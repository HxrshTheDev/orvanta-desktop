"""SkydiveInferenceEngine: adapts Skydive providers to OpenJarvis InferenceEngine."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, Callable, Dict, List

import httpx

from openjarvis.core.types import Message as OJMessage, Role as OJRole
from openjarvis.engine._base import EngineConnectionError, messages_to_dicts
from openjarvis.engine._stubs import InferenceEngine, StreamChunk
from skydive_agent.inference_policy import assert_inference_allowed
from skydive_agent.providers._http import client as pooled_http_client
from skydive_agent.providers.base import Message as SkydiveMessage, ProviderError
from skydive_agent.providers.nvidia import NvidiaProvider
from skydive_agent.redact import redact, redact_provider_text

logger = logging.getLogger(__name__)


def _to_skydive_messages(messages: Sequence[OJMessage]) -> list[SkydiveMessage]:
    out: list[SkydiveMessage] = []
    for msg in messages:
        role = msg.role.value if isinstance(msg.role, OJRole) else str(msg.role)
        # Skydive Message roles are "system" | "user" | "assistant"
        if role == "tool":
            role = "user"
            content = f"[Tool result ({msg.name or 'tool'})]: {msg.text}"
        elif msg.tool_calls:
            calls_desc = "; ".join(f"{tc.name}({tc.arguments})" for tc in msg.tool_calls)
            content = f"{msg.text}\n[Tool calls: {calls_desc}]".strip()
        else:
            content = msg.text
        if role not in ("system", "user", "assistant"):
            role = "user"
        out.append(SkydiveMessage(role=role, content=content))
    return out


def _supports_openai_chat(provider: Any) -> bool:
    return (
        hasattr(provider, "base_url")
        and hasattr(provider, "headers")
        and hasattr(provider, "model")
        and bool(getattr(provider, "base_url", ""))
        and getattr(provider, "vendor", "") not in ("fake", "chatgpt", "anthropic", "gemini")
    )


class SkydiveInferenceEngine(InferenceEngine):
    """Bridges an instantiated Skydive provider into OpenJarvis agents.

    Reuses Skydive's Credential Manager keys, NVIDIA NIM multi-key 401/429
    rotation, OpenRouter reasoning fallback, local engines, and redaction.
    """

    engine_id = "skydive-provider"
    is_cloud = True

    def __init__(
        self,
        provider: Any,
        *,
        provider_spec: str,
        loop: asyncio.AbstractEventLoop | None = None,
        on_delta: Callable[[str], None] | None = None,
        stop_check: Callable[[], bool] | None = None,
    ) -> None:
        self._provider = provider
        self._provider_spec = provider_spec
        self._vendor = getattr(provider, "vendor", provider_spec.split(":", 1)[0])
        self.engine_id = f"skydive:{self._vendor}"
        self.is_cloud = self._vendor not in ("ollama", "lmstudio", "fake")
        self._loop = loop
        self._on_delta = on_delta
        self._stop_check = stop_check
        self._last_native_tools_supported: bool | None = None

    def _check_cancelled(self) -> None:
        if self._stop_check is not None and self._stop_check():
            raise EngineConnectionError("Stopped by user")

    def _run_coro(self, coro: Any) -> Any:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is None:
            if self._loop is not None and self._loop.is_running():
                return asyncio.run_coroutine_threadsafe(coro, self._loop).result()
            return asyncio.run(coro)
        # Called inside an event loop unexpectedly — run in dedicated worker thread
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: asyncio.run(coro)).result()

    def _candidate_keys(self) -> list[str | None]:
        if isinstance(self._provider, NvidiaProvider):
            keys = list(getattr(self._provider, "_keys", []) or [])
            if keys:
                return keys
        return [getattr(self._provider, "_key", None)]

    def _headers_for_key(self, key: str | None) -> dict[str, str]:
        orig_key = getattr(self._provider, "_key", None)
        try:
            if hasattr(self._provider, "_key"):
                self._provider._key = key
            hdrs = dict(self._provider.headers())
            return hdrs
        finally:
            if hasattr(self._provider, "_key"):
                self._provider._key = orig_key

    async def _stream_openai_native(
        self,
        messages: Sequence[OJMessage],
        *,
        model: str,
        temperature: float,
        max_tokens: int,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
    ) -> Dict[str, Any]:
        base_url = str(self._provider.base_url).rstrip("/")
        url = f"{base_url}/chat/completions"
        actual_model = getattr(self._provider, "model", model)
        payload: Dict[str, Any] = {
            "model": actual_model,
            "messages": messages_to_dicts(messages),
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice or "auto"
        if getattr(self._provider, "think_off", False):
            payload.update({"reasoning_effort": "none", "think": False})
        elif getattr(self._provider, "reasoning_effort", ""):
            payload["reasoning_effort"] = self._provider.reasoning_effort
        if self._vendor == "openrouter":
            if getattr(self._provider, "reasoning_required", False):
                payload["reasoning"] = {"effort": "low", "exclude": True}
                payload["max_tokens"] = max_tokens + 2048
            else:
                payload["reasoning"] = {"enabled": False}

        keys = self._candidate_keys()
        assert_inference_allowed(kind="openjarvis_inference", target=f"{self._provider_spec}:{base_url}")
        last_err: Exception | None = None
        for idx, key in enumerate(keys):
            self._check_cancelled()
            headers = self._headers_for_key(key)
            content_parts: list[str] = []
            tool_acc: dict[int, dict[str, str]] = {}
            usage: Dict[str, Any] = {}
            finish_reason = "stop"
            http_client = pooled_http_client(base_url)

            try:
                async with http_client.stream("POST", url, headers=headers, json=payload) as resp:
                    if resp.status_code in (401, 429) and idx + 1 < len(keys):
                        last_err = ProviderError(
                            f"HTTP {resp.status_code} from {self._vendor}",
                            status=resp.status_code,
                        )
                        continue
                    if resp.status_code == 400 and tools:
                        body_txt = (await resp.aread()).decode("utf-8", errors="replace")
                        if self._vendor == "openrouter" and "reasoning is mandatory" in body_txt.lower():
                            self._provider.reasoning_required = True
                            payload["reasoning"] = {"effort": "low", "exclude": True}
                            payload["max_tokens"] = max_tokens + 2048
                            continue
                        # Endpoint/model rejected `tools` parameter — retry once without tools
                        payload.pop("tools", None)
                        payload.pop("tool_choice", None)
                        self._last_native_tools_supported = False
                        tools = None
                        async with http_client.stream("POST", url, headers=headers, json=payload) as resp2:
                            if resp2.status_code >= 400:
                                detail = (await resp2.aread()).decode("utf-8", errors="replace")
                                raise EngineConnectionError(
                                    redact_provider_text(f"HTTP {resp2.status_code} from {self._vendor}: {detail[:300]}")
                                )
                            async for line in resp2.aiter_lines():
                                self._check_cancelled()
                                self._consume_sse_line(line, content_parts, tool_acc, usage)
                            return self._finalize_chat_result(actual_model, content_parts, tool_acc, usage, finish_reason)
                    if resp.status_code >= 400:
                        detail = (await resp.aread()).decode("utf-8", errors="replace")
                        raise EngineConnectionError(
                            redact_provider_text(f"HTTP {resp.status_code} from {self._vendor}: {detail[:300]}")
                        )
                    async for line in resp.aiter_lines():
                        self._check_cancelled()
                        fr = self._consume_sse_line(line, content_parts, tool_acc, usage)
                        if fr:
                            finish_reason = fr
                    self._last_native_tools_supported = True if tools else self._last_native_tools_supported
                    return self._finalize_chat_result(actual_model, content_parts, tool_acc, usage, finish_reason)
            except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPError) as exc:
                last_err = exc
                if idx + 1 < len(keys):
                    continue
                raise EngineConnectionError(redact(f"{self._vendor} connection error: {exc}")) from exc
            except ProviderError as exc:
                raise EngineConnectionError(redact(str(exc))) from exc

        raise EngineConnectionError(redact(str(last_err or f"{self._vendor} failed")))

    def _consume_sse_line(
        self,
        line: str,
        content_parts: list[str],
        tool_acc: dict[int, dict[str, str]],
        usage: Dict[str, Any],
    ) -> str | None:
        if not line or not line.startswith("data:"):
            return None
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            return None
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(ev.get("usage"), dict):
            usage.update(ev["usage"])
        choices = ev.get("choices") or []
        if not choices:
            return None
        c0 = choices[0]
        delta = c0.get("delta") or {}
        text = delta.get("content")
        if text:
            content_parts.append(text)
            if self._on_delta is not None:
                self._on_delta(text)
        for tc in delta.get("tool_calls") or []:
            index = int(tc.get("index", 0))
            slot = tool_acc.setdefault(index, {"id": "", "name": "", "arguments": ""})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name"):
                slot["name"] += fn["name"]
            if fn.get("arguments"):
                slot["arguments"] += fn["arguments"]
        return c0.get("finish_reason")

    @staticmethod
    def _finalize_chat_result(
        model: str,
        content_parts: list[str],
        tool_acc: dict[int, dict[str, str]],
        usage: Dict[str, Any],
        finish_reason: str,
    ) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "content": "".join(content_parts),
            "usage": {
                "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                "total_tokens": int(usage.get("total_tokens", 0) or 0),
            },
            "model": model,
            "finish_reason": finish_reason,
        }
        if tool_acc:
            out["tool_calls"] = [
                {
                    "id": tool_acc[i]["id"] or f"call_{i}",
                    "name": tool_acc[i]["name"],
                    "arguments": tool_acc[i]["arguments"] or "{}",
                }
                for i in sorted(tool_acc)
            ]
        return out

    async def _stream_via_provider(
        self,
        messages: Sequence[OJMessage],
        *,
        max_tokens: int,
    ) -> Dict[str, Any]:
        s_msgs = _to_skydive_messages(messages)
        parts: list[str] = []
        try:
            async for delta in self._provider.stream(s_msgs, max_tokens=max_tokens):
                self._check_cancelled()
                piece = str(delta)
                if piece:
                    parts.append(piece)
                    if self._on_delta is not None:
                        self._on_delta(piece)
        except Exception as exc:
            raise EngineConnectionError(redact(str(exc))) from exc
        content = "".join(parts)
        return {
            "content": content,
            "usage": {
                "prompt_tokens": 0,
                "completion_tokens": max(1, len(content) // 4) if content else 0,
                "total_tokens": max(1, len(content) // 4) if content else 0,
            },
            "model": getattr(self._provider, "model", self._provider_spec),
            "finish_reason": "stop",
        }

    def generate(
        self,
        messages: Sequence[OJMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        self._check_cancelled()
        assert_inference_allowed(kind="openjarvis_inference", target=self._provider_spec)
        tools = kwargs.get("tools")
        tool_choice = kwargs.get("tool_choice")
        t0 = time.monotonic()
        if _supports_openai_chat(self._provider):
            res = self._run_coro(
                self._stream_openai_native(
                    messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    tools=tools,
                    tool_choice=tool_choice,
                )
            )
        else:
            res = self._run_coro(self._stream_via_provider(messages, max_tokens=max_tokens))
        res.setdefault("latency_seconds", round(time.monotonic() - t0, 3))
        return res

    async def stream(
        self,
        messages: Sequence[OJMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[str]:
        assert_inference_allowed(kind="openjarvis_inference", target=self._provider_spec)
        s_msgs = _to_skydive_messages(messages)
        try:
            async for delta in self._provider.stream(s_msgs, max_tokens=max_tokens):
                self._check_cancelled()
                piece = str(delta)
                if piece:
                    yield piece
        except Exception as exc:
            raise EngineConnectionError(redact(str(exc))) from exc

    async def stream_full(
        self,
        messages: Sequence[OJMessage],
        *,
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        res = await asyncio.to_thread(
            self.generate,
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            **kwargs,
        )
        if res.get("content"):
            yield StreamChunk(content=res["content"])
        if res.get("tool_calls"):
            yield StreamChunk(tool_calls=res["tool_calls"], finish_reason=res.get("finish_reason"))
        yield StreamChunk(finish_reason=res.get("finish_reason", "stop"), usage=res.get("usage"))

    def list_models(self) -> List[str]:
        m = getattr(self._provider, "model", None) or self._provider_spec
        return [str(m)]

    def health(self) -> bool:
        return self._provider is not None

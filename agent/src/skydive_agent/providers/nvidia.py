"""NVIDIA NIM vision-language streaming provider with automatic multi-key rotation."""

from __future__ import annotations

import os
from pathlib import Path
from typing import AsyncIterator, Sequence

from ..redact import remember_secret
from .base import Frame, Message, ProviderError, ToolSpec
from .openai_compatible import OpenAICompatibleProvider

NVIDIA_KEY_VARS: tuple[str, ...] = ("NVIDIA_API_KEY", "NVIDIA_API_KEY_2", "NVIDIA_API_KEY_3")
DEFAULT_NVIDIA_URL = "https://integrate.api.nvidia.com/v1"


def _clean_secret(raw: str | None) -> str:
    s = (raw or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1].strip()
    return s.strip("\"'").strip()


def _strip_nvidia_prefix(model: str) -> str:
    cleaned = model.strip()
    while cleaned.lower().startswith("nvidia:"):
        cleaned = cleaned[len("nvidia:") :].strip()
    return cleaned


def _hermes_opt_in_enabled() -> bool:
    return os.environ.get("SKYDIVE_ALLOW_HERMES_ENV", "").strip().lower() in ("1", "true", "yes")


def default_env_files(*, allow_hermes_env: bool = False) -> tuple[Path, ...]:
    """Return user .env paths checked for NVIDIA NIM keys.

    %USERPROFILE%\\.hermes\\.env is disabled by default and loaded ONLY when explicitly
    opted in via allow_hermes_env=True or SKYDIVE_ALLOW_HERMES_ENV=1.
    """
    home = Path.home()
    if allow_hermes_env or _hermes_opt_in_enabled():
        return (home / ".env", home / ".hermes" / ".env")
    return (home / ".env",)


def _parse_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a dotenv file without mutating os.environ."""
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        cleaned = _clean_secret(val)
        if key and cleaned:
            out[key] = cleaned
    return out


def resolve_nvidia_keys(
    config=None,
    env_files: Sequence[Path] | None = None,
    *,
    allow_hermes_env: bool = False,
) -> list[str]:
    """Return ordered unique NVIDIA NIM API keys from Credential Manager/env and .env files."""
    var_names: list[str] = []
    if config is not None:
        for name in config.key_envs.get("nvidia", []):
            if name and name not in var_names:
                var_names.append(name)
    for name in NVIDIA_KEY_VARS:
        if name not in var_names:
            var_names.append(name)

    keys: list[str] = []
    seen: set[str] = set()

    def add(raw: str | None) -> None:
        cleaned = _clean_secret(raw)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            remember_secret(cleaned)
            keys.append(cleaned)

    # Process env first (includes Credential Manager Skydive/api/nvidia -> NVIDIA_API_KEY)
    for name in var_names:
        add(os.environ.get(name))

    # Optional user-level .env (.hermes/.env disabled unless explicitly opted in)
    files = default_env_files(allow_hermes_env=allow_hermes_env) if env_files is None else env_files
    for env_file in files:
        parsed = _parse_env_file(env_file)
        for name in var_names:
            add(parsed.get(name))

    return keys


class NvidiaProvider(OpenAICompatibleProvider):
    """OpenAI-compatible NVIDIA NIM client with automatic 401/429 multi-key rotation."""

    vendor = "nvidia"

    def __init__(
        self,
        model: str,
        api_keys: Sequence[str],
        base_url: str = DEFAULT_NVIDIA_URL,
    ):
        self._keys: list[str] = []
        for raw in api_keys:
            cleaned = _clean_secret(raw)
            if cleaned and cleaned not in self._keys:
                remember_secret(cleaned)
                self._keys.append(cleaned)
        self._key_index = 0
        self._send_reasoning_none = True
        initial_key = self._keys[0] if self._keys else None
        super().__init__(_strip_nvidia_prefix(model), initial_key, base_url or DEFAULT_NVIDIA_URL, vendor="nvidia")

    def headers(self) -> dict[str, str]:
        if not self._keys:
            raise ProviderError(
                "no NVIDIA NIM API key (set NVIDIA_API_KEY or save it in Settings -> AI Model Provider)"
            )
        self._key = self._keys[self._key_index % len(self._keys)]
        return super().headers()

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        self.model = _strip_nvidia_prefix(self.model)
        p = super().payload(messages, images, max_tokens)
        if self._send_reasoning_none and "reasoning_effort" not in p:
            # Skip slow internal reasoning traces on NIM models like Nemotron 3.5 unless unsupported.
            p["reasoning_effort"] = "none"
        return p

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self._keys:
            raise ProviderError(
                "no NVIDIA NIM API key (set NVIDIA_API_KEY or save it in Settings -> AI Model Provider)"
            )
        total = len(self._keys)
        start_idx = self._key_index % total
        for attempt in range(total):
            idx = (start_idx + attempt) % total
            self._key_index = idx
            self._key = self._keys[idx]
            yielded = False
            try:
                async for text in super().stream(messages, images=images, tools=tools, max_tokens=max_tokens):
                    yielded = True
                    yield text
                return
            except ProviderError as exc:
                if (
                    exc.status == 400
                    and self._send_reasoning_none
                    and not yielded
                    and "reasoning_effort" in str(exc).lower()
                ):
                    self._send_reasoning_none = False
                    async for text in super().stream(messages, images=images, tools=tools, max_tokens=max_tokens):
                        yielded = True
                        yield text
                    return
                # Rotate on 401 (bad/stale CredMan key -> .env fallback) and 429 rate-limits.
                if exc.status in (401, 429) and not yielded and attempt + 1 < total:
                    self._key_index = (idx + 1) % total
                    continue
                raise


def create(model: str, config) -> NvidiaProvider:
    keys = resolve_nvidia_keys(config)
    base_url = config.base_url("nvidia") or DEFAULT_NVIDIA_URL
    return NvidiaProvider(model, keys, base_url)

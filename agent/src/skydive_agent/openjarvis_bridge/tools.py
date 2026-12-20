"""Unified Skydive tool adapter for OpenJarvis agents.

All OpenJarvis tool calls construct a TypedAction and execute strictly through
Skydive's shared UnifiedActionPipeline (SafetyGate + confirmations + KillSwitch).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Optional

from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec
from skydive_agent.action_protocol import TypedAction, UnifiedActionPipeline, is_protected_fs_path
from skydive_agent.redact import redact
from skydive_agent.safety.killswitch import KillSwitch


class SkydiveActionBridge:
    """Thread-safe bridge submitting OpenJarvis TypedActions into UnifiedActionPipeline."""

    def __init__(
        self,
        *,
        loop: asyncio.AbstractEventLoop,
        bridge: Any,
        gate: Any,
        executor: Any,
        ring: Any,
        killswitch: KillSwitch,
        bus: EventBus,
        task_id: str,
        emit_async: Callable[[str, dict[str, Any]], None],
        confirm_cb: Any = None,
    ) -> None:
        self.loop = loop
        self.bridge = bridge
        self.gate = gate
        self.executor = executor
        self.ring = ring
        self.killswitch = killswitch
        self.bus = bus
        self.task_id = task_id
        self.emit_async = emit_async

        async def _emit(kind: str, payload: dict[str, Any]) -> None:
            emit_async(kind, payload)

        self.pipeline = UnifiedActionPipeline(
            gate=gate,
            executor=executor,
            bridge=bridge,
            ring=ring,
            killswitch=killswitch,
            confirm_cb=confirm_cb,
            emit_cb=_emit,
        )

    def _run_on_loop(self, coro: Any) -> Any:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            raise RuntimeError("SkydiveActionBridge must run from a worker thread when loop is active")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return fut.result(timeout=135.0)

    def run_typed_action(self, action: TypedAction, tool_name: str) -> ToolResult:
        res = self._run_on_loop(self.pipeline.authorize_and_execute(action, engine="openjarvis"))
        if not res.ok and res.verdict_action == "deny":
            self.bus.publish(
                EventType.CAPABILITY_DENIED,
                {"tool": tool_name, "verb": action.verb, "reason": res.verdict_reason or res.error or "denied"},
            )
        return ToolResult(tool_name=tool_name, content=res.output, success=res.ok)


class DesktopObserveTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_observe",
            description="Inspect the current Windows desktop state: active window, display bounds, and numbered visible UI elements (#1, #2, ...).",
            parameters={"type": "object", "properties": {}, "required": []},
            required_capabilities=("desktop:observe",),
            timeout_seconds=15.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        action = TypedAction(
            capability="desktop.observe",
            verb="desktop_observe",
            params={},
            target="active_desktop",
            cancellation_id=self._ab.task_id,
            timeout_s=15.0,
        )
        return self._ab.run_typed_action(action, "desktop_observe")


class DesktopClickTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_click",
            description="Click at normalized desktop coordinates (0..1000) or double-click when double_click is true. Subject to Skydive SafetyGate and confirmations.",
            parameters={
                "type": "object",
                "properties": {
                    "x": {"type": "integer", "description": "Horizontal coordinate in 0..1000 space"},
                    "y": {"type": "integer", "description": "Vertical coordinate in 0..1000 space"},
                    "double_click": {"type": "boolean", "description": "Double click instead of single click"},
                },
                "required": ["x", "y"],
            },
            required_capabilities=("desktop:input",),
        )

    def execute(self, **params: Any) -> ToolResult:
        verb = "double" if params.get("double_click") else "click"
        action = TypedAction(
            capability="desktop.input",
            verb=verb,
            params={"x": int(params["x"]), "y": int(params["y"])},
            target="pointer",
            cancellation_id=self._ab.task_id,
            destructive=True,
        )
        return self._ab.run_typed_action(action, "desktop_click")


class DesktopTypeTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_type",
            description="Type text into the currently focused desktop window via Skydive SafetyGate.",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Text to type"}},
                "required": ["text"],
            },
            required_capabilities=("desktop:input",),
        )

    def execute(self, **params: Any) -> ToolResult:
        action = TypedAction(
            capability="desktop.input",
            verb="type",
            params={"text": str(params["text"])},
            target="focused_window",
            cancellation_id=self._ab.task_id,
            destructive=True,
        )
        return self._ab.run_typed_action(action, "desktop_type")


class DesktopPressTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_press",
            description="Press a key or hotkey chord (e.g. 'enter', 'ctrl+c', 'alt+tab') via Skydive SafetyGate.",
            parameters={
                "type": "object",
                "properties": {"keys": {"type": "string", "description": "Key name or chord"}},
                "required": ["keys"],
            },
            required_capabilities=("desktop:input",),
        )

    def execute(self, **params: Any) -> ToolResult:
        action = TypedAction(
            capability="desktop.input",
            verb="press",
            params={"keys": str(params["keys"])},
            target="focused_window",
            cancellation_id=self._ab.task_id,
            destructive=True,
        )
        return self._ab.run_typed_action(action, "desktop_press")


class DesktopScrollTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_scroll",
            description="Scroll the active window vertically by wheel clicks (negative scrolls down).",
            parameters={
                "type": "object",
                "properties": {"dy": {"type": "integer", "description": "Scroll wheel delta (-20..20)"}},
                "required": ["dy"],
            },
            required_capabilities=("desktop:input",),
        )

    def execute(self, **params: Any) -> ToolResult:
        action = TypedAction(
            capability="desktop.input",
            verb="scroll",
            params={"dy": int(params["dy"])},
            target="focused_window",
            cancellation_id=self._ab.task_id,
        )
        return self._ab.run_typed_action(action, "desktop_scroll")


class DesktopOpenAppTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_open_app",
            description="Open a Windows application by safe name (e.g. 'Notepad', 'Calculator') or safe https URL via Skydive SafetyGate.",
            parameters={
                "type": "object",
                "properties": {"target": {"type": "string", "description": "Application name or URL"}},
                "required": ["target"],
            },
            required_capabilities=("desktop:open",),
        )

    def execute(self, **params: Any) -> ToolResult:
        target = str(params["target"])
        action = TypedAction(
            capability="desktop.open",
            verb="open",
            params={"target": target},
            target=target,
            cancellation_id=self._ab.task_id,
            destructive=True,
        )
        return self._ab.run_typed_action(action, "desktop_open_app")


class DesktopElementTool(BaseTool):
    is_local = True

    def __init__(self, action_bridge: SkydiveActionBridge) -> None:
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="desktop_element_action",
            description="Act on a numbered UI element (#N from desktop_observe): 'press', 'focus', or 'type'.",
            parameters={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["press", "focus", "type"]},
                    "element_id": {"type": "integer", "description": "Element number N from desktop_observe"},
                    "text": {"type": "string", "description": "Required when action is 'type'"},
                },
                "required": ["action", "element_id"],
            },
            required_capabilities=("desktop:input",),
        )

    def execute(self, **params: Any) -> ToolResult:
        act = str(params["action"]).strip().lower()
        el_id = int(params["element_id"])
        if act == "press":
            verb, p = "el_press", {"el": el_id}
        elif act == "focus":
            verb, p = "el_focus", {"el": el_id}
        elif act == "type":
            verb, p = "el_type", {"el": el_id, "text": str(params.get("text", ""))}
        else:
            return ToolResult(tool_name="desktop_element_action", content=f"Unsupported action: {act}", success=False)
        action = TypedAction(
            capability="desktop.input",
            verb=verb,
            params=p,
            target=f"#{el_id}",
            cancellation_id=self._ab.task_id,
            destructive=(act != "focus"),
        )
        return self._ab.run_typed_action(action, "desktop_element_action")


class SafeFileReadTool(BaseTool):
    is_local = True

    def __init__(self, killswitch: KillSwitch, action_bridge: Optional[SkydiveActionBridge] = None) -> None:
        self._killswitch = killswitch
        self._ab = action_bridge

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="file_read_safe",
            description="Read a UTF-8 text file safely (protected system, SSH, .env, and credential directories are blocked; secrets redacted).",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read"},
                    "max_chars": {"type": "integer", "description": "Maximum characters to return (default 4000)"},
                },
                "required": ["path"],
            },
            required_capabilities=("file:read",),
        )

    def execute(self, **params: Any) -> ToolResult:
        raw_path = str(params.get("path", "")).strip()
        if not raw_path:
            return ToolResult(tool_name="file_read_safe", content="Missing file path", success=False)
        action = TypedAction(
            capability="fs.read",
            verb="fs_read",
            params={"path": raw_path, "max_chars": int(params.get("max_chars", 4000))},
            target=raw_path,
            cancellation_id=self._ab.task_id if self._ab else "",
        )
        if self._ab is not None:
            return self._ab.run_typed_action(action, "file_read_safe")
        if self._killswitch.stopped:
            return ToolResult(tool_name="file_read_safe", content="Aborted: emergency stop active.", success=False)
        target = Path(raw_path).expanduser().resolve()
        if is_protected_fs_path(target):
            return ToolResult(
                tool_name="file_read_safe",
                content=f"Denied: '{target.name}' is inside a protected or credential path.",
                success=False,
            )
        if not target.is_file():
            return ToolResult(tool_name="file_read_safe", content=f"File not found: {target}", success=False)
        limit = max(100, min(int(params.get("max_chars", 4000)), 16000))
        return ToolResult(
            tool_name="file_read_safe",
            content=redact(target.read_text(encoding="utf-8", errors="replace")[:limit]),
            success=True,
        )


class IsolatedMemorySearchTool(BaseTool):
    is_local = True

    def __init__(self, memory_store: Any) -> None:
        self._mem = memory_store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_search",
            description="Search Skydive's isolated local FTS5 knowledge memory.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "description": "Number of results (1..10)"},
                },
                "required": ["query"],
            },
            required_capabilities=("memory:read",),
        )

    def execute(self, **params: Any) -> ToolResult:
        hits = self._mem.retrieve(str(params.get("query", "")), top_k=int(params.get("top_k", 5)))
        if not hits:
            return ToolResult(tool_name="memory_search", content="No matching memory entries found.", success=True)
        lines = [f"- [{h.source or 'note'}] (score={h.score}): {h.content}" for h in hits]
        return ToolResult(tool_name="memory_search", content=redact("\n".join(lines)), success=True)


class IsolatedMemoryStoreTool(BaseTool):
    is_local = True

    def __init__(self, memory_store: Any) -> None:
        self._mem = memory_store

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="memory_store",
            description="Save a durable non-secret fact or note into Skydive's isolated memory.",
            parameters={
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "source": {"type": "string"},
                },
                "required": ["content"],
            },
            required_capabilities=("memory:write",),
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            doc_id = self._mem.store(str(params.get("content", "")), source=str(params.get("source", "agent")))
            return ToolResult(tool_name="memory_store", content=f"Stored memory entry {doc_id}", success=True)
        except Exception as exc:
            return ToolResult(tool_name="memory_store", content=redact(str(exc)), success=False)


def build_skydive_tools(
    action_bridge: SkydiveActionBridge,
    *,
    killswitch: KillSwitch,
    memory_store: Optional[Any] = None,
) -> list[BaseTool]:
    """Build the ordered list of permission-gated tools exposed to OpenJarvis agents."""
    tools: list[BaseTool] = [
        DesktopObserveTool(action_bridge),
        DesktopClickTool(action_bridge),
        DesktopTypeTool(action_bridge),
        DesktopPressTool(action_bridge),
        DesktopScrollTool(action_bridge),
        DesktopOpenAppTool(action_bridge),
        DesktopElementTool(action_bridge),
        SafeFileReadTool(killswitch, action_bridge=action_bridge),
    ]
    if memory_store is not None:
        tools.append(IsolatedMemorySearchTool(memory_store))
        tools.append(IsolatedMemoryStoreTool(memory_store))
    return tools

"""OpenJarvis runtime manager, agent dispatch, event forwarding, and traces."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable

from openjarvis.core.events import Event, EventBus, EventType
from openjarvis.core.types import Conversation, Message as OJMessage, Role as OJRole
from openjarvis.traces.collector import TraceCollector
from openjarvis.traces.store import TraceStore
from skydive_agent.redact import redact

from .engine import SkydiveInferenceEngine
from .memory_store import SkydiveSQLiteMemory
from .tools import SkydiveActionBridge, build_skydive_tools

SUPPORTED_OPENJARVIS_AGENTS: tuple[dict[str, Any], ...] = (
    {
        "id": "openjarvis:orchestrator",
        "label": "OpenJarvis Orchestrator",
        "backend": "openjarvis",
        "oj_agent": "orchestrator",
        "description": "Multi-turn reasoning & gated Skydive tools via OpenJarvis Orchestrator",
        "supports_tools": True,
    },
    {
        "id": "openjarvis:react",
        "label": "OpenJarvis ReAct",
        "backend": "openjarvis",
        "oj_agent": "native_react",
        "description": "Thought/Action/Observation loop with gated Skydive tools",
        "supports_tools": True,
    },
    {
        "id": "openjarvis:simple",
        "label": "OpenJarvis Direct (No Tools)",
        "backend": "openjarvis",
        "oj_agent": "simple",
        "description": "Fast single-turn OpenJarvis response without desktop tool invocation",
        "supports_tools": False,
    },
)

MAX_TRACES_RETAINED = 200


def get_openjarvis_data_dir() -> Path:
    override = os.environ.get("SKYDIVE_DATA_DIR", "").strip()
    base = Path(override) if override else (Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "Skydive")
    root = base / "openjarvis"
    root.mkdir(parents=True, exist_ok=True)
    return root


def available_openjarvis_agents() -> list[dict[str, Any]]:
    from . import openjarvis_available

    if not openjarvis_available():
        return []
    import openjarvis.agents  # noqa: F401
    from openjarvis.core.registry import AgentRegistry

    return [dict(item) for item in SUPPORTED_OPENJARVIS_AGENTS if AgentRegistry.contains(str(item["oj_agent"]))]


def _redact_obj(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {k: _redact_obj(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    return value


def _scrub_trace(trace: Any) -> None:
    trace.query = redact(trace.query)
    trace.result = redact(trace.result)
    trace.metadata = _redact_obj(trace.metadata)
    trace.messages = _redact_obj(trace.messages)
    for step in trace.steps:
        step.input = _redact_obj(step.input)
        step.output = _redact_obj(step.output)
        step.metadata = _redact_obj(step.metadata)


def _prune_old_traces(store: TraceStore, keep: int = MAX_TRACES_RETAINED) -> int:
    try:
        total = store.count()
        if total <= keep:
            return 0
        excess = total - keep
        with store._db_lock, store._conn:
            rows = store._conn.execute(
                "SELECT trace_id FROM traces ORDER BY started_at ASC LIMIT ?", (excess,)
            ).fetchall()
            ids = [r[0] for r in rows]
            if not ids:
                return 0
            placeholders = ",".join("?" for _ in ids)
            store._conn.execute(f"DELETE FROM trace_steps WHERE trace_id IN ({placeholders})", ids)
            store._conn.execute(f"DELETE FROM traces WHERE trace_id IN ({placeholders})", ids)
            return len(ids)
    except Exception:
        return 0


class OpenJarvisRuntime:
    """Manages isolated OpenJarvis EventBus, SQLite memory, and TraceStore."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = (data_dir or get_openjarvis_data_dir()).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.bus = EventBus()
        self._memory: SkydiveSQLiteMemory | None = None
        self._traces: TraceStore | None = None

    @property
    def memory_db_path(self) -> Path:
        return self.data_dir / "memory.db"

    @property
    def traces_db_path(self) -> Path:
        return self.data_dir / "traces.db"

    def get_memory(self) -> SkydiveSQLiteMemory:
        if self._memory is None:
            self._memory = SkydiveSQLiteMemory(self.memory_db_path, bus=self.bus)
        return self._memory

    def get_traces(self) -> TraceStore:
        if self._traces is None:
            self._traces = TraceStore(self.traces_db_path)
        return self._traces

    @classmethod
    def status_snapshot(cls, settings: dict[str, Any]) -> dict[str, Any]:
        from . import openjarvis_available

        avail = openjarvis_available()
        data_dir = get_openjarvis_data_dir()
        mem_count = 0
        trace_count = 0
        mem_db = data_dir / "memory.db"
        trace_db = data_dir / "traces.db"
        if avail and mem_db.is_file():
            try:
                ms = SkydiveSQLiteMemory(mem_db)
                mem_count = ms.count()
                ms.close()
            except Exception:
                pass
        if avail and trace_db.is_file():
            try:
                ts = TraceStore(trace_db)
                trace_count = ts.count()
                ts.close()
            except Exception:
                pass
        return {
            "available": avail,
            "enabled": bool(settings.get("openjarvis_enabled", True)) and avail,
            "execution_mode": str(settings.get("execution_mode") or "hybrid"),
            "openjarvis_agent": str(settings.get("openjarvis_agent") or "openjarvis:orchestrator"),
            "agent": str(settings.get("agent_profile") or "hybrid"),
            "memory_enabled": bool(settings.get("openjarvis_memory_enabled", False)),
            "traces_enabled": bool(settings.get("openjarvis_traces_enabled", True)),
            "memory_entries": mem_count,
            "trace_count": trace_count,
            "data_dir": str(data_dir),
            "telemetry": "disabled",
            "agents": available_openjarvis_agents(),
        }

    def list_recent_traces(self, limit: int = 20) -> list[dict[str, Any]]:
        store = self.get_traces()
        traces = store.list_traces(limit=max(1, min(limit, 100)))
        out: list[dict[str, Any]] = []
        for tr in traces:
            out.append(
                {
                    "trace_id": tr.trace_id,
                    "query": redact(tr.query),
                    "agent": tr.agent,
                    "model": tr.model,
                    "engine": tr.engine,
                    "result": redact(tr.result)[:400],
                    "outcome": tr.outcome,
                    "started_at": tr.started_at,
                    "ended_at": tr.ended_at,
                    "total_tokens": tr.total_tokens,
                    "total_latency_seconds": round(tr.total_latency_seconds, 3),
                    "step_count": len(tr.steps),
                }
            )
        return out

    def close(self) -> None:
        if self._memory is not None:
            try:
                self._memory.close()
            except Exception:
                pass
            self._memory = None
        if self._traces is not None:
            try:
                self._traces._conn.close()
            except Exception:
                pass
            self._traces = None


def _build_conversation_from_history(history: list[dict[str, Any]], max_items: int = 6) -> Conversation:
    conv = Conversation()
    for item in reversed(history[:max_items]):
        q = redact(str(item.get("text") or "").strip())
        a = redact(str(item.get("summary") or "").strip())
        if q:
            conv.add(OJMessage(role=OJRole.USER, content=q))
        if a:
            conv.add(OJMessage(role=OJRole.ASSISTANT, content=a))
    return conv


async def run_openjarvis_task(
    *,
    runtime: OpenJarvisRuntime,
    bridge: Any,
    text: str,
    task_id: str,
    agent_profile: str,
    mode: str,
    cfg: Any,
    provider: Any,
    gate: Any,
    executor: Any,
    ring: Any,
    killswitch: Any,
    emit_async: Callable[[str, dict[str, Any]], None],
    memory_enabled: bool,
    traces_enabled: bool,
) -> dict[str, Any]:
    """Execute one user task via an OpenJarvis agent on top of Skydive safety/tools."""
    import openjarvis.agents  # noqa: F401
    from openjarvis.agents._stubs import AgentContext
    from openjarvis.core.registry import AgentRegistry

    loop = asyncio.get_running_loop()
    spec_map = {item["id"]: item for item in SUPPORTED_OPENJARVIS_AGENTS if item["backend"] == "openjarvis"}
    agent_meta = spec_map.get(agent_profile, spec_map["openjarvis:orchestrator"])
    oj_agent_key = str(agent_meta["oj_agent"])

    stream_buf: list[str] = []

    def on_delta(chunk: str) -> None:
        stream_buf.append(chunk)
        joined = "".join(stream_buf)
        if "\n" in chunk or len(joined) >= 80:
            clean = redact(joined).strip()
            if clean:
                emit_async("assistant.say", {"task_id": task_id, "text": clean, "final": False})
            stream_buf.clear()

    engine = SkydiveInferenceEngine(
        provider,
        provider_spec=cfg.provider,
        loop=loop,
        on_delta=on_delta,
        stop_check=lambda: killswitch.stopped,
    )

    mem_store = runtime.get_memory() if memory_enabled else None
    action_bridge = SkydiveActionBridge(
        loop=loop,
        bridge=bridge,
        gate=gate,
        executor=executor,
        ring=ring,
        killswitch=killswitch,
        bus=runtime.bus,
        task_id=task_id,
        emit_async=emit_async,
    )
    tools = build_skydive_tools(action_bridge, killswitch=killswitch, memory_store=mem_store)

    def before_tool_call(_name: str, _args: dict[str, Any]) -> bool:
        return not killswitch.stopped

    unsubs: list[Callable[[], None]] = []

    def _on_bus_event(ev: Event) -> None:
        etype = ev.event_type
        d = ev.data or {}
        if etype == EventType.INFERENCE_START:
            emit_async("plan.step", {"task_id": task_id, "text": f"OpenJarvis inference ({d.get('model', '')})"})
        elif etype == EventType.INFERENCE_END:
            tok = d.get("tokens") or d.get("total_tokens")
            dur = d.get("duration_seconds")
            suffix = f" ({dur:.2f}s" + (f", {tok} tok" if tok else "") + ")" if isinstance(dur, (int, float)) else ""
            emit_async("plan.step", {"task_id": task_id, "text": f"Model step complete{suffix}"})
        elif etype == EventType.TOOL_CALL_START:
            emit_async(
                "plan.step",
                {"task_id": task_id, "text": redact(f"OpenJarvis tool: {d.get('tool', '')} {d.get('arguments', {})}")},
            )
        elif etype == EventType.TOOL_CALL_END:
            if not d.get("success", True):
                emit_async(
                    "plan.step",
                    {"task_id": task_id, "text": redact(f"Tool failed: {d.get('tool', '')}"), "is_error": True},
                )
        elif etype == EventType.MEMORY_RETRIEVE:
            emit_async(
                "plan.step",
                {"task_id": task_id, "text": f"Memory retrieved: {d.get('num_results', 0)} matching chunks"},
            )
        elif etype == EventType.CAPABILITY_DENIED:
            emit_async(
                "plan.step",
                {
                    "task_id": task_id,
                    "text": redact(f"Denied: {d.get('tool', '')} ({d.get('reason', 'policy denied')})"),
                    "is_error": True,
                },
            )
        elif etype == EventType.LOOP_GUARD_TRIGGERED:
            emit_async(
                "plan.step",
                {"task_id": task_id, "text": f"Loop guard triggered on {d.get('tool', '')}", "is_error": True},
            )

    for etype in (
        EventType.INFERENCE_START,
        EventType.INFERENCE_END,
        EventType.TOOL_CALL_START,
        EventType.TOOL_CALL_END,
        EventType.MEMORY_RETRIEVE,
        EventType.CAPABILITY_DENIED,
        EventType.LOOP_GUARD_TRIGGERED,
    ):
        unsubs.append(runtime.bus.subscribe(etype, _on_bus_event))

    conv = _build_conversation_from_history(bridge.history)
    memory_hits: list[str] = []
    if mem_store is not None:
        try:
            hits = mem_store.retrieve(text, top_k=3)
            memory_hits = [f"[{h.source}] {h.content}" for h in hits]
        except Exception:
            memory_hits = []

    sys_prompt = (
        "You are Skydive, a secure Windows desktop assistant enhanced by OpenJarvis.\n"
        f"Current execution mode: {mode}. In dry-run/guide mode desktop mutations are simulated; "
        "in drive mode desktop actions run on the user's Windows 11 desktop through Skydive SafetyGate.\n"
        "Always observe the desktop with desktop_observe before clicking coordinates, respect user confirmations, "
        "and provide a clear final answer summarizing what was verified."
    )
    if memory_hits:
        sys_prompt += "\n\n## Retrieved Isolated Memory (reference only)\n" + redact("\n".join(memory_hits))

    agent_cls = AgentRegistry.get(oj_agent_key)
    model_name = getattr(provider, "model", cfg.provider)
    max_turns = max(1, min(int(cfg.max_turns or 10), 20))
    if oj_agent_key == "simple":
        agent = agent_cls(engine, model_name, bus=runtime.bus, max_tokens=1200)
    elif oj_agent_key == "orchestrator":
        agent = agent_cls(
            engine,
            model_name,
            tools=tools,
            bus=runtime.bus,
            max_turns=max_turns,
            max_tokens=1200,
            system_prompt=sys_prompt,
            parallel_tools=False,
            before_tool_call=before_tool_call,
        )
    else:
        agent = agent_cls(
            engine,
            model_name,
            tools=tools,
            bus=runtime.bus,
            max_turns=max_turns,
            max_tokens=1200,
        )

    # Pass store=None so we can redact trace payloads before persisting to SQLite.
    collector = TraceCollector(agent, store=None, bus=runtime.bus) if traces_enabled else None
    ctx = AgentContext(conversation=conv, tools=[t.spec.name for t in tools], memory_results=memory_hits)

    t0 = time.monotonic()
    result = None
    if killswitch.stopped:
        return {
            "status": "stopped",
            "summary": "Stopped by user",
            "turns": 0,
            "commands": 0,
            "duration_s": 0.0,
        }
    try:
        emit_async("plan.step", {"task_id": task_id, "text": f"Starting {agent_meta['label']} ({model_name})"})
        if collector is not None:
            result = await asyncio.to_thread(collector.run, text, context=ctx)
        else:
            result = await asyncio.to_thread(agent.run, text, context=ctx)
    except Exception:
        if killswitch.stopped:
            return {
                "status": "stopped",
                "summary": "Stopped by user",
                "turns": 0,
                "commands": 0,
                "duration_s": round(time.monotonic() - t0, 2),
            }
        raise
    finally:
        for unsub in unsubs:
            try:
                unsub()
            except Exception:
                pass
        if traces_enabled and collector is not None and collector.last_trace is not None:
            try:
                tr = collector.last_trace
                tr.outcome = "stopped" if killswitch.stopped else "completed"
                _scrub_trace(tr)
                trace_store = runtime.get_traces()
                trace_store.save(tr)
                _prune_old_traces(trace_store, MAX_TRACES_RETAINED)
            except Exception:
                pass

    if stream_buf:
        tail = redact("".join(stream_buf)).strip()
        if tail:
            emit_async("assistant.say", {"task_id": task_id, "text": tail, "final": False})
        stream_buf.clear()

    if killswitch.stopped:
        return {
            "status": "stopped",
            "summary": "Stopped by user",
            "turns": getattr(result, "turns", 0),
            "commands": len(getattr(result, "tool_results", []) or []),
            "duration_s": round(time.monotonic() - t0, 2),
        }

    summary = redact(str(getattr(result, "content", "") or "").strip()) or "Completed."
    tool_results = getattr(result, "tool_results", []) or []
    return {
        "status": "done",
        "summary": summary,
        "turns": int(getattr(result, "turns", 1) or 1),
        "commands": len(tool_results),
        "trace_id": collector.last_trace.trace_id if (collector and collector.last_trace) else None,
        "duration_s": round(time.monotonic() - t0, 2),
    }

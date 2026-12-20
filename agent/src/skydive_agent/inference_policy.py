"""Centralized execution and global inference policy for Skydive.

Enforces exact execution-mode semantics at every provider, decider, vision
loop, screen-analysis, HTTP transport, retry, and OpenJarvis invocation boundary.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import threading
from typing import Any, Iterator

from .config import split_spec

EXECUTION_MODES: tuple[str, ...] = ("local", "hybrid", "openjarvis")
DEFAULT_EXECUTION_MODE = "hybrid"
OPENJARVIS_AGENTS: tuple[str, ...] = (
    "openjarvis:orchestrator",
    "openjarvis:react",
    "openjarvis:simple",
)


class InferenceBlockedError(PermissionError):
    """Raised when an execution mode or policy forbids invoking AI inference."""

    def __init__(self, message: str, *, mode: str = "", kind: str = "", target: str = "") -> None:
        super().__init__(message)
        self.mode = mode
        self.kind = kind
        self.target = target


@dataclass
class PolicySnapshot:
    execution_mode: str = DEFAULT_EXECUTION_MODE
    openjarvis_enabled: bool = True
    caller_kind: str = ""  # local_fastpath | openjarvis | provider_test | background | ""
    task_id: str = ""
    enforced: bool = False


_LOCK = threading.RLock()
_APP_POLICY = PolicySnapshot(enforced=False)
_SCOPE_POLICY: ContextVar[PolicySnapshot | None] = ContextVar("skydive_inference_scope", default=None)

_ALLOWED_COUNTS: Counter[str] = Counter()
_BLOCKED_COUNTS: Counter[str] = Counter()
_CALL_LOG: list[dict[str, str]] = []


def normalize_execution_mode(raw: Any, *, openjarvis_enabled: bool = True) -> str:
    val = str(raw or "").strip().lower()
    if val in EXECUTION_MODES:
        return val
    if val == "skydive":
        # Legacy default-agent settings migrate cleanly to HYBRID (no silent default fallback when OJ is off).
        return DEFAULT_EXECUTION_MODE
    if val.startswith("openjarvis:"):
        return "openjarvis"
    return DEFAULT_EXECUTION_MODE


def migrate_execution_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Migrate legacy settings.json fields cleanly to canonical execution_mode settings."""
    out = dict(settings)
    oj_enabled = bool(out.get("openjarvis_enabled", True))
    raw_mode = out.get("execution_mode")
    raw_profile = str(out.get("agent_profile") or "").strip().lower()

    if raw_mode is None or str(raw_mode).strip().lower() not in EXECUTION_MODES:
        if raw_profile == "local":
            mode = "local"
        elif raw_profile.startswith("openjarvis:"):
            mode = "openjarvis"
        else:
            mode = DEFAULT_EXECUTION_MODE
    else:
        mode = str(raw_mode).strip().lower()

    oj_agent = str(out.get("openjarvis_agent") or "").strip()
    if not oj_agent or oj_agent not in OPENJARVIS_AGENTS:
        if raw_profile in OPENJARVIS_AGENTS:
            oj_agent = raw_profile
        else:
            oj_agent = OPENJARVIS_AGENTS[0]

    out["openjarvis_enabled"] = oj_enabled
    out["execution_mode"] = mode
    out["openjarvis_agent"] = oj_agent
    # Keep legacy agent_profile synchronized for existing API consumers
    if mode == "local":
        out["agent_profile"] = "local"
    elif mode == "hybrid":
        out["agent_profile"] = "hybrid"
    else:
        out["agent_profile"] = oj_agent
    return out


def set_app_inference_policy(
    *,
    execution_mode: str,
    openjarvis_enabled: bool,
    enforced: bool = True,
) -> None:
    """Update the process-level active DesktopBridge inference policy."""
    global _APP_POLICY
    with _LOCK:
        _APP_POLICY = PolicySnapshot(
            execution_mode=normalize_execution_mode(execution_mode, openjarvis_enabled=openjarvis_enabled),
            openjarvis_enabled=bool(openjarvis_enabled),
            enforced=enforced,
        )


def clear_app_inference_policy() -> None:
    """Reset the active app policy (used on DesktopBridge close / test cleanup)."""
    global _APP_POLICY
    with _LOCK:
        _APP_POLICY = PolicySnapshot(enforced=False)


def current_policy() -> PolicySnapshot:
    scoped = _SCOPE_POLICY.get()
    if scoped is not None:
        return scoped
    with _LOCK:
        return _APP_POLICY


@contextmanager
def inference_scope(
    *,
    execution_mode: str,
    openjarvis_enabled: bool,
    caller_kind: str,
    task_id: str = "",
) -> Iterator[None]:
    """Bind a strict execution-mode & caller policy to the current async/thread context."""
    snap = PolicySnapshot(
        execution_mode=normalize_execution_mode(execution_mode, openjarvis_enabled=openjarvis_enabled),
        openjarvis_enabled=bool(openjarvis_enabled),
        caller_kind=caller_kind,
        task_id=task_id,
        enforced=True,
    )
    tok = _SCOPE_POLICY.set(snap)
    try:
        yield
    finally:
        _SCOPE_POLICY.reset(tok)


def reset_inference_stats() -> None:
    with _LOCK:
        _ALLOWED_COUNTS.clear()
        _BLOCKED_COUNTS.clear()
        _CALL_LOG.clear()


def get_inference_stats() -> dict[str, Any]:
    with _LOCK:
        return {
            "allowed_total": sum(_ALLOWED_COUNTS.values()),
            "blocked_total": sum(_BLOCKED_COUNTS.values()),
            "allowed_by_key": dict(_ALLOWED_COUNTS),
            "blocked_by_key": dict(_BLOCKED_COUNTS),
            "recent_calls": list(_CALL_LOG[-30:]),
        }


def _vendor_bucket(target: str) -> str:
    low = (target or "").lower()
    if "nvidia" in low:
        return "nvidia"
    if "openrouter" in low:
        return "openrouter"
    if "openai.com" in low or low.startswith("openai:"):
        return "openai"
    if "anthropic" in low:
        return "anthropic"
    if "gemini" in low or "generativelanguage" in low:
        return "gemini"
    if "ollama" in low or "11434" in low:
        return "ollama"
    if "lmstudio" in low or "1234" in low:
        return "lmstudio"
    if ":" in low:
        v, _ = split_spec(low)
        return v or "other"
    return low or "other"


def assert_inference_allowed(
    *,
    kind: str,
    target: str = "",
) -> None:
    """Single enforcement point checked by all inference entry points."""
    snap = current_policy()
    bucket = _vendor_bucket(target)

    # Local heuristic deciders and explicitly local offline ASR never call a conversational LLM
    if kind == "decider_init" and bucket in ("local", "heuristic", "none"):
        return
    if kind == "local_asr":
        return

    if not snap.enforced:
        # Unscoped direct library/unit harness execution (outside DesktopBridge)
        with _LOCK:
            _ALLOWED_COUNTS[f"{kind}:{bucket}"] += 1
        return

    reason: str | None = None
    mode = snap.execution_mode

    if snap.caller_kind == "local_fastpath":
        reason = f"Blocked {kind} ({target}): local deterministic path must never invoke AI inference."
    elif mode == "local":
        reason = (
            f"AI inference blocked in LOCAL mode ({kind}: {target}). "
            "LOCAL mode permits deterministic local execution and local offline ASR only."
        )
    elif kind == "cloud_stt":
        reason = None
    elif mode in ("hybrid", "openjarvis"):
        if not snap.openjarvis_enabled and snap.caller_kind != "provider_test":
            reason = (
                f"AI inference blocked in {mode.upper()} mode ({kind}: {target}): "
                "OpenJarvis integration is disabled and hidden default-agent fallback is forbidden."
            )
        elif kind in ("vision_inference", "screen_analysis", "background_inference") and snap.caller_kind != "openjarvis":
            reason = (
                f"Duplicate/hidden {kind} blocked in {mode.upper()} mode: "
                "all contextual AI reasoning must run strictly through OpenJarvis."
            )
    else:
        reason = f"Unsupported execution mode {mode!r} blocked {kind}."

    with _LOCK:
        if reason is not None:
            _BLOCKED_COUNTS[f"{kind}:{bucket}"] += 1
            _CALL_LOG.append({"decision": "blocked", "mode": mode, "kind": kind, "target": bucket})
            raise InferenceBlockedError(reason, mode=mode, kind=kind, target=target)
        _ALLOWED_COUNTS[f"{kind}:{bucket}"] += 1
        _CALL_LOG.append({"decision": "allowed", "mode": mode, "kind": kind, "target": bucket})

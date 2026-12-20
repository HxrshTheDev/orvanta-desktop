"""Core types and execution context for Skydive registered capabilities."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any, Callable


def get_skydive_data_dir() -> Path:
    override = os.environ.get("SKYDIVE_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "Skydive"


@dataclass(slots=True)
class CapabilityOutcome:
    """Observable outcome returned by a registered capability handler."""

    ok: bool
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)
    verified: bool = True
    clarification_needed: bool = False
    options: list[str] = field(default_factory=list)
    error: str | None = None
    dry_run: bool = False


@dataclass
class CapabilityContext:
    """Shared runtime context passed through UnifiedActionPipeline to capability handlers."""

    data_dir: Path
    task_id: str = ""
    execution_mode: str = "hybrid"
    dry_run: bool = False
    kill_switch: Any = None
    safety_gate: Any = None
    executor: Any = None
    ring: Any = None
    confirm_fn: Callable[[str, str], Any] | None = None
    emit_event: Callable[[dict[str, Any]], None] | None = None
    clipboard_read_override: Callable[[], str] | None = None
    clipboard_write_override: Callable[[str], None] | None = None

    def emit(self, kind: str, text: str, **extra: Any) -> None:
        if self.emit_event is None:
            return
        payload = {"kind": kind, "text": text, **extra}
        self.emit_event(payload)

    def is_killed(self) -> bool:
        if self.kill_switch is None:
            return False
        stopped = getattr(self.kill_switch, "stopped", None)
        if stopped is not None:
            return bool(stopped() if callable(stopped) else stopped)
        killed = getattr(self.kill_switch, "killed", None)
        if killed is not None:
            return bool(killed() if callable(killed) else killed)
        return False

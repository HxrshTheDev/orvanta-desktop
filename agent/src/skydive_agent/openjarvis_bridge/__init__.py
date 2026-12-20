"""Optional in-process OpenJarvis adapter for Skydive Desktop.

All imports of OpenJarvis primitives are isolated here so Skydive continues
working identically if OpenJarvis is disabled or unavailable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def _ensure_isolated_openjarvis_home() -> Path:
    override = os.environ.get("SKYDIVE_DATA_DIR", "").strip()
    base = Path(override) if override else (Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "Skydive")
    home = (base / "openjarvis").resolve()
    home.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("OPENJARVIS_HOME", str(home))
    return home


_ensure_isolated_openjarvis_home()


def openjarvis_available() -> bool:
    """Return True when the vendored OpenJarvis runtime imports cleanly."""
    try:
        import openjarvis  # noqa: F401
        from openjarvis.core.events import EventBus  # noqa: F401
        from openjarvis.core.registry import AgentRegistry  # noqa: F401
        import openjarvis.agents  # noqa: F401
        from openjarvis.traces.store import TraceStore  # noqa: F401

        return True
    except Exception:
        return False


def get_openjarvis_status(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a concise, secret-free runtime health snapshot for UI/diagnostics."""
    from .runtime import OpenJarvisRuntime

    return OpenJarvisRuntime.status_snapshot(settings or {})


__all__ = [
    "openjarvis_available",
    "get_openjarvis_status",
]

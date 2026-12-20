"""Local user-saved reusable routines & workflows stored safely in APPDATA."""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from ..capabilities import get_default_registry
from ..capabilities.core_types import get_skydive_data_dir as default_data_dir


class UserWorkflowStore:
    """Stores user-defined reusable multi-step workflows locally without arbitrary code."""

    def __init__(self, *, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.wf_dir = self.data_dir / "workflows"
        self.path = self.wf_dir / "user_workflows.json"

    def _read(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return list(raw) if isinstance(raw, list) else []
        except Exception:
            return []

    def _write(self, items: list[dict[str, Any]]) -> None:
        self.wf_dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(items[:100], indent=2), encoding="utf-8")

    def list_workflows(self) -> list[dict[str, Any]]:
        return self._read()

    def get_workflow(self, name_or_id: str) -> dict[str, Any] | None:
        q = name_or_id.strip().lower()
        for wf in self._read():
            if wf.get("workflow_id", "").lower() == q or wf.get("name", "").lower() == q:
                return wf
        return None

    def save_workflow(self, *, name: str, steps: list[dict[str, Any]], description: str = "") -> dict[str, Any]:
        clean_name = name.strip()
        if not clean_name:
            return {"ok": False, "error": "Workflow name is required."}
        if not steps:
            return {"ok": False, "error": "At least one step is required."}
        reg = get_default_registry()
        validated_steps: list[dict[str, Any]] = []
        for idx, st in enumerate(steps):
            cap_id = str(st.get("capability_id") or "").strip()
            if cap_id:
                spec = reg.get(cap_id)
                if spec is None:
                    return {"ok": False, "error": f"Step {idx + 1} references unknown capability {cap_id!r}"}
                params = reg.validate_params(spec.capability_id, dict(st.get("params") or {}))
                validated_steps.append(
                    {
                        "capability_id": spec.capability_id,
                        "params": params,
                        "description": str(st.get("description") or spec.name),
                    }
                )
            elif st.get("command_text"):
                validated_steps.append({"command_text": str(st["command_text"]).strip()})
            else:
                return {"ok": False, "error": f"Step {idx + 1} must specify capability_id or command_text."}

        wf_id = clean_name.lower().replace(" ", "_")[:48]
        entry = {
            "workflow_id": wf_id,
            "name": clean_name,
            "description": description.strip() or f"User routine ({len(validated_steps)} step(s))",
            "steps": validated_steps,
            "updated_at": int(time.time()),
        }
        items = [w for w in self._read() if w.get("workflow_id") != wf_id]
        items.insert(0, entry)
        self._write(items)
        return {"ok": True, "workflow": entry}

    def delete_workflow(self, workflow_id: str) -> dict[str, Any]:
        items = self._read()
        kept = [w for w in items if w.get("workflow_id") != workflow_id]
        if len(kept) == len(items):
            return {"ok": False, "error": f"Workflow {workflow_id!r} not found."}
        self._write(kept)
        return {"ok": True, "workflow_id": workflow_id}

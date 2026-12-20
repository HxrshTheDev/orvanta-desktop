"""Command autocomplete, typo suggestions, and recent command history."""

from __future__ import annotations

import difflib
import json
from pathlib import Path
import time
from typing import Any

from ..capabilities import CapabilityRegistry, get_default_registry
from ..capabilities.core_types import get_skydive_data_dir as default_data_dir
from .manager import SkillManager
from .user_workflows import UserWorkflowStore


def record_recent_command(command: str, *, data_dir: Path | None = None, ok: bool = True) -> None:
    clean = " ".join(str(command or "").strip().split())
    if not clean or len(clean) > 240:
        return
    root = (Path(data_dir) if data_dir is not None else default_data_dir()) / "skills"
    root.mkdir(parents=True, exist_ok=True)
    path = root / "recent_commands.json"
    rows: list[dict[str, Any]] = []
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                rows = [r for r in raw if isinstance(r, dict) and r.get("command") != clean]
        except Exception:
            rows = []
    rows.insert(0, {"command": clean, "ok": bool(ok), "ts": int(time.time())})
    path.write_text(json.dumps(rows[:30], indent=2), encoding="utf-8")


def list_recent_commands(*, data_dir: Path | None = None, limit: int = 10) -> list[str]:
    path = (Path(data_dir) if data_dir is not None else default_data_dir()) / "skills" / "recent_commands.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(r["command"]) for r in raw[:limit] if isinstance(r, dict) and r.get("command")]
    except Exception:
        pass
    return []


def build_command_suggestions(
    query: str = "",
    *,
    data_dir: Path | None = None,
    registry: CapabilityRegistry | None = None,
    skill_manager: SkillManager | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Return structured autocomplete suggestions & spelling corrections without ever executing them."""
    reg = registry or get_default_registry()
    sm = skill_manager or SkillManager(data_dir=data_dir, registry=reg)
    wf_store = UserWorkflowStore(data_dir=data_dir)
    q = " ".join(str(query or "").strip().lower().split())

    candidates: list[dict[str, str]] = []
    seen: set[str] = set()

    def _add(text: str, source: str, desc: str = "") -> None:
        key = text.strip().lower()
        if not key or key in seen:
            return
        seen.add(key)
        candidates.append({"text": text.strip(), "source": source, "description": desc})

    for cmd in list_recent_commands(data_dir=data_dir, limit=8):
        _add(cmd, "recent", "Recently used command")

    for wf in wf_store.list_workflows()[:10]:
        _add(f"run routine {wf['name']}", "workflow", str(wf.get("description") or "Saved routine"))

    for sk in sm.load_all().values():
        if not sk.enabled:
            continue
        for c in sk.commands:
            for ex in c.examples or (c.phrase,):
                _add(ex, f"skill:{sk.manifest.skill_id}", c.description or sk.manifest.name)
        for wf in sk.workflows:
            if wf.activation_phrases:
                _add(wf.activation_phrases[0], f"workflow:{sk.manifest.skill_id}", wf.description)

    for spec in reg.list_all():
        if not sm.is_capability_enabled(spec.capability_id):
            continue
        for ex in spec.examples:
            _add(ex, f"cap:{spec.family}", spec.description)

    if not q:
        return {
            "query": query,
            "suggestions": candidates[:limit],
            "corrections": [],
            "recent": list_recent_commands(data_dir=data_dir, limit=6),
        }

    # Prefix & substring matches
    prefix_hits = [c for c in candidates if c["text"].lower().startswith(q)]
    substr_hits = [c for c in candidates if q in c["text"].lower() and c not in prefix_hits]
    token_hits = []
    q_tokens = set(q.split())
    for c in candidates:
        if c in prefix_hits or c in substr_hits:
            continue
        overlap = len(q_tokens & set(c["text"].lower().split()))
        if overlap > 0:
            token_hits.append((overlap, c))
    token_hits.sort(key=lambda pair: pair[0], reverse=True)

    # Typo / close match suggestions via SequenceMatcher (never auto-executed!)
    all_texts = [c["text"] for c in candidates]
    close_names = difflib.get_close_matches(q, [t.lower() for t in all_texts], n=5, cutoff=0.48)
    close_items = [c for c in candidates if c["text"].lower() in close_names]

    # Query-aware contextual suggestion for common patterns like "in chrome search X"
    did_you_mean: list[str] = []
    if "chrome" in q and "search" in q:
        topic = " ".join(w for w in q.split() if w not in ("in", "chrome", "search", "for")) or "AI"
        did_you_mean.extend([f"Search {topic} in Chrome", f"Open Chrome and search Google for {topic}"])
    for c in close_items:
        if c["text"] not in did_you_mean:
            did_you_mean.append(c["text"])

    combined = (prefix_hits + substr_hits + [c for _, c in token_hits] + close_items)[:limit]
    return {
        "query": query,
        "suggestions": combined,
        "corrections": did_you_mean[:5],
        "recent": list_recent_commands(data_dir=data_dir, limit=6),
    }

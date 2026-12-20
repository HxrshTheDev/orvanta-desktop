"""Deterministic Local Command Parser, Hybrid Router, and Reliable WorkflowRunner.

LOCAL MODE strictly never initializes or invokes any AI inference provider.
All executable actions emit validated TypedActions through UnifiedActionPipeline.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import instant
from .action_protocol import ActionResult, TypedAction, UnifiedActionPipeline
from .browser_support import discover_browsers
from .commands import parse_line
from .open_links import link_error
from .redact import redact

_SPLIT_STEPS_RE = re.compile(r"\s*(?:;|\r?\n|\bthen\b)\s*", re.I)

_AMBIGUOUS_PHRASES = (
    (re.compile(r"^(?:open|launch|start)\s*$", re.I), "Which application or URL should I open (e.g. Notepad, Calculator, Chrome, Edge)?"),
    (re.compile(r"^type\s*$", re.I), "What exact text would you like me to type?"),
    (re.compile(r"^press\s*$", re.I), "Which key or shortcut chord should I press (e.g. enter, ctrl+s)?"),
    (re.compile(r"^(?:create|write)\s+(?:a\s+)?file\s*$", re.I), "Provide both the target file path and content, e.g. create file note.txt with \"hello\"."),
    (re.compile(r"^read\s+(?:a\s+)?file\s*$", re.I), "Provide the file path to read safely."),
    (re.compile(r"^(?:write|create)\s+(?:a\s+)?(?:quick\s+)?note\s*$", re.I), "What content would you like in the note?"),
    (re.compile(r"^(?:open\s+(?:my\s+)?project\s+folder)\s*$", re.I), "Specify which project folder path to open (e.g. open project directory Desktop/MyProject)."),
    (re.compile(r"^(?:create|make)\s+(?:a\s+)?(?:project\s+)?folder\s*$", re.I), "Specify the folder name to create (e.g. create project folder MyDemo)."),
)

# Phrases that must NEVER be fuzzy-guessed into destructive operations in any mode
_DANGEROUS_AMBIGUOUS_RE = re.compile(
    r"\b(?:delete|wipe|erase|format|destroy|rm|remove|uninstall|shutdown|kill)\b", re.I
)

_BROWSER_OPEN_RE = re.compile(
    r"^(?:open|launch|start)\s+(chrome|google chrome|edge|microsoft edge|msedge|firefox)(?:\s+(?:with|at|to)\s+(\S+))?$",
    re.I,
)
_FILE_CREATE_RE = re.compile(
    r"^(?:create|write)\s+(?:the\s+|a\s+)?file\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s+(?:with(?:\s+content|\s+text)?|:)\s*(?:\"([^\"]*)\"|'([^']*)'|(.+))$",
    re.I | re.S,
)
_FILE_READ_RE = re.compile(
    r"^read\s+(?:the\s+)?file\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$",
    re.I,
)
_WAIT_RE = re.compile(r"^wait\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)?$", re.I)
_TYPE_QUOTED_RE = re.compile(r'^type\s+(?:"(.*)"|\'(.*)\')$', re.S | re.I)
_TYPE_BARE_RE = re.compile(r"^type\s+(.+)$", re.I)
_PRESS_RE = re.compile(r"^press\s+([a-z0-9_+ -]+)$", re.I)
_CLICK_XY_RE = re.compile(r"^(double[\s-]+)?click\s+(?:at\s+)?(\d{1,4})[,\s]+(\d{1,4})$", re.I)
_OBSERVE_RE = re.compile(r"^(?:observe(?:\s+screen)?|inspect\s+(?:screen|elements|window)|list\s+(?:elements|windows))$", re.I)
_BROWSER_STATUS_RE = re.compile(r"^(?:check|list|show)\s+browsers?$", re.I)


@dataclass
class LocalParseResult:
    kind: str  # actions | info | ambiguous | unsupported | disabled_skill
    actions: list[TypedAction] = field(default_factory=list)
    message: str = ""
    info_payload: dict[str, Any] = field(default_factory=dict)
    suggestions: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)


@dataclass
class WorkflowStepResult:
    step_index: int
    action_id: str
    capability: str
    verb: str
    target: str
    status: str  # completed | simulated | skipped_idempotent | denied | cancelled | timed_out | error
    attempts: int
    ok: bool
    output: str
    error: str | None = None
    duration_ms: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WorkflowExecutionState:
    workflow_id: str
    status: str  # pending | running | completed | partial | failed | cancelled
    total_steps: int
    completed_steps: int
    steps: list[WorkflowStepResult] = field(default_factory=list)
    completed_idempotency_keys: list[str] = field(default_factory=list)
    engine: str = "local"
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _strip_quotes(*vals: str | None) -> str:
    for v in vals:
        if v is not None:
            return v
    return ""


def _parse_single_clause_legacy(clause: str, *, task_id: str, step_idx: int) -> LocalParseResult:
    text = clause.strip()
    if not text:
        return LocalParseResult(kind="ambiguous", message="Empty command clause.")

    for pat, prompt in _AMBIGUOUS_PHRASES:
        if pat.match(text):
            return LocalParseResult(kind="ambiguous", message=prompt)

    # Check browser discovery (pure local, read-only)
    if _BROWSER_STATUS_RE.match(text):
        browsers = discover_browsers()
        summary = ", ".join(
            f"{b['label']}: {'installed' if b['installed'] else 'not found'}"
            for b in browsers.values()
        )
        return LocalParseResult(
            kind="info",
            message=f"Installed Windows browsers: {summary}",
            info_payload={"browsers": browsers},
        )

    if _OBSERVE_RE.match(text):
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="desktop.observe",
                    verb="desktop_observe",
                    params={},
                    target="active_desktop",
                    cancellation_id=task_id,
                    timeout_s=15.0,
                    destructive=False,
                    idempotency_key=f"{task_id}:obs:{step_idx}",
                )
            ],
        )

    m_br = _BROWSER_OPEN_RE.match(text)
    if m_br:
        br_name = m_br.group(1).strip().lower()
        url = (m_br.group(2) or "").strip() or None
        if url:
            err = link_error(url)
            if err:
                return LocalParseResult(kind="unsupported", message=err)
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="browser.open",
                    verb="browser_open",
                    params={"browser": br_name, "url": url or ""},
                    target=url or br_name,
                    cancellation_id=task_id,
                    timeout_s=15.0,
                    destructive=True,
                )
            ],
        )

    m_fw = _FILE_CREATE_RE.match(text)
    if m_fw:
        path = _strip_quotes(m_fw.group(1), m_fw.group(2), m_fw.group(3)).strip()
        content = _strip_quotes(m_fw.group(4), m_fw.group(5), m_fw.group(6))
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="fs.write",
                    verb="fs_write",
                    params={"path": path, "content": content},
                    target=path,
                    requires_confirmation=True,
                    cancellation_id=task_id,
                    timeout_s=10.0,
                    destructive=True,
                )
            ],
        )

    m_fr = _FILE_READ_RE.match(text)
    if m_fr:
        path = _strip_quotes(m_fr.group(1), m_fr.group(2), m_fr.group(3)).strip()
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="fs.read",
                    verb="fs_read",
                    params={"path": path, "max_chars": 4000},
                    target=path,
                    cancellation_id=task_id,
                    timeout_s=10.0,
                    destructive=False,
                    idempotency_key=f"{task_id}:read:{path}",
                )
            ],
        )

    m_w = _WAIT_RE.match(text)
    if m_w:
        secs = float(m_w.group(1))
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="desktop.input",
                    verb="wait",
                    params={"seconds": secs},
                    target="timer",
                    cancellation_id=task_id,
                    timeout_s=max(5.0, secs + 3.0),
                    destructive=False,
                )
            ],
        )

    m_tq = _TYPE_QUOTED_RE.match(text) or _TYPE_BARE_RE.match(text)
    if m_tq:
        body = _strip_quotes(m_tq.group(1), m_tq.group(2) if m_tq.lastindex and m_tq.lastindex >= 2 else None)
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="desktop.input",
                    verb="type",
                    params={"text": body},
                    target="focused_window",
                    cancellation_id=task_id,
                    timeout_s=15.0,
                    destructive=True,
                )
            ],
        )

    m_pr = _PRESS_RE.match(text)
    if m_pr:
        keys = "+".join(part.strip().lower() for part in m_pr.group(1).replace(" ", "+").split("+") if part.strip())
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="desktop.input",
                    verb="press",
                    params={"keys": keys},
                    target="focused_window",
                    cancellation_id=task_id,
                    timeout_s=10.0,
                    destructive=True,
                )
            ],
        )

    m_cl = _CLICK_XY_RE.match(text)
    if m_cl:
        verb = "double" if m_cl.group(1) else "click"
        return LocalParseResult(
            kind="actions",
            actions=[
                TypedAction(
                    capability="desktop.input",
                    verb=verb,
                    params={"x": int(m_cl.group(2)), "y": int(m_cl.group(3))},
                    target="pointer",
                    cancellation_id=task_id,
                    timeout_s=10.0,
                    destructive=True,
                )
            ],
        )

    # Delegate single safe desktop grammar lines to Skydive's instant module
    intent = instant.match(text, platform="windows", app="")
    if intent is not None:
        try:
            lines = instant.plan(intent, 1000, 1000)
        except instant.InstantError as exc:
            return LocalParseResult(kind="unsupported", message=str(exc))
        actions: list[TypedAction] = []
        for line in lines:
            cmd = parse_line(line)
            if cmd.verb == "error":
                return LocalParseResult(kind="unsupported", message=str(cmd.args.get("reason") or "invalid command"))
            verb = cmd.verb
            cap = "desktop.open" if verb == "open" else "desktop.input"
            target = str(cmd.args.get("target") or cmd.args.get("text") or "desktop")
            actions.append(
                TypedAction(
                    capability=cap,
                    verb=verb,
                    params=dict(cmd.args),
                    target=target,
                    cancellation_id=task_id,
                    timeout_s=15.0,
                    destructive=(verb != "scroll"),
                )
            )
        if actions:
            return LocalParseResult(kind="actions", actions=actions)

    if _DANGEROUS_AMBIGUOUS_RE.search(text):
        return LocalParseResult(
            kind="unsupported",
            message="Refused: destructive or wipe-style command is not supported by deterministic local automation.",
        )

    return LocalParseResult(
        kind="unsupported",
        message=f"Command not recognized as a deterministic local action: {text!r}",
    )


def _skill_gate_for_legacy(actions: list[TypedAction], skill_manager: Any) -> LocalParseResult | None:
    if skill_manager is None or not actions:
        return None
    cap_map = {
        "browser.open": ("browser", "browser.open_url"),
        "desktop.open": ("windows", "app.open"),
        "desktop.input": ("windows", "keyboard.type"),
        "desktop.observe": ("windows", "uia.observe"),
        "fs.read": ("filesystem", "fs.read_file"),
        "fs.write": ("filesystem", "fs.create_file"),
    }
    for act in actions:
        mapped = cap_map.get(act.capability)
        if mapped:
            skill_id, rep_cap = mapped
            sk = skill_manager.get_skill(skill_id)
            if sk is not None and not sk.enabled:
                return LocalParseResult(
                    kind="disabled_skill",
                    message=f"Skill {sk.manifest.name!r} is disabled in Skills Manager.",
                    matched_skills=[skill_id],
                )
    return None


def _parse_single_clause(
    clause: str,
    *,
    task_id: str,
    step_idx: int,
    data_dir: Path | None = None,
    skill_manager: Any = None,
) -> LocalParseResult:
    # Check IntentRouter FIRST for saved user routines, skill workflow/command triggers,
    # conversational prefixes, browser search/URL/tabs, system info, media, or multi-step clauses.
    from .intent_router import RoutedIntent, route_natural_command, strip_polite_framing

    raw = clause.strip()
    if raw and not _TYPE_QUOTED_RE.match(raw) and not _FILE_CREATE_RE.match(raw) and not _FILE_READ_RE.match(raw):
        # Defer simple legacy syntax (e.g. "open chrome", "open notepad", "click 500 500", "wait 2", "observe screen")
        legacy = _parse_single_clause_legacy(raw, task_id=task_id, step_idx=step_idx)
        if legacy.kind == "ambiguous":
            return legacy
        if legacy.kind in ("actions", "info"):
            gated = _skill_gate_for_legacy(legacy.actions, skill_manager)
            if gated is not None:
                return gated
            return legacy
        routed: RoutedIntent = route_natural_command(
            raw,
            task_id=task_id,
            data_dir=data_dir,
            skill_manager=skill_manager,
        )
        return LocalParseResult(
            kind=routed.kind,
            actions=routed.actions,
            message=routed.message,
            info_payload=routed.info_payload,
            suggestions=routed.suggestions,
            matched_skills=routed.matched_skills,
        )

    legacy = _parse_single_clause_legacy(raw, task_id=task_id, step_idx=step_idx)
    if legacy.kind == "ambiguous":
        return legacy
    if legacy.kind in ("actions", "info"):
        gated = _skill_gate_for_legacy(legacy.actions, skill_manager)
        if gated is not None:
            return gated
        return legacy
    routed = route_natural_command(
        raw,
        task_id=task_id,
        data_dir=data_dir,
        skill_manager=skill_manager,
    )
    return LocalParseResult(
        kind=routed.kind,
        actions=routed.actions,
        message=routed.message,
        info_payload=routed.info_payload,
        suggestions=routed.suggestions,
        matched_skills=routed.matched_skills,
    )


def parse_local_plan(
    text: str,
    *,
    task_id: str = "",
    data_dir: Path | None = None,
    skill_manager: Any = None,
) -> LocalParseResult:
    """Parse single or multi-step deterministic local & skill commands cleanly."""
    cleaned = text.strip()
    if not cleaned:
        return LocalParseResult(kind="ambiguous", message="Empty instruction.")

    if _TYPE_QUOTED_RE.match(cleaned) or _FILE_CREATE_RE.match(cleaned) or _FILE_READ_RE.match(cleaned):
        return _parse_single_clause(
            cleaned,
            task_id=task_id,
            step_idx=0,
            data_dir=data_dir,
            skill_manager=skill_manager,
        )

    clauses = _split_outside_quotes(cleaned)
    if len(clauses) == 1:
        # Try rich IntentRouter compound splitting (handles "and then", ", and ", "after that", "next", "finally", context chaining)
        legacy = _parse_single_clause_legacy(clauses[0], task_id=task_id, step_idx=0)
        if legacy.kind == "ambiguous":
            return legacy
        if legacy.kind in ("actions", "info"):
            gated = _skill_gate_for_legacy(legacy.actions, skill_manager)
            return gated if gated is not None else legacy

        from .intent_router import route_natural_command

        routed = route_natural_command(
            clauses[0],
            task_id=task_id,
            data_dir=data_dir,
            skill_manager=skill_manager,
        )
        return LocalParseResult(
            kind=routed.kind,
            actions=routed.actions,
            message=routed.message,
            info_payload=routed.info_payload,
            suggestions=routed.suggestions,
            matched_skills=routed.matched_skills,
        )

    all_actions: list[TypedAction] = []
    skills_used: list[str] = []
    for idx, cl in enumerate(clauses):
        if not cl.strip():
            continue
        res = _parse_single_clause(
            cl,
            task_id=task_id,
            step_idx=idx,
            data_dir=data_dir,
            skill_manager=skill_manager,
        )
        if res.kind != "actions":
            return LocalParseResult(
                kind=res.kind,
                message=f"Workflow step {idx + 1} ({cl!r}): {res.message}",
                suggestions=res.suggestions,
                matched_skills=skills_used,
            )
        all_actions.extend(res.actions)
        for sk in res.matched_skills:
            if sk not in skills_used:
                skills_used.append(sk)
    if not all_actions:
        return LocalParseResult(kind="ambiguous", message="No executable workflow steps found.")
    return LocalParseResult(kind="actions", actions=all_actions, matched_skills=skills_used)


def _split_outside_quotes(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote_ch: str | None = None
    i = 0
    low = text.lower()
    while i < len(text):
        ch = text[i]
        if quote_ch:
            if ch == quote_ch:
                quote_ch = None
            buf.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            quote_ch = ch
            buf.append(ch)
            i += 1
            continue
        if ch in (";", "\n"):
            parts.append("".join(buf))
            buf.clear()
            i += 1
            continue
        if low.startswith(" then ", i):
            parts.append("".join(buf))
            buf.clear()
            i += 6
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _split_word_and_outside_quotes(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    quote_ch: str | None = None
    i = 0
    low = text.lower()
    while i < len(text):
        ch = text[i]
        if quote_ch:
            if ch == quote_ch:
                quote_ch = None
            buf.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            quote_ch = ch
            buf.append(ch)
            i += 1
            continue
        if low.startswith(" and ", i):
            parts.append("".join(buf))
            buf.clear()
            i += 5
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


class WorkflowRunner:
    """Executes ordered TypedActions with state, cancellation, idempotency, and safe retry rules."""

    def __init__(
        self,
        pipeline: UnifiedActionPipeline,
        *,
        max_idempotent_retries: int = 1,
        engine_label: str = "local",
    ) -> None:
        self.pipeline = pipeline
        self.max_idempotent_retries = max(0, max_idempotent_retries)
        self.engine_label = engine_label

    async def run(
        self,
        actions: list[TypedAction],
        *,
        workflow_id: str | None = None,
        completed_keys: set[str] | None = None,
        cancel_event: asyncio.Event | None = None,
        emit_step: Callable[[dict[str, Any]], Any] | None = None,
    ) -> WorkflowExecutionState:
        wf_id = workflow_id or uuid.uuid4().hex[:12]
        done_keys = set(completed_keys or ())
        state = WorkflowExecutionState(
            workflow_id=wf_id,
            status="running",
            total_steps=len(actions),
            completed_steps=0,
            completed_idempotency_keys=sorted(done_keys),
            engine=self.engine_label,
        )

        for idx, action in enumerate(actions):
            if self.pipeline.killswitch.stopped or (cancel_event is not None and cancel_event.is_set()):
                state.status = "partial" if state.completed_steps > 0 else "cancelled"
                state.summary = f"Cancelled after {state.completed_steps}/{state.total_steps} step(s)."
                return state

            if action.idempotency_key and action.idempotency_key in done_keys:
                step_res = WorkflowStepResult(
                    step_index=idx,
                    action_id=action.action_id,
                    capability=action.capability,
                    verb=action.verb,
                    target=action.target,
                    status="skipped_idempotent",
                    attempts=0,
                    ok=True,
                    output=f"Skipped already-completed idempotent step ({action.idempotency_key})",
                )
                state.steps.append(step_res)
                state.completed_steps += 1
                if emit_step:
                    await emit_step(step_res.to_dict())
                continue

            # Only non-destructive read/observe actions may retry automatically on transient timeout/error
            allow_retry = (not action.destructive) and (
                action.capability in ("desktop.observe", "fs.read")
                or action.permission in ("desktop:observe", "fs:read")
            )
            attempts_allowed = 1 + self.max_idempotent_retries if allow_retry else 1

            last_res: ActionResult | None = None
            attempts = 0
            for attempt in range(attempts_allowed):
                attempts += 1
                last_res = await self.pipeline.authorize_and_execute(action, engine=self.engine_label)
                if last_res.ok or last_res.status in ("denied", "cancelled", "clarification_needed"):
                    break
                # Never auto-retry destructive commands after timeout or error
                if not allow_retry:
                    break

            assert last_res is not None
            step_res = WorkflowStepResult(
                step_index=idx,
                action_id=action.action_id,
                capability=action.capability,
                verb=action.verb,
                target=action.target,
                status=last_res.status,
                attempts=attempts,
                ok=last_res.ok,
                output=last_res.output,
                error=last_res.error,
                duration_ms=last_res.duration_ms,
            )
            state.steps.append(step_res)
            if emit_step:
                await emit_step(step_res.to_dict())

            if last_res.ok:
                state.completed_steps += 1
                if action.idempotency_key:
                    done_keys.add(action.idempotency_key)
                    state.completed_idempotency_keys = sorted(done_keys)
            else:
                if last_res.status == "cancelled" or self.pipeline.killswitch.stopped:
                    state.status = "partial" if state.completed_steps > 0 else "cancelled"
                elif state.completed_steps > 0:
                    state.status = "partial"
                else:
                    state.status = "failed"
                state.summary = (
                    f"Stopped at step {idx + 1}/{state.total_steps} ({last_res.status}): "
                    f"{redact(last_res.output)}"
                )
                return state

        state.status = "completed"
        outputs = [s.output for s in state.steps if s.output]
        state.summary = outputs[-1] if len(outputs) == 1 else f"Completed {state.completed_steps}/{state.total_steps} local step(s)."
        return state

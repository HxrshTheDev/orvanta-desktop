"""Skill-aware Natural-Language Intent Router & Compound Command Parser.

Normalizes conversational phrasing, extracts entities & parameters across all
12 Skydive capability families, enforces enabled skill checks, and returns
validated TypedActions + constructive typo suggestions without ever auto-guessing
destructive operations.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any

from .action_protocol import TypedAction
from .capabilities import CapabilityRegistry, get_default_registry
from .open_links import link_error
from .skills_system import SkillManager, UserWorkflowStore, build_command_suggestions

_POLITE_PREFIX_RE = re.compile(
    r"^(?:hey\s+skydive[,:\s]+|skydive[,:\s]+|please\s+|kindly\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|will\s+you\s+|help\s+me\s+)+",
    re.I,
)

# Phrases that must NEVER be fuzzy-guessed into destructive operations
_DANGEROUS_AMBIGUOUS_RE = re.compile(
    r"\b(?:wipe|erase|format|destroy|rm\b|uninstall|shutdown|kill\s+process)\b",
    re.I,
)

_CONTEXT_BROWSER_NAMES = ("chrome", "edge", "firefox")


@dataclass
class IntentContext:
    last_app: str = ""
    last_browser: str = ""
    last_folder: str = ""
    last_file: str = ""


@dataclass
class RoutedIntent:
    kind: str  # actions | info | ambiguous | unsupported | disabled_skill
    actions: list[TypedAction] = field(default_factory=list)
    message: str = ""
    info_payload: dict[str, Any] = field(default_factory=dict)
    suggestions: list[str] = field(default_factory=list)
    matched_skills: list[str] = field(default_factory=list)


def strip_polite_framing(text: str) -> str:
    s = " ".join(text.strip().split())
    # Strip trailing punctuation outside quotes cleanly
    if s.endswith(("?", ".")) and not (s.startswith(('"', "'")) and s.endswith(('"', "'"))):
        s = s[:-1].strip()
    prev = None
    while prev != s:
        prev = s
        s = _POLITE_PREFIX_RE.sub("", s).strip()
    return s


def _strip_outer_quotes(s: str) -> str:
    t = s.strip()
    if len(t) >= 2 and ((t[0] == '"' and t[-1] == '"') or (t[0] == "'" and t[-1] == "'")):
        return t[1:-1]
    return t


_CLAUSE_LEAD_VERBS = re.compile(
    r"^(?:open|go|search|write|type|enter|create|make|press|hit|scroll|switch|focus|close|exit|quit|save|click|activate|sort|list|take|capture|show|copy|paste|read|append|rename|move|delete|refresh|reload|find|select|clear|volume|mute|unmute|play|pause|next|previous|minimize|maximize|restore|and|then|finally|after)\b",
    re.I,
)


def split_compound_clauses(text: str) -> list[str]:
    """Split sequential instructions on unquoted connectors preserving quoted text."""
    connectors = (
        ", and then ",
        " and then ",
        ", after that ",
        " after that ",
        ", then ",
        " then ",
        ", finally ",
        " finally ",
        ", next ",
        " next ",
        ", and ",
        ";",
        "\n",
    )
    parts: list[str] = []
    buf: list[str] = []
    quote_ch: str | None = None
    low = text.lower()
    i = 0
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
        matched_conn = None
        for conn in connectors:
            if low.startswith(conn, i):
                matched_conn = conn
                break
        if matched_conn is not None:
            seg = "".join(buf).strip(" ,")
            if seg:
                parts.append(seg)
            buf.clear()
            i += len(matched_conn)
            continue
        if low.startswith(", ", i) and _CLAUSE_LEAD_VERBS.match(text[i + 2 :].lstrip()):
            seg = "".join(buf).strip(" ,")
            if seg:
                parts.append(seg)
            buf.clear()
            i += 2
            continue
        buf.append(ch)
        i += 1
    if buf:
        seg = "".join(buf).strip(" ,")
        if seg:
            parts.append(seg)
    return parts if parts else [text.strip()]


def split_unquoted_and(text: str) -> list[str]:
    """Split on ' and ' outside quotes cleanly."""
    parts: list[str] = []
    buf: list[str] = []
    quote_ch: str | None = None
    low = text.lower()
    i = 0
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
            parts.append("".join(buf).strip(" ,"))
            buf.clear()
            i += 5
            continue
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip(" ,"))
    return [p for p in parts if p]


def _normalize_url_candidate(raw: str) -> str | None:
    s = _strip_outer_quotes(raw).strip().rstrip(".,;!?")
    if not s or " " in s:
        return None
    if s.startswith(("http://", "https://")):
        return None if link_error(s) else s
    if "." in s and not any(s.lower().endswith(ext) for ext in (".txt", ".md", ".py", ".json", ".csv", ".exe", ".lnk")):
        candidate = f"https://{s}"
        return None if link_error(candidate) else candidate
    return None


def _cap_action(
    cap_id: str,
    params: dict[str, Any],
    *,
    target: str = "",
    task_id: str = "",
    registry: CapabilityRegistry,
    step_idx: int = 0,
    timeout_s: float | None = None,
) -> TypedAction:
    spec = registry.get(cap_id)
    assert spec is not None, f"Unregistered capability {cap_id!r}"
    validated = registry.validate_params(cap_id, params)
    return TypedAction(
        capability=spec.capability_id,
        verb="capability_exec",
        params=validated,
        target=target or spec.name,
        permission=spec.required_permission,
        requires_confirmation=spec.requires_confirmation,
        cancellation_id=task_id,
        timeout_s=timeout_s or (20.0 if spec.capability_id == "scroll.continuous" else 15.0),
        destructive=spec.destructive or (spec.required_permission in ("fs:write", "desktop:act", "desktop:open", "browser:launch")),
        idempotency_key=(
            f"{task_id}:{spec.capability_id}:{step_idx}"
            if not (spec.destructive or spec.requires_confirmation)
            else ""
        ),
    )


def _skill_gate_check(
    cap_id: str,
    *,
    skill_manager: SkillManager | None,
) -> tuple[bool, str | None, str | None]:
    """Return (allowed, owner_skill_id, disabled_message)."""
    if skill_manager is None:
        return True, None, None
    owner = skill_manager.capability_owner_skill(cap_id)
    if owner is not None and not skill_manager.is_capability_enabled(cap_id):
        return False, owner.manifest.skill_id, f"Skill {owner.manifest.name!r} is disabled in Skills Manager."
    return True, (owner.manifest.skill_id if owner else None), None


def _route_single_clause(
    clause: str,
    *,
    ctx: IntentContext,
    task_id: str,
    step_idx: int,
    registry: CapabilityRegistry,
    skill_manager: SkillManager | None,
    workflow_store: UserWorkflowStore | None,
) -> RoutedIntent:
    raw = strip_polite_framing(clause)
    low = raw.lower()

    if not raw:
        return RoutedIntent(kind="ambiguous", message="Empty command clause.")

    def _emit(cap_id: str, params: dict[str, Any], target: str = "") -> RoutedIntent:
        allowed, owner_id, err_msg = _skill_gate_check(cap_id, skill_manager=skill_manager)
        if not allowed:
            return RoutedIntent(kind="disabled_skill", message=err_msg or "Skill is disabled.", matched_skills=[owner_id] if owner_id else [])
        act = _cap_action(cap_id, params, target=target, task_id=task_id, registry=registry, step_idx=step_idx)
        return RoutedIntent(
            kind="actions",
            actions=[act],
            matched_skills=[owner_id] if owner_id else [],
        )

    # 1. Exact saved user routines ("run routine <name>" / "run workflow <name>")
    m_routine = re.match(r"^(?:run|execute|start)\s+(?:routine|workflow)\s+(.+)$", raw, re.I)
    if m_routine and workflow_store is not None:
        wf = workflow_store.get_workflow(m_routine.group(1).strip())
        if wf is None:
            return RoutedIntent(kind="unsupported", message=f"Saved routine {m_routine.group(1).strip()!r} was not found.")
        actions: list[TypedAction] = []
        for idx2, st in enumerate(wf.get("steps", [])):
            cid = str(st.get("capability_id") or "")
            if cid:
                actions.append(
                    _cap_action(cid, dict(st.get("params") or {}), target=wf["name"], task_id=task_id, registry=registry, step_idx=step_idx + idx2)
                )
            elif st.get("command_text"):
                sub = _route_single_clause(
                    str(st["command_text"]),
                    ctx=ctx,
                    task_id=task_id,
                    step_idx=step_idx + idx2,
                    registry=registry,
                    skill_manager=skill_manager,
                    workflow_store=None,
                )
                if sub.kind != "actions":
                    return sub
                actions.extend(sub.actions)
        return RoutedIntent(kind="actions", actions=actions, matched_skills=["user_workflows"])

    # 2. Installed skill exact command/workflow phrases
    if skill_manager is not None:
        match_sk = skill_manager.match_skill_command_or_workflow(low)
        if match_sk is not None:
            sk, sk_cmd, sk_wf = match_sk
            if sk_cmd is not None:
                act = _cap_action(sk_cmd.capability_id, dict(sk_cmd.params), target=sk.manifest.name, task_id=task_id, registry=registry, step_idx=step_idx)
                return RoutedIntent(kind="actions", actions=[act], matched_skills=[sk.manifest.skill_id])
            if sk_wf is not None:
                acts = [
                    _cap_action(st.capability_id, dict(st.params), target=sk_wf.name, task_id=task_id, registry=registry, step_idx=step_idx + j)
                    for j, st in enumerate(sk_wf.steps)
                ]
                return RoutedIntent(kind="actions", actions=acts, matched_skills=[sk.manifest.skill_id])

    # 3. Ambiguous incomplete commands that MUST ask clarification instead of fabricating
    if re.match(r"^(?:write|create)\s+(?:a\s+)?(?:quick\s+)?note\s*$", low):
        return RoutedIntent(kind="ambiguous", message="What content would you like in the note?")
    if re.match(r"^(?:open\s+(?:my\s+)?project\s+folder|open\s+my\s+project\s+folder)\s*$", low):
        return RoutedIntent(kind="ambiguous", message="Specify which project folder path to open (e.g. open project directory Desktop/MyProject).")
    if re.match(r"^(?:create|make)\s+(?:a\s+)?(?:project\s+)?folder\s*$", low):
        return RoutedIntent(kind="ambiguous", message="Specify the folder name to create (e.g. create project folder MyDemo).")

    # 4. Accessibility & Screen (Family J)
    if re.match(r"^(?:observe(?:\s+current)?\s+desktop|list\s+accessible\s+elements|inspect\s+elements)$", low):
        return _emit("uia.observe", {}, target="active_desktop")
    m_role = re.match(r"^(?:find|list|show)\s+(buttons|text\s*fields|menus|checkboxes|links)$", low)
    if m_role:
        return _emit("uia.list_role", {"role": m_role.group(1).replace(" ", "_")}, target=m_role.group(1))
    if re.match(r"^(?:identify\s+(?:active\s+)?app(?:lication)?|what\s+app\s+is\s+(?:open|active)|active\s+(?:app|window))$", low):
        return _emit("uia.active_app", {}, target="active_window")

    # 5. Browser Navigation & Search (Family B) — check BEFORE app.open so "open chrome and search X" / "in chrome search AI" match cleanly!
    # "in chrome search AI" / "in edge search for machine learning"
    m_in_search = re.match(
        r"^in\s+(chrome|google chrome|edge|microsoft edge|msedge|firefox)\s+search(?:\s+google)?(?:\s+for)?\s+(.+)$",
        raw,
        re.I,
    )
    if m_in_search:
        br = m_in_search.group(1).lower()
        br = "chrome" if "chrome" in br else ("edge" if "edge" in br else "firefox")
        ctx.last_browser = br
        q = _strip_outer_quotes(m_in_search.group(2))
        exact = m_in_search.group(2).strip().startswith('"')
        return _emit("browser.search", {"query": q, "browser": br, "exact": exact}, target=f"{br}: {q}")

    # "search [google] [for] <query> [in <browser>]"
    m_search = re.match(
        r"^search(?:\s+(?:google|the\s+web))?(?:\s+for)?\s+(.+?)(?:\s+in\s+(chrome|google chrome|edge|microsoft edge|msedge|firefox))?$",
        raw,
        re.I,
    )
    # Guard against "search files for X" / "search for duplicate filenames"
    if m_search and not low.startswith(("search files", "search for duplicate")):
        raw_q = m_search.group(1).strip()
        br_raw = (m_search.group(2) or "").lower()
        br = "chrome" if "chrome" in br_raw else ("edge" if "edge" in br_raw else ("firefox" if "firefox" in br_raw else ctx.last_browser))
        exact = (raw_q.startswith('"') and raw_q.endswith('"')) or "exact phrase" in low
        q = _strip_outer_quotes(raw_q.replace("exact phrase", "").strip())
        if br:
            ctx.last_browser = br
        return _emit("browser.search", {"query": q, "browser": br, "exact": exact}, target=q)

    # Tab / Navigation shortcuts
    if re.match(r"^(?:check\s+browser\s+session|browser\s+connection\s+status)$", low):
        return _emit("browser.session_status", {}, target="browser_session")
    m_att = re.match(r"^attach\s+(?:to\s+)?(?:chrome|edge|browser)(?:\s+on\s+port\s+(\d{1,5}))?$", low)
    if m_att:
        return _emit("browser.attach", {"port": int(m_att.group(1) or 9222)}, target="cdp_attach")
    if re.match(r"^(?:launch|open)\s+managed\s+(chrome|edge|browser)$", low):
        br = "edge" if "edge" in low else "chrome"
        return _emit("browser.launch_managed", {"browser": br}, target=br)
    m_res_dom = re.match(r"^click\s+verified\s+result\s+(\S+)$", low)
    if m_res_dom:
        dom = m_res_dom.group(1).strip()
        return _emit("browser.open_first_result", {"expected_domain": dom, "browser": ctx.last_browser}, target=dom)

    nav_phrases = (
        (r"^(?:refresh|reload)(?:\s+the)?(?:\s+page|\s+tab)?$", "browser.refresh"),
        (r"^(?:go\s+back|browser\s+back)$", "browser.back"),
        (r"^(?:go\s+forward|browser\s+forward)$", "browser.forward"),
        (r"^(?:open\s+homepage|go\s+home)$", "browser.home"),
        (r"^(?:open\s+(?:a\s+)?new\s+tab|new\s+tab)$", "browser.new_tab"),
        (r"^close\s+(?:the\s+|current\s+)?tab$", "browser.close_tab"),
        (r"^(?:switch\s+to\s+)?(?:the\s+)?next\s+tab$", "browser.next_tab"),
        (r"^(?:switch\s+to\s+)?(?:the\s+)?(?:previous|prev)\s+tab$", "browser.prev_tab"),
        (r"^duplicate\s+(?:the\s+|current\s+)?tab$", "browser.duplicate_tab"),
        (r"^(?:view|open|show)\s+bookmarks$", "browser.bookmarks_view"),
        (r"^(?:add\s+bookmark|bookmark\s+this\s+page)$", "browser.bookmark_add"),
        (r"^(?:open\s+browser\s+downloads|show\s+downloads\s+in\s+browser)$", "browser.downloads_open"),
        (r"^(?:open|click)\s+(?:the\s+)?first(?:\s+search)?\s+result$", "browser.open_first_result"),
        (r"^read\s+(?:visible\s+)?(?:page|browser)\s+text$", "browser.read_visible_text"),
    )
    for pat, cap_id in nav_phrases:
        if re.match(pat, low):
            spec_obj = registry.get(cap_id)
            has_br = spec_obj is not None and any(p.name == "browser" for p in spec_obj.params)
            return _emit(cap_id, {"browser": ctx.last_browser} if has_br else {}, target=cap_id)

    # Open URL ("open youtube.com", "go to github.com in chrome", "navigate to https://example.com")
    m_url = re.match(
        r"^(?:open|go\s+to|navigate\s+to|visit)\s+(?:website\s+)?(\S+)(?:\s+in\s+(chrome|google chrome|edge|microsoft edge|firefox))?$",
        raw,
        re.I,
    )
    if m_url:
        cand_url = _normalize_url_candidate(m_url.group(1))
        if cand_url:
            br_raw = (m_url.group(2) or "").lower()
            br = "chrome" if "chrome" in br_raw else ("edge" if "edge" in br_raw else ("firefox" if "firefox" in br_raw else ctx.last_browser))
            if br:
                ctx.last_browser = br
            return _emit("browser.open_url", {"url": cand_url, "browser": br}, target=cand_url)

    # 6. Windows System & Media (Family H & L)
    if re.match(r"^(?:open\s+)?(?:windows\s+)?settings$", low):
        return _emit("sys.open_settings", {}, target="Windows Settings")
    if re.match(r"^open\s+task\s+manager$", low):
        return _emit("sys.open_task_manager", {}, target="Task Manager")
    if re.match(r"^open\s+device\s+manager$", low):
        return _emit("sys.open_device_manager", {}, target="Device Manager")
    if re.match(r"^open\s+control\s+panel$", low):
        return _emit("sys.open_control_panel", {}, target="Control Panel")
    if re.match(r"^lock\s+(?:workstation|computer|pc|screen)$", low):
        return _emit("sys.lock", {}, target="workstation")
    if re.match(r"^(?:show|list)\s+running\s+processes$", low):
        return _emit("sys.processes", {}, target="processes")
    if re.match(r"^(?:take(?:\s+a)?\s+screenshot|capture\s+screen)$", low):
        return _emit("sys.screenshot", {"mode": "screen"}, target="screen")
    if re.match(r"^capture\s+active\s+window$", low):
        return _emit("sys.screenshot", {"mode": "window"}, target="active_window")

    sys_topic_map = (
        (r"^(?:show|what(?:\s+is|\'s))\s+(?:the\s+)?(?:date\s+and\s+time|current\s+time|time\s+and\s+date)$", "datetime"),
        (r"^(?:show|check)\s+battery(?:\s+status)?$", "battery"),
        (r"^(?:show|check)\s+(?:memory|ram)(?:\s+info(?:rmation)?)?$", "memory"),
        (r"^(?:show|check)\s+(?:storage|disk)(?:\s+info(?:rmation)?)?$", "storage"),
        (r"^(?:show|check)\s+(?:cpu|processor)(?:\s+info(?:rmation)?)?$", "cpu"),
        (r"^(?:show|check)\s+(?:windows|os)\s+version$", "version"),
        (r"^(?:show|check)\s+network\s+status$", "network"),
        (r"^(?:show|view)\s+system\s+info(?:rmation)?$", "all"),
    )
    for pat, topic in sys_topic_map:
        if re.match(pat, low):
            return _emit("sys.info", {"topic": topic}, target=topic)

    if re.match(r"^(?:volume\s+up|turn\s+volume\s+up|increase\s+volume)$", low):
        return _emit("sys.volume", {"action": "up", "steps": 2}, target="volume")
    if re.match(r"^(?:volume\s+down|turn\s+volume\s+down|decrease\s+volume)$", low):
        return _emit("sys.volume", {"action": "down", "steps": 2}, target="volume")
    if re.match(r"^(?:mute(?:\s+audio|\s+volume|\s+sound)?)$", low):
        return _emit("sys.volume", {"action": "mute"}, target="volume")
    if re.match(r"^(?:unmute(?:\s+audio|\s+volume|\s+sound)?)$", low):
        return _emit("sys.volume", {"action": "unmute"}, target="volume")

    if re.match(r"^(?:play\s+(?:music|media)|pause(?:\s+music|\s+media)?|play\s*/?\s*pause)$", low):
        return _emit("media.control", {"action": "play_pause"}, target="media")
    if re.match(r"^(?:next\s+track|next\s+song|skip\s+track)$", low):
        return _emit("media.control", {"action": "next"}, target="media")
    if re.match(r"^(?:previous\s+track|prev\s+track|previous\s+song)$", low):
        return _emit("media.control", {"action": "prev"}, target="media")
    if re.match(r"^(?:open\s+sound\s+settings|audio\s+output\s+settings)$", low):
        return _emit("media.sound_settings", {}, target="sound_settings")

    # 7. Clipboard (Family I)
    m_clip_copy = re.match(r"^copy\s+(?:text|url|path)\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_clip_copy:
        val = m_clip_copy.group(1) or m_clip_copy.group(2) or m_clip_copy.group(3)
        return _emit("clipboard.copy_text", {"text": val.strip()}, target="clipboard")
    if re.match(r"^copy(?:\s+selected\s+text|\s+selection)$", low):
        return _emit("clipboard.copy_selection", {}, target="clipboard")
    if re.match(r"^paste(?:\s+text)?$", low):
        return _emit("clipboard.paste", {}, target="clipboard")
    if re.match(r"^(?:read\s+clipboard|what\s+is\s+in\s+(?:my\s+)?clipboard)$", low):
        return _emit("clipboard.read", {}, target="clipboard")
    if re.match(r"^clear\s+clipboard$", low):
        return _emit("clipboard.clear", {}, target="clipboard")
    if re.match(r"^check\s+clipboard\s+format$", low):
        return _emit("clipboard.format", {}, target="clipboard")

    # 8. Files & Folders (Family G & K)
    m_known = re.match(r"^(?:open|go\s+to)\s+(desktop|documents|downloads|pictures)(?:\s+folder)?$", low)
    if m_known:
        folder = m_known.group(1)
        ctx.last_folder = folder
        return _emit("fs.open_known_folder", {"folder": folder}, target=folder)

    m_mkdir = re.match(r"^(?:create|make)\s+(?:a\s+)?(?:project\s+)?folder\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_mkdir:
        is_project = "project folder" in low
        arg = (m_mkdir.group(1) or m_mkdir.group(2) or m_mkdir.group(3)).strip()
        if is_project and "/" not in arg and "\\" not in arg:
            ctx.last_folder = f"Desktop/{arg}"
            return _emit("productivity.project_folder", {"name": arg, "base": "Desktop"}, target=ctx.last_folder)
        ctx.last_folder = arg
        return _emit("fs.mkdir", {"path": arg}, target=arg)

    m_readme = re.match(r"^create\s+(?:a\s+)?readme(?:\s+file)?$", low)
    if m_readme:
        folder = ctx.last_folder or "Desktop"
        fpath = f"{folder}/README.md"
        ctx.last_file = fpath
        return _emit("fs.create_file", {"path": fpath, "content": "# README\n"}, target=fpath)

    m_open_it = re.match(r"^open\s+(?:it|that\s+file|the\s+file)$", low)
    if m_open_it and (ctx.last_file or ctx.last_folder):
        tgt = ctx.last_file or ctx.last_folder
        return _emit("fs.open_path", {"path": tgt}, target=tgt)

    m_open_fs = re.match(r"^open\s+(?:project\s+directory|folder|file)\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_open_fs and not re.match(r"^open\s+file\s+explorer$", low):
        p = (m_open_fs.group(1) or m_open_fs.group(2) or m_open_fs.group(3)).strip()
        ctx.last_folder = p
        return _emit("fs.open_path", {"path": p}, target=p)

    m_fcreate = re.match(
        r"^create\s+(?:the\s+|a\s+)?file\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))(?:\s+(?:with|content)\s+(?:\"([^\"]*)\"|'([^']*)'|(.+)))?$",
        raw,
        re.I | re.S,
    )
    if m_fcreate:
        p = (m_fcreate.group(1) or m_fcreate.group(2) or m_fcreate.group(3)).strip()
        c = m_fcreate.group(4) if m_fcreate.group(4) is not None else (m_fcreate.group(5) if m_fcreate.group(5) is not None else (m_fcreate.group(6) or ""))
        ctx.last_file = p
        return _emit("fs.create_file", {"path": p, "content": c}, target=p)

    m_fappend = re.match(r"^append\s+(?:\"([^\"]+)\"|'([^']+)'|(.+?))\s+to\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))$", raw, re.I)
    if m_fappend:
        c = (m_fappend.group(1) or m_fappend.group(2) or m_fappend.group(3)).strip()
        p = (m_fappend.group(4) or m_fappend.group(5) or m_fappend.group(6)).strip()
        return _emit("fs.append_file", {"path": p, "content": c}, target=p)

    m_list = re.match(
        r"^(?:list\s+files(?:\s+in)?|sort\s+files(?:\s+in)?)\s*([A-Za-z0-9_./:\\ -]+?)?(?:\s+by\s+(name|size|date|extension))?$",
        low,
    )
    if m_list and ("list files" in low or "sort files" in low):
        folder = (m_list.group(1) or "").strip() or ctx.last_folder or "downloads"
        sort_by = (m_list.group(2) or "name").lower()
        return _emit("fs.list", {"path": folder, "sort_by": sort_by}, target=folder)

    m_rename = re.match(r"^rename\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s+to\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_rename:
        src = (m_rename.group(1) or m_rename.group(2) or m_rename.group(3)).strip()
        dst = (m_rename.group(4) or m_rename.group(5) or m_rename.group(6)).strip()
        return _emit("fs.rename", {"src": src, "dst": dst}, target=src)

    m_copyf = re.match(r"^copy\s+file\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s+to\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_copyf:
        src = (m_copyf.group(1) or m_copyf.group(2) or m_copyf.group(3)).strip()
        dst = (m_copyf.group(4) or m_copyf.group(5) or m_copyf.group(6)).strip()
        return _emit("fs.copy", {"src": src, "dst": dst}, target=src)

    m_movef = re.match(r"^move\s+file\s+(?:\"([^\"]+)\"|'([^']+)'|(\S+))\s+to\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_movef:
        src = (m_movef.group(1) or m_movef.group(2) or m_movef.group(3)).strip()
        dst = (m_movef.group(4) or m_movef.group(5) or m_movef.group(6)).strip()
        return _emit("fs.move", {"src": src, "dst": dst}, target=src)

    m_delf = re.match(r"^delete\s+(?:file|folder)\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_delf:
        p = (m_delf.group(1) or m_delf.group(2) or m_delf.group(3)).strip()
        return _emit("fs.delete", {"path": p}, target=p)

    m_fsearch = re.match(r"^(?:search\s+files\s+for|find\s+file)\s+(.+)$", raw, re.I)
    if m_fsearch:
        return _emit("fs.search", {"pattern": _strip_outer_quotes(m_fsearch.group(1))}, target=m_fsearch.group(1).strip())

    m_fprop = re.match(r"^show\s+file\s+properties\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_fprop:
        p = (m_fprop.group(1) or m_fprop.group(2) or m_fprop.group(3)).strip()
        return _emit("fs.properties", {"path": p}, target=p)

    if re.match(r"^organize\s+downloads$", low):
        return _emit("fs.organize_downloads", {"path": "downloads"}, target="Downloads")
    if re.match(r"^(?:search\s+for\s+duplicate\s+filenames|find\s+duplicate\s+files)$", low):
        return _emit("fs.find_duplicates", {"path": "downloads"}, target="Downloads")
    if re.match(r"^(?:locate\s+recently\s+modified\s+files|show\s+recent\s+files)$", low):
        return _emit("fs.recent_files", {"path": "documents"}, target="Documents")

    # Quick note with explicit content
    m_qnote = re.match(r"^(?:create|write)\s+(?:a\s+)?quick\s+note\s+(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    if m_qnote:
        content = (m_qnote.group(1) or m_qnote.group(2) or m_qnote.group(3)).strip()
        return _emit("productivity.quick_note", {"content": content}, target="Desktop/quick_note.txt")

    m_ws = re.match(r"^open\s+workspace(?:\s+(.+))?$", low)
    if m_ws:
        return _emit("productivity.workspace", {"name": (m_ws.group(1) or "default").strip()}, target="workspace")

    # 9. Scrolling (Family C)
    if re.match(r"^scroll\s+(?:to\s+)?(?:the\s+)?top(?:\s+of\s+(?:page|document))?$", low):
        return _emit("scroll.top", {"app": ctx.last_app}, target=ctx.last_app or "active_window")
    if re.match(r"^scroll\s+(?:to\s+)?(?:the\s+)?bottom(?:\s+of\s+(?:page|document))?$", low):
        return _emit("scroll.bottom", {"app": ctx.last_app}, target=ctx.last_app or "active_window")

    m_sc_cont = re.match(r"^scroll\s+(up|down|left|right)\s+for\s+(\d+(?:\.\d+)?)\s*(?:s|sec|secs|seconds?)$", low)
    if m_sc_cont:
        return _emit(
            "scroll.continuous",
            {"direction": m_sc_cont.group(1), "duration_s": float(m_sc_cont.group(2)), "app": ctx.last_app},
            target=ctx.last_app or "active_window",
        )

    m_sc_dir = re.match(
        r"^scroll\s+(?:(slightly|slowly|quickly)\s+)?(up|down|left|right)(?:\s+(slightly|slowly|quickly))?(?:\s+(\d+)\s*(?:screens?|pages?|steps?))?(?:\s+in\s+(.+))?$",
        low,
    )
    if m_sc_dir:
        speed = m_sc_dir.group(1) or m_sc_dir.group(3) or "normal"
        direction = m_sc_dir.group(2)
        screens = int(m_sc_dir.group(4)) if m_sc_dir.group(4) else 0
        app = (m_sc_dir.group(5) or ctx.last_app or "").strip()
        return _emit("scroll.direction", {"direction": direction, "speed": speed, "screens": screens, "app": app}, target=app or direction)

    m_sc_el = re.match(r"^scroll\s+to\s+(.+)$", raw, re.I)
    if m_sc_el and m_sc_el.group(1).strip().lower() not in ("top", "bottom", "the top", "the bottom"):
        return _emit("scroll.to_element", {"element": _strip_outer_quotes(m_sc_el.group(1))}, target=m_sc_el.group(1).strip())

    # 10. Mouse & UIA Click (Family D)
    m_drag = re.match(r"^drag\s+(\d{1,4})[,\s]+(\d{1,4})\s+to\s+(\d{1,4})[,\s]+(\d{1,4})$", low)
    if m_drag:
        return _emit(
            "mouse.drag",
            {"x": int(m_drag.group(1)), "y": int(m_drag.group(2)), "x2": int(m_drag.group(3)), "y2": int(m_drag.group(4))},
            target="pointer",
        )
    m_click_mode = re.match(r"^(double\s+click|right\s+click|move\s+pointer(?:\s+to)?|hover(?:\s+at)?|click)\s+(?:at\s+)?(\d{1,4})[,\s]+(\d{1,4})$", low)
    if m_click_mode:
        mtxt = m_click_mode.group(1)
        mode = "double" if "double" in mtxt else ("right_click" if "right" in mtxt else ("move" if "move" in mtxt else ("hover" if "hover" in mtxt else "click")))
        return _emit("mouse.click_coord", {"x": int(m_click_mode.group(2)), "y": int(m_click_mode.group(3)), "mode": mode}, target="pointer")

    m_click_el = re.match(r"^(?:click|activate|press)\s+(?:button\s+|link\s+|element\s+)?(?:\"([^\"]+)\"|'([^']+)'|(.+))$", raw, re.I)
    # Handle click element ONLY when it's explicitly click/activate OR "press button X" (keep "press ctrl+s" for shortcuts!)
    if m_click_el and (low.startswith(("click", "activate")) or low.startswith("press button ")):
        el_name = (m_click_el.group(1) or m_click_el.group(2) or m_click_el.group(3)).strip()
        role = "Button" if "button " in low else ("Hyperlink" if "link " in low else "")
        return _emit("mouse.click_element", {"element": el_name, "role": role}, target=el_name)

    # 11. Keyboard & Text Editing (Family E & F)
    if re.match(r"^select\s+all$", low):
        return _emit("text.select_all", {"app": ctx.last_app}, target=ctx.last_app or "focused_window")
    if re.match(r"^(?:find\s+text|open\s+find|find\s+on\s+page)$", low):
        return _emit("text.find", {"app": ctx.last_app}, target=ctx.last_app or "focused_window")
    if re.match(r"^save(?:\s+it\s+on\s+(?:my\s+)?desktop|\s+document|\s+file)?$", low):
        return _emit("text.save", {"app": ctx.last_app}, target=ctx.last_app or "focused_window")
    if re.match(r"^(?:insert\s+newline|new\s+line)$", low):
        return _emit("text.newline", {"app": ctx.last_app}, target=ctx.last_app or "focused_window")
    if re.match(r"^clear\s+(?:the\s+)?(?:editable\s+)?(?:field|input)$", low):
        return _emit("text.clear_field", {"app": ctx.last_app}, target=ctx.last_app or "focused_window")

    m_write = re.match(r"^(?:type|write|enter\s+text)\s+(?:\"([^\"]*)\"|'([^']*)'|(.+))$", raw, re.I | re.S)
    if m_write:
        body = m_write.group(1) if m_write.group(1) is not None else (m_write.group(2) if m_write.group(2) is not None else m_write.group(3))
        if not body.strip():
            return RoutedIntent(kind="ambiguous", message="Specify the text you want me to type.")
        return _emit("keyboard.type", {"text": body, "app": ctx.last_app}, target=ctx.last_app or "focused_window")

    m_key = re.match(r"^(?:press|hit)\s+([a-z0-9_+ -]+)$", low)
    if m_key:
        return _emit("keyboard.shortcut", {"keys": m_key.group(1).strip(), "app": ctx.last_app}, target=ctx.last_app or "focused_window")

    # 12. Applications & Windows (Family A)
    if re.match(r"^(?:show\s+desktop|hide\s+all\s+windows)$", low):
        return _emit("window.show_desktop", {}, target="desktop")
    if re.match(r"^(?:switch\s+window|next\s+window|alt\s+tab)$", low):
        return _emit("window.switch_next", {}, target="window")
    if re.match(r"^(?:list\s+(?:running\s+apps|open\s+applications|open\s+windows)|show\s+active\s+windows)$", low):
        return _emit("app.list_running", {}, target="windows")
    if re.match(r"^(?:list\s+installed\s+apps|find\s+installed\s+applications)$", low):
        return _emit("app.list_installed", {}, target="applications")
    if re.match(r"^(?:start|open|launch)\s+(?:my\s+)?browser$", low):
        return _emit("app.open", {"app": "edge"}, target="browser")

    m_loc = re.match(r"^(?:locate|find\s+app)\s+(.+)$", raw, re.I)
    if m_loc:
        app_q = m_loc.group(1).strip()
        return _emit("app.locate", {"app": app_q}, target=app_q)

    m_focus = re.match(r"^(?:switch\s+to|focus|bring\s+(?:to\s+foreground)?)\s+(.+?)(?:\s+to\s+foreground)?$", raw, re.I)
    if m_focus:
        app_q = m_focus.group(1).strip()
        ctx.last_app = app_q
        return _emit("window.focus", {"app": app_q}, target=app_q)

    m_wstate = re.match(r"^(minimize|maximize|restore|toggle\s+maximize)(?:\s+(?:the\s+)?(?:window|(.+)))?$", low)
    if m_wstate:
        verb_raw = m_wstate.group(1).replace(" ", "_")
        cap_id = f"window.{verb_raw}"
        app_q = (m_wstate.group(2) or "").strip()
        return _emit(cap_id, {"app": app_q}, target=app_q or "active_window")

    m_close = re.match(r"^(?:close|exit|quit)\s+(.+)$", raw, re.I)
    if m_close:
        app_q = m_close.group(1).strip()
        return _emit("app.close", {"app": app_q}, target=app_q)

    m_open_app = re.match(r"^(?:open|launch|start)\s+(?:new\s+instance\s+of\s+)?(.+)$", raw, re.I)
    if m_open_app:
        target_str = m_open_app.group(1).strip()
        # Handle "open notepad and calculator" or "open chrome and youtube.com" cleanly!
        if " and " in target_str.lower():
            subs = split_unquoted_and(target_str)
            if len(subs) > 1:
                sub_actions: list[TypedAction] = []
                for idx_s, item in enumerate(subs):
                    url_c = _normalize_url_candidate(item)
                    if url_c:
                        r = _emit("browser.open_url", {"url": url_c, "browser": ctx.last_browser}, target=url_c)
                    else:
                        r = _emit("app.open", {"app": item}, target=item)
                    if r.kind != "actions":
                        return r
                    sub_actions.extend(r.actions)
                return RoutedIntent(kind="actions", actions=sub_actions, matched_skills=["productivity"])
        from .capabilities.applications import resolve_registered_app

        if resolve_registered_app(target_str) is not None:
            norm_b = "chrome" if "chrome" in target_str.lower() else ("edge" if "edge" in target_str.lower() else ("firefox" if "firefox" in target_str.lower() else ""))
            if norm_b:
                ctx.last_browser = norm_b
            ctx.last_app = target_str
            return _emit("app.open", {"app": target_str}, target=target_str)

    # 13. Safety refuse + non-destructive suggestions on unrecognized input
    if _DANGEROUS_AMBIGUOUS_RE.search(low):
        return RoutedIntent(
            kind="unsupported",
            message="Refused: destructive or wipe-style command is not supported by deterministic local automation.",
        )

    sugg_data = build_command_suggestions(raw, registry=registry, skill_manager=skill_manager, limit=5)
    did_you_mean = list(sugg_data.get("corrections") or [])
    if not did_you_mean:
        did_you_mean = [s["text"] for s in (sugg_data.get("suggestions") or [])[:4]]
    return RoutedIntent(
        kind="unsupported",
        message=f"Command not recognized in Local Mode: {raw!r}",
        suggestions=did_you_mean,
    )


def route_natural_command(
    text: str,
    *,
    task_id: str = "",
    data_dir: Path | None = None,
    registry: CapabilityRegistry | None = None,
    skill_manager: SkillManager | None = None,
    workflow_store: UserWorkflowStore | None = None,
) -> RoutedIntent:
    """Route a single or compound natural-language request into validated TypedActions."""
    reg = registry or get_default_registry()
    sm = skill_manager or SkillManager(data_dir=data_dir, registry=reg)
    wf_store = workflow_store or UserWorkflowStore(data_dir=data_dir)
    ctx = IntentContext()

    clauses = split_compound_clauses(text.strip())
    if len(clauses) == 1:
        # Also allow "open notepad and write Hello" ONLY when both sides resolve cleanly!
        stripped = strip_polite_framing(clauses[0])
        if " and " in stripped.lower():
            # Don't pre-split "open A and B" (handled in single_clause multi-app) unless second half has a verb!
            parts = split_unquoted_and(stripped)
            if len(parts) > 1 and re.match(r"^(?:open|go|search|write|type|create|press|scroll|switch|close|save|click|sort|list|take|show)\b", parts[1], re.I):
                clauses = parts

    if len(clauses) == 1:
        return _route_single_clause(
            clauses[0],
            ctx=ctx,
            task_id=task_id,
            step_idx=0,
            registry=reg,
            skill_manager=sm,
            workflow_store=wf_store,
        )

    all_actions: list[TypedAction] = []
    skills_used: list[str] = []
    for idx, cl in enumerate(clauses):
        # Improve compound UX: "Open Chrome, search for AI, and open the first result" -> don't launch Chrome twice if browser.search follows open chrome!
        res = _route_single_clause(
            cl,
            ctx=ctx,
            task_id=task_id,
            step_idx=len(all_actions),
            registry=reg,
            skill_manager=sm,
            workflow_store=wf_store,
        )
        if res.kind != "actions":
            return RoutedIntent(
                kind=res.kind,
                message=f"Workflow step {idx + 1} ({cl!r}): {res.message}",
                suggestions=res.suggestions,
                matched_skills=skills_used,
            )
        # Insert brief settle pause after launching an interactive GUI window or search page
        if all_actions and all_actions[-1].capability == "app.open" and res.actions[0].capability in ("keyboard.type", "text.save", "mouse.click_element"):
            all_actions.append(
                TypedAction(
                    capability="desktop.input",
                    verb="wait",
                    params={"seconds": 0.65},
                    target="window_ready",
                    cancellation_id=task_id,
                    timeout_s=5.0,
                    destructive=False,
                    idempotency_key=f"{task_id}:wait:{len(all_actions)}",
                )
            )
        elif all_actions and all_actions[-1].capability == "browser.search" and res.actions[0].capability == "browser.open_first_result":
            all_actions.append(
                TypedAction(
                    capability="desktop.input",
                    verb="wait",
                    params={"seconds": 1.2},
                    target="search_results_ready",
                    cancellation_id=task_id,
                    timeout_s=5.0,
                    destructive=False,
                    idempotency_key=f"{task_id}:wait:{len(all_actions)}",
                )
            )
        all_actions.extend(res.actions)
        for sk in res.matched_skills:
            if sk not in skills_used:
                skills_used.append(sk)

    return RoutedIntent(kind="actions", actions=all_actions, matched_skills=skills_used)

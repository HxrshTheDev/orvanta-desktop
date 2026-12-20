"""Family E & F: Keyboard Shortcuts, Safe Text Typing & Document Editing Capabilities."""

from __future__ import annotations

import ctypes
import sys
import time
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

KEY_ALIASES: dict[str, str] = {
    "enter": "return",
    "return": "return",
    "esc": "escape",
    "escape": "escape",
    "tab": "tab",
    "space": "space",
    "spacebar": "space",
    "backspace": "delete",
    "delete": "forwarddelete",
    "del": "forwarddelete",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "pageup": "pageup",
    "page up": "pageup",
    "pgup": "pageup",
    "pagedown": "pagedown",
    "page down": "pagedown",
    "pgdn": "pagedown",
    "insert": "insert",
    "ins": "insert",
    "ctrl": "control",
    "control": "control",
    "alt": "option",
    "option": "option",
    "shift": "shift",
    "win": "cmd",
    "windows": "cmd",
    "super": "cmd",
    "cmd": "cmd",
    **{f"f{i}": f"f{i}" for i in range(1, 13)},
}

DESTRUCTIVE_OR_CLOSE_SHORTCUTS = frozenset({"option+f4", "control+w", "control+q", "shift+forwarddelete"})


def canonicalize_shortcut(raw: str) -> list[str]:
    parts = [p.strip().lower() for p in str(raw or "").replace("-", "+").split("+") if p.strip()]
    out: list[str] = []
    for p in parts:
        mapped = KEY_ALIASES.get(p, p)
        if mapped not in out:
            out.append(mapped)
    return out


def _send_keys(canonical_keys: list[str]) -> None:
    if sys.platform != "win32":
        return
    from ..act.events import OSEvent
    from ..act.windows import WindowsBackend, VK_NAMES

    # Ensure Insert key is present cleanly
    VK_NAMES.setdefault("insert", 0x2D)
    backend = WindowsBackend()
    for k in canonical_keys:
        backend.post(OSEvent(kind="key_down", key=k))
    for k in reversed(canonical_keys):
        backend.post(OSEvent(kind="key_up", key=k))


def _verify_target_window(expected_app: str) -> tuple[bool, str]:
    if not expected_app:
        from ..act.win_uia import active_window_info

        win = active_window_info()
        proc = (win.process or "").lower()
        title = (win.title or "").lower()
        if any(w in title for w in ("credential", "password", "user account control")) or proc in ("consent.exe", "credentialuibroker.exe"):
            return False, f"Refusing unconfirmed keyboard input into sensitive window {win.title!r}"
        return True, win.title or win.process or "active window"

    from .applications import _find_matching_window, _focus_hwnd

    win, _ = _find_matching_window(expected_app)
    if win is None:
        return False, f"Expected target window {expected_app!r} is not open."
    _focus_hwnd(win["hwnd"])
    time.sleep(0.1)
    return True, f"{win['title']} ({win['process']})"


def _handle_type_text(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    text = str(params.get("text") or "")
    target_app = str(params.get("app") or "").strip()
    if not text:
        return CapabilityOutcome(
            ok=False,
            summary="No text content was supplied. Tell me the exact text to type.",
            clarification_needed=True,
            error="missing_text",
        )
    if len(text) > 1000:
        return CapabilityOutcome(ok=False, summary="Text exceeds 1000 character single-action limit.", error="text_too_long")

    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would type {len(text)} char(s)" + (f" into {target_app}" if target_app else ""),
            detail={"length": len(text), "app": target_app},
            dry_run=True,
        )

    ok_win, win_desc = _verify_target_window(target_app)
    if not ok_win:
        return CapabilityOutcome(ok=False, summary=win_desc, error="invalid_target_window")

    from ..act.events import OSEvent
    from ..act.windows import WindowsBackend

    WindowsBackend().post(OSEvent(kind="unicode", text=text))
    return CapabilityOutcome(
        ok=True,
        summary=f"Typed {len(text)} character(s) into {win_desc}",
        detail={"length": len(text), "window": win_desc},
        verified=True,
    )


def _handle_press_shortcut(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    raw = str(params.get("keys") or "").strip()
    target_app = str(params.get("app") or "").strip()
    keys = canonicalize_shortcut(raw)
    if not keys:
        return CapabilityOutcome(ok=False, summary="No key or shortcut specified.", error="missing_keys")

    # Validate keys against VK_NAMES (allow 'insert')
    from ..act.windows import VK_NAMES

    allowed = set(VK_NAMES.keys()) | {"insert"}
    bad = [k for k in keys if k not in allowed]
    if bad:
        return CapabilityOutcome(ok=False, summary=f"Unsupported key(s): {', '.join(bad)}", error="unsupported_key")

    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would press {'+'.join(keys)}",
            detail={"keys": keys},
            dry_run=True,
        )

    ok_win, win_desc = _verify_target_window(target_app)
    if not ok_win:
        return CapabilityOutcome(ok=False, summary=win_desc, error="invalid_target_window")

    _send_keys(keys)
    return CapabilityOutcome(
        ok=True,
        summary=f"Pressed {'+'.join(keys)} in {win_desc}",
        detail={"keys": keys, "window": win_desc},
        verified=True,
    )


def _handle_text_edit(action: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target_app = str(params.get("app") or "").strip()
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would execute text.{action}", dry_run=True)
    ok_win, win_desc = _verify_target_window(target_app)
    if not ok_win:
        return CapabilityOutcome(ok=False, summary=win_desc, error="invalid_target_window")

    combo_map = {
        "select_all": ["control", "a"],
        "copy_selection": ["control", "c"],
        "cut_selection": ["control", "x"],
        "paste": ["control", "v"],
        "save": ["control", "s"],
        "save_as": ["control", "shift", "s"],
        "new_document": ["control", "n"],
        "find": ["control", "f"],
        "undo": ["control", "z"],
        "redo": ["control", "y"],
        "newline": ["return"],
    }
    if action in combo_map:
        _send_keys(combo_map[action])
        return CapabilityOutcome(ok=True, summary=f"Performed {action} in {win_desc}", detail={"window": win_desc}, verified=True)
    if action == "clear_field":
        _send_keys(["control", "a"])
        time.sleep(0.05)
        _send_keys(["delete"])
        return CapabilityOutcome(ok=True, summary=f"Cleared editable field in {win_desc}", detail={"window": win_desc}, verified=True)
    if action == "replace_selection":
        text = str(params.get("text") or "")
        if not text:
            return CapabilityOutcome(ok=False, summary="Supply replacement text.", clarification_needed=True, error="missing_text")
        _send_keys(["delete"])
        from ..act.events import OSEvent
        from ..act.windows import WindowsBackend

        WindowsBackend().post(OSEvent(kind="unicode", text=text))
        return CapabilityOutcome(ok=True, summary=f"Replaced selection with {len(text)} char(s)", verified=True)
    return CapabilityOutcome(ok=False, summary=f"Unsupported text edit action: {action}", error="unsupported")


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="keyboard.type",
            name="Type Text",
            family="keyboard",
            description="Type supplied text safely after verifying the foreground window.",
            patterns=("type <text>", "write <text>", "enter text <text>"),
            aliases=("type_text", "write_text"),
            params=(
                ParamRule("text", "string", required=True, max_length=1000, description="Exact text to type"),
                ParamRule("app", "string", required=False, default="", max_length=120, description="Optional target app check"),
            ),
            required_permission="desktop:act",
            examples=('type "Hello World"', 'write "Meeting notes"'),
            handler=_handle_type_text,
        ),
        CapabilitySpec(
            capability_id="keyboard.shortcut",
            name="Press Key or Shortcut",
            family="keyboard",
            description="Press a validated key or modifier shortcut (Ctrl/Alt/Shift/Win + key).",
            patterns=("press <keys>", "hit <keys>"),
            aliases=("press_key", "shortcut", "hotkey"),
            params=(
                ParamRule("keys", "string", required=True, max_length=60, description="Key or combination like ctrl+s"),
                ParamRule("app", "string", required=False, default="", max_length=120),
            ),
            required_permission="desktop:act",
            examples=("press Enter", "press Ctrl+S", "press Alt+Tab", "press Win+E"),
            handler=_handle_press_shortcut,
        ),
        CapabilitySpec(
            capability_id="text.select_all",
            name="Select All Text",
            family="text",
            description="Select all content in the focused document/field (Ctrl+A).",
            patterns=("select all",),
            aliases=("select_all",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("select all",),
            handler=lambda p, c: _handle_text_edit("select_all", p, c),
        ),
        CapabilitySpec(
            capability_id="text.save",
            name="Save Document",
            family="text",
            description="Trigger Save (Ctrl+S) in the focused document.",
            patterns=("save document", "save file"),
            aliases=("save_document",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("save document",),
            handler=lambda p, c: _handle_text_edit("save", p, c),
        ),
        CapabilitySpec(
            capability_id="text.find",
            name="Find Text",
            family="text",
            description="Open Find bar (Ctrl+F) in the active window and optionally type query.",
            patterns=("find <text>", "find text"),
            aliases=("find_text",),
            params=(
                ParamRule("app", "string", required=False, default=""),
            ),
            required_permission="desktop:act",
            examples=("find text",),
            handler=lambda p, c: _handle_text_edit("find", p, c),
        ),
        CapabilitySpec(
            capability_id="text.newline",
            name="Insert Newline",
            family="text",
            description="Insert a line break (Enter).",
            patterns=("insert newline", "new line"),
            aliases=("newline",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("insert newline",),
            handler=lambda p, c: _handle_text_edit("newline", p, c),
        ),
        CapabilitySpec(
            capability_id="text.clear_field",
            name="Clear Editable Field",
            family="text",
            description="Select all and clear the currently focused editable field.",
            patterns=("clear field", "clear input"),
            aliases=("clear_field",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            requires_confirmation=True,
            destructive=True,
            examples=("clear field",),
            handler=lambda p, c: _handle_text_edit("clear_field", p, c),
        ),
    ]

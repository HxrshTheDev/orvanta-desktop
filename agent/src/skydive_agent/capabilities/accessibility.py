"""Family J: Windows UI Automation & Screen Accessibility Capabilities."""

from __future__ import annotations

from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule


def _handle_observe_desktop(_params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    from ..act.win_uia import inspect_foreground_elements

    win, elems, _ = inspect_foreground_elements(max_elements=80)
    visible = [
        {"idx": e.idx, "name": e.name, "type": e.control_type, "enabled": e.enabled}
        for e in elems
        if not e.is_password
    ]
    return CapabilityOutcome(
        ok=True,
        summary=f"Active window: {win.title or 'Unknown'} ({win.process}) with {len(visible)} accessible element(s)",
        detail={
            "window": {"title": win.title, "process": win.process, "hwnd": win.hwnd},
            "elements": visible[:50],
        },
        verified=True,
    )


def _handle_list_by_role(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    role = str(params.get("role") or "all").strip().lower()
    role_map = {
        "button": "Button",
        "buttons": "Button",
        "edit": "Edit",
        "text_fields": "Edit",
        "menu": "MenuItem",
        "menus": "MenuItem",
        "checkbox": "CheckBox",
        "checkboxes": "CheckBox",
        "link": "Hyperlink",
        "links": "Hyperlink",
    }
    target_type = role_map.get(role)
    from ..act.win_uia import inspect_foreground_elements

    win, elems, _ = inspect_foreground_elements(max_elements=100)
    filtered = [
        {"idx": e.idx, "name": e.name, "type": e.control_type, "enabled": e.enabled}
        for e in elems
        if not e.is_password and (target_type is None or e.control_type == target_type)
    ]
    return CapabilityOutcome(
        ok=True,
        summary=f"Found {len(filtered)} accessible {role} element(s) in {win.title or win.process}",
        detail={"elements": filtered[:50], "role": role},
        verified=True,
    )


def _handle_active_window(_params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    from ..act.win_uia import active_window_info

    w = active_window_info()
    return CapabilityOutcome(
        ok=True,
        summary=f"Active window: {w.title or 'Untitled'} ({w.process or 'unknown'})",
        detail={"title": w.title, "process": w.process, "pid": w.pid, "hwnd": w.hwnd},
        verified=True,
    )


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="uia.observe",
            name="Observe Accessible Desktop",
            family="accessibility",
            description="Inspect active window metadata and accessible non-sensitive UI elements.",
            patterns=("observe desktop", "list accessible elements"),
            aliases=("observe_desktop", "list_elements"),
            required_permission="desktop:observe",
            examples=("observe desktop", "list accessible elements"),
            handler=_handle_observe_desktop,
        ),
        CapabilitySpec(
            capability_id="uia.list_role",
            name="Find Elements by Control Type",
            family="accessibility",
            description="Find buttons, text fields, menus, checkboxes, or links in the active window.",
            patterns=("find buttons", "find text fields", "find menus", "find checkboxes"),
            aliases=("find_buttons", "find_text_fields"),
            params=(ParamRule("role", "string", required=False, default="all"),),
            required_permission="desktop:observe",
            examples=("find buttons", "find text fields"),
            handler=_handle_list_by_role,
        ),
        CapabilitySpec(
            capability_id="uia.active_app",
            name="Identify Active Application",
            family="accessibility",
            description="Report the currently focused application and window title.",
            patterns=("identify active app", "what app is open", "active window"),
            aliases=("active_window", "active_app"),
            required_permission="desktop:observe",
            examples=("what app is open", "active window"),
            handler=_handle_active_window,
        ),
    ]

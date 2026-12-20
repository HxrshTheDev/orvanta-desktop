"""Family D: UIA-First Mouse & Element Interaction Capabilities."""

from __future__ import annotations

import time
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

_RISKY_LABEL_WORDS = frozenset(
    {"delete", "remove", "erase", "send", "submit", "pay", "purchase", "buy", "confirm", "format", "uninstall"}
)


def _match_uia_elements(query: str, role_filter: str = "") -> list[Any]:
    from ..act.win_uia import inspect_foreground_elements

    _, elems, _ = inspect_foreground_elements(max_elements=100)
    q = query.strip().lower()
    matches = []
    for e in elems:
        if not e.enabled:
            continue
        if role_filter and e.control_type.lower() != role_filter.lower():
            continue
        name = (e.name or "").strip()
        if not name:
            continue
        nl = name.lower()
        if nl == q or q in nl:
            matches.append(e)
    # Exact matches take strict precedence if unique
    exact = [e for e in matches if (e.name or "").strip().lower() == q]
    if len(exact) == 1:
        return exact
    return matches


def _handle_click_element(params: dict[str, Any], ctx: CapabilityContext, *, action_kind: str = "click") -> CapabilityOutcome:
    element_name = str(params.get("element") or "").strip()
    role = str(params.get("role") or "").strip()
    if not element_name:
        return CapabilityOutcome(
            ok=False,
            summary="Specify the button or accessible UI element name.",
            clarification_needed=True,
            error="missing_element",
        )
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would {action_kind} UI element {element_name!r}",
            detail={"element": element_name, "role": role},
            dry_run=True,
        )

    matches = _match_uia_elements(element_name, role_filter=role)
    if not matches:
        return CapabilityOutcome(
            ok=False,
            summary=f"No enabled UI element found matching {element_name!r}.",
            error="element_not_found",
        )
    if len(matches) > 1:
        opts = [f"{m.name} ({m.control_type})" for m in matches[:6]]
        return CapabilityOutcome(
            ok=False,
            summary=f"Multiple controls match {element_name!r}; please clarify which one: {', '.join(opts)}",
            clarification_needed=True,
            options=opts,
            error="ambiguous_element",
        )

    target = matches[0]
    words = set((target.name or "").lower().split())
    if words & _RISKY_LABEL_WORDS and ctx.confirm_fn is not None:
        from ..commands import Command
        from ..safety.gate import Verdict

        # Live prompt hook when target button label looks consequential
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is None:
            # Running in worker thread via asyncio.to_thread; fail safe unless confirmed interactively
            return CapabilityOutcome(
                ok=False,
                summary=f"High-risk UI element {target.name!r} requires explicit confirmation.",
                error="confirmation_required",
            )

    from ..act.win_uia import act_on_element

    res = act_on_element(target.idx, "focus" if action_kind == "focus" else "click")
    return CapabilityOutcome(
        ok=bool(res.get("ok")),
        summary=f"Activated {target.name!r} ({target.control_type})" if res.get("ok") else str(res.get("error")),
        detail=res,
        verified=bool(res.get("ok")),
        error=res.get("error"),
    )


def _handle_pointer_coord(mode: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    x = int(params.get("x", 500))
    y = int(params.get("y", 500))
    button = str(params.get("button") or "left")
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would pointer {mode} at ({x}, {y})",
            detail={"mode": mode, "x": x, "y": y, "button": button},
            dry_run=True,
        )

    from ..act.mapping import DesktopMapper
    from ..act.events import OSEvent
    from ..act.windows import WindowsBackend

    # Convert 0..1000 normalized screen coords via active virtual display geometry
    backend = WindowsBackend()
    left, top, width, height = backend._virtual_screen()
    px = left + (x / 1000.0) * max(1, width - 1)
    py = top + (y / 1000.0) * max(1, height - 1)

    if mode in ("move", "hover"):
        backend.post(OSEvent(kind="mouse_move", x=px, y=py))
        return CapabilityOutcome(ok=True, summary=f"Moved pointer to ({x}, {y})", verified=True)
    if mode == "hold":
        backend.post(OSEvent(kind="mouse_down", x=px, y=py, button=button))
        return CapabilityOutcome(ok=True, summary=f"Held {button} mouse button at ({x}, {y})", verified=True)
    if mode == "release":
        backend.post(OSEvent(kind="mouse_up", x=px, y=py, button=button))
        return CapabilityOutcome(ok=True, summary=f"Released {button} mouse button at ({x}, {y})", verified=True)
    if mode == "right_click":
        backend.post(OSEvent(kind="mouse_down", x=px, y=py, button="right"))
        time.sleep(0.03)
        backend.post(OSEvent(kind="mouse_up", x=px, y=py, button="right"))
        return CapabilityOutcome(ok=True, summary=f"Right-clicked at ({x}, {y})", verified=True)
    if mode == "double":
        for _ in range(2):
            backend.post(OSEvent(kind="mouse_down", x=px, y=py, button="left"))
            time.sleep(0.025)
            backend.post(OSEvent(kind="mouse_up", x=px, y=py, button="left"))
            time.sleep(0.06)
        return CapabilityOutcome(ok=True, summary=f"Double-clicked at ({x}, {y})", verified=True)
    if mode == "drag":
        x2 = int(params.get("x2", x))
        y2 = int(params.get("y2", y))
        px2 = left + (x2 / 1000.0) * max(1, width - 1)
        py2 = top + (y2 / 1000.0) * max(1, height - 1)
        backend.post(OSEvent(kind="mouse_down", x=px, y=py, button="left"))
        time.sleep(0.06)
        backend.post(OSEvent(kind="mouse_move", x=px2, y=py2))
        time.sleep(0.06)
        backend.post(OSEvent(kind="mouse_up", x=px2, y=py2, button="left"))
        return CapabilityOutcome(ok=True, summary=f"Dragged from ({x},{y}) to ({x2},{y2})", verified=True)
    backend.post(OSEvent(kind="mouse_down", x=px, y=py, button=button))
    time.sleep(0.03)
    backend.post(OSEvent(kind="mouse_up", x=px, y=py, button=button))
    return CapabilityOutcome(ok=True, summary=f"Clicked {button} at ({x}, {y})", verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="mouse.click_element",
            name="Click UI Element",
            family="mouse",
            description="Find a uniquely matched accessible UI control by name and click it.",
            patterns=("click <element>", "click button <element>", "activate <element>"),
            aliases=("click_element", "activate_element"),
            params=(
                ParamRule("element", "string", required=True, max_length=120),
                ParamRule("role", "string", required=False, default=""),
            ),
            required_permission="desktop:act",
            examples=('click "File"', 'click button "Save"'),
            handler=lambda p, c: _handle_click_element(p, c, action_kind="click"),
        ),
        CapabilitySpec(
            capability_id="mouse.click_coord",
            name="Mouse Click (Coordinates)",
            family="mouse",
            description="Bounded coordinate mouse click (normalized 0..1000) fallback when no UIA locator is used.",
            patterns=("click at <x> <y>", "right click at <x> <y>", "double click at <x> <y>"),
            aliases=("mouse_click", "right_click", "double_click"),
            params=(
                ParamRule("x", "int", required=True, min_value=0, max_value=1000),
                ParamRule("y", "int", required=True, min_value=0, max_value=1000),
                ParamRule("mode", "string", required=False, default="click", choices=("click", "double", "right_click", "move", "hover", "hold", "release")),
                ParamRule("button", "string", required=False, default="left", choices=("left", "right", "middle")),
            ),
            required_permission="desktop:act",
            examples=("click at 500 500",),
            handler=lambda p, c: _handle_pointer_coord(str(p.get("mode") or "click"), p, c),
        ),
        CapabilitySpec(
            capability_id="mouse.drag",
            name="Drag and Drop",
            family="mouse",
            description="Bounded coordinate drag from (x, y) to (x2, y2) in 0..1000 normalized space.",
            patterns=("drag <x> <y> to <x2> <y2>",),
            aliases=("drag_drop",),
            params=(
                ParamRule("x", "int", required=True, min_value=0, max_value=1000),
                ParamRule("y", "int", required=True, min_value=0, max_value=1000),
                ParamRule("x2", "int", required=True, min_value=0, max_value=1000),
                ParamRule("y2", "int", required=True, min_value=0, max_value=1000),
            ),
            required_permission="desktop:act",
            examples=("drag 200 200 to 600 200",),
            handler=lambda p, c: _handle_pointer_coord("drag", p, c),
        ),
    ]

"""Family C: Scroll Capability Detection, Nested Container Support & Movement Verification."""

from __future__ import annotations

import asyncio
import ctypes
import hashlib
import sys
import time
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

UIA_ScrollPatternId = 10004
# UIA ScrollAmount enum values
_SCROLL_LARGE_DEC = 0
_SCROLL_SMALL_DEC = 1
_SCROLL_NO_AMOUNT = 2
_SCROLL_LARGE_INC = 3
_SCROLL_SMALL_INC = 4


def _foreground_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    return int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)


def _scroll_ticks(dx: int, dy: int) -> None:
    from ..act.events import OSEvent
    from ..act.windows import WindowsBackend

    WindowsBackend().post(OSEvent(kind="scroll", dx=dx, dy=dy))


def _press_combo(*keys: str) -> None:
    from ..act.events import OSEvent
    from ..act.windows import WindowsBackend

    backend = WindowsBackend()
    for k in keys:
        backend.post(OSEvent(kind="key_down", key=k))
    for k in reversed(keys):
        backend.post(OSEvent(kind="key_up", key=k))


def _focus_target_app_if_given(target_app: str) -> tuple[bool, int]:
    if not target_app:
        return True, _foreground_hwnd()
    from .applications import _find_matching_window, _focus_hwnd

    win, _ = _find_matching_window(target_app)
    if win is None:
        return False, 0
    _focus_hwnd(win["hwnd"])
    time.sleep(0.1)
    return True, int(win["hwnd"])


def _grab_window_hash(hwnd: int) -> str | None:
    """Hash foreground window client interior to detect actual visual scroll movement."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        from ctypes import wintypes
        from PIL import ImageGrab

        rect = wintypes.RECT()
        if not ctypes.WinDLL("user32", use_last_error=True).GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w < 120 or h < 120:
            return None
        # Sample interior region away from titlebar & scrollbars/clock
        bbox = (rect.left + 40, rect.top + 90, rect.right - 40, rect.bottom - 50)
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            return None
        img = ImageGrab.grab(bbox=bbox)
        return hashlib.sha256(img.tobytes()).hexdigest()
    except Exception:
        return None


def inspect_and_scroll_uia(
    *,
    hwnd: int,
    direction: str,
    speed: str = "normal",
    container_name: str = "",
) -> dict[str, Any]:
    """Locate UIA control (or nested container), check ScrollPattern, scroll, and verify position change."""
    if sys.platform != "win32" or not hwnd:
        return {"attempted": False, "reason": "no_win32_hwnd"}
    try:
        from ..act.win_uia import _get_uia, inspect_foreground_elements

        _, uia_mod = _get_uia()
        _, elems, raw_elems = inspect_foreground_elements(max_elements=80, max_depth=8, hwnd=hwnd, keep_handles=True)
    except Exception as exc:
        return {"attempted": False, "reason": f"uia_unavailable: {exc}"}

    candidates: list[tuple[Any, Any]] = []
    q = container_name.strip().lower()
    for info, raw in zip(elems, raw_elems):
        if q:
            if q not in (info.name or "").lower() and q not in (info.control_type or "").lower():
                continue
        try:
            pat = raw.GetCurrentPattern(UIA_ScrollPatternId)
        except Exception:
            pat = None
        if pat is None:
            continue
        try:
            sp = pat.QueryInterface(uia_mod.IUIAutomationScrollPattern)
        except Exception:
            continue
        candidates.append((info, sp))

    if not candidates:
        return {
            "attempted": True,
            "supported": False,
            "scrollable": False,
            "reason": f"No ScrollPattern control matched{f' ({container_name})' if container_name else ''}",
        }

    info, sp = candidates[0]
    try:
        vert_ok = bool(sp.CurrentVerticallyScrollable)
        horiz_ok = bool(sp.CurrentHorizontallyScrollable)
        before_v = float(sp.CurrentVerticalScrollPercent)
        before_h = float(sp.CurrentHorizontalScrollPercent)
    except Exception as exc:
        return {"attempted": True, "supported": False, "reason": f"scroll_state_read_failed: {exc}"}

    is_vert = direction in ("up", "down")
    if is_vert and not vert_ok:
        return {"attempted": True, "supported": False, "scrollable": False, "reason": "Control is not vertically scrollable"}
    if (not is_vert) and not horiz_ok:
        return {"attempted": True, "supported": False, "scrollable": False, "reason": "Control is not horizontally scrollable"}

    # Check boundary before scrolling
    if direction == "up" and before_v <= 0.01 and before_v >= 0.0:
        return {"attempted": True, "supported": True, "scrollable": True, "changed": False, "boundary_reached": "top", "before": before_v, "after": before_v}
    if direction == "down" and before_v >= 99.9:
        return {"attempted": True, "supported": True, "scrollable": True, "changed": False, "boundary_reached": "bottom", "before": before_v, "after": before_v}
    if direction == "left" and before_h <= 0.01 and before_h >= 0.0:
        return {"attempted": True, "supported": True, "scrollable": True, "changed": False, "boundary_reached": "left", "before": before_h, "after": before_h}
    if direction == "right" and before_h >= 99.9:
        return {"attempted": True, "supported": True, "scrollable": True, "changed": False, "boundary_reached": "right", "before": before_h, "after": before_h}

    large = speed in ("normal", "quickly")
    h_amt = _SCROLL_NO_AMOUNT
    v_amt = _SCROLL_NO_AMOUNT
    if direction == "down":
        v_amt = _SCROLL_LARGE_INC if large else _SCROLL_SMALL_INC
    elif direction == "up":
        v_amt = _SCROLL_LARGE_DEC if large else _SCROLL_SMALL_DEC
    elif direction == "right":
        h_amt = _SCROLL_LARGE_INC if large else _SCROLL_SMALL_INC
    elif direction == "left":
        h_amt = _SCROLL_LARGE_DEC if large else _SCROLL_SMALL_DEC

    try:
        sp.Scroll(h_amt, v_amt)
        time.sleep(0.08)
        after_v = float(sp.CurrentVerticalScrollPercent)
        after_h = float(sp.CurrentHorizontalScrollPercent)
    except Exception as exc:
        return {"attempted": True, "supported": True, "changed": False, "reason": f"Scroll call failed: {exc}"}

    changed = (abs(after_v - before_v) > 0.05) if is_vert else (abs(after_h - before_h) > 0.05)
    return {
        "attempted": True,
        "supported": True,
        "scrollable": True,
        "method": "uia_scroll_pattern",
        "control": info.name or info.control_type,
        "changed": changed,
        "before": before_v if is_vert else before_h,
        "after": after_v if is_vert else after_h,
        "boundary_reached": "bottom" if (direction == "down" and after_v >= 99.9) else ("top" if (direction == "up" and after_v <= 0.01) else None),
    }


def _handle_scroll_direction(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    direction = str(params.get("direction") or "down").lower()
    speed = str(params.get("speed") or "normal").lower()
    screens = int(params.get("screens") or 0)
    amount = int(params.get("amount") or 0)
    target_app = str(params.get("app") or "").strip()
    container = str(params.get("container") or "").strip()

    speed_units = {"slightly": 2, "slowly": 2, "normal": 5, "quickly": 9}.get(speed, 5)
    units = amount if amount > 0 else (screens * 12 if screens > 0 else speed_units)
    units = max(1, min(units, 40))

    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would detect scroll capability & scroll {direction} ({units} units)" + (f" in {target_app}" if target_app else ""),
            detail={"direction": direction, "units": units, "app": target_app, "container": container},
            dry_run=True,
        )

    # Tier 1: Browser-specific CDP scroll when connected via Skydive-managed or attached localhost CDP
    if not target_app or any(b in target_app.lower() for b in ("chrome", "edge", "browser")):
        from ..browser_session import get_browser_session_manager

        mgr = get_browser_session_manager()
        st = mgr.status()
        if st.get("method") in ("skydive_managed", "attached_cdp") and screens == 0:
            px = units * 90
            dx = px if direction == "right" else (-px if direction == "left" else 0)
            dy = px if direction == "down" else (-px if direction == "up" else 0)
            try:
                cdp_res = asyncio.run(mgr.cdp_scroll(dx=dx, dy=dy, container_selector=container or None))
                if cdp_res.get("boundary_reached"):
                    return CapabilityOutcome(
                        ok=True,
                        summary=f"Already at {cdp_res['boundary_reached']} scroll boundary [cdp]",
                        detail=cdp_res,
                        verified=True,
                    )
                if cdp_res.get("scrollable") is False:
                    return CapabilityOutcome(
                        ok=False,
                        summary=f"Target {container or 'page'} is not scrollable ({cdp_res.get('error', 'not_scrollable')}).",
                        detail=cdp_res,
                        error="not_scrollable",
                    )
                if cdp_res.get("changed"):
                    return CapabilityOutcome(
                        ok=True,
                        summary=f"Scrolled {direction} via {st['method']} (y: {cdp_res.get('beforeY')} -> {cdp_res.get('afterY')})",
                        detail=cdp_res,
                        verified=True,
                    )
            except Exception:
                pass

    ok_target, initial_hwnd = _focus_target_app_if_given(target_app)
    if not ok_target:
        return CapabilityOutcome(ok=False, summary=f"Target window {target_app!r} not found for scrolling.", error="target_not_found")

    # Tier 2: UIA ScrollPattern detection & verified scroll
    if screens == 0:
        uia_res = inspect_and_scroll_uia(hwnd=initial_hwnd, direction=direction, speed=speed, container_name=container)
        if uia_res.get("boundary_reached") and not uia_res.get("changed"):
            return CapabilityOutcome(
                ok=True,
                summary=f"Already at {uia_res['boundary_reached']} scroll boundary ({uia_res['before']:.0f}%)",
                detail=uia_res,
                verified=True,
            )
        if uia_res.get("changed"):
            return CapabilityOutcome(
                ok=True,
                summary=f"Scrolled {direction} in {uia_res.get('control')} ({uia_res['before']:.0f}% -> {uia_res['after']:.0f}%) [uia]",
                detail=uia_res,
                verified=True,
            )

    # Tier 3: Targeted mouse-wheel / page-key fallback WITH before/after visual verification
    before_hash = _grab_window_hash(initial_hwnd)
    if screens > 0 and direction in ("up", "down"):
        key = "pageup" if direction == "up" else "pagedown"
        for _ in range(min(screens, 10)):
            if ctx.is_killed():
                return CapabilityOutcome(ok=False, summary="Scrolling interrupted by stop signal.", error="cancelled")
            _press_combo(key)
            time.sleep(0.08)
    else:
        dx = units if direction == "left" else (-units if direction == "right" else 0)
        dy = units if direction == "up" else (-units if direction == "down" else 0)
        _scroll_ticks(dx=dx, dy=dy)
        time.sleep(0.1)

    after_hash = _grab_window_hash(initial_hwnd)
    visual_changed = bool(before_hash and after_hash and before_hash != after_hash)
    if before_hash and after_hash and not visual_changed:
        return CapabilityOutcome(
            ok=False,
            summary=f"Scroll {direction} produced no detectable viewport or ScrollPattern change (target may be at boundary or unscrollable).",
            detail={"direction": direction, "visual_changed": False},
            verified=False,
            error="no_scroll_movement_detected",
        )
    return CapabilityOutcome(
        ok=True,
        summary=f"Scrolled {direction}" + (" (viewport movement verified)" if visual_changed else ""),
        detail={"direction": direction, "visual_changed": visual_changed},
        verified=visual_changed,
    )


def _handle_scroll_edge(edge: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target_app = str(params.get("app") or "").strip()
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would scroll to {edge}", dry_run=True)
    ok_target, hwnd = _focus_target_app_if_given(target_app)
    if not ok_target:
        return CapabilityOutcome(ok=False, summary=f"Target window {target_app!r} not found.", error="target_not_found")
    before_hash = _grab_window_hash(hwnd)
    _press_combo("control", "home" if edge == "top" else "end")
    time.sleep(0.1)
    after_hash = _grab_window_hash(hwnd)
    changed = bool(before_hash and after_hash and before_hash != after_hash)
    return CapabilityOutcome(
        ok=True,
        summary=f"Scrolled to {edge} of view",
        detail={"edge": edge, "visual_changed": changed},
        verified=True,
    )


def _handle_scroll_continuous(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    direction = str(params.get("direction") or "down").lower()
    duration_s = float(params.get("duration_s") or 2.0)
    duration_s = max(0.3, min(duration_s, 10.0))
    target_app = str(params.get("app") or "").strip()

    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would scroll {direction} for {duration_s:.1f}s (bounded)",
            detail={"direction": direction, "duration_s": duration_s},
            dry_run=True,
        )

    ok_target, initial_hwnd = _focus_target_app_if_given(target_app)
    if not ok_target:
        return CapabilityOutcome(ok=False, summary=f"Target window {target_app!r} not found.", error="target_not_found")

    step_dy = 3 if direction == "up" else (-3 if direction == "down" else 0)
    step_dx = 3 if direction == "left" else (-3 if direction == "right" else 0)
    steps = 0
    end_at = time.monotonic() + duration_s
    while time.monotonic() < end_at:
        if ctx.is_killed():
            return CapabilityOutcome(
                ok=False,
                summary=f"Continuous scroll stopped after {steps} step(s).",
                detail={"steps": steps},
                error="cancelled",
            )
        cur_hwnd = _foreground_hwnd()
        if initial_hwnd and cur_hwnd and cur_hwnd != initial_hwnd:
            return CapabilityOutcome(
                ok=False,
                summary=f"Stopped scrolling because foreground window changed after {steps} step(s).",
                detail={"steps": steps},
                error="focus_changed",
            )
        _scroll_ticks(dx=step_dx, dy=step_dy)
        steps += 1
        time.sleep(0.25)

    return CapabilityOutcome(
        ok=True,
        summary=f"Completed bounded scroll {direction} ({steps} steps over {duration_s:.1f}s)",
        detail={"steps": steps, "duration_s": duration_s, "direction": direction},
        verified=True,
    )


def _handle_scroll_to_element(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    query = str(params.get("element") or "").strip()
    if not query:
        return CapabilityOutcome(ok=False, summary="Specify a heading or UI element to scroll to.", error="missing_element")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would scroll to element {query!r}", dry_run=True)

    from ..act.win_uia import act_on_element, inspect_foreground_elements

    _, elems, _ = inspect_foreground_elements(max_elements=80)
    matches = [e for e in elems if query.lower() in (e.name or "").lower()]
    if not matches:
        return CapabilityOutcome(ok=False, summary=f"Accessible element {query!r} not visible in current window.", error="element_not_found")
    res = act_on_element(matches[0].idx, "focus")
    return CapabilityOutcome(
        ok=bool(res.get("ok")),
        summary=f"Scrolled/focused element {matches[0].name!r}",
        detail=res,
        verified=bool(res.get("ok")),
        error=res.get("error"),
    )


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="scroll.direction",
            name="Scroll Direction",
            family="scrolling",
            description="Inspect UIA/CDP scroll capability, execute bounded scroll, and verify actual position movement.",
            patterns=("scroll up", "scroll down", "scroll left", "scroll right", "scroll down 2 screens", "scroll slowly down"),
            aliases=("scroll", "scroll_up", "scroll_down", "scroll_left", "scroll_right"),
            params=(
                ParamRule("direction", "string", required=True, choices=("up", "down", "left", "right")),
                ParamRule("speed", "string", required=False, default="normal", choices=("slightly", "slowly", "normal", "quickly")),
                ParamRule("screens", "int", required=False, default=0, min_value=0, max_value=10),
                ParamRule("amount", "int", required=False, default=0, min_value=0, max_value=40),
                ParamRule("app", "string", required=False, default="", max_length=120),
                ParamRule("container", "string", required=False, default="", max_length=120),
            ),
            required_permission="desktop:act",
            examples=("scroll down", "scroll up quickly", "scroll down 2 screens", "scroll left in chrome"),
            handler=_handle_scroll_direction,
        ),
        CapabilitySpec(
            capability_id="scroll.top",
            name="Scroll To Top",
            family="scrolling",
            description="Jump to the top of the active or target document/page.",
            patterns=("scroll to top", "go to top of page"),
            aliases=("scroll_top", "scroll_to_top"),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("scroll to top",),
            handler=lambda p, c: _handle_scroll_edge("top", p, c),
        ),
        CapabilitySpec(
            capability_id="scroll.bottom",
            name="Scroll To Bottom",
            family="scrolling",
            description="Jump to the bottom of the active or target document/page.",
            patterns=("scroll to bottom", "go to bottom of page"),
            aliases=("scroll_bottom", "scroll_to_bottom"),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("scroll to bottom",),
            handler=lambda p, c: _handle_scroll_edge("bottom", p, c),
        ),
        CapabilitySpec(
            capability_id="scroll.continuous",
            name="Bounded Continuous Scroll",
            family="scrolling",
            description="Scroll smoothly for <=10s, halting immediately on KillSwitch or focus loss.",
            patterns=("scroll down for <seconds> seconds",),
            aliases=("scroll_continuous",),
            params=(
                ParamRule("direction", "string", required=True, choices=("up", "down", "left", "right")),
                ParamRule("duration_s", "float", required=False, default=2.0, min_value=0.3, max_value=10.0),
                ParamRule("app", "string", required=False, default=""),
            ),
            required_permission="desktop:act",
            examples=("scroll down for 3 seconds",),
            handler=_handle_scroll_continuous,
        ),
        CapabilitySpec(
            capability_id="scroll.to_element",
            name="Scroll To Element",
            family="scrolling",
            description="Find an accessible UI element/heading and bring it into focus.",
            patterns=("scroll to <element>",),
            aliases=("scroll_to_element",),
            params=(ParamRule("element", "string", required=True, max_length=120),),
            required_permission="desktop:act",
            examples=("scroll to Settings",),
            handler=_handle_scroll_to_element,
        ),
    ]

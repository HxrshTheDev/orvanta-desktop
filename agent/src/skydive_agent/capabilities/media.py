"""Family L: Supported Windows Media & Sound Capabilities."""

from __future__ import annotations

import os
import sys
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3


def _send_media_vk(vk: int) -> None:
    if sys.platform != "win32":
        return
    from ..act.windows import WindowsBackend

    backend = WindowsBackend()
    backend._dispatch(backend._vk_inputs(vk, up=False) + backend._vk_inputs(vk, up=True))


def _handle_media_control(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    action = str(params.get("action") or "play_pause").lower()
    vk_map = {
        "play_pause": (VK_MEDIA_PLAY_PAUSE, "Toggled media play/pause"),
        "next": (VK_MEDIA_NEXT_TRACK, "Skipped to next track"),
        "prev": (VK_MEDIA_PREV_TRACK, "Returned to previous track"),
    }
    if action not in vk_map:
        return CapabilityOutcome(ok=False, summary=f"Unsupported media action: {action}", error="unsupported")
    vk, msg = vk_map[action]
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would send media key ({action})", dry_run=True)
    _send_media_vk(vk)
    return CapabilityOutcome(ok=True, summary=msg, detail={"action": action}, verified=True)


def _handle_sound_settings(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would open Windows Sound Settings", dry_run=True)
    if sys.platform == "win32":
        os.startfile("ms-settings:sound")  # noqa: S606 - constant Windows Settings URI
    return CapabilityOutcome(ok=True, summary="Opened Windows Sound Settings", verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="media.control",
            name="Media Playback Control",
            family="media",
            description="Play/pause, skip next, or go to previous track using standard Windows media keys.",
            patterns=("play music", "pause media", "next track", "previous track"),
            aliases=("play_pause", "next_track", "previous_track"),
            params=(ParamRule("action", "string", required=True, choices=("play_pause", "next", "prev")),),
            required_permission="desktop:act",
            examples=("pause media", "next track", "previous track"),
            handler=_handle_media_control,
        ),
        CapabilitySpec(
            capability_id="media.sound_settings",
            name="Open Sound Settings",
            family="media",
            description="Open Windows Sound Settings to inspect or change audio output devices.",
            patterns=("open sound settings", "audio output settings"),
            aliases=("sound_settings",),
            required_permission="desktop:open",
            examples=("open sound settings",),
            handler=_handle_sound_settings,
        ),
    ]

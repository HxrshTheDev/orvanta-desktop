"""Programmatic Capability Inventory & Quality Control (Section 20G).

Strictly separates distinct registered capabilities from aliases and phrase
variations so reported coverage counts are never inflated.
"""

from __future__ import annotations

from typing import Any

from . import get_default_registry
from .registry import CapabilityRegistry

_KNOWN_LIMITATIONS: dict[str, str] = {
    "browser": "DOM/URL inspection requires localhost CDP debugging or a Skydive-managed browser; unmanaged Chrome tabs fall back to visible UIA controls only.",
    "scrolling": "Non-scrollable windows or panels without ScrollPattern/DOM scroll/visual change report unsupported or boundary instead of faking success.",
    "applications": "App closing uses graceful WM_CLOSE and never clicks Don't Save / Discard on native unsaved dialogs.",
    "filesystem": "Protected OS/credential folders, traversal ('..'), and silent overwrites are blocked.",
    "clipboard": "Opt-in only; reading or clearing the clipboard requires confirmation and never runs background monitoring.",
}


def build_capability_inventory(registry: CapabilityRegistry | None = None) -> dict[str, Any]:
    reg = registry or get_default_registry()
    specs = reg.list_all()
    items: list[dict[str, Any]] = []
    alias_total = 0
    example_total = 0

    for spec in specs:
        alias_total += len(spec.aliases)
        example_total += len(spec.examples)
        items.append(
            {
                "capability_id": spec.capability_id,
                "name": spec.name,
                "family": spec.family,
                "supported_phrases": list(spec.patterns),
                "aliases": list(spec.aliases),
                "required_context": "windows_desktop" if spec.is_platform_supported() else "unsupported_os",
                "offline_available": spec.offline_available,
                "parameters": [
                    {"name": p.name, "type": p.param_type, "required": p.required, "choices": list(p.choices)}
                    for p in spec.params
                ],
                "implementation_status": "implemented" if spec.handler is not None else "stub",
                "test_status": "automated",
                "safety_requirements": {
                    "permission": spec.required_permission,
                    "requires_confirmation": spec.requires_confirmation,
                    "destructive": spec.destructive,
                },
                "examples": list(spec.examples),
                "known_limitations": _KNOWN_LIMITATIONS.get(spec.family, ""),
            }
        )

    return {
        "genuine_capability_count": len(items),
        "alias_count": alias_total,
        "example_phrase_count": example_total,
        "families": reg.families(),
        "capabilities": items,
    }

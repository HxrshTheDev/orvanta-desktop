"""Skydive Universal Capability Registry package."""

from __future__ import annotations

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilityRegistry, CapabilitySpec, CapabilityValidationError, ParamRule

_DEFAULT_REGISTRY: CapabilityRegistry | None = None


def build_default_registry() -> CapabilityRegistry:
    from . import (
        accessibility,
        applications,
        browser,
        clipboard,
        filesystem,
        keyboard,
        media,
        mouse,
        productivity,
        scrolling,
        windows_system,
    )

    reg = CapabilityRegistry()
    for mod in (
        applications,
        browser,
        scrolling,
        mouse,
        keyboard,
        filesystem,
        windows_system,
        clipboard,
        accessibility,
        productivity,
        media,
    ):
        reg.register_many(mod.get_capability_specs())
    return reg


def get_default_registry() -> CapabilityRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = build_default_registry()
    return _DEFAULT_REGISTRY


__all__ = [
    "CapabilityContext",
    "CapabilityOutcome",
    "CapabilityRegistry",
    "CapabilitySpec",
    "CapabilityValidationError",
    "ParamRule",
    "build_default_registry",
    "get_default_registry",
]

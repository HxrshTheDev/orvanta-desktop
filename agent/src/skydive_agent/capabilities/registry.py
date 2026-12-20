"""Centralized CapabilityRegistry for Skydive deterministic & AI-routed actions."""

from __future__ import annotations

import platform
import shutil
import sys
from dataclasses import dataclass, field
from typing import Any, Callable

from .core_types import CapabilityContext, CapabilityOutcome


CapabilityHandler = Callable[[dict[str, Any], CapabilityContext], CapabilityOutcome]


@dataclass(slots=True)
class ParamRule:
    """Validation rule for a single capability parameter."""

    name: str
    param_type: str = "string"  # string | int | float | bool | path | url | list
    required: bool = False
    default: Any = None
    choices: tuple[str, ...] = ()
    min_value: float | None = None
    max_value: float | None = None
    max_length: int | None = None
    description: str = ""


@dataclass(slots=True)
class CapabilitySpec:
    """Full metadata and handler specification for a validated Skydive capability."""

    capability_id: str
    name: str
    family: str
    description: str
    patterns: tuple[str, ...] = ()
    aliases: tuple[str, ...] = ()
    params: tuple[ParamRule, ...] = ()
    required_permission: str = "desktop:act"
    requires_confirmation: bool = False
    destructive: bool = False
    platforms: tuple[str, ...] = ("windows",)
    offline_available: bool = True
    required_apps: tuple[str, ...] = ()
    examples: tuple[str, ...] = ()
    desktop_verb: str | None = None  # optional mapping onto Desktop ObservableExecutor verb
    handler: CapabilityHandler | None = None
    verify_hint: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "name": self.name,
            "family": self.family,
            "description": self.description,
            "patterns": list(self.patterns),
            "aliases": list(self.aliases),
            "params": [
                {
                    "name": p.name,
                    "type": p.param_type,
                    "required": p.required,
                    "default": p.default,
                    "choices": list(p.choices),
                    "min_value": p.min_value,
                    "max_value": p.max_value,
                    "description": p.description,
                }
                for p in self.params
            ],
            "required_permission": self.required_permission,
            "requires_confirmation": self.requires_confirmation,
            "destructive": self.destructive,
            "platforms": list(self.platforms),
            "offline_available": self.offline_available,
            "required_apps": list(self.required_apps),
            "examples": list(self.examples),
            "available": self.is_platform_supported(),
        }

    def is_platform_supported(self) -> bool:
        cur = "windows" if sys.platform == "win32" else ("macos" if sys.platform == "darwin" else "linux")
        return cur in self.platforms or "all" in self.platforms


class CapabilityValidationError(ValueError):
    """Raised when capability parameters violate the registered schema."""


class CapabilityRegistry:
    """Thread-safe in-memory catalog of validated automation capabilities."""

    def __init__(self) -> None:
        self._caps: dict[str, CapabilitySpec] = {}
        self._alias_index: dict[str, str] = {}

    def register(self, spec: CapabilitySpec) -> CapabilitySpec:
        self._caps[spec.capability_id] = spec
        for alias in (spec.capability_id, spec.name.lower(), *(a.lower() for a in spec.aliases)):
            if alias and alias not in self._alias_index:
                self._alias_index[alias] = spec.capability_id
        return spec

    def register_many(self, specs: list[CapabilitySpec] | tuple[CapabilitySpec, ...]) -> None:
        for spec in specs:
            self.register(spec)

    def get(self, capability_id: str) -> CapabilitySpec | None:
        if capability_id in self._caps:
            return self._caps[capability_id]
        mapped = self._alias_index.get(capability_id.lower().strip())
        return self._caps.get(mapped) if mapped else None

    def exists(self, capability_id: str) -> bool:
        return self.get(capability_id) is not None

    def list_all(self, *, family: str | None = None) -> list[CapabilitySpec]:
        items = list(self._caps.values())
        if family:
            items = [c for c in items if c.family == family]
        return sorted(items, key=lambda c: (c.family, c.capability_id))

    def families(self) -> list[str]:
        return sorted({c.family for c in self._caps.values()})

    def validate_params(self, capability_id: str, raw_params: dict[str, Any] | None) -> dict[str, Any]:
        spec = self.get(capability_id)
        if spec is None:
            raise CapabilityValidationError(f"Unknown capability: {capability_id!r}")
        if not spec.is_platform_supported():
            raise CapabilityValidationError(
                f"Capability {capability_id!r} is not supported on {platform.system()}"
            )
        params_in = dict(raw_params or {})
        out: dict[str, Any] = {}
        known = {p.name: p for p in spec.params}
        for rule in spec.params:
            if rule.name not in params_in or params_in[rule.name] is None or params_in[rule.name] == "":
                if rule.required:
                    raise CapabilityValidationError(
                        f"Capability {spec.capability_id} requires parameter {rule.name!r}"
                    )
                if rule.default is not None:
                    out[rule.name] = rule.default
                continue
            val = params_in[rule.name]
            if rule.param_type == "int":
                try:
                    val = int(val)
                except (TypeError, ValueError) as exc:
                    raise CapabilityValidationError(f"{rule.name} must be an integer") from exc
                if rule.min_value is not None and val < rule.min_value:
                    raise CapabilityValidationError(f"{rule.name} must be >= {int(rule.min_value)}")
                if rule.max_value is not None and val > rule.max_value:
                    raise CapabilityValidationError(f"{rule.name} must be <= {int(rule.max_value)}")
            elif rule.param_type == "float":
                try:
                    val = float(val)
                except (TypeError, ValueError) as exc:
                    raise CapabilityValidationError(f"{rule.name} must be a number") from exc
                if rule.min_value is not None and val < rule.min_value:
                    raise CapabilityValidationError(f"{rule.name} must be >= {rule.min_value}")
                if rule.max_value is not None and val > rule.max_value:
                    raise CapabilityValidationError(f"{rule.name} must be <= {rule.max_value}")
            elif rule.param_type == "bool":
                if isinstance(val, str):
                    val = val.strip().lower() in ("1", "true", "yes", "on")
                else:
                    val = bool(val)
            elif rule.param_type in ("string", "path", "url"):
                val = str(val).strip()
                if rule.max_length is not None and len(val) > rule.max_length:
                    val = val[: rule.max_length]
            elif rule.param_type == "list":
                if isinstance(val, str):
                    val = [x.strip() for x in val.split(",") if x.strip()]
                elif not isinstance(val, (list, tuple)):
                    raise CapabilityValidationError(f"{rule.name} must be a list")
                else:
                    val = list(val)
            if rule.choices and str(val) not in rule.choices:
                raise CapabilityValidationError(
                    f"{rule.name} must be one of {list(rule.choices)}, got {val!r}"
                )
            out[rule.name] = val

        # Preserve validated extra keys like idempotency hints only if explicitly safe scalars
        for k, v in params_in.items():
            if k not in known and k in ("dry_run", "source_skill"):
                out[k] = v
        return out

    def check_dependencies(self, spec: CapabilitySpec) -> list[str]:
        """Return list of missing external requirements for a capability, if any."""
        missing: list[str] = []
        for req in spec.required_apps:
            if shutil.which(req):
                continue
            # Known Windows builtins don't need PATH match if present in System32
            if req.lower() in ("explorer", "notepad", "calc", "mspaint", "ms-settings:"):
                continue
            missing.append(req)
        return missing

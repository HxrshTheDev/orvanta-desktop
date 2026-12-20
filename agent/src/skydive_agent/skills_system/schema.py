"""Strict declarative JSON validation for Skydive Skill Packages.

Security invariant: Skills are purely declarative manifests + command/workflow
templates mapped onto registered CapabilityRegistry IDs. Arbitrary Python/shell/eval
hooks in skill packages are explicitly rejected.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from ..capabilities import CapabilityRegistry, get_default_registry

SKILL_SCHEMA_VERSION = "1.0"
_SKILL_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,48}$")
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?$")

_FORBIDDEN_KEYS = frozenset(
    {"code", "exec", "eval", "python", "python_code", "script", "shell", "command_line", "subprocess", "entrypoint", "module"}
)

_DESTRUCTIVE_PERMISSIONS = frozenset({"fs:write", "system:admin", "desktop:admin"})


class SkillValidationError(ValueError):
    """Raised when a skill package manifest, command table, or workflow violates schema/safety rules."""


@dataclass(slots=True)
class SkillCommandDef:
    phrase: str
    capability_id: str
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    examples: tuple[str, ...] = ()


@dataclass(slots=True)
class SkillWorkflowStep:
    capability_id: str
    params: dict[str, Any] = field(default_factory=dict)
    description: str = ""
    requires_network: bool = False


@dataclass(slots=True)
class SkillWorkflowDef:
    workflow_id: str
    name: str
    description: str
    activation_phrases: tuple[str, ...]
    steps: tuple[SkillWorkflowStep, ...]


@dataclass(slots=True)
class SkillManifest:
    skill_id: str
    name: str
    version: str
    schema_version: str
    description: str
    activation_phrases: tuple[str, ...]
    required_capabilities: tuple[str, ...]
    required_dependencies: tuple[str, ...]
    permissions: tuple[str, ...]
    requires_confirmation: bool
    offline_available: bool
    supported_apps: tuple[str, ...]
    author: str
    license: str
    builtin: bool = False
    trusted: bool = False


@dataclass
class LoadedSkill:
    manifest: SkillManifest
    commands: tuple[SkillCommandDef, ...]
    workflows: tuple[SkillWorkflowDef, ...]
    readme: str = ""
    path: str = ""
    enabled: bool = True
    missing_dependencies: list[str] = field(default_factory=list)
    validation_errors: list[str] = field(default_factory=list)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.manifest.skill_id,
            "name": self.manifest.name,
            "version": self.manifest.version,
            "schema_version": self.manifest.schema_version,
            "description": self.manifest.description,
            "activation_phrases": list(self.manifest.activation_phrases),
            "required_capabilities": list(self.manifest.required_capabilities),
            "required_dependencies": list(self.manifest.required_dependencies),
            "permissions": list(self.manifest.permissions),
            "requires_confirmation": self.manifest.requires_confirmation,
            "offline_available": self.manifest.offline_available,
            "supported_apps": list(self.manifest.supported_apps),
            "author": self.manifest.author,
            "license": self.manifest.license,
            "builtin": self.manifest.builtin,
            "trusted": self.manifest.trusted,
            "enabled": self.enabled,
            "missing_dependencies": list(self.missing_dependencies),
            "commands": [
                {
                    "phrase": c.phrase,
                    "capability_id": c.capability_id,
                    "description": c.description,
                    "examples": list(c.examples),
                }
                for c in self.commands
            ],
            "workflows": [
                {
                    "workflow_id": w.workflow_id,
                    "name": w.name,
                    "description": w.description,
                    "activation_phrases": list(w.activation_phrases),
                    "steps": [
                        {"capability_id": s.capability_id, "description": s.description}
                        for s in w.steps
                    ],
                }
                for w in self.workflows
            ],
            "readme": self.readme[:4000],
            "path": self.path,
            "validation_errors": list(self.validation_errors),
        }


def _scan_forbidden_keys(obj: Any, trail: str = "root") -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).strip().lower()
            if kl in _FORBIDDEN_KEYS:
                raise SkillValidationError(f"Executable key {k!r} is forbidden in declarative skill packages ({trail})")
            _scan_forbidden_keys(v, f"{trail}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _scan_forbidden_keys(item, f"{trail}[{idx}]")


def validate_manifest_dict(data: Any, *, registry: CapabilityRegistry | None = None, builtin: bool = False) -> SkillManifest:
    if not isinstance(data, dict):
        raise SkillValidationError("manifest.json must be a JSON object")
    _scan_forbidden_keys(data, "manifest")
    reg = registry or get_default_registry()

    schema_ver = str(data.get("schema_version") or SKILL_SCHEMA_VERSION).strip()
    if schema_ver != SKILL_SCHEMA_VERSION:
        raise SkillValidationError(f"Unsupported skill schema_version {schema_ver!r} (expected {SKILL_SCHEMA_VERSION!r})")

    skill_id = str(data.get("skill_id") or "").strip()
    if not _SKILL_ID_RE.match(skill_id):
        raise SkillValidationError(f"Invalid skill_id {skill_id!r} (must match lowercase identifier)")

    name = str(data.get("name") or "").strip()
    if not name or len(name) > 80:
        raise SkillValidationError("manifest.name must be a non-empty string <= 80 chars")

    version = str(data.get("version") or "").strip()
    if not _SEMVER_RE.match(version):
        raise SkillValidationError(f"Invalid skill semver version {version!r}")

    description = str(data.get("description") or "").strip()
    if not description:
        raise SkillValidationError("manifest.description is required")

    req_caps_raw = data.get("required_capabilities")
    if not isinstance(req_caps_raw, list) or not req_caps_raw:
        raise SkillValidationError("manifest.required_capabilities must be a non-empty list")
    req_caps: list[str] = []
    declared_perms = set(str(p) for p in (data.get("permissions") or []))
    for cap_id in req_caps_raw:
        cid = str(cap_id).strip()
        spec = reg.get(cid)
        if spec is None:
            raise SkillValidationError(f"Skill references unregistered capability {cid!r}")
        req_caps.append(cid)
        if spec.required_permission not in declared_perms:
            raise SkillValidationError(
                f"Skill missing declared permission {spec.required_permission!r} required by {cid!r}"
            )

    return SkillManifest(
        skill_id=skill_id,
        name=name,
        version=version,
        schema_version=schema_ver,
        description=description,
        activation_phrases=tuple(str(x).strip() for x in (data.get("activation_phrases") or []) if str(x).strip()),
        required_capabilities=tuple(req_caps),
        required_dependencies=tuple(str(x).strip() for x in (data.get("required_dependencies") or []) if str(x).strip()),
        permissions=tuple(sorted(declared_perms)),
        requires_confirmation=bool(data.get("requires_confirmation", False)),
        offline_available=bool(data.get("offline_available", True)),
        supported_apps=tuple(str(x).strip() for x in (data.get("supported_apps") or []) if str(x).strip()),
        author=str(data.get("author") or "Unknown").strip(),
        license=str(data.get("license") or "Apache-2.0").strip(),
        builtin=builtin,
        trusted=builtin,
    )


def validate_commands_list(
    raw: Any,
    manifest: SkillManifest,
    *,
    registry: CapabilityRegistry | None = None,
) -> tuple[SkillCommandDef, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not isinstance(raw.get("commands"), list):
        raise SkillValidationError("commands.json must be an object with a 'commands' list")
    _scan_forbidden_keys(raw, "commands")
    reg = registry or get_default_registry()
    out: list[SkillCommandDef] = []
    allowed_caps = set(manifest.required_capabilities)
    for item in raw["commands"]:
        if not isinstance(item, dict):
            raise SkillValidationError("Each command entry must be an object")
        phrase = str(item.get("phrase") or "").strip()
        cap_id = str(item.get("capability_id") or "").strip()
        if not phrase or not cap_id:
            raise SkillValidationError("Command entry requires phrase and capability_id")
        if cap_id not in allowed_caps:
            raise SkillValidationError(f"Command references undeclared capability {cap_id!r}")
        if reg.get(cap_id) is None:
            raise SkillValidationError(f"Command references unknown capability {cap_id!r}")
        params = dict(item.get("params") or {})
        out.append(
            SkillCommandDef(
                phrase=phrase,
                capability_id=cap_id,
                params=params,
                description=str(item.get("description") or "").strip(),
                examples=tuple(str(e).strip() for e in (item.get("examples") or []) if str(e).strip()),
            )
        )
    return tuple(out)


def validate_workflows_list(
    raw: Any,
    manifest: SkillManifest,
    *,
    registry: CapabilityRegistry | None = None,
) -> tuple[SkillWorkflowDef, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not isinstance(raw.get("workflows"), list):
        raise SkillValidationError("workflows.json must be an object with a 'workflows' list")
    _scan_forbidden_keys(raw, "workflows")
    reg = registry or get_default_registry()
    out: list[SkillWorkflowDef] = []
    allowed_caps = set(manifest.required_capabilities)
    for wf in raw["workflows"]:
        if not isinstance(wf, dict):
            raise SkillValidationError("Each workflow entry must be an object")
        wf_id = str(wf.get("workflow_id") or "").strip()
        name = str(wf.get("name") or "").strip()
        steps_raw = wf.get("steps")
        if not wf_id or not name or not isinstance(steps_raw, list) or not steps_raw:
            raise SkillValidationError("Workflow requires workflow_id, name, and non-empty steps list")
        steps: list[SkillWorkflowStep] = []
        for st in steps_raw:
            if not isinstance(st, dict):
                raise SkillValidationError("Workflow step must be an object")
            cid = str(st.get("capability_id") or "").strip()
            if cid not in allowed_caps or reg.get(cid) is None:
                raise SkillValidationError(f"Workflow step references undeclared/unknown capability {cid!r}")
            steps.append(
                SkillWorkflowStep(
                    capability_id=cid,
                    params=dict(st.get("params") or {}),
                    description=str(st.get("description") or cid),
                    requires_network=bool(st.get("requires_network", False)),
                )
            )
        out.append(
            SkillWorkflowDef(
                workflow_id=wf_id,
                name=name,
                description=str(wf.get("description") or "").strip(),
                activation_phrases=tuple(str(p).strip() for p in (wf.get("activation_phrases") or []) if str(p).strip()),
                steps=tuple(steps),
            )
        )
    return tuple(out)

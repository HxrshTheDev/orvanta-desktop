"""Modular SkillManager: discovery, schema validation, trust checks, install/remove, and state persistence."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import threading
import time
from typing import Any
import zipfile

from ..capabilities import CapabilityRegistry, get_default_registry
from ..capabilities.core_types import get_skydive_data_dir as default_data_dir
from .schema import (
    LoadedSkill,
    SkillCommandDef,
    SkillValidationError,
    SkillWorkflowDef,
    validate_commands_list,
    validate_manifest_dict,
    validate_workflows_list,
)


def builtin_skills_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "builtin_skills"


class SkillManager:
    """Manages built-in and custom declarative Skydive skills with caching and trust isolation."""

    def __init__(self, *, data_dir: Path | None = None, registry: CapabilityRegistry | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.registry = registry or get_default_registry()
        self.skills_root = self.data_dir / "skills"
        self.custom_dir = self.skills_root / "custom"
        self.state_path = self.skills_root / "state.json"
        self.history_path = self.skills_root / "history.json"
        self._lock = threading.RLock()
        self._cache: dict[str, LoadedSkill] | None = None
        self._state_cache: dict[str, Any] | None = None

    def _load_state(self) -> dict[str, Any]:
        if self._state_cache is not None:
            return self._state_cache
        default = {"disabled": [], "trusted_custom": {}}
        if not self.state_path.exists():
            self._state_cache = default
            return default
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._state_cache = {
                    "disabled": [str(x) for x in raw.get("disabled", [])],
                    "trusted_custom": dict(raw.get("trusted_custom") or {}),
                }
                return self._state_cache
        except Exception:
            pass
        self._state_cache = default
        return default

    def _save_state(self, state: dict[str, Any]) -> None:
        self.skills_root.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
        self._state_cache = state

    def _check_missing_deps(self, manifest) -> list[str]:
        missing: list[str] = []
        for cid in manifest.required_capabilities:
            spec = self.registry.get(cid)
            if spec is None:
                missing.append(cid)
                continue
            if not spec.is_platform_supported():
                missing.append(f"{cid} (unsupported OS)")
            for req in self.registry.check_dependencies(spec):
                if req not in missing:
                    missing.append(req)
        for dep in manifest.required_dependencies:
            if dep in ("chrome", "edge", "firefox"):
                from ..browser_support import discover_browsers

                installed = {bid for bid, b in discover_browsers().items() if isinstance(b, dict) and b.get("installed")}
                if dep not in installed and dep not in missing:
                    missing.append(dep)
        return missing

    def _load_skill_dir(self, folder: Path, *, builtin: bool, state: dict[str, Any]) -> LoadedSkill:
        manifest_path = folder / "manifest.json"
        if not manifest_path.is_file():
            raise SkillValidationError(f"Missing manifest.json in {folder}")
        manifest_raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest = validate_manifest_dict(manifest_raw, registry=self.registry, builtin=builtin)

        # Reject custom skill overriding a builtin skill_id
        if not builtin and manifest.skill_id in ("browser", "windows", "filesystem", "productivity", "system_media"):
            raise SkillValidationError(f"Custom skill cannot override built-in skill_id {manifest.skill_id!r}")

        cmd_path = folder / "commands.json"
        cmds_raw = json.loads(cmd_path.read_text(encoding="utf-8")) if cmd_path.is_file() else None
        commands = validate_commands_list(cmds_raw, manifest, registry=self.registry)

        wf_path = folder / "workflows.json"
        wfs_raw = json.loads(wf_path.read_text(encoding="utf-8")) if wf_path.is_file() else None
        workflows = validate_workflows_list(wfs_raw, manifest, registry=self.registry)

        readme_path = folder / "README.md"
        readme = readme_path.read_text(encoding="utf-8") if readme_path.is_file() else ""

        trusted = builtin or (state.get("trusted_custom", {}).get(manifest.skill_id) == manifest.version)
        manifest.trusted = trusted
        disabled = set(state.get("disabled", []))
        enabled = trusted and (manifest.skill_id not in disabled)

        return LoadedSkill(
            manifest=manifest,
            commands=commands,
            workflows=workflows,
            readme=readme,
            path=str(folder),
            enabled=enabled,
            missing_dependencies=self._check_missing_deps(manifest),
        )

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = None

    def load_all(self, *, force_refresh: bool = False) -> dict[str, LoadedSkill]:
        with self._lock:
            if self._cache is not None and not force_refresh:
                return dict(self._cache)
            state = self._load_state()
            loaded: dict[str, LoadedSkill] = {}

            bdir = builtin_skills_dir()
            if bdir.is_dir():
                for child in sorted(bdir.iterdir()):
                    if child.is_dir() and (child / "manifest.json").is_file():
                        try:
                            sk = self._load_skill_dir(child, builtin=True, state=state)
                            loaded[sk.manifest.skill_id] = sk
                        except Exception:
                            continue

            if self.custom_dir.is_dir():
                for child in sorted(self.custom_dir.iterdir()):
                    if child.is_dir() and (child / "manifest.json").is_file():
                        try:
                            sk = self._load_skill_dir(child, builtin=False, state=state)
                            loaded[sk.manifest.skill_id] = sk
                        except Exception:
                            continue

            self._cache = loaded
            return dict(loaded)

    def list_skills(self) -> list[dict[str, Any]]:
        skills = self.load_all()
        return [sk.to_public_dict() for sk in sorted(skills.values(), key=lambda s: (not s.manifest.builtin, s.manifest.name))]

    def get_skill(self, skill_id: str) -> LoadedSkill | None:
        return self.load_all().get(skill_id)

    def set_enabled(self, skill_id: str, enabled: bool) -> dict[str, Any]:
        with self._lock:
            skills = self.load_all()
            sk = skills.get(skill_id)
            if sk is None:
                return {"ok": False, "error": f"Unknown skill: {skill_id}"}
            if enabled and not sk.manifest.trusted:
                return {"ok": False, "error": f"Skill {skill_id!r} is untrusted; trust approval required before enabling."}
            state = self._load_state()
            disabled = set(state.get("disabled", []))
            if enabled:
                disabled.discard(skill_id)
            else:
                disabled.add(skill_id)
            state["disabled"] = sorted(disabled)
            self._save_state(state)
            self.invalidate_cache()
            return {"ok": True, "skill_id": skill_id, "enabled": enabled}

    def install_local_package(self, source_path: str | Path, *, trust_approved: bool = False) -> dict[str, Any]:
        """Validate and install a local declarative skill folder or .zip package cleanly."""
        if not trust_approved:
            return {
                "ok": False,
                "error": "Explicit trust approval (trust_approved=True) is required before installing a custom skill.",
            }
        src = Path(source_path).expanduser().resolve()
        if not src.exists():
            return {"ok": False, "error": f"Skill package not found: {src}"}

        temp_extract: Path | None = None
        pkg_dir = src
        try:
            if src.is_file() and src.suffix.lower() == ".zip":
                temp_extract = self.skills_root / f"_staging_{int(time.time() * 1000)}"
                temp_extract.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(src, "r") as zf:
                    for member in zf.infolist():
                        # Block zip-slip traversal and non-declarative binaries/scripts
                        clean_name = member.filename.replace("\\", "/")
                        if ".." in clean_name.split("/") or clean_name.startswith("/"):
                            raise SkillValidationError(f"Unsafe archive entry path: {member.filename}")
                        ext = Path(clean_name).suffix.lower()
                        if ext and ext not in (".json", ".md", ".txt"):
                            raise SkillValidationError(
                                f"Disallowed file type {ext!r} in declarative skill package ({member.filename})"
                            )
                    zf.extractall(temp_extract)
                # Handle wrapped single subdirectory inside zip
                if not (temp_extract / "manifest.json").is_file():
                    subs = [d for d in temp_extract.iterdir() if d.is_dir() and (d / "manifest.json").is_file()]
                    if len(subs) == 1:
                        pkg_dir = subs[0]
                    else:
                        raise SkillValidationError("Archive does not contain a top-level manifest.json")
                else:
                    pkg_dir = temp_extract
            elif src.is_dir():
                for f in src.rglob("*"):
                    if f.is_file() and f.suffix.lower() not in (".json", ".md", ".txt"):
                        raise SkillValidationError(
                            f"Disallowed file type {f.suffix!r} in declarative skill folder ({f.name})"
                        )
            else:
                return {"ok": False, "error": "Package must be a directory or .zip archive"}

            # Strict schema + permission validation BEFORE installing into custom_dir
            state = self._load_state()
            validated = self._load_skill_dir(pkg_dir, builtin=False, state={"disabled": [], "trusted_custom": {}})
            sid = validated.manifest.skill_id
            ver = validated.manifest.version

            self.custom_dir.mkdir(parents=True, exist_ok=True)
            dst = self.custom_dir / sid
            upgraded = dst.exists()
            if dst.exists():
                shutil.rmtree(dst)
            shutil.copytree(pkg_dir, dst)

            # Record trust approval for this exact version (never auto-executes on install)
            trusted_map = dict(state.get("trusted_custom") or {})
            trusted_map[sid] = ver
            state["trusted_custom"] = trusted_map
            disabled = set(state.get("disabled", []))
            disabled.discard(sid)
            state["disabled"] = sorted(disabled)
            self._save_state(state)
            self.invalidate_cache()
            return {
                "ok": True,
                "skill_id": sid,
                "version": ver,
                "upgraded": upgraded,
                "path": str(dst),
            }
        except SkillValidationError as exc:
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            return {"ok": False, "error": f"Failed to install skill package: {exc}"}
        finally:
            if temp_extract is not None and temp_extract.exists():
                shutil.rmtree(temp_extract, ignore_errors=True)

    def remove_custom_skill(self, skill_id: str) -> dict[str, Any]:
        with self._lock:
            skills = self.load_all()
            sk = skills.get(skill_id)
            if sk is None:
                return {"ok": False, "error": f"Skill {skill_id!r} is not installed."}
            if sk.manifest.builtin:
                return {"ok": False, "error": "Built-in skills cannot be removed (disable instead)."}
            target = self.custom_dir / skill_id
            if target.exists():
                shutil.rmtree(target)
            state = self._load_state()
            trusted_map = dict(state.get("trusted_custom") or {})
            trusted_map.pop(skill_id, None)
            state["trusted_custom"] = trusted_map
            disabled = set(state.get("disabled", []))
            disabled.discard(skill_id)
            state["disabled"] = sorted(disabled)
            self._save_state(state)
            self.invalidate_cache()
            return {"ok": True, "skill_id": skill_id}

    def match_skill_command_or_workflow(
        self, normalized_text: str
    ) -> tuple[LoadedSkill, SkillCommandDef | None, SkillWorkflowDef | None] | None:
        """Match an exact enabled skill activation phrase, command phrase, or workflow phrase."""
        q = " ".join(normalized_text.strip().lower().split())
        if not q:
            return None
        for sk in self.load_all().values():
            if not sk.enabled:
                continue
            for cmd in sk.commands:
                if q == cmd.phrase.strip().lower() or q in [e.strip().lower() for e in cmd.examples]:
                    return sk, cmd, None
            for wf in sk.workflows:
                if any(q == ap.strip().lower() for ap in wf.activation_phrases):
                    return sk, None, wf
        return None

    def capability_owner_skill(self, capability_id: str) -> LoadedSkill | None:
        """Return the enabled skill owning or declaring *capability_id*, if any."""
        for sk in self.load_all().values():
            if capability_id in sk.manifest.required_capabilities:
                return sk
        return None

    def is_capability_enabled(self, capability_id: str) -> bool:
        """Return True unless every built-in/custom skill declaring *capability_id* was explicitly disabled."""
        owners = [sk for sk in self.load_all().values() if capability_id in sk.manifest.required_capabilities]
        if not owners:
            return True
        return any(sk.enabled for sk in owners)

    def record_execution(self, *, skill_id: str, capability_id: str, command_text: str, ok: bool, status: str) -> None:
        with self._lock:
            self.skills_root.mkdir(parents=True, exist_ok=True)
            rows: list[dict[str, Any]] = []
            if self.history_path.exists():
                try:
                    raw = json.loads(self.history_path.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        rows = raw
                except Exception:
                    rows = []
            rows.insert(
                0,
                {
                    "timestamp": int(time.time()),
                    "skill_id": skill_id,
                    "capability_id": capability_id,
                    "command": command_text[:160],
                    "ok": bool(ok),
                    "status": status,
                },
            )
            self.history_path.write_text(json.dumps(rows[:100], indent=2), encoding="utf-8")

    def get_execution_history(self, limit: int = 30) -> list[dict[str, Any]]:
        if not self.history_path.exists():
            return []
        try:
            raw = json.loads(self.history_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return raw[:limit]
        except Exception:
            pass
        return []

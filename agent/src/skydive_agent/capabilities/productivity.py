"""Family K: Safe Productivity & Multi-App Workspace Capabilities."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .applications import _handle_app_open
from .browser import _handle_open_url
from .core_types import CapabilityContext, CapabilityOutcome
from .filesystem import _handle_create_or_write_file, _handle_mkdir, _handle_open_path
from .registry import CapabilitySpec, ParamRule


def _handle_quick_note(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    content = str(params.get("content") or "").strip()
    path = str(params.get("path") or "Desktop/quick_note.txt").strip()
    if not content:
        return CapabilityOutcome(
            ok=False,
            summary="No note content was supplied. What text should I write in the note?",
            clarification_needed=True,
            error="missing_content",
        )
    res = _handle_create_or_write_file({"path": path, "content": content, "overwrite": bool(params.get("overwrite"))}, ctx)
    return res


def _handle_create_project_folder(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    name = str(params.get("name") or "").strip()
    base = str(params.get("base") or "Desktop").strip()
    if not name:
        return CapabilityOutcome(
            ok=False,
            summary="Specify a project folder name.",
            clarification_needed=True,
            error="missing_name",
        )
    folder_path = f"{base}/{name}"
    mk = _handle_mkdir({"path": folder_path}, ctx)
    if not mk.ok:
        return mk
    readme_res = _handle_create_or_write_file(
        {"path": f"{folder_path}/README.md", "content": f"# {name}\n", "overwrite": False},
        ctx,
    )
    return CapabilityOutcome(
        ok=True,
        summary=f"Prepared project folder {folder_path}" + (" with README.md" if readme_res.ok else ""),
        detail={"folder": mk.detail, "readme": readme_res.detail},
        verified=True,
    )


def _handle_open_multiple_apps(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    apps = [str(a).strip() for a in params.get("apps", []) if str(a).strip()]
    if not apps:
        return CapabilityOutcome(ok=False, summary="Specify one or more applications to open.", error="missing_apps")
    opened: list[str] = []
    failed: list[str] = []
    for a in apps[:8]:
        if ctx.is_killed():
            return CapabilityOutcome(
                ok=False,
                summary=f"Stopped after opening {len(opened)} app(s) ({', '.join(opened)}).",
                detail={"opened": opened, "failed": failed},
                error="cancelled",
            )
        r = _handle_app_open({"app": a}, ctx)
        if r.ok:
            opened.append(a)
        else:
            failed.append(f"{a}: {r.summary}")
    return CapabilityOutcome(
        ok=len(opened) > 0 and len(failed) == 0,
        summary=f"Opened {', '.join(opened)}" + (f"; failed: {'; '.join(failed)}" if failed else ""),
        detail={"opened": opened, "failed": failed},
        verified=len(failed) == 0,
    )


def _handle_open_workspace(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    name = str(params.get("name") or "default").strip().lower()
    ws_file = ctx.data_dir / "workflows" / "workspaces.json"
    if not ws_file.exists():
        return CapabilityOutcome(
            ok=False,
            summary=f"No saved workspace named {name!r}. Save a workspace or routine in Skills & Workflows first.",
            error="workspace_not_found",
        )
    try:
        data = json.loads(ws_file.read_text(encoding="utf-8"))
    except Exception as exc:
        return CapabilityOutcome(ok=False, summary=f"Failed reading workspaces: {exc}", error="invalid_workspace_file")
    spec = data.get(name)
    if not isinstance(spec, dict):
        return CapabilityOutcome(ok=False, summary=f"Workspace {name!r} not found.", error="workspace_not_found")
    apps = list(spec.get("apps") or [])
    urls = list(spec.get("urls") or [])
    results = []
    if apps:
        results.append(_handle_open_multiple_apps({"apps": apps}, ctx).summary)
    for u in urls[:5]:
        results.append(_handle_open_url({"url": str(u)}, ctx).summary)
    return CapabilityOutcome(ok=True, summary=" | ".join(results) or f"Workspace {name} opened", detail=spec, verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="productivity.quick_note",
            name="Create Quick Note",
            family="productivity",
            description="Write supplied note content to a user file without fabricating text.",
            patterns=("create a quick note <content>",),
            aliases=("quick_note",),
            params=(
                ParamRule("content", "string", required=True, max_length=64000),
                ParamRule("path", "path", required=False, default="Desktop/quick_note.txt"),
                ParamRule("overwrite", "bool", required=False, default=False),
            ),
            required_permission="fs:write",
            examples=('create a quick note "Call Alex at 3pm"',),
            handler=_handle_quick_note,
        ),
        CapabilitySpec(
            capability_id="productivity.project_folder",
            name="Create Project Folder",
            family="productivity",
            description="Create a project folder with an initial README.md in Desktop/Documents.",
            patterns=("create project folder <name>",),
            aliases=("create_project_folder",),
            params=(
                ParamRule("name", "string", required=True, max_length=120),
                ParamRule("base", "string", required=False, default="Desktop"),
            ),
            required_permission="fs:write",
            examples=("create project folder SkydiveDemo",),
            handler=_handle_create_project_folder,
        ),
        CapabilitySpec(
            capability_id="productivity.open_apps",
            name="Open Multiple Applications",
            family="productivity",
            description="Launch multiple validated applications sequentially.",
            patterns=("open <app1> and <app2>",),
            aliases=("open_multiple_apps",),
            params=(ParamRule("apps", "list", required=True),),
            required_permission="desktop:open",
            examples=("open notepad and calculator",),
            handler=_handle_open_multiple_apps,
        ),
        CapabilitySpec(
            capability_id="productivity.workspace",
            name="Open Predefined Workspace",
            family="productivity",
            description="Open apps and URLs defined in a locally saved workspace preset.",
            patterns=("open workspace <name>",),
            aliases=("open_workspace",),
            params=(ParamRule("name", "string", required=False, default="default"),),
            required_permission="desktop:open",
            examples=("open workspace coding",),
            handler=_handle_open_workspace,
        ),
        CapabilitySpec(
            capability_id="productivity.open_project_dir",
            name="Open Project Directory",
            family="productivity",
            description="Open a validated project directory in File Explorer.",
            patterns=("open project directory <path>",),
            aliases=("open_project_dir",),
            params=(ParamRule("path", "path", required=True),),
            required_permission="desktop:open",
            examples=("open project directory Desktop/MyProject",),
            handler=_handle_open_path,
        ),
    ]

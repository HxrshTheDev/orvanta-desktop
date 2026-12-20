"""Family G: Safe Path-Validated File and Folder Capabilities."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

KNOWN_FOLDERS = ("desktop", "documents", "downloads", "pictures")

_EXT_GROUPS: dict[str, str] = {
    ".png": "Images",
    ".jpg": "Images",
    ".jpeg": "Images",
    ".gif": "Images",
    ".webp": "Images",
    ".svg": "Images",
    ".pdf": "Documents",
    ".doc": "Documents",
    ".docx": "Documents",
    ".txt": "Documents",
    ".md": "Documents",
    ".xlsx": "Documents",
    ".csv": "Documents",
    ".pptx": "Documents",
    ".zip": "Archives",
    ".7z": "Archives",
    ".rar": "Archives",
    ".tar": "Archives",
    ".gz": "Archives",
    ".exe": "Installers",
    ".msi": "Installers",
    ".mp4": "Media",
    ".mp3": "Media",
    ".wav": "Media",
    ".mkv": "Media",
    ".py": "Code",
    ".ts": "Code",
    ".js": "Code",
    ".json": "Code",
}


def resolve_known_folder(name: str) -> Path:
    home = Path.home()
    low = name.strip().lower()
    mapping = {
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
        "pictures": home / "Pictures",
        "home": home,
    }
    return mapping.get(low, home / name)


def resolve_safe_user_path(raw_path: str, *, base: Path | None = None) -> tuple[Path | None, str | None]:
    """Validate and resolve a user path without allowing traversal or protected locations."""
    raw = str(raw_path or "").strip()
    if not raw or "\x00" in raw or raw.startswith("\\\\.\\") or raw.startswith("\\??\\"):
        return None, "Invalid or empty filesystem path"

    lower = raw.lower()
    parts = lower.replace("\\", "/").split("/")
    if ".." in parts:
        return None, "Path traversal ('..') segments are not allowed"

    if parts[0] in ("desktop", "documents", "downloads", "pictures", "home"):
        root = resolve_known_folder(parts[0])
        rel = "/".join(raw.replace("\\", "/").split("/")[1:])
        candidate = (root / rel) if rel else root
    else:
        p = Path(raw).expanduser()
        candidate = p if p.is_absolute() else ((base or (Path.home() / "Desktop")) / p)

    try:
        resolved = candidate.resolve()
    except OSError as exc:
        return None, f"Could not resolve path: {exc}"

    from ..action_protocol import is_protected_fs_path

    if is_protected_fs_path(resolved):
        return None, f"Blocked access to protected system/credential path: {resolved.name}"
    return resolved, None


def _handle_open_known(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    folder_name = str(params.get("folder") or "").strip().lower()
    if folder_name not in KNOWN_FOLDERS:
        return CapabilityOutcome(ok=False, summary=f"Unknown user folder: {folder_name}", error="invalid_folder")
    target = resolve_known_folder(folder_name)
    if not target.exists():
        return CapabilityOutcome(ok=False, summary=f"Folder does not exist: {target}", error="not_found")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would open {target}", detail={"path": str(target)}, dry_run=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # noqa: S606 - validated Path.home() known folder
    return CapabilityOutcome(ok=True, summary=f"Opened {target}", detail={"path": str(target)}, verified=True)


def _handle_open_path(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid path", error="invalid_path")
    if not target.exists():
        return CapabilityOutcome(ok=False, summary=f"Path not found: {target}", error="not_found")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would open {target}", detail={"path": str(target)}, dry_run=True)
    if sys.platform == "win32":
        os.startfile(str(target))  # noqa: S606 - validated non-protected user path
    return CapabilityOutcome(ok=True, summary=f"Opened {target}", detail={"path": str(target)}, verified=True)


def _handle_mkdir(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid folder path", error="invalid_path")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would create folder {target}", detail={"path": str(target)}, dry_run=True)
    already = target.exists()
    target.mkdir(parents=True, exist_ok=True)
    if not target.is_dir():
        return CapabilityOutcome(ok=False, summary=f"Target exists and is not a directory: {target}", error="not_a_directory")
    msg = f"Folder already exists: {target}" if already else f"Created folder {target}"
    return CapabilityOutcome(ok=True, summary=msg, detail={"path": str(target), "already_existed": already}, verified=True)


def _handle_create_or_write_file(params: dict[str, Any], ctx: CapabilityContext, *, append: bool = False) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid file path", error="invalid_path")
    content = str(params.get("content") or "")
    overwrite = bool(params.get("overwrite"))
    if target.exists() and not append and not overwrite:
        return CapabilityOutcome(
            ok=False,
            summary=f"Refusing silent overwrite: {target.name} already exists (pass overwrite=True after confirmation).",
            error="file_exists",
        )
    if len(content.encode("utf-8", errors="replace")) > 512_000:
        return CapabilityOutcome(ok=False, summary="File write exceeds 512 KB local safety limit.", error="too_large")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would write {target}", detail={"path": str(target)}, dry_run=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if append and target.exists():
        with target.open("a", encoding="utf-8") as fh:
            fh.write(content)
    else:
        target.write_text(content, encoding="utf-8")
    return CapabilityOutcome(
        ok=True,
        summary=f"{'Appended to' if append else 'Wrote'} {target} ({target.stat().st_size} bytes)",
        detail={"path": str(target), "bytes": target.stat().st_size},
        verified=target.exists(),
    )


def _handle_read_file(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid path", error="invalid_path")
    if not target.is_file():
        return CapabilityOutcome(ok=False, summary=f"File not found: {target}", error="not_found")
    max_bytes = min(int(params.get("max_bytes") or 32_000), 128_000)
    data = target.read_bytes()[:max_bytes]
    if b"\x00" in data[:1024]:
        return CapabilityOutcome(ok=False, summary=f"{target.name} appears to be binary; refusing text read.", error="binary_file")
    text = data.decode("utf-8", errors="replace")
    return CapabilityOutcome(
        ok=True,
        summary=f"Read {len(text)} chars from {target.name}",
        detail={"path": str(target), "content": text},
        verified=True,
    )


def _handle_list_folder(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    raw = str(params.get("path") or "downloads").strip()
    target, err = resolve_safe_user_path(raw)
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid directory", error="invalid_path")
    if not target.is_dir():
        return CapabilityOutcome(ok=False, summary=f"Directory not found: {target}", error="not_found")
    sort_by = str(params.get("sort_by") or "name").lower()
    entries = []
    for p in list(target.iterdir())[:200]:
        try:
            st = p.stat()
            entries.append(
                {
                    "name": p.name,
                    "is_dir": p.is_dir(),
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "ext": p.suffix.lower(),
                }
            )
        except OSError:
            continue
    if sort_by == "size":
        entries.sort(key=lambda e: e["size"], reverse=True)
    elif sort_by in ("date", "modified", "recent"):
        entries.sort(key=lambda e: e["mtime"], reverse=True)
    elif sort_by == "extension":
        entries.sort(key=lambda e: (e["is_dir"], e["ext"], e["name"].lower()))
    else:
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    return CapabilityOutcome(
        ok=True,
        summary=f"Listed {len(entries)} item(s) in {target} (sorted by {sort_by})",
        detail={"path": str(target), "entries": entries[:100]},
        verified=True,
    )


def _handle_rename_or_transfer(op: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    src, err = resolve_safe_user_path(str(params.get("src") or params.get("path") or ""))
    if err or src is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid source path", error="invalid_path")
    if not src.exists():
        return CapabilityOutcome(ok=False, summary=f"Source does not exist: {src}", error="not_found")
    dst_raw = str(params.get("dst") or params.get("new_name") or "")
    dst_base = src.parent if op == "rename" and "/" not in dst_raw and "\\" not in dst_raw else None
    dst, err2 = resolve_safe_user_path(dst_raw, base=dst_base)
    if err2 or dst is None:
        return CapabilityOutcome(ok=False, summary=err2 or "Invalid destination path", error="invalid_path")
    if dst.exists():
        return CapabilityOutcome(ok=False, summary=f"Destination already exists (refusing silent overwrite): {dst}", error="destination_exists")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would {op} {src} -> {dst}", dry_run=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if op == "rename":
        src.rename(dst)
    elif op == "move":
        shutil.move(str(src), str(dst))
    elif op == "copy":
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    return CapabilityOutcome(ok=True, summary=f"{op.title()} complete: {src.name} -> {dst}", detail={"src": str(src), "dst": str(dst)}, verified=dst.exists())


def _handle_delete(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None:
        return CapabilityOutcome(ok=False, summary=err or "Invalid target path", error="invalid_path")
    if not target.exists():
        return CapabilityOutcome(ok=False, summary=f"Path not found: {target}", error="not_found")
    if target in (Path.home(), Path.home() / "Desktop", Path.home() / "Documents", Path.home() / "Downloads", Path.home() / "Pictures"):
        return CapabilityOutcome(ok=False, summary=f"Refused to delete top-level user root directory {target}", error="protected_root")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would delete {target}", dry_run=True)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return CapabilityOutcome(ok=True, summary=f"Deleted {target}", detail={"deleted": str(target)}, verified=not target.exists())


def _handle_search_files(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    pattern = str(params.get("pattern") or "*").strip().lower()
    folder_raw = str(params.get("path") or "home").strip()
    root, err = resolve_safe_user_path(folder_raw)
    if err or root is None or not root.is_dir():
        return CapabilityOutcome(ok=False, summary=err or f"Search folder not found: {folder_raw}", error="not_found")
    hits: list[str] = []
    scanned = 0
    for cur, dirs, files in os.walk(root):
        rel_depth = len(Path(cur).relative_to(root).parts)
        if rel_depth > 4:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in ("node_modules", ".venv", "__pycache__", "appdata")]
        for name in files + dirs:
            scanned += 1
            if scanned > 4000:
                break
            if pattern in name.lower():
                hits.append(str(Path(cur) / name))
                if len(hits) >= 40:
                    break
        if len(hits) >= 40 or scanned > 4000:
            break
    return CapabilityOutcome(
        ok=True,
        summary=f"Found {len(hits)} match(es) for {pattern!r} under {root}",
        detail={"matches": hits, "root": str(root)},
        verified=True,
    )


def _handle_properties(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    target, err = resolve_safe_user_path(str(params.get("path") or ""))
    if err or target is None or not target.exists():
        return CapabilityOutcome(ok=False, summary=err or "Target path not found", error="not_found")
    st = target.stat()
    info = {
        "path": str(target),
        "is_dir": target.is_dir(),
        "size_bytes": st.st_size,
        "modified_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
    }
    return CapabilityOutcome(ok=True, summary=f"{target.name}: {st.st_size} bytes, modified {info['modified_iso']}", detail=info, verified=True)


def _handle_organize_downloads(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    folder_raw = str(params.get("path") or "downloads")
    root, err = resolve_safe_user_path(folder_raw)
    if err or root is None or not root.is_dir():
        return CapabilityOutcome(ok=False, summary=err or "Downloads folder not found", error="not_found")
    moves: list[tuple[Path, Path]] = []
    for item in root.iterdir():
        if not item.is_file() or item.name.startswith("."):
            continue
        group = _EXT_GROUPS.get(item.suffix.lower(), "Other")
        dst = root / group / item.name
        if not dst.exists():
            moves.append((item, dst))
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would organize {len(moves)} file(s) in {root}",
            detail={"planned_moves": len(moves)},
            dry_run=True,
        )
    moved = 0
    for src, dst in moves:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moved += 1
    return CapabilityOutcome(ok=True, summary=f"Organized {moved} file(s) into categorized folders in {root}", detail={"moved": moved}, verified=True)


def _handle_find_duplicates(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    root, err = resolve_safe_user_path(str(params.get("path") or "downloads"))
    if err or root is None or not root.is_dir():
        return CapabilityOutcome(ok=False, summary=err or "Folder not found", error="not_found")
    by_name: dict[str, list[str]] = {}
    for cur, dirs, files in os.walk(root):
        if len(Path(cur).relative_to(root).parts) > 3:
            dirs[:] = []
            continue
        for f in files:
            by_name.setdefault(f.lower(), []).append(str(Path(cur) / f))
    dups = {k: v for k, v in by_name.items() if len(v) > 1}
    return CapabilityOutcome(
        ok=True,
        summary=f"Found {len(dups)} duplicate filename group(s) in {root}",
        detail={"duplicates": dups},
        verified=True,
    )


def _handle_recent_files(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    root, err = resolve_safe_user_path(str(params.get("path") or "documents"))
    if err or root is None or not root.is_dir():
        return CapabilityOutcome(ok=False, summary=err or "Folder not found", error="not_found")
    items: list[tuple[float, str]] = []
    for p in list(root.iterdir())[:200]:
        if p.is_file():
            try:
                items.append((p.stat().st_mtime, str(p)))
            except OSError:
                continue
    items.sort(reverse=True)
    top = [p for _, p in items[:15]]
    return CapabilityOutcome(ok=True, summary=f"Found {len(top)} recent file(s) in {root.name}", detail={"files": top}, verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="fs.open_known_folder",
            name="Open User Folder",
            family="filesystem",
            description="Open Desktop, Documents, Downloads, or Pictures in File Explorer.",
            patterns=("open desktop", "open documents", "open downloads", "open pictures"),
            aliases=("open_downloads", "open_desktop", "open_documents", "open_pictures"),
            params=(ParamRule("folder", "string", required=True, choices=KNOWN_FOLDERS),),
            required_permission="desktop:open",
            examples=("open downloads", "open desktop"),
            handler=_handle_open_known,
        ),
        CapabilitySpec(
            capability_id="fs.open_path",
            name="Open File or Folder",
            family="filesystem",
            description="Open a validated non-protected user file or directory.",
            patterns=("open folder <path>", "open file <path>"),
            aliases=("open_folder", "open_file"),
            params=(ParamRule("path", "path", required=True, max_length=400),),
            required_permission="desktop:open",
            examples=("open folder Desktop/Project",),
            handler=_handle_open_path,
        ),
        CapabilitySpec(
            capability_id="fs.mkdir",
            name="Create Folder",
            family="filesystem",
            description="Create a new folder at a validated user path.",
            patterns=("create folder <path>", "make directory <path>"),
            aliases=("create_folder", "mkdir"),
            params=(ParamRule("path", "path", required=True, max_length=400),),
            required_permission="fs:write",
            examples=("create folder Desktop/MyProject",),
            handler=_handle_mkdir,
        ),
        CapabilitySpec(
            capability_id="fs.create_file",
            name="Create Text File",
            family="filesystem",
            description="Create a validated text file without silently overwriting existing files.",
            patterns=("create file <path>", "write text <content> to <path>"),
            aliases=("create_file", "write_file"),
            params=(
                ParamRule("path", "path", required=True, max_length=400),
                ParamRule("content", "string", required=False, default="", max_length=512000),
                ParamRule("overwrite", "bool", required=False, default=False),
            ),
            required_permission="fs:write",
            examples=("create file Desktop/notes.txt",),
            handler=lambda p, c: _handle_create_or_write_file(p, c, append=False),
        ),
        CapabilitySpec(
            capability_id="fs.append_file",
            name="Append Text to File",
            family="filesystem",
            description="Append text safely to an existing or new user file.",
            patterns=("append <content> to <path>",),
            aliases=("append_file",),
            params=(
                ParamRule("path", "path", required=True, max_length=400),
                ParamRule("content", "string", required=True, max_length=256000),
            ),
            required_permission="fs:write",
            examples=('append "Line 2" to Desktop/notes.txt',),
            handler=lambda p, c: _handle_create_or_write_file(p, c, append=True),
        ),
        CapabilitySpec(
            capability_id="fs.read_file",
            name="Read Text File",
            family="filesystem",
            description="Read a permitted non-protected user text file.",
            patterns=("read file <path>",),
            aliases=("read_file",),
            params=(ParamRule("path", "path", required=True, max_length=400),),
            required_permission="fs:read",
            examples=("read file Desktop/notes.txt",),
            handler=_handle_read_file,
        ),
        CapabilitySpec(
            capability_id="fs.list",
            name="List Folder Contents",
            family="filesystem",
            description="List and sort files and folders inside a permitted directory.",
            patterns=("list files in <path>", "sort files in <path> by <sort_by>"),
            aliases=("list_folder", "sort_files"),
            params=(
                ParamRule("path", "path", required=False, default="downloads"),
                ParamRule("sort_by", "string", required=False, default="name", choices=("name", "size", "date", "extension")),
            ),
            required_permission="fs:read",
            examples=("list files in downloads", "sort files in downloads by extension"),
            handler=_handle_list_folder,
        ),
        CapabilitySpec(
            capability_id="fs.rename",
            name="Rename File or Folder",
            family="filesystem",
            description="Rename a user file or folder (requires confirmation).",
            patterns=("rename <src> to <dst>",),
            aliases=("rename_file",),
            params=(
                ParamRule("src", "path", required=True),
                ParamRule("dst", "path", required=True),
            ),
            required_permission="fs:write",
            requires_confirmation=True,
            destructive=True,
            examples=("rename Desktop/old.txt to new.txt",),
            handler=lambda p, c: _handle_rename_or_transfer("rename", p, c),
        ),
        CapabilitySpec(
            capability_id="fs.copy",
            name="Copy File or Folder",
            family="filesystem",
            description="Copy a user file or folder without overwriting existing targets.",
            patterns=("copy file <src> to <dst>",),
            aliases=("copy_file",),
            params=(
                ParamRule("src", "path", required=True),
                ParamRule("dst", "path", required=True),
            ),
            required_permission="fs:write",
            examples=("copy file Desktop/a.txt to Documents/a.txt",),
            handler=lambda p, c: _handle_rename_or_transfer("copy", p, c),
        ),
        CapabilitySpec(
            capability_id="fs.move",
            name="Move File or Folder",
            family="filesystem",
            description="Move a user file or folder (requires confirmation).",
            patterns=("move file <src> to <dst>",),
            aliases=("move_file",),
            params=(
                ParamRule("src", "path", required=True),
                ParamRule("dst", "path", required=True),
            ),
            required_permission="fs:write",
            requires_confirmation=True,
            destructive=True,
            examples=("move file Desktop/a.txt to Documents/a.txt",),
            handler=lambda p, c: _handle_rename_or_transfer("move", p, c),
        ),
        CapabilitySpec(
            capability_id="fs.delete",
            name="Delete File or Folder",
            family="filesystem",
            description="Delete a validated user file or folder (always requires confirmation).",
            patterns=("delete file <path>", "delete folder <path>"),
            aliases=("delete_file", "delete_folder"),
            params=(ParamRule("path", "path", required=True),),
            required_permission="fs:write",
            requires_confirmation=True,
            destructive=True,
            examples=("delete file Desktop/temp.txt",),
            handler=_handle_delete,
        ),
        CapabilitySpec(
            capability_id="fs.search",
            name="Search Files",
            family="filesystem",
            description="Search filenames within a safe user directory.",
            patterns=("search files for <pattern>", "find file <pattern>"),
            aliases=("search_files", "find_files"),
            params=(
                ParamRule("pattern", "string", required=True, max_length=120),
                ParamRule("path", "path", required=False, default="home"),
            ),
            required_permission="fs:read",
            examples=("search files for report",),
            handler=_handle_search_files,
        ),
        CapabilitySpec(
            capability_id="fs.properties",
            name="Show File Properties",
            family="filesystem",
            description="Show size and modification timestamp for a user file or folder.",
            patterns=("show file properties <path>",),
            aliases=("file_properties",),
            params=(ParamRule("path", "path", required=True),),
            required_permission="fs:read",
            examples=("show file properties Desktop/notes.txt",),
            handler=_handle_properties,
        ),
        CapabilitySpec(
            capability_id="fs.organize_downloads",
            name="Organize Downloads",
            family="filesystem",
            description="Group loose files in Downloads into Images, Documents, Archives, Installers, Media, Code (requires confirmation).",
            patterns=("organize downloads",),
            aliases=("organize_downloads",),
            params=(ParamRule("path", "path", required=False, default="downloads"),),
            required_permission="fs:write",
            requires_confirmation=True,
            destructive=True,
            examples=("organize downloads",),
            handler=_handle_organize_downloads,
        ),
        CapabilitySpec(
            capability_id="fs.find_duplicates",
            name="Find Duplicate Filenames",
            family="filesystem",
            description="Scan a user folder for duplicate filenames without deleting anything.",
            patterns=("search for duplicate filenames", "find duplicate files"),
            aliases=("find_duplicates",),
            params=(ParamRule("path", "path", required=False, default="downloads"),),
            required_permission="fs:read",
            examples=("search for duplicate filenames",),
            handler=_handle_find_duplicates,
        ),
        CapabilitySpec(
            capability_id="fs.recent_files",
            name="Locate Recent Files",
            family="filesystem",
            description="List recently modified files in a user directory.",
            patterns=("locate recently modified files", "show recent files"),
            aliases=("recent_files",),
            params=(ParamRule("path", "path", required=False, default="documents"),),
            required_permission="fs:read",
            examples=("show recent files",),
            handler=_handle_recent_files,
        ),
    ]

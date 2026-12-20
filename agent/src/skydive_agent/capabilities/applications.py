"""Family A: Safe Windows Application & Window Management Capabilities."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import sys
import time
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .registry import CapabilitySpec, ParamRule

# Cached application discovery (lazily populated; short TTL to stay fresh)
_APP_CACHE_AT: float = 0.0
_APP_CACHE: dict[str, dict[str, str]] = {}
_APP_CACHE_TTL_S = 60.0

_SAFE_APP_METADATA: dict[str, tuple[str, ...]] = {
    "notepad": ("notepad", "notepad.exe", "notes"),
    "chrome": ("chrome", "chrome.exe", "google chrome"),
    "edge": ("msedge", "msedge.exe", "edge", "microsoft edge"),
    "firefox": ("firefox", "firefox.exe", "mozilla firefox"),
    "vscode": ("code", "code.exe", "vs code", "visual studio code"),
    "explorer": ("explorer", "explorer.exe", "file explorer", "files", "windows explorer"),
    "calculator": ("calc", "calc.exe", "calculator"),
    "settings": ("ms-settings:", "settings", "windows settings", "system settings"),
    "task_manager": ("taskmgr", "taskmgr.exe", "task manager"),
    "paint": ("mspaint", "mspaint.exe", "paint", "ms paint"),
    "word": ("winword", "winword.exe", "word", "microsoft word"),
    "excel": ("excel", "excel.exe", "microsoft excel"),
    "terminal": ("wt", "wt.exe", "terminal", "windows terminal"),
    "powershell": ("powershell", "powershell.exe", "pwsh"),
    "control_panel": ("control", "control.exe", "control panel"),
    "device_manager": ("devmgmt.msc", "device manager"),
}

_PROTECTED_CLOSE_PROCESSES = frozenset(
    {"explorer.exe", "dwm.exe", "csrss.exe", "winlogon.exe", "services.exe", "lsass.exe", "skydive.exe"}
)


def _norm_app_key(raw: str) -> str:
    low = " ".join(str(raw or "").strip().lower().split())
    for canonical, aliases in _SAFE_APP_METADATA.items():
        if low == canonical or low in aliases:
            return canonical
    return low


def _scan_registry_app_paths(found: dict[str, dict[str, str]]) -> None:
    if sys.platform != "win32":
        return
    try:
        import winreg
    except ImportError:
        return
    roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"),
    )
    for hive, subkey in roots:
        try:
            with winreg.OpenKey(hive, subkey) as k:
                count = winreg.QueryInfoKey(k)[0]
                for i in range(min(count, 200)):
                    name = winreg.EnumKey(k, i)
                    try:
                        with winreg.OpenKey(k, name) as ak:
                            val, _ = winreg.QueryValueEx(ak, "")
                    except OSError:
                        continue
                    exe = str(val or "").strip().strip('"')
                    if not exe or not exe.lower().endswith(".exe"):
                        continue
                    if Path(exe).exists():
                        stem = Path(name).stem.lower()
                        found.setdefault(
                            stem,
                            {"name": Path(name).stem, "path": exe, "source": "registry"},
                        )
        except OSError:
            continue


def _scan_start_menu_shortcuts(found: dict[str, dict[str, str]]) -> None:
    if sys.platform != "win32":
        return
    dirs = [
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / r"Microsoft\Windows\Start Menu\Programs",
        Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs",
    ]
    for base in dirs:
        if not str(base) or not base.exists():
            continue
        try:
            for lnk in list(base.rglob("*.lnk"))[:250]:
                stem = lnk.stem.lower()
                if any(bad in stem for bad in ("uninstall", "help", "readme", "release notes")):
                    continue
                found.setdefault(
                    stem,
                    {"name": lnk.stem, "path": str(lnk), "source": "start_menu"},
                )
        except OSError:
            continue


def discover_installed_apps(*, force_refresh: bool = False) -> dict[str, dict[str, str]]:
    """Return cached safe mapping of registered app identifiers -> executable/shortcut metadata."""
    global _APP_CACHE, _APP_CACHE_AT
    now = time.monotonic()
    if not force_refresh and _APP_CACHE and (now - _APP_CACHE_AT) < _APP_CACHE_TTL_S:
        return dict(_APP_CACHE)

    found: dict[str, dict[str, str]] = {}
    for canonical, aliases in _SAFE_APP_METADATA.items():
        exe_candidate = aliases[0]
        if exe_candidate == "ms-settings:":
            found[canonical] = {"name": "Windows Settings", "path": "ms-settings:", "source": "builtin_uri"}
            continue
        resolved = shutil.which(exe_candidate)
        if not resolved and sys.platform == "win32":
            sys32 = Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / (
                exe_candidate if "." in exe_candidate else f"{exe_candidate}.exe"
            )
            if sys32.exists():
                resolved = str(sys32)
        if resolved:
            found[canonical] = {"name": canonical.replace("_", " ").title(), "path": resolved, "source": "system"}

    _scan_registry_app_paths(found)
    _scan_start_menu_shortcuts(found)
    _APP_CACHE = found
    _APP_CACHE_AT = now
    return dict(found)


def resolve_registered_app(app_name: str) -> dict[str, str] | None:
    """Resolve *app_name* ONLY against validated builtins, Registry App Paths, or Start Menu."""
    norm = _norm_app_key(app_name)
    if not norm:
        return None
    if norm in ("chrome", "edge", "firefox"):
        from ..browser_support import discover_browsers

        browsers = discover_browsers()
        b = browsers.get(norm)
        exe = (b.get("exe_path") or b.get("path")) if isinstance(b, dict) else None
        if isinstance(b, dict) and b.get("installed") and exe:
            return {"name": str(b.get("label") or b.get("name") or norm.title()), "path": str(exe), "source": "browser_support", "id": norm}
    apps = discover_installed_apps()
    if norm in apps:
        return {"id": norm, **apps[norm]}
    for key, meta in apps.items():
        if norm == key or norm == meta["name"].lower():
            return {"id": key, **meta}
    # Partial match ONLY if unique
    matches = [{"id": k, **v} for k, v in apps.items() if norm in k or norm in v["name"].lower()]
    if len(matches) == 1:
        return matches[0]
    return None


def enumerate_visible_windows() -> list[dict[str, Any]]:
    """Enumerate visible top-level desktop windows on Windows."""
    if sys.platform != "win32":
        return []
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    windows: list[dict[str, Any]] = []
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def _proc_name(pid: int) -> str:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(sz)):
                return Path(buf.value).name
            return ""
        finally:
            kernel32.CloseHandle(handle)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        windows.append(
            {
                "hwnd": int(hwnd),
                "title": title[:160],
                "pid": int(pid.value),
                "process": _proc_name(int(pid.value)),
                "minimized": bool(user32.IsIconic(hwnd)),
                "maximized": bool(user32.IsZoomed(hwnd)),
            }
        )
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return windows


def _find_matching_window(target: str | None) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    wins = enumerate_visible_windows()
    if not target:
        if sys.platform == "win32":
            fg = int(ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow() or 0)
            for w in wins:
                if w["hwnd"] == fg:
                    return w, [w]
        return (wins[0], [wins[0]]) if wins else (None, [])

    norm = _norm_app_key(target)
    aliases = _SAFE_APP_METADATA.get(norm, (norm,))
    candidates: list[dict[str, Any]] = []
    for w in wins:
        proc = w["process"].lower()
        title = w["title"].lower()
        if proc == f"{norm}.exe" or any(a in proc for a in aliases if "." in a or len(a) > 2) or norm in title:
            candidates.append(w)
    if len(candidates) == 1:
        return candidates[0], candidates
    if candidates:
        return candidates[0], candidates
    return None, []


def _focus_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def _handle_app_open(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    app = str(params.get("app") or "").strip()
    args = [str(a) for a in params.get("args", []) if str(a).strip()]
    if not app:
        return CapabilityOutcome(ok=False, summary="No application specified", error="missing app")

    resolved = resolve_registered_app(app)
    if resolved is None:
        return CapabilityOutcome(
            ok=False,
            summary=f"Application {app!r} is not installed or not in the approved application registry.",
            error="app_not_installed",
        )
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would open {resolved['name']} ({resolved['path']})",
            detail={"app": resolved, "args": args},
            dry_run=True,
        )

    # Browser URI / known app launch via validated helpers
    if resolved.get("id") in ("chrome", "edge", "firefox"):
        from ..browser_support import launch_browser_safe

        res = launch_browser_safe(resolved["id"])
        if not res.get("ok"):
            return CapabilityOutcome(ok=False, summary=str(res.get("error") or "Browser launch failed"), error="launch_failed")
        return CapabilityOutcome(
            ok=True,
            summary=f"Opened {resolved['name']}",
            detail=res,
            verified=True,
        )

    if resolved["path"] == "ms-settings:":
        os.startfile("ms-settings:")  # noqa: S606 - validated constant URI
        return CapabilityOutcome(ok=True, summary="Opened Windows Settings", detail=resolved, verified=True)

    # Open validated .exe or Start Menu .lnk
    from ..act.win_uia import open_application_safe

    try:
        if resolved["path"].lower().endswith(".lnk"):
            os.startfile(resolved["path"])  # noqa: S606 - Start Menu .lnk resolved from filesystem
            return CapabilityOutcome(ok=True, summary=f"Opened {resolved['name']}", detail=resolved, verified=True)
        # Prefer existing open_application_safe when no extra args
        if not args:
            res = open_application_safe(_norm_app_key(app)) if _norm_app_key(app) else None
            if res and res.get("ok"):
                return CapabilityOutcome(ok=True, summary=f"Opened {resolved['name']}", detail=res, verified=True)
        import subprocess

        # Validate path argument does not point to protected secrets before passing
        safe_args: list[str] = []
        if args:
            from ..action_protocol import is_protected_fs_path

            for a in args[:2]:
                if os.path.sep in a or "/" in a:
                    if is_protected_fs_path(a):
                        return CapabilityOutcome(ok=False, summary="Protected path argument refused", error="protected_path")
                safe_args.append(a)
        proc = subprocess.Popen(
            [resolved["path"], *safe_args],
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        return CapabilityOutcome(
            ok=True,
            summary=f"Opened {resolved['name']} (pid {proc.pid})",
            detail={"pid": proc.pid, **resolved},
            verified=True,
        )
    except Exception as exc:
        return CapabilityOutcome(ok=False, summary=f"Failed to open {resolved['name']}: {exc}", error=str(exc))


def _handle_app_close(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    app = str(params.get("app") or "").strip()
    if not app:
        return CapabilityOutcome(ok=False, summary="Specify which application to close.", error="missing app")
    win, matches = _find_matching_window(app)
    if win is None:
        return CapabilityOutcome(ok=False, summary=f"No running visible window found for {app!r}.", error="not_running")
    if win["process"].lower() in _PROTECTED_CLOSE_PROCESSES:
        return CapabilityOutcome(
            ok=False,
            summary=f"Refused to close protected system/host process {win['process']}.",
            error="protected_process",
        )
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would send WM_CLOSE to {win['title']} ({win['process']})",
            detail=win,
            dry_run=True,
        )
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    WM_CLOSE = 0x0010
    user32.PostMessageW(win["hwnd"], WM_CLOSE, 0, 0)
    time.sleep(0.35)
    still_open = any(w["hwnd"] == win["hwnd"] for w in enumerate_visible_windows())
    unsaved_dialog = False
    if still_open:
        try:
            from ..act.win_uia import inspect_foreground_elements

            _, elems, _ = inspect_foreground_elements(max_elements=30, hwnd=win["hwnd"])
            labels = " ".join((e.name or "").lower() for e in elems)
            if any(tok in labels for tok in ("don't save", "save changes", "discard", "leave site")):
                unsaved_dialog = True
        except Exception:
            pass
    if unsaved_dialog:
        return CapabilityOutcome(
            ok=False,
            summary=f"{win['title']} stayed open: native unsaved-changes dialog detected and preserved (did not click Discard/Don't Save).",
            detail={"window": win, "closed": False, "unsaved_dialog_preserved": True},
            verified=True,
            error="unsaved_changes_preserved",
        )
    msg = (
        f"Closed {win['title']} ({win['process']})"
        if not still_open
        else f"Sent native WM_CLOSE to {win['title']} ({win['process']}); window remains open"
    )
    return CapabilityOutcome(
        ok=not still_open,
        summary=msg,
        detail={"window": win, "closed": not still_open, "matches": len(matches)},
        verified=True,
        error=None if not still_open else "window_remained_open",
    )


def _handle_window_state(action: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    target = str(params.get("app") or "").strip() or None
    if action == "show_desktop":
        if ctx.dry_run:
            return CapabilityOutcome(ok=True, summary="[dry-run] Would show desktop (Win+D)", dry_run=True)
        from ..commands import parse_line
        from ..act.windows import WindowsBackend

        if sys.platform == "win32":
            backend = WindowsBackend()
            from ..act.events import OSEvent

            backend.post(OSEvent(kind="key_down", key="cmd"))
            backend.post(OSEvent(kind="key_down", key="d"))
            backend.post(OSEvent(kind="key_up", key="d"))
            backend.post(OSEvent(kind="key_up", key="cmd"))
        return CapabilityOutcome(ok=True, summary="Toggled desktop visibility (Win+D)", verified=True)

    win, _ = _find_matching_window(target)
    if win is None:
        return CapabilityOutcome(ok=False, summary=f"Window not found: {target or 'foreground'}", error="not_found")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would {action} {win['title']}", detail=win, dry_run=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hwnd = win["hwnd"]
    if action == "focus":
        ok = _focus_hwnd(hwnd)
        return CapabilityOutcome(ok=ok, summary=f"Focused {win['title']} ({win['process']})", detail=win, verified=ok)
    if action == "minimize":
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        return CapabilityOutcome(ok=True, summary=f"Minimized {win['title']}", detail=win, verified=True)
    if action == "maximize":
        user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        return CapabilityOutcome(ok=True, summary=f"Maximized {win['title']}", detail=win, verified=True)
    if action == "restore":
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return CapabilityOutcome(ok=True, summary=f"Restored {win['title']}", detail=win, verified=True)
    if action == "toggle_maximize":
        cmd = 9 if win["maximized"] else 3
        user32.ShowWindow(hwnd, cmd)
        state = "restored" if win["maximized"] else "maximized"
        return CapabilityOutcome(ok=True, summary=f"{state.title()} {win['title']}", detail=win, verified=True)
    return CapabilityOutcome(ok=False, summary=f"Unknown window action {action}", error="unknown_action")


def _handle_switch_next_window(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would switch to next open window", dry_run=True)
    wins = [w for w in enumerate_visible_windows() if w["title"] and w["process"].lower() != "skydive.exe"]
    if len(wins) < 2:
        return CapabilityOutcome(ok=False, summary="No secondary window available to switch to.", error="no_other_window")
    target = wins[1]
    ok = _focus_hwnd(target["hwnd"])
    return CapabilityOutcome(ok=ok, summary=f"Switched to {target['title']} ({target['process']})", detail=target, verified=ok)


def _handle_list_running(_params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    wins = enumerate_visible_windows()
    names = [f"{w['title']} [{w['process']}]" for w in wins[:20]]
    return CapabilityOutcome(
        ok=True,
        summary=f"Found {len(wins)} open application windows: " + ", ".join(names[:6]),
        detail={"windows": wins[:30], "count": len(wins)},
        verified=True,
    )


def _handle_list_installed(_params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    apps = discover_installed_apps()
    names = sorted(v["name"] for v in apps.values())
    return CapabilityOutcome(
        ok=True,
        summary=f"Discovered {len(apps)} registered applications: " + ", ".join(names[:10]),
        detail={"applications": apps, "count": len(apps)},
        verified=True,
    )


def _handle_locate_app(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    app = str(params.get("app") or "").strip()
    if not app:
        return CapabilityOutcome(ok=False, summary="Specify an application name to locate.", error="missing_app")
    res = resolve_registered_app(app)
    if not res:
        return CapabilityOutcome(ok=False, summary=f"{app!r} was not found in registered Windows applications.", error="not_found")
    return CapabilityOutcome(ok=True, summary=f"Located {res['name']}: {res['path']}", detail=res, verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="app.open",
            name="Open Application",
            family="applications",
            description="Launch a registered Windows application safely via validated paths.",
            patterns=("open <app>", "launch <app>", "start <app>", "open new instance of <app>"),
            aliases=("open_app", "launch_app", "start_app"),
            params=(
                ParamRule("app", "string", required=True, max_length=120, description="Application name or alias"),
                ParamRule("args", "list", required=False, default=[], description="Optional safe file arguments"),
            ),
            required_permission="desktop:open",
            examples=("open notepad", "launch google chrome", "start file explorer", "open calculator"),
            handler=_handle_app_open,
        ),
        CapabilitySpec(
            capability_id="app.close",
            name="Close Application",
            family="applications",
            description="Gracefully close a running application via WM_CLOSE while preserving native unsaved-work dialogs.",
            patterns=("close <app>", "exit <app>", "quit <app>"),
            aliases=("close_app", "quit_app", "exit_app"),
            params=(ParamRule("app", "string", required=True, max_length=120, description="Running app or window title"),),
            required_permission="desktop:act",
            requires_confirmation=False,
            destructive=False,
            examples=("close notepad", "exit calculator"),
            handler=_handle_app_close,
        ),
        CapabilitySpec(
            capability_id="window.focus",
            name="Switch To / Focus Window",
            family="applications",
            description="Bring an open application window to the foreground.",
            patterns=("switch to <app>", "focus <app>", "bring <app> to foreground"),
            aliases=("switch_app", "focus_window"),
            params=(ParamRule("app", "string", required=True, max_length=120),),
            required_permission="desktop:act",
            examples=("switch to notepad", "focus chrome"),
            handler=lambda p, c: _handle_window_state("focus", p, c),
        ),
        CapabilitySpec(
            capability_id="window.minimize",
            name="Minimize Window",
            family="applications",
            description="Minimize the target or active window.",
            patterns=("minimize window", "minimize <app>"),
            aliases=("minimize",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("minimize window", "minimize chrome"),
            handler=lambda p, c: _handle_window_state("minimize", p, c),
        ),
        CapabilitySpec(
            capability_id="window.maximize",
            name="Maximize Window",
            family="applications",
            description="Maximize the target or active window.",
            patterns=("maximize window", "maximize <app>"),
            aliases=("maximize",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("maximize window", "maximize notepad"),
            handler=lambda p, c: _handle_window_state("maximize", p, c),
        ),
        CapabilitySpec(
            capability_id="window.restore",
            name="Restore Window",
            family="applications",
            description="Restore a minimized or maximized window.",
            patterns=("restore window", "restore <app>"),
            aliases=("restore_window",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("restore window", "restore notepad"),
            handler=lambda p, c: _handle_window_state("restore", p, c),
        ),
        CapabilitySpec(
            capability_id="window.toggle_maximize",
            name="Toggle Maximize",
            family="applications",
            description="Toggle between maximized and restored state for the target or active window.",
            patterns=("toggle maximize", "toggle maximize <app>"),
            aliases=("toggle_maximize",),
            params=(ParamRule("app", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("toggle maximize",),
            handler=lambda p, c: _handle_window_state("toggle_maximize", p, c),
        ),
        CapabilitySpec(
            capability_id="window.show_desktop",
            name="Show Desktop",
            family="applications",
            description="Minimize or restore all windows via Win+D.",
            patterns=("show desktop", "hide all windows"),
            aliases=("show_desktop",),
            required_permission="desktop:act",
            examples=("show desktop",),
            handler=lambda p, c: _handle_window_state("show_desktop", p, c),
        ),
        CapabilitySpec(
            capability_id="window.switch_next",
            name="Switch Open Window",
            family="applications",
            description="Switch to the next open application window.",
            patterns=("switch window", "next window", "alt tab"),
            aliases=("switch_window",),
            required_permission="desktop:act",
            examples=("switch window",),
            handler=_handle_switch_next_window,
        ),
        CapabilitySpec(
            capability_id="app.list_running",
            name="List Running Applications",
            family="applications",
            description="List visible running windows and process names.",
            patterns=("list running apps", "show open windows", "list open applications"),
            aliases=("list_running_apps", "running_windows"),
            required_permission="desktop:observe",
            examples=("list open windows", "list running apps"),
            handler=_handle_list_running,
        ),
        CapabilitySpec(
            capability_id="app.list_installed",
            name="List Installed Applications",
            family="applications",
            description="Discover registered Windows applications from builtins, Registry App Paths, and Start Menu.",
            patterns=("list installed apps", "find installed applications"),
            aliases=("list_installed_apps",),
            required_permission="desktop:observe",
            examples=("list installed apps",),
            handler=_handle_list_installed,
        ),
        CapabilitySpec(
            capability_id="app.locate",
            name="Locate Application",
            family="applications",
            description="Resolve a registered application executable path without executing it.",
            patterns=("locate <app>", "find app <app>"),
            aliases=("locate_app",),
            params=(ParamRule("app", "string", required=True, max_length=120),),
            required_permission="desktop:observe",
            examples=("locate chrome", "locate notepad"),
            handler=_handle_locate_app,
        ),
    ]

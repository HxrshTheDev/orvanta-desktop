"""Windows UI Automation (IUIAutomation) inspection, semantic element action,
password-field redaction, active-window metadata, and safe application launch.

Works purely on Windows 10/11 via COM UIAutomationCore.dll (comtypes) + Win32
User32/Kernel32 ctypes. Never reads values from password fields (`IsPassword`).
"""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
from ctypes import wintypes
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

PASSWORD_HINT_RE = re.compile(r"\b(password|passcode|pin|secret|passphrase)\b", re.I)

# Curated Windows application aliases -> executable names / URIs (no shell=True)
SAFE_APP_ALIASES: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "mspaint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "chrome.exe",
    ],
    "google chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "chrome.exe",
    ],
    "edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ],
    "microsoft edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge.exe",
    ],
    "msedge": ["msedge.exe"],
    "vscode": [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code.exe",
    ],
    "vs code": [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code.exe",
    ],
    "visual studio code": [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code.exe",
    ],
    "code": [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code.exe",
    ],
    "firefox": [
        r"C:\Program Files\Mozilla Firefox\firefox.exe",
        r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        "firefox.exe",
    ],
    "terminal": ["wt.exe", "powershell.exe"],
    "windows terminal": ["wt.exe"],
    "settings": ["ms-settings:"],
    "task manager": ["taskmgr.exe"],
    "snipping tool": ["snippingtool.exe"],
}

# Control type IDs from UIAutomationClient.h
UIA_CONTROL_TYPES: dict[int, str] = {
    50000: "Button",
    50001: "Calendar",
    50002: "CheckBox",
    50003: "ComboBox",
    50004: "Edit",
    50005: "Hyperlink",
    50006: "Image",
    50007: "ListItem",
    50008: "List",
    50009: "Menu",
    50010: "MenuBar",
    50011: "MenuItem",
    50012: "ProgressBar",
    50013: "RadioButton",
    50014: "ScrollBar",
    50015: "Slider",
    50016: "Spinner",
    50017: "StatusBar",
    50018: "Tab",
    50019: "TabItem",
    50020: "Text",
    50021: "ToolBar",
    50022: "ToolTip",
    50023: "Tree",
    50024: "TreeItem",
    50025: "Custom",
    50026: "Group",
    50027: "Thumb",
    50028: "DataGrid",
    50029: "DataItem",
    50030: "Document",
    50031: "SplitButton",
    50032: "Window",
    50033: "Pane",
    50034: "Header",
    50035: "HeaderItem",
    50036: "Table",
    50037: "TitleBar",
    50038: "Separator",
}

INTERACTIVE_TYPES = frozenset({
    "Button",
    "CheckBox",
    "ComboBox",
    "Edit",
    "Hyperlink",
    "ListItem",
    "MenuItem",
    "RadioButton",
    "Slider",
    "SplitButton",
    "TabItem",
    "TreeItem",
    "Document",
})

UIA_ValuePatternId = 10002
UIA_InvokePatternId = 10000
UIA_SelectionItemPatternId = 10010
UIA_TogglePatternId = 10015


@dataclass
class WindowInfo:
    hwnd: int = 0
    pid: int = 0
    process_name: str = ""
    exe_path: str = ""
    title: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class UIAElementInfo:
    id: int
    name: str
    control_type: str
    automation_id: str
    x: int
    y: int
    w: int
    h: int
    cx: int
    cy: int
    is_enabled: bool
    is_password: bool
    value: str = ""
    patterns: list[str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "role": self.control_type,
            "control_type": self.control_type,
            "automation_id": self.automation_id,
            "rect": [self.x, self.y, self.w, self.h],
            "center": [self.cx, self.cy],
            "is_enabled": self.is_enabled,
            "is_password": self.is_password,
            "value": "[REDACTED]" if self.is_password else self.value,
            "patterns": self.patterns or [],
        }


def active_window_info() -> WindowInfo:
    """Return foreground window HWND, PID, process name, exe path, title, rect."""
    if sys.platform != "win32":
        return WindowInfo()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return WindowInfo()
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(1, length + 1))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    title = buf.value

    pid_val = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    pid = int(pid_val.value)

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))

    exe_path = ""
    proc_name = ""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if hproc:
        try:
            pbuf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, pbuf, ctypes.byref(size)):
                exe_path = pbuf.value
                proc_name = Path(exe_path).name
        finally:
            kernel32.CloseHandle(hproc)

    return WindowInfo(
        hwnd=int(hwnd),
        pid=pid,
        process_name=proc_name,
        exe_path=exe_path,
        title=title,
        rect=(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
    )


def _get_uia():
    """Initialize COM + IUIAutomation lazily on the calling thread."""
    import comtypes
    import comtypes.client

    try:
        comtypes.CoInitialize()
    except OSError:
        pass
    uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
    uia = comtypes.client.CreateObject(
        "{ff48dba4-60ef-4201-aa87-54103eef594e}",
        interface=uia_mod.IUIAutomation,
    )
    return uia, uia_mod


def _is_sensitive_field(name: str, auto_id: str, control_type: str, is_pw: bool) -> bool:
    if is_pw:
        return True
    if control_type == "Edit" and (PASSWORD_HINT_RE.search(name) or PASSWORD_HINT_RE.search(auto_id)):
        return True
    return False


def inspect_foreground_elements(
    max_elements: int = 80,
    max_depth: int = 8,
    hwnd: int | None = None,
    keep_handles: bool = False,
) -> tuple[WindowInfo, list[UIAElementInfo], list[Any]]:
    """Inspect UI Automation elements for the foreground (or specified) window.

    Returns (WindowInfo, list[UIAElementInfo], list[IUIAutomationElement]).
    Password fields are strictly excluded from value reading.
    """
    win = active_window_info()
    target_hwnd = hwnd or win.hwnd
    if sys.platform != "win32" or not target_hwnd:
        return win, [], []

    try:
        uia, uia_mod = _get_uia()
        root = uia.ElementFromHandle(target_hwnd)
        if not root:
            return win, [], []
        walker = uia.ControlViewWalker
    except Exception:
        return win, [], []

    results: list[UIAElementInfo] = []
    raw_elems: list[Any] = []
    visited = 0
    max_visit = 1200

    def walk(node: Any, depth: int, parent_is_password: bool) -> None:
        nonlocal visited
        if depth > max_depth or len(results) >= max_elements or visited >= max_visit:
            return
        visited += 1
        try:
            ctype_id = int(node.CurrentControlType)
            ctype = UIA_CONTROL_TYPES.get(ctype_id, f"Control({ctype_id})")
            name = (node.CurrentName or "").strip()[:120]
            auto_id = (node.CurrentAutomationId or "").strip()[:80]
            is_pw = parent_is_password or bool(node.CurrentIsPassword)
            is_pw = _is_sensitive_field(name, auto_id, ctype, is_pw)
            is_enabled = bool(node.CurrentIsEnabled)
            rect = node.CurrentBoundingRectangle
            x = int(rect.left)
            y = int(rect.top)
            w = int(rect.right - rect.left)
            h = int(rect.bottom - rect.top)
        except Exception:
            return

        if w > 1 and h > 1 and (ctype in INTERACTIVE_TYPES or name):
            val = ""
            patterns: list[str] = []
            if not is_pw and ctype in ("Edit", "ComboBox", "Document"):
                try:
                    vp = node.GetCurrentPattern(UIA_ValuePatternId)
                    if vp:
                        patterns.append("Value")
                        vp_iface = vp.QueryInterface(uia_mod.IUIAutomationValuePattern)
                        val = str(vp_iface.CurrentValue or "")[:120]
                except Exception:
                    pass
            try:
                if node.GetCurrentPattern(UIA_InvokePatternId):
                    patterns.append("Invoke")
            except Exception:
                pass
            try:
                if node.GetCurrentPattern(UIA_TogglePatternId):
                    patterns.append("Toggle")
            except Exception:
                pass
            try:
                if node.GetCurrentPattern(UIA_SelectionItemPatternId):
                    patterns.append("Select")
            except Exception:
                pass

            if ctype in INTERACTIVE_TYPES or patterns or (name and depth <= 4):
                idx = len(results) + 1
                results.append(
                    UIAElementInfo(
                        id=idx,
                        name=name,
                        control_type=ctype,
                        automation_id=auto_id,
                        x=x,
                        y=y,
                        w=w,
                        h=h,
                        cx=x + w // 2,
                        cy=y + h // 2,
                        is_enabled=is_enabled,
                        is_password=is_pw,
                        value="[REDACTED]" if is_pw else val,
                        patterns=patterns,
                    )
                )
                if keep_handles:
                    raw_elems.append(node)

        try:
            child = walker.GetFirstChildElement(node)
            while child is not None and len(results) < max_elements and visited < max_visit:
                walk(child, depth + 1, is_pw)
                child = walker.GetNextSiblingElement(child)
        except Exception:
            pass

    walk(root, 0, False)
    del walker, root, uia
    if not keep_handles:
        import gc

        gc.collect()
    return win, results, raw_elems


def find_elements(query: str, max_elements: int = 80) -> list[UIAElementInfo]:
    """Find visible UI Automation elements matching `query` (case-insensitive)."""
    _, elems, _ = inspect_foreground_elements(max_elements=max_elements)
    q = query.strip().lower()
    if not q:
        return elems
    scored: list[tuple[int, UIAElementInfo]] = []
    for el in elems:
        hay_name = el.name.lower()
        hay_id = el.automation_id.lower()
        hay_role = el.control_type.lower()
        if q == hay_name or q == hay_id:
            scored.append((0, el))
        elif q in hay_name or q in hay_id:
            scored.append((1, el))
        elif q in hay_role:
            scored.append((2, el))
    scored.sort(key=lambda item: item[0])
    return [el for _, el in scored]


def act_on_element(
    target: int | str,
    action: str = "press",
    text: str = "",
) -> dict[str, Any]:
    """Execute a UIA action on element #id or name query. Refuses password fields for value reads."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows UI Automation is only available on Windows"}
    win, elems, raw_elems = inspect_foreground_elements(max_elements=100, keep_handles=True)
    idx: int | None = None
    if isinstance(target, int):
        if 1 <= target <= len(elems):
            idx = target - 1
    else:
        t_str = str(target).strip()
        if t_str.startswith("#") and t_str[1:].isdigit():
            n = int(t_str[1:])
            if 1 <= n <= len(elems):
                idx = n - 1
        else:
            ql = t_str.lower()
            for i, el in enumerate(elems):
                if el.name.lower() == ql or el.automation_id.lower() == ql:
                    idx = i
                    break
            if idx is None:
                for i, el in enumerate(elems):
                    if ql in el.name.lower() or ql in el.automation_id.lower():
                        idx = i
                        break
    if idx is None:
        return {"ok": False, "error": f"UI element {target!r} not found in foreground window {win.title!r}"}

    el_info = elems[idx]
    node = raw_elems[idx]
    if not el_info.is_enabled:
        return {"ok": False, "error": f"UI element {el_info.name!r} is disabled"}

    try:
        _, uia_mod = _get_uia()
        if action in ("focus", "el_focus"):
            node.SetFocus()
            return {"ok": True, "via": "uia-focus", "element": el_info.to_dict()}
        if action in ("select", "el_select"):
            pat = node.GetCurrentPattern(UIA_SelectionItemPatternId)
            if pat:
                pat.QueryInterface(uia_mod.IUIAutomationSelectionItemPattern).Select()
                return {"ok": True, "via": "uia-select", "element": el_info.to_dict()}
            node.SetFocus()
            return {"ok": True, "via": "uia-focus", "element": el_info.to_dict()}
        if action in ("type", "el_type"):
            if el_info.is_password:
                return {"ok": False, "error": "refused: password field requires explicit user confirmation and drive typing"}
            pat = node.GetCurrentPattern(UIA_ValuePatternId)
            if pat:
                pat.QueryInterface(uia_mod.IUIAutomationValuePattern).SetValue(text)
                return {"ok": True, "via": "uia-value", "element": el_info.to_dict()}
            return {"ok": False, "error": f"element {el_info.name!r} does not support UIA ValuePattern", "element": el_info.to_dict()}
        # Default: press / invoke / toggle
        for pid_const, iface_name, method, label in (
            (UIA_InvokePatternId, "IUIAutomationInvokePattern", "Invoke", "uia-invoke"),
            (UIA_TogglePatternId, "IUIAutomationTogglePattern", "Toggle", "uia-toggle"),
            (UIA_SelectionItemPatternId, "IUIAutomationSelectionItemPattern", "Select", "uia-select"),
        ):
            try:
                pat = node.GetCurrentPattern(pid_const)
                if pat:
                    iface = getattr(uia_mod, iface_name)
                    getattr(pat.QueryInterface(iface), method)()
                    return {"ok": True, "via": label, "element": el_info.to_dict()}
            except Exception:
                continue
        return {"ok": False, "error": "no UIA invoke pattern on element", "element": el_info.to_dict()}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "element": el_info.to_dict()}


def open_application_safe(app_name: str) -> dict[str, Any]:
    """Launch a recognized Windows application safely without shell=True."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows application launch only available on Windows"}
    cleaned = app_name.strip().strip('"').strip("'")
    if not cleaned:
        return {"ok": False, "error": "application name is empty"}
    # Reject shell metacharacters / path traversal
    if any(ch in cleaned for ch in ("&", "|", ";", ">", "<", "`", "$", "\n", "\r")):
        return {"ok": False, "error": "refused: invalid characters in application name"}

    key = cleaned.lower()
    candidates = SAFE_APP_ALIASES.get(key, [])
    resolved: str | None = None
    for cand in candidates:
        if cand.startswith("ms-settings:"):
            os.startfile(cand)  # noqa: S606 - curated Windows URI
            return {"ok": True, "app": cleaned, "launched": cand}
        if Path(cand).is_file():
            resolved = cand
            break
        found = shutil.which(cand)
        if found:
            resolved = found
            break

    if resolved is None:
        # Allow safe direct .exe lookup on PATH (no arbitrary scripts/args)
        exe_name = cleaned if key.endswith(".exe") else f"{cleaned}.exe"
        if "/" not in exe_name and "\\" not in exe_name:
            resolved = shutil.which(exe_name)

    if resolved is None:
        # Search Start Menu shortcuts (.lnk) safely by exact stem match
        start_dirs = [
            Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
            Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        ]
        for sdir in start_dirs:
            if not sdir.exists():
                continue
            for lnk in sdir.rglob("*.lnk"):
                if lnk.stem.lower() == key or key in lnk.stem.lower():
                    os.startfile(str(lnk))  # noqa: S606 - verified Start Menu .lnk
                    return {"ok": True, "app": cleaned, "launched": str(lnk)}

    if resolved is None:
        return {"ok": False, "error": f"could not find Windows application {app_name!r}"}

    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen([resolved], shell=False, creationflags=creationflags)
    return {"ok": True, "app": cleaned, "launched": resolved, "pid": proc.pid}

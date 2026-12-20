"""Bring the target app back to the front before keyboard input (issue #236).

The CLI posts keys to whichever app has focus. To answer a terminal
confirmation the user brings the terminal forward (cmd-tab or a click), so
after the prompt an approved `type` or `press` would land in the terminal.
The brain records the app in front when a prompt opens and, before the next
keyboard line, activates it again and checks it is frontmost
(`bring_to_front`); if it cannot, the line is refused and nothing is typed.
Activation is asked of AppKit first; `activateWithOptions_` is deprecated
from macOS 14 and may be declined for a process that is not an app with a
main run loop (the CLI), so when the target is not read back in front the
app is opened by its bundle id (`/usr/bin/open -b`) and read back again.

macOS only. The frontmost app is read from LaunchServices (`lsappinfo`),
which is always current: NSWorkspace's frontmostApplication is refreshed on
the main run loop, which the CLI does not run, so it can be stale. Other
platforms have no reader (`make_front_app` returns None): no target is
recorded and keyboard lines go to whichever app has focus, as before.
"""

from __future__ import annotations

import re
import subprocess
import sys
import time
from typing import Callable, Protocol

LSAPPINFO = "/usr/bin/lsappinfo"
OPEN = "/usr/bin/open"
# NSApplicationActivateIgnoringOtherApps
ACTIVATE_IGNORING_OTHER_APPS = 1 << 1
# How long the target app has to become frontmost after it is activated.
REFOCUS_TIMEOUT_S = 1.0
REFOCUS_POLL_S = 0.05
_PID = re.compile(r'"pid"\s*=\s*(\d+)')
# A bundle id as `open -b` takes it; anything else (NULL, an option-like
# string) is not passed on.
_BUNDLE = re.compile(r'"CFBundleIdentifier"\s*=\s*"([A-Za-z0-9][A-Za-z0-9.\-]*)"')
_NAME = re.compile(r'"LSDisplayName"\s*=\s*"(.*)"\s*$', re.M)


class FrontApp(Protocol):
    def front_pid(self) -> int | None:
        """The frontmost app's process id, None if it cannot be read."""

    def activate(self, pid: int) -> bool:
        """Ask for the app with this pid to come to the front."""

    def open_app(self, pid: int) -> bool:
        """Fallback: open the app with this pid by its bundle id."""

    def bundle_id(self, pid: int) -> str | None:
        """The app's bundle id, None if it cannot be read."""

    def app_name(self, pid: int) -> str | None:
        """The app's display name, None if it cannot be read."""


class MacFrontApp:
    def _run(self, *args: str) -> str:
        return subprocess.run([LSAPPINFO, *args], capture_output=True, text=True, timeout=2, check=False).stdout.strip()

    def front_pid(self) -> int | None:
        try:
            asn = self._run("front")
            if not asn:
                return None
            m = _PID.search(self._run("info", "-only", "pid", asn))
        except Exception:
            return None
        return int(m.group(1)) if m else None

    def activate(self, pid: int) -> bool:
        try:
            from AppKit import NSRunningApplication

            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            return bool(app is not None and app.activateWithOptions_(ACTIVATE_IGNORING_OTHER_APPS))
        except Exception:
            return False

    def bundle_id(self, pid: int) -> str | None:
        try:
            m = _BUNDLE.search(self._run("info", "-only", "bundleid", f"#{pid}"))
        except Exception:
            return None
        return m.group(1) if m else None

    def app_name(self, pid: int) -> str | None:
        """The display name for a prompt: control characters dropped, at
        most 60 characters."""
        try:
            m = _NAME.search(self._run("info", "-only", "name", f"#{pid}"))
        except Exception:
            return None
        if not m:
            return None
        name = "".join(ch for ch in m.group(1) if ch.isprintable())[:60].strip()
        return name or None

    def open_app(self, pid: int) -> bool:
        """`/usr/bin/open -b <bundle id>`: a fixed argv, no shell. If several
        instances share the bundle id, another may come forward; the caller
        reads the front app back by pid, so that fails closed."""
        bundle = self.bundle_id(pid)
        if bundle is None:
            return False
        try:
            done = subprocess.run([OPEN, "-b", bundle], capture_output=True, text=True, timeout=5, check=False)
        except Exception:
            return False
        return done.returncode == 0


def bring_to_front(
    front: FrontApp,
    pid: int,
    timeout_s: float = REFOCUS_TIMEOUT_S,
    poll_s: float = REFOCUS_POLL_S,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Bring `pid` to the front and wait until it is frontmost. Returns how it
    got there ("already", "activate", "open") only once the frontmost app has
    been read back as `pid`; None if it never was (activation declined or not
    obeyed, and the `open -b` fallback did not bring it either)."""
    if front.front_pid() == pid:
        return "already"

    def read_back() -> bool:
        for _ in range(max(1, round(timeout_s / poll_s))):
            sleep(poll_s)
            if front.front_pid() == pid:
                return True
        return False

    if front.activate(pid) and read_back():
        return "activate"
    if front.open_app(pid) and read_back():
        return "open"
    return None


def make_front_app() -> FrontApp | None:
    if sys.platform == "darwin":
        return MacFrontApp()
    if sys.platform == "win32":
        return WinFrontApp()
    return None


class WinFrontApp:
    """Windows foreground application inspector and refocuser via User32/Kernel32."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _pid_hwnds(self, pid: int) -> list[int]:
        hwnds: list[int] = []
        WNDENUMPROC = self._ctypes.WINFUNCTYPE(self._wintypes.BOOL, self._wintypes.HWND, self._wintypes.LPARAM)

        def cb(hwnd, _lp):
            if not self._user32.IsWindowVisible(hwnd):
                return True
            wpid = self._wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(hwnd, self._ctypes.byref(wpid))
            if int(wpid.value) == pid:
                hwnds.append(int(hwnd))
            return True

        self._user32.EnumWindows(WNDENUMPROC(cb), 0)
        return hwnds

    def front_pid(self) -> int | None:
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = self._wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, self._ctypes.byref(pid))
        return int(pid.value) or None

    def activate(self, pid: int) -> bool:
        hwnds = self._pid_hwnds(pid)
        if not hwnds:
            return False
        hwnd = hwnds[0]
        SW_RESTORE = 9
        if self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, SW_RESTORE)
        fg = self._user32.GetForegroundWindow()
        fg_tid = self._user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = self._kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(self._user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            self._user32.BringWindowToTop(hwnd)
            ok = bool(self._user32.SetForegroundWindow(hwnd))
        finally:
            if attached:
                self._user32.AttachThreadInput(cur_tid, fg_tid, False)
        return ok

    def bundle_id(self, pid: int) -> str | None:
        return self.app_name(pid)

    def app_name(self, pid: int) -> str | None:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not hproc:
            return None
        try:
            buf = self._ctypes.create_unicode_buffer(1024)
            size = self._wintypes.DWORD(1024)
            if self._kernel32.QueryFullProcessImageNameW(hproc, 0, buf, self._ctypes.byref(size)):
                from pathlib import Path

                return Path(buf.value).name[:60]
        finally:
            self._kernel32.CloseHandle(hproc)
        return None

    def open_app(self, pid: int) -> bool:
        return self.activate(pid)

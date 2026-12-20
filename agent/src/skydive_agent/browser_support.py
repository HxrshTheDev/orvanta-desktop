"""Windows installed-browser discovery and safe launch without external runtimes.

Discovers Chrome, Microsoft Edge, and Firefox installed on Windows via registry
App Paths and standard installation folders without downloading a bundled
Chromium runtime and without ever reading Cookies, Login Data, or session tokens.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .open_links import link_error

BROWSER_DEFS: dict[str, dict[str, Any]] = {
    "edge": {
        "label": "Microsoft Edge",
        "exe_name": "msedge.exe",
        "candidates": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        "user_data_env": ("LOCALAPPDATA", r"Microsoft\Edge\User Data"),
    },
    "chrome": {
        "label": "Google Chrome",
        "exe_name": "chrome.exe",
        "candidates": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        ],
        "user_data_env": ("LOCALAPPDATA", r"Google\Chrome\User Data"),
    },
    "firefox": {
        "label": "Mozilla Firefox",
        "exe_name": "firefox.exe",
        "candidates": [
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        ],
        "user_data_env": ("APPDATA", r"Mozilla\Firefox\Profiles"),
    },
}


def _registry_app_path(exe_name: str) -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, None)
                cleaned = str(val or "").strip().strip('"')
                if cleaned and Path(cleaned).is_file():
                    return cleaned
        except OSError:
            continue
    return None


def _profile_summary(base_env: str, rel_dir: str) -> dict[str, Any]:
    """Return safe directory-level presence info; never reads cookies/credentials."""
    root_val = os.environ.get(base_env, "").strip()
    if not root_val:
        return {"present": False, "profile_count": 0}
    p = Path(root_val) / rel_dir
    if not p.is_dir():
        return {"present": False, "profile_count": 0}
    profiles = []
    try:
        for child in p.iterdir():
            if child.is_dir() and (child.name == "Default" or child.name.startswith("Profile ") or ".default" in child.name):
                profiles.append(child.name)
    except OSError:
        pass
    return {"present": True, "profile_count": len(profiles)}


def discover_browsers() -> dict[str, dict[str, Any]]:
    """Discover installed Windows browsers safely without probing cookies or secrets."""
    found: dict[str, dict[str, Any]] = {}
    for key, spec in BROWSER_DEFS.items():
        exe_path = _registry_app_path(spec["exe_name"])
        if not exe_path:
            for cand in spec["candidates"]:
                expanded = os.path.expandvars(cand)
                if Path(expanded).is_file():
                    exe_path = expanded
                    break
        if not exe_path:
            which_hit = shutil.which(spec["exe_name"])
            if which_hit:
                exe_path = which_hit

        env_name, rel_dir = spec["user_data_env"]
        found[key] = {
            "id": key,
            "label": spec["label"],
            "installed": bool(exe_path),
            "exe_path": exe_path,
            "profiles": _profile_summary(env_name, rel_dir),
            "note": "Uses standard OS user profile; cookies and passwords are never accessed.",
        }
    return found


def launch_browser_safe(browser: str = "edge", url: str | None = None) -> dict[str, Any]:
    """Launch an installed browser without shell=True, optionally with a safe URL."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Windows browser launch is only available on Windows"}
    normalized = browser.strip().lower()
    if normalized in ("microsoft edge", "msedge"):
        normalized = "edge"
    elif normalized in ("google chrome",):
        normalized = "chrome"

    browsers = discover_browsers()
    info = browsers.get(normalized)
    if not info or not info.get("installed") or not info.get("exe_path"):
        return {
            "ok": False,
            "error": f"Browser '{browser}' is not installed on this Windows machine.",
            "available_browsers": [k for k, v in browsers.items() if v.get("installed")],
        }

    args = [str(info["exe_path"])]
    requires_network = False
    if url:
        cleaned_url = url.strip()
        err = link_error(cleaned_url)
        if err:
            return {"ok": False, "error": err}
        args.append(cleaned_url)
        requires_network = True

    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(args, shell=False, creationflags=creationflags)
    return {
        "ok": True,
        "browser": info["label"],
        "launched": info["exe_path"],
        "pid": proc.pid,
        "url": url,
        "requires_network": requires_network,
    }

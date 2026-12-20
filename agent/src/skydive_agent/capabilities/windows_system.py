"""Family H: Windows System Information, Utilities, Volume & Screenshot Capabilities."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys
import time
from typing import Any

from .applications import enumerate_visible_windows
from .core_types import CapabilityContext, CapabilityOutcome
from .keyboard import _send_keys
from .registry import CapabilitySpec, ParamRule


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_byte),
        ("BatteryFlag", ctypes.c_byte),
        ("BatteryLifePercent", ctypes.c_byte),
        ("SystemStatusFlag", ctypes.c_byte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def collect_system_info() -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": platform.platform(),
        "windows_version": platform.version(),
        "machine": platform.machine(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count() or 1,
        "datetime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if sys.platform == "win32":
        mem = _MEMORYSTATUSEX()
        mem.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx(ctypes.byref(mem)):
            info["memory_total_gb"] = round(mem.ullTotalPhys / (1024**3), 2)
            info["memory_available_gb"] = round(mem.ullAvailPhys / (1024**3), 2)
            info["memory_load_pct"] = int(mem.dwMemoryLoad)

        pwr = _SYSTEM_POWER_STATUS()
        if ctypes.WinDLL("kernel32", use_last_error=True).GetSystemPowerStatus(ctypes.byref(pwr)):
            if 0 <= pwr.BatteryLifePercent <= 100:
                info["battery_percent"] = int(pwr.BatteryLifePercent)
                info["ac_online"] = pwr.ACLineStatus == 1
            else:
                info["battery_percent"] = None
                info["ac_online"] = pwr.ACLineStatus == 1
    try:
        du = shutil.disk_usage(Path.home())
        info["disk_total_gb"] = round(du.total / (1024**3), 2)
        info["disk_free_gb"] = round(du.free / (1024**3), 2)
    except OSError:
        pass
    try:
        host = socket.gethostname()
        info["hostname"] = host
        info["local_ip_present"] = bool(socket.gethostbyname(host))
    except OSError:
        info["local_ip_present"] = False
    return info


def _handle_sys_info(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    topic = str(params.get("topic") or "all").lower()
    info = collect_system_info()
    if topic == "datetime":
        return CapabilityOutcome(ok=True, summary=f"Current date and time: {info['datetime']}", detail=info, verified=True)
    if topic == "battery":
        pct = info.get("battery_percent")
        msg = f"Battery: {pct}% ({'charging/AC' if info.get('ac_online') else 'on battery'})" if pct is not None else "No system battery reported (AC desktop or unavailable)."
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    if topic == "memory":
        msg = f"RAM: {info.get('memory_available_gb', '?')} GB free of {info.get('memory_total_gb', '?')} GB ({info.get('memory_load_pct', '?')}% used)"
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    if topic == "storage":
        msg = f"Storage: {info.get('disk_free_gb', '?')} GB free of {info.get('disk_total_gb', '?')} GB"
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    if topic == "cpu":
        msg = f"CPU: {info.get('processor') or info.get('machine')} ({info.get('cpu_count')} logical cores)"
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    if topic == "version":
        msg = f"Windows version: {info.get('os')} ({info.get('windows_version')})"
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    if topic == "network":
        msg = "Network interface address present" if info.get("local_ip_present") else "No active network address resolved"
        return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)
    msg = (
        f"{info.get('os')} | CPU {info.get('cpu_count')} cores | "
        f"RAM {info.get('memory_available_gb', '?')}/{info.get('memory_total_gb', '?')} GB free | "
        f"Disk {info.get('disk_free_gb', '?')}/{info.get('disk_total_gb', '?')} GB free"
    )
    return CapabilityOutcome(ok=True, summary=msg, detail=info, verified=True)


def _handle_open_utility(util: str, ctx: CapabilityContext) -> CapabilityOutcome:
    targets = {
        "settings": ("Windows Settings", "ms-settings:"),
        "task_manager": ("Task Manager", "taskmgr.exe"),
        "device_manager": ("Device Manager", "devmgmt.msc"),
        "control_panel": ("Control Panel", "control.exe"),
        "explorer": ("File Explorer", "explorer.exe"),
    }
    label, target = targets[util]
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would open {label}", dry_run=True)
    if sys.platform == "win32":
        if target.startswith("ms-") or target.endswith(".msc"):
            os.startfile(target)  # noqa: S606 - constant built-in Windows target
        else:
            subprocess.Popen([target], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return CapabilityOutcome(ok=True, summary=f"Opened {label}", detail={"target": target}, verified=True)


def _handle_lock_workstation(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would lock Windows workstation", dry_run=True)
    if sys.platform != "win32":
        return CapabilityOutcome(ok=False, summary="LockWorkStation is Windows-only.", error="unsupported_os")
    ok = bool(ctypes.WinDLL("user32", use_last_error=True).LockWorkStation())
    return CapabilityOutcome(ok=ok, summary="Workstation locked" if ok else "LockWorkStation failed", verified=ok)


def _handle_running_processes(_params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    wins = enumerate_visible_windows()
    procs = sorted({w["process"] for w in wins if w["process"]})
    return CapabilityOutcome(
        ok=True,
        summary=f"{len(procs)} active window process(es): " + ", ".join(procs[:12]),
        detail={"processes": procs, "windows": wins[:25]},
        verified=True,
    )


def _handle_volume(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    action = str(params.get("action") or "mute")
    steps = max(1, min(int(params.get("steps") or 2), 10))
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would adjust volume ({action})", dry_run=True)
    if action == "mute" or action == "unmute":
        _send_keys(["mute"])
        return CapabilityOutcome(ok=True, summary=f"Sent Windows volume {action} key toggle", verified=True)
    key = "volumeup" if action == "up" else "volumedown"
    for _ in range(steps):
        _send_keys([key])
        time.sleep(0.03)
    return CapabilityOutcome(ok=True, summary=f"Adjusted system volume {action} ({steps} step(s))", verified=True)


def _handle_screenshot(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    mode = str(params.get("mode") or "screen")
    out_dir = Path.home() / "Pictures" / "Skydive Screenshots"
    out_path = out_dir / f"skydive_{mode}_{int(time.time())}.png"
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would save {mode} screenshot to {out_path}", detail={"path": str(out_path)}, dry_run=True)
    try:
        from PIL import ImageGrab

        bbox = None
        if mode == "window" and sys.platform == "win32":
            fg = ctypes.WinDLL("user32", use_last_error=True).GetForegroundWindow()
            if fg:
                rect = wintypes.RECT()
                if ctypes.WinDLL("user32", use_last_error=True).GetWindowRect(fg, ctypes.byref(rect)):
                    if (rect.right - rect.left) > 20 and (rect.bottom - rect.top) > 20:
                        bbox = (rect.left, rect.top, rect.right, rect.bottom)
        img = ImageGrab.grab(bbox=bbox, all_screens=(bbox is None))
        out_dir.mkdir(parents=True, exist_ok=True)
        img.save(out_path)
        return CapabilityOutcome(
            ok=True,
            summary=f"Saved {mode} screenshot to {out_path}",
            detail={"path": str(out_path), "width": img.width, "height": img.height},
            verified=out_path.exists(),
        )
    except Exception as exc:
        return CapabilityOutcome(ok=False, summary=f"Screenshot capture failed: {exc}", error=str(exc))


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="sys.info",
            name="System & Device Information",
            family="system",
            description="Report OS version, CPU, memory, storage, battery, network status, or date and time.",
            patterns=("show system information", "show battery status", "show memory info", "show date and time"),
            aliases=("system_info", "show_battery", "show_datetime"),
            params=(ParamRule("topic", "string", required=False, default="all", choices=("all", "version", "cpu", "memory", "storage", "battery", "network", "datetime")),),
            required_permission="desktop:observe",
            examples=("show system information", "show battery status", "show date and time"),
            handler=_handle_sys_info,
        ),
        CapabilitySpec(
            capability_id="sys.open_settings",
            name="Open Windows Settings",
            family="system",
            description="Open the Windows Settings app.",
            patterns=("open windows settings", "open settings"),
            aliases=("open_settings",),
            required_permission="desktop:open",
            examples=("open windows settings",),
            handler=lambda p, c: _handle_open_utility("settings", c),
        ),
        CapabilitySpec(
            capability_id="sys.open_task_manager",
            name="Open Task Manager",
            family="system",
            description="Open Windows Task Manager.",
            patterns=("open task manager",),
            aliases=("open_task_manager",),
            required_permission="desktop:open",
            examples=("open task manager",),
            handler=lambda p, c: _handle_open_utility("task_manager", c),
        ),
        CapabilitySpec(
            capability_id="sys.open_device_manager",
            name="Open Device Manager",
            family="system",
            description="Open Windows Device Manager.",
            patterns=("open device manager",),
            aliases=("open_device_manager",),
            required_permission="desktop:open",
            examples=("open device manager",),
            handler=lambda p, c: _handle_open_utility("device_manager", c),
        ),
        CapabilitySpec(
            capability_id="sys.open_control_panel",
            name="Open Control Panel",
            family="system",
            description="Open Windows Control Panel.",
            patterns=("open control panel",),
            aliases=("open_control_panel",),
            required_permission="desktop:open",
            examples=("open control panel",),
            handler=lambda p, c: _handle_open_utility("control_panel", c),
        ),
        CapabilitySpec(
            capability_id="sys.processes",
            name="Show Running Processes",
            family="system",
            description="List processes associated with visible desktop windows.",
            patterns=("show running processes", "list running processes"),
            aliases=("show_processes",),
            required_permission="desktop:observe",
            examples=("show running processes",),
            handler=_handle_running_processes,
        ),
        CapabilitySpec(
            capability_id="sys.lock",
            name="Lock Workstation",
            family="system",
            description="Lock the Windows session (requires confirmation).",
            patterns=("lock workstation", "lock computer", "lock screen"),
            aliases=("lock_pc",),
            required_permission="desktop:act",
            requires_confirmation=True,
            destructive=True,
            examples=("lock workstation",),
            handler=_handle_lock_workstation,
        ),
        CapabilitySpec(
            capability_id="sys.volume",
            name="Adjust System Audio Volume",
            family="system",
            description="Increase, decrease, mute, or unmute Windows system audio via media keys.",
            patterns=("volume up", "volume down", "mute audio", "unmute audio"),
            aliases=("volume_up", "volume_down", "mute_audio"),
            params=(
                ParamRule("action", "string", required=True, choices=("up", "down", "mute", "unmute")),
                ParamRule("steps", "int", required=False, default=2, min_value=1, max_value=10),
            ),
            required_permission="desktop:act",
            examples=("volume up", "mute audio"),
            handler=_handle_volume,
        ),
        CapabilitySpec(
            capability_id="sys.screenshot",
            name="Take Screenshot",
            family="system",
            description="Capture the screen or active window and save PNG to Pictures/Skydive Screenshots.",
            patterns=("take screenshot", "capture active window"),
            aliases=("take_screenshot", "capture_window"),
            params=(ParamRule("mode", "string", required=False, default="screen", choices=("screen", "window")),),
            required_permission="desktop:observe",
            examples=("take screenshot", "capture active window"),
            handler=_handle_screenshot,
        ),
    ]

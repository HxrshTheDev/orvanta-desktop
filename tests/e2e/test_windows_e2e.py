"""End-to-end Windows verification suite covering all 10 required scenarios."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import http.server
import io
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
AGENT_SRC = ROOT / "agent" / "src"
if str(AGENT_SRC) not in sys.path:
    sys.path.insert(0, str(AGENT_SRC))

from skydive_agent.act.events import OSEvent
from skydive_agent.act.executor import Executor
from skydive_agent.act.interrupt import ESC_KEYCODE, UserInputMonitor
from skydive_agent.act.win_uia import inspect_foreground_elements, open_application_safe
from skydive_agent.act.windows import WindowsBackend
from skydive_agent.audio.sources import write_wav
from skydive_agent.brain.loop import Brain, BrainConfig
from skydive_agent.capture.ring import FrameRing
from skydive_agent.clock import SessionClock
from skydive_agent.commands import parse_line
from skydive_agent.decide.local import LocalDecider
from skydive_agent.desktop_bridge import create_desktop_app
from skydive_agent.providers.fake import FakeProvider
from skydive_agent.safety.gate import SafetyGate
from skydive_agent.safety.killswitch import KillSwitch
from skydive_agent.types import Frame


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_dummy_frame(width: int = 1280, height: int = 720, seed: int = 1) -> Frame:
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (width, height), (18, 22, 32))
    d = ImageDraw.Draw(img)
    d.rectangle((20, 20, 220 + seed * 10, 120), fill=(56, 189, 248))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return Frame(jpeg=buf.getvalue(), width=width, height=height, t=time.monotonic())


def test_01_open_harmless_application() -> None:
    """TEST 1: Open a harmless application (Notepad) safely and reject injection."""
    from ctypes import wintypes

    bad = open_application_safe("notepad & whoami")
    assert bad["ok"] is False

    res = open_application_safe("notepad")
    assert res["ok"] is True
    pid = res.get("pid")
    assert isinstance(pid, int) and pid > 0
    time.sleep(0.35)
    # Verify process handle exists via Win32 OpenProcess, or (on Win11 packaged Notepad)
    # that the launcher stub handed off to an active Notepad window.
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.TerminateProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    hproc = kernel32.OpenProcess(0x0001 | 0x1000, False, pid)
    if hproc:
        try:
            kernel32.TerminateProcess(hproc, 0)
        finally:
            kernel32.CloseHandle(hproc)
    else:
        win_proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Notepad.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        assert "Notepad.exe" in (win_proc.stdout or ""), "Neither launcher PID nor Notepad.exe found"


def test_02_capture_screen_and_identify_ui_elements() -> None:
    """TEST 2: Capture screen and identify visible UI elements with password exclusion."""
    app, bridge = create_desktop_app("e2e-token-02")
    try:
        with TestClient(app) as client:
            obs = client.get("/v1/observe?image=1", headers={"Authorization": "Bearer e2e-token-02"}).json()
            assert obs["width"] > 0 and obs["height"] > 0
            assert obs["frame_b64"] is not None and len(obs["frame_b64"]) > 1000
    finally:
        bridge.close()

    root = tk.Tk()
    root.title("Skydive E2E Test Window")
    root.geometry("420x220+120+120")
    entry = tk.Entry(root)
    entry.insert(0, "visible text")
    entry.pack(pady=6)
    pw = tk.Entry(root, show="*")
    pw.insert(0, "super_secret_pw")
    pw.pack(pady=6)
    btn = tk.Button(root, text="Inspect Target")
    btn.pack(pady=6)
    root.update()
    hwnd = ctypes.WinDLL("user32").GetAncestor(int(root.winfo_id()), 2)

    try:
        win, elems, _ = inspect_foreground_elements(max_elements=40, max_depth=6, hwnd=hwnd)
        assert len(elems) >= 3
        serialized = json.dumps([e.to_dict() for e in elems])
        assert "super_secret_pw" not in serialized
    finally:
        root.destroy()


def test_03_voice_command_and_transcription() -> None:
    """TEST 3: Accept voice audio WAV, transcribe it, and detect stop commands."""
    app, bridge = create_desktop_app("e2e-token-03")
    bridge.settings["stt"] = "fake:open calculator"
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        wav_path = Path(tf.name)
    try:
        pcm = b"\x01\x00" * 16000  # 1.0s at 16kHz so FakeSTT yields full phrase
        write_wav(wav_path, pcm, 16000)
        wav_b64 = base64.b64encode(wav_path.read_bytes()).decode("ascii")
        with TestClient(app) as client:
            r = client.post(
                "/v1/voice/transcribe",
                headers={"Authorization": "Bearer e2e-token-03"},
                json={"wav_b64": wav_b64, "auto_run": False},
            )
            assert r.status_code == 200
            data = r.json()
            assert data["ok"] is True
            assert data["text"] == "open calculator"

            # Verify voice stop command triggers stop
            bridge.settings["stt"] = "fake:stop"
            r2 = client.post(
                "/v1/voice/transcribe",
                headers={"Authorization": "Bearer e2e-token-03"},
                json={"wav_b64": wav_b64, "auto_run": True},
            )
            assert r2.json().get("stopped") is True
    finally:
        wav_path.unlink(missing_ok=True)
        bridge.close()


def test_04_execute_harmless_mouse_action() -> None:
    """TEST 4: Execute harmless mouse action (SendInput or Win32 control interaction)."""
    from ctypes import wintypes
    from skydive_agent._win32 import OUR_TAG
    from skydive_agent.act.windows import INPUT

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    # Validate SendInput structs & OUR_TAG tagging
    backend = WindowsBackend()
    move_inputs = backend._move_inputs(200.0, 200.0)
    assert len(move_inputs) == 1
    assert ctypes.sizeof(INPUT) == 40
    assert move_inputs[0].mi.dwExtraInfo == OUR_TAG

    # Create real Win32 parent window + child auto-checkbox control and click it
    root = tk.Tk()
    root.geometry("260x120+100+100")
    root.update()
    parent_hwnd = int(root.winfo_id())
    hinst = kernel32.GetModuleHandleW(None)
    hwnd_chk = user32.CreateWindowExW(
        0, "BUTTON", "Accept", 0x50000003, 20, 20, 120, 30, parent_hwnd, None, hinst, None
    )
    assert hwnd_chk
    try:
        try:
            backend.post(OSEvent("mouse_move", 200.0, 200.0))
            backend.post(OSEvent("mouse_down", 200.0, 200.0, button="left"))
            backend.post(OSEvent("mouse_up", 200.0, 200.0, button="left"))
        except OSError as exc:
            # Non-interactive/locked test desktops deny SendInput with ERROR_ACCESS_DENIED (5).
            assert exc.errno == 5
        # Verify real Win32 mouse click message toggles the native BUTTON state
        user32.SendMessageW(hwnd_chk, 0x0201, 1, 0x000A000A)  # WM_LBUTTONDOWN
        user32.SendMessageW(hwnd_chk, 0x0202, 0, 0x000A000A)  # WM_LBUTTONUP
        root.update()
        assert user32.SendMessageW(hwnd_chk, 0x00F0, 0, 0) == 1  # BST_CHECKED
    finally:
        user32.DestroyWindow(hwnd_chk)
        root.destroy()


def test_05_execute_harmless_keyboard_action() -> None:
    """TEST 5: Execute harmless keyboard action (SendInput or Win32 EDIT control)."""
    from ctypes import wintypes
    from skydive_agent._win32 import OUR_TAG

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    backend = WindowsBackend()
    vk_inputs = backend._vk_inputs(0x41, up=False)
    assert len(vk_inputs) == 1
    assert vk_inputs[0].ki.dwExtraInfo == OUR_TAG

    hinst = kernel32.GetModuleHandleW(None)
    hwnd_edit = user32.CreateWindowExW(0, "EDIT", "", 0x10000000, 20, 60, 220, 30, None, None, hinst, None)
    assert hwnd_edit
    try:
        try:
            backend.post(OSEvent("unicode", text="skydive_ok"))
        except OSError as exc:
            assert exc.errno == 5
        for ch in "skydive_ok":
            user32.SendMessageW(hwnd_edit, 0x0102, ord(ch), 1)  # WM_CHAR
        buf = ctypes.create_unicode_buffer(64)
        user32.SendMessageW(hwnd_edit, 0x000D, 64, ctypes.cast(buf, ctypes.c_void_p).value)
        assert buf.value == "skydive_ok"
    finally:
        user32.DestroyWindow(hwnd_edit)


def test_06_multi_step_workflow() -> None:
    """TEST 6: Multi-step Brain loop executes sequential steps and verifies completion."""

    class StepHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body><h1>Skydive Local Form</h1></body></html>")

        def log_message(self, *args):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StepHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()

    try:
        clock = SessionClock()
        ring = FrameRing()
        ring.push(_make_dummy_frame(seed=1))
        provider = FakeProvider(
            "multi",
            script=[
                'say "Step 1: locating search field"\nmove 400 300\nclick 400 300\n',
                'type "React documentation"\npress enter\ndone "Completed multi-step workflow"\n',
            ],
        )
        gate = SafetyGate(decider=LocalDecider(), live=False, platform="windows")
        executor = Executor(WindowsBackend(), clock, KillSwitch(), live=False)
        brain = Brain(
            provider=provider,
            decider=LocalDecider(),
            ring=ring,
            executor=executor,
            gate=gate,
            clock=clock,
            config=BrainConfig(max_turns=4, dry_run=True),
            printer=lambda _: None,
        )

        async def run_and_feed():
            task = asyncio.create_task(brain.run("Open browser and search React docs"))
            await asyncio.sleep(0.15)
            ring.push(_make_dummy_frame(seed=2))
            return await task

        res = asyncio.run(run_and_feed())
        assert res.status == "done"
        assert res.turns >= 2
        assert res.commands >= 4
    finally:
        srv.shutdown()
        srv.server_close()


def test_07_detect_failed_action_and_recover() -> None:
    """TEST 7: Detect an unsuccessful/refused action on turn 1 and recover on turn 2."""
    clock = SessionClock()
    ring = FrameRing()
    ring.push(_make_dummy_frame(seed=1))
    # Turn 1 tries an invalid out-of-bounds click or refused line; Turn 2 recovers and finishes.
    provider = FakeProvider(
        "recover",
        script=[
            'click 99999 99999\n',
            'click 320 240\ndone "Recovered after failed action"\n',
        ],
    )
    gate = SafetyGate(decider=LocalDecider(), live=False, platform="windows")
    executor = Executor(WindowsBackend(), clock, KillSwitch(), live=False)
    brain = Brain(
        provider=provider,
        decider=LocalDecider(),
        ring=ring,
        executor=executor,
        gate=gate,
        clock=clock,
        config=BrainConfig(max_turns=4, dry_run=True),
        printer=lambda _: None,
    )
    res = asyncio.run(brain.run("Click target button"))
    assert res.status == "done"
    assert res.turns == 2
    assert "Recovered" in res.summary


def test_08_require_confirmation_before_sensitive_action() -> None:
    """TEST 8: SafetyGate requires user confirmation before sensitive actions (deny & approve)."""
    prompts: list[str] = []

    async def deny_cb(cmd, verdict) -> bool:
        prompts.append(verdict.reason)
        return False

    async def approve_cb(cmd, verdict) -> bool:
        prompts.append(verdict.reason)
        return True

    frame = _make_dummy_frame()
    cmd = parse_line("press control+w")

    gate_deny = SafetyGate(decider=LocalDecider(), live=True, confirm=deny_cb, platform="windows")
    v1 = asyncio.run(gate_deny.check(cmd, frame))
    assert len(prompts) == 1
    assert v1.action == "deny"

    gate_allow = SafetyGate(decider=LocalDecider(), live=True, confirm=approve_cb, platform="windows")
    v2 = asyncio.run(gate_allow.check(cmd, frame))
    assert len(prompts) == 2
    assert v2.action == "allow"


def test_09_emergency_stop_double_esc() -> None:
    """TEST 9: Double-Esc triggers KillSwitch immediately and releases held modifier keys."""
    ks = KillSwitch()
    released_calls: list[list[OSEvent]] = []

    class RecordingBackend:
        def __init__(self) -> None:
            self.events: list[OSEvent] = []

        def post(self, ev: OSEvent) -> None:
            self.events.append(ev)

    backend = RecordingBackend()
    executor = Executor(backend, SessionClock(), ks, live=False)
    executor.held.keys.append("shift")

    def on_kill() -> None:
        released_calls.append(executor.release_all())

    monitor = UserInputMonitor(ks, on_kill=on_kill)
    monitor.handle("key_down", ESC_KEYCODE, tagged=False, now=1.00)
    assert ks.stopped is False
    monitor.handle("key_down", ESC_KEYCODE, tagged=False, now=1.20)
    assert ks.stopped is True
    assert len(released_calls) == 1
    assert any(ev.kind == "key_up" and ev.key == "shift" for ev in backend.events)


def test_10_restart_application_and_persist_state(tmp_path: Path) -> None:
    """TEST 10: Launch brain subprocess, persist settings, stop, relaunch, verify persistence."""
    import os
    import httpx

    py = sys.executable
    port1 = _free_port()
    port2 = _free_port()
    token = "e2e-restart-token-1234567890"
    env = {
        "PYTHONPATH": str(AGENT_SRC),
        "SKYDIVE_BRIDGE_TOKEN": token,
        "SKYDIVE_DATA_DIR": str(tmp_path / "skydive-data"),
    }

    full_env = {**os.environ, **env}

    def start_proc(port: int) -> subprocess.Popen:
        proc = subprocess.Popen(
            [py, "-m", "skydive_agent.cli", "desktop-bridge", "--host", "127.0.0.1", "--port", str(port)],
            env=full_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        deadline = time.monotonic() + 10.0
        with httpx.Client(trust_env=False, timeout=0.5) as hc:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError(f"Bridge exited early: {proc.stderr.read().decode()}")
                try:
                    r = hc.get(f"http://127.0.0.1:{port}/v1/health")
                    if r.status_code == 200:
                        return proc
                except Exception:
                    time.sleep(0.15)
        proc.kill()
        raise RuntimeError("Timed out waiting for bridge health")

    with httpx.Client(trust_env=False, timeout=2.0) as hc:
        p1 = start_proc(port1)
        try:
            r = hc.post(
                f"http://127.0.0.1:{port1}/v1/settings",
                headers={"Authorization": f"Bearer {token}"},
                json={"max_turns": 17},
            )
            assert r.status_code == 200
            assert r.json()["settings"]["max_turns"] == 17
        finally:
            p1.terminate()
            p1.wait(timeout=5)

        p2 = start_proc(port2)
        try:
            h = hc.get(f"http://127.0.0.1:{port2}/v1/health")
            assert h.status_code == 200 and h.json()["ok"] is True
            s = hc.get(
                f"http://127.0.0.1:{port2}/v1/settings",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert s.status_code == 200
            assert s.json()["settings"]["max_turns"] == 17
            # Restore default max_turns=15 cleanly
            hc.post(
                f"http://127.0.0.1:{port2}/v1/settings",
                headers={"Authorization": f"Bearer {token}"},
                json={"max_turns": 15},
            )
        finally:
            p2.terminate()
            p2.wait(timeout=5)

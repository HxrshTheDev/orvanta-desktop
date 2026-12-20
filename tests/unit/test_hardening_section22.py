"""Hardening, routing, workflow reliability, browser, and true offline tests (Section 22)."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
AGENT_SRC = ROOT / "agent" / "src"
if str(AGENT_SRC) not in sys.path:
    sys.path.insert(0, str(AGENT_SRC))

from skydive_agent.action_protocol import (
    ActionResult,
    TypedAction,
    UnifiedActionPipeline,
    validate_typed_action,
)
from skydive_agent.browser_support import discover_browsers, launch_browser_safe
from skydive_agent.desktop_bridge import create_desktop_app
from skydive_agent.local_engine import WorkflowRunner, parse_local_plan
from skydive_agent.safety.killswitch import KillSwitch


def test_typed_action_protocol_and_validation(tmp_path: Path) -> None:
    act = TypedAction(
        capability="desktop.input",
        verb="click",
        params={"x": 500, "y": 300},
        target="pointer",
        cancellation_id="c1",
    )
    d = act.to_dict()
    for field in (
        "action_id",
        "capability",
        "params",
        "target",
        "permission",
        "requires_confirmation",
        "cancellation_id",
        "timeout_s",
    ):
        assert field in d
    assert d["permission"] == "desktop:act"
    ok, err = validate_typed_action(act)
    assert ok is True and err is None

    bad_coords = TypedAction(capability="desktop.input", verb="click", params={"x": 2500, "y": 10})
    ok2, err2 = validate_typed_action(bad_coords)
    assert ok2 is False and "bounds" in str(err2)

    env_file = tmp_path / ".env"
    bad_fs = TypedAction(
        capability="fs.write",
        verb="fs_write",
        params={"path": str(env_file), "content": "SECRET=1"},
        target=str(env_file),
    )
    ok3, err3 = validate_typed_action(bad_fs)
    assert ok3 is False and "Protected" in str(err3)


def test_local_mode_never_initializes_or_calls_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))

    def _forbid_provider(*_args, **_kwargs):
        raise AssertionError("get_provider MUST NOT be initialized or called in LOCAL mode")

    monkeypatch.setattr("skydive_agent.desktop_bridge.get_provider", _forbid_provider)

    app, bridge = create_desktop_app("local-mode-token")
    try:
        headers = {"Authorization": "Bearer local-mode-token"}
        with TestClient(app) as client:
            client.post("/v1/settings", headers=headers, json={"agent_profile": "local", "mode": "dry-run"})

            # 1. Deterministic command succeeds without touching any provider
            note_path = tmp_path / "local_note.txt"
            r1 = client.post(
                "/v1/run",
                headers=headers,
                json={"text": f'create file "{note_path}" with "offline deterministic text"'},
            )
            assert r1.status_code == 200 and r1.json()["ok"] is True

            # Wait briefly for task completion
            for _ in range(40):
                st = client.get("/v1/state", headers=headers).json()
                if st["status"] == "idle":
                    break
                time.sleep(0.05)

            # 2. Ambiguous command requests clarification instead of guessing
            r2 = client.post("/v1/run", headers=headers, json={"text": "open"})
            assert r2.status_code == 200
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            # 3. Fuzzy destructive phrase is honestly refused
            r3 = client.post("/v1/run", headers=headers, json={"text": "delete everything now please"})
            assert r3.status_code == 200
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            hist = client.get("/v1/history", headers=headers).json()["items"]
            assert len(hist) >= 3
            assert all(h["engine"] == "local" for h in hist)
            assert all(h["provider"] == "local:none" for h in hist)
            statuses = {h["text"]: h["status"] for h in hist}
            assert statuses["open"] == "clarification_needed"
            assert statuses["delete everything now please"] == "unsupported"
    finally:
        bridge.close()


def test_hybrid_mode_routing_and_engine_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    provider_calls: list[str] = []

    from skydive_agent.providers import get_provider as real_get_provider

    def _spy_get_provider(spec, cfg=None):
        provider_calls.append(spec)
        return real_get_provider(spec, cfg)

    monkeypatch.setattr("skydive_agent.desktop_bridge.get_provider", _spy_get_provider)

    app, bridge = create_desktop_app("hybrid-token")
    try:
        headers = {"Authorization": "Bearer hybrid-token"}
        with TestClient(app) as client:
            client.post(
                "/v1/settings",
                headers=headers,
                json={"agent_profile": "hybrid", "provider": "fake:demo", "mode": "dry-run"},
            )

            # Deterministic local request -> ZERO provider calls
            client.post("/v1/run", headers=headers, json={"text": "scroll down 2"})
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)
            assert provider_calls == []

            # Contextual request -> delegates cleanly to OpenJarvis and records engine="openjarvis"
            client.post("/v1/run", headers=headers, json={"text": "Summarize why modular automation helps reliability"})
            for _ in range(60):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)
            assert len(provider_calls) == 1

            hist = client.get("/v1/history", headers=headers).json()["items"]
            engines_by_text = {h["text"]: h["engine"] for h in hist}
            assert engines_by_text["scroll down 2"] == "local"
            assert engines_by_text["Summarize why modular automation helps reliability"] == "openjarvis"
    finally:
        bridge.close()


def test_workflow_runner_no_destructive_retry_partial_and_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))

    class _FakePipeline:
        def __init__(self) -> None:
            self.killswitch = KillSwitch()
            self.calls: list[tuple[str, str]] = []

        async def authorize_and_execute(self, action: TypedAction, *, engine: str = "local") -> ActionResult:
            self.calls.append((action.action_id, action.verb))
            if action.verb == "type":
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="timed_out",
                    output="Timed out typing",
                    error="timeout",
                    engine=engine,
                )
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed",
                output=f"OK {action.verb}",
                engine=engine,
            )

    async def _run() -> None:
        pipe = _FakePipeline()
        runner = WorkflowRunner(pipe, max_idempotent_retries=2, engine_label="local")
        obs = TypedAction(
            capability="desktop.observe",
            verb="desktop_observe",
            params={},
            target="screen",
            destructive=False,
            idempotency_key="step-obs-1",
        )
        typ = TypedAction(
            capability="desktop.input",
            verb="type",
            params={"text": "hello"},
            target="notepad",
            destructive=True,
        )
        opn = TypedAction(
            capability="desktop.open",
            verb="open",
            params={"target": "calc"},
            target="calc",
            destructive=True,
        )
        st = await runner.run([obs, typ, opn], workflow_id="wf-1")
        assert st.status == "partial"
        assert st.completed_steps == 1
        assert st.steps[1].attempts == 1  # Destructive timeout MUST NOT retry automatically
        assert "step-obs-1" in st.completed_idempotency_keys

        # Resume skipping completed idempotent step and replacing failing step
        opn2 = TypedAction(capability="desktop.observe", verb="desktop_observe", params={}, target="screen", destructive=False)
        pipe.calls.clear()
        st2 = await runner.run([obs, opn2], workflow_id="wf-1", completed_keys=set(st.completed_idempotency_keys))
        assert st2.status == "completed"
        assert st2.steps[0].status == "skipped_idempotent"
        assert st2.steps[0].attempts == 0
        assert len(pipe.calls) == 1

    asyncio.run(_run())


def test_browser_discovery_safe_no_secret_exposure() -> None:
    browsers = discover_browsers()
    assert "edge" in browsers and "chrome" in browsers
    dumped = json.dumps(browsers).lower()
    assert "cookie" not in dumped or "never accessed" in dumped
    assert "encrypted_value" not in dumped
    assert "login data" not in dumped
    bad_launch = launch_browser_safe("edge", url="javascript:alert(1)")
    assert bad_launch["ok"] is False


def test_true_offline_subprocess_runtime(tmp_path: Path) -> None:
    """True offline runtime test in an isolated child process with outbound sockets blocked."""
    script = tmp_path / "offline_check.py"
    note_target = tmp_path / "offline_created.txt"
    script.write_text(
        f"""
import json, os, socket, sys, time
from pathlib import Path
from starlette.testclient import TestClient

os.environ["SKYDIVE_DATA_DIR"] = {str(tmp_path)!r}
for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
    os.environ.pop(k, None)

# Block ALL non-loopback outbound TCP connections at OS socket level
_orig_connect = socket.socket.connect
def _offline_connect(self, address):
    host = address[0] if isinstance(address, tuple) else str(address)
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise OSError(10051, f"Offline test blocked external network connect to {{host}}")
    return _orig_connect(self, address)
socket.socket.connect = _offline_connect

sys.path.insert(0, {str(AGENT_SRC)!r})
from skydive_agent.desktop_bridge import create_desktop_app
from skydive_agent.openjarvis_bridge import openjarvis_available

assert openjarvis_available() is True
app, bridge = create_desktop_app("true-offline-tok")
try:
    h = {{"Authorization": "Bearer true-offline-tok"}}
    with TestClient(app) as client:
        assert client.get("/v1/health").json()["ok"] is True
        client.post("/v1/settings", headers=h, json={{"agent_profile": "local", "mode": "drive", "confirmations": False}})

        # Multi-step offline workflow: wait + write file locally
        cmd_text = {json.dumps(f'wait 0.1s then create file "{note_target}" with "verified true offline"')}
        r = client.post("/v1/run", headers=h, json={{"text": cmd_text}})
        assert r.json()["ok"] is True
        for _ in range(60):
            if client.get("/v1/state", headers=h).json()["status"] == "idle":
                break
            time.sleep(0.05)

        hist_dbg = client.get("/v1/history", headers=h).json()
        assert Path({str(note_target)!r}).is_file(), f"Missing note! history={{hist_dbg}}"
        assert Path({str(note_target)!r}).read_text(encoding="utf-8") == "verified true offline"

        # Verify confirmation blocks silent overwrite when confirmations=True (no confirm dialog approved)
        client.post("/v1/settings", headers=h, json={{"agent_profile": "local", "mode": "drive", "confirmations": True}})
        r_over = client.post("/v1/run", headers=h, json={{"text": {json.dumps(f'create file "{note_target}" with "should require confirm"')}}})
        assert r_over.json()["ok"] is True
        for _ in range(25):
            st_over = client.get("/v1/state", headers=h).json()
            if st_over["status"] == "confirming":
                # Deny via stop / emergency cancel
                client.post("/v1/stop", headers=h, json={{"reason": "deny overwrite"}})
                break
            if st_over["status"] == "idle":
                break
            time.sleep(0.05)
        for _ in range(40):
            if client.get("/v1/state", headers=h).json()["status"] == "idle":
                break
            time.sleep(0.05)
        assert Path({str(note_target)!r}).read_text(encoding="utf-8") == "verified true offline"

        # Local Notepad parse + dry-run workflow
        client.post("/v1/settings", headers=h, json={{"agent_profile": "local", "mode": "dry-run"}})
        client.post("/v1/run", headers=h, json={{"text": 'open notepad then wait 0.1s then type "Offline Notepad Test"'}})
        for _ in range(60):
            if client.get("/v1/state", headers=h).json()["status"] == "idle":
                break
            time.sleep(0.05)

        # Stop command offline
        assert client.post("/v1/stop", headers=h, json={{"reason": "offline stop"}}).json()["ok"] is True
        hist = client.get("/v1/history", headers=h).json()["items"]
        assert len(hist) >= 2
        assert all(it["engine"] == "local" for it in hist)
        assert any(it["status"] == "done" for it in hist)
        print("TRUE_OFFLINE_PASSED")
finally:
    bridge.close()
""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=30,
        env={k: v for k, v in os.environ.items() if k not in ("NVIDIA_API_KEY", "OPENROUTER_API_KEY")},
    )
    assert proc.returncode == 0, f"STDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    assert "TRUE_OFFLINE_PASSED" in proc.stdout

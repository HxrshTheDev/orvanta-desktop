"""Mandatory tests for Global Inference Policy, Execution Modes, and Priority 1-3 Routing."""

from __future__ import annotations

import asyncio
import json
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

from skydive_agent.act.backend import make_input_backend
from skydive_agent.act.executor import Executor
from skydive_agent.brain.loop import Brain, BrainConfig
from skydive_agent.capture.ring import FrameRing
from skydive_agent.clock import SessionClock
from skydive_agent.config import Config
from skydive_agent.decide import get_decider
from skydive_agent.decide.local import LocalDecider
from skydive_agent.desktop_bridge import create_desktop_app, load_desktop_settings
from skydive_agent.inference_policy import (
    InferenceBlockedError,
    get_inference_stats,
    migrate_execution_settings,
    reset_inference_stats,
)
from skydive_agent.live.resolve import ProviderGrounder
from skydive_agent.openjarvis_bridge.engine import SkydiveInferenceEngine
from skydive_agent.providers import get_provider
from skydive_agent.providers._http import sse_json
from skydive_agent.providers.fake import FakeProvider
from skydive_agent.safety.gate import SafetyGate
from skydive_agent.safety.killswitch import KillSwitch
from skydive_agent.types import Frame


def test_settings_migration_defaults_to_hybrid_and_preserves_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    sf = tmp_path / "settings.json"
    sf.write_text(
        json.dumps(
            {
                "provider": "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
                "mode": "drive",
                "openjarvis_enabled": False,
                "agent_profile": "skydive",
            }
        ),
        encoding="utf-8",
    )
    loaded = load_desktop_settings()
    assert loaded["execution_mode"] == "hybrid"
    assert loaded["provider"] == "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert loaded["openjarvis_enabled"] is False
    assert loaded["openjarvis_agent"] == "openjarvis:orchestrator"

    assert migrate_execution_settings({"agent_profile": "local"})["execution_mode"] == "local"
    assert migrate_execution_settings({"agent_profile": "openjarvis:react"})["execution_mode"] == "openjarvis"


def test_priority1_local_mode_blocks_all_inference_pathways_and_counters_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    reset_inference_stats()
    app, bridge = create_desktop_app("p1-local-tok")
    try:
        headers = {"Authorization": "Bearer p1-local-tok"}
        with TestClient(app) as client:
            client.post(
                "/v1/settings",
                headers=headers,
                json={
                    "execution_mode": "local",
                    "openjarvis_enabled": False,
                    "provider": "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
                    "mode": "dry-run",
                },
            )

            # 1. Deterministic Notepad command runs with ZERO provider calls
            r = client.post("/v1/run", headers=headers, json={"text": "open notepad"})
            assert r.status_code == 200 and r.json()["ok"] is True
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            # 2. Unsupported contextual request in LOCAL mode does NOT call any provider
            client.post("/v1/run", headers=headers, json={"text": "Summarize my unread emails"})
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            # 3. Settings Test Connection is also blocked at the global policy boundary in LOCAL mode
            tp = client.post("/v1/provider/test", headers=headers, json={"provider": "nvidia:meta/llama-3.2-90b-vision-instruct"}).json()
            assert tp["ok"] is False and tp.get("blocked") is True

            # 4. Direct invocation probes across ALL provider adapters, HTTP transport,
            #    non-local deciders, Brain vision loop, screen analysis, and OpenJarvis engine
            for spec in (
                "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
                "openrouter:google/gemini-2.5-flash",
                "openai:gpt-4o",
                "ollama:qwen2.5vl:7b",
                "lmstudio:local-model",
                "openai-compatible:local-model",
                "fake:demo",
            ):
                with pytest.raises(InferenceBlockedError):
                    get_provider(spec, Config())

            with pytest.raises(InferenceBlockedError):
                get_decider("openai:gpt-6-luna", Config())

            # Local heuristic decider IS permitted
            assert get_decider("local", Config()) is not None

            async def _probe_async_paths() -> None:
                with pytest.raises(InferenceBlockedError):
                    async for _ in sse_json(
                        "https://integrate.api.nvidia.com/v1/chat/completions",
                        headers={},
                        payload={},
                    ):
                        pass

                ring = FrameRing()
                ring.push(Frame(jpeg=b"x", width=1280, height=720, t=0.0))
                ex = Executor(make_input_backend(live=False), SessionClock(), KillSwitch(), live=False)
                brain = Brain(
                    provider=FakeProvider(),
                    decider=LocalDecider(),
                    ring=ring,
                    executor=ex,
                    gate=SafetyGate(decider=LocalDecider(), live=False, platform="windows"),
                    clock=SessionClock(),
                    config=BrainConfig(dry_run=True, platform="windows"),
                )
                with pytest.raises(InferenceBlockedError):
                    await brain.run("Take screenshot and plan click")

                eng = SkydiveInferenceEngine(FakeProvider(), provider_spec="nvidia:test")
                with pytest.raises(InferenceBlockedError):
                    eng.generate([], model="test")

                grounder = object.__new__(ProviderGrounder)
                grounder.spec = "nvidia:test"
                grounder.provider = FakeProvider()
                grounder.calls = 0
                with pytest.raises(InferenceBlockedError):
                    await grounder.locate("OK button", Frame(jpeg=b"x", width=1280, height=720, t=0.0))

            asyncio.run(_probe_async_paths())

            stats = get_inference_stats()
            assert stats["allowed_total"] == 0, f"Unexpected allowed inference calls: {stats}"
            assert stats["blocked_total"] >= 10
    finally:
        bridge.close()


def test_hybrid_and_openjarvis_policy_no_hidden_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    reset_inference_stats()
    app, bridge = create_desktop_app("p3-hybrid-tok")
    try:
        headers = {"Authorization": "Bearer p3-hybrid-tok"}
        with TestClient(app) as client:
            # 1. HYBRID with OpenJarvis DISABLED:
            #    - "open notepad" runs locally (0 inference)
            #    - Contextual task is BLOCKED (NO hidden NVIDIA/Brain fallback!)
            client.post(
                "/v1/settings",
                headers=headers,
                json={
                    "execution_mode": "hybrid",
                    "openjarvis_enabled": False,
                    "provider": "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
                    "mode": "dry-run",
                },
            )
            client.post("/v1/run", headers=headers, json={"text": "open notepad"})
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            client.post("/v1/run", headers=headers, json={"text": "Explain quantum computing in 2 sentences"})
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)

            stats_disabled = get_inference_stats()
            assert stats_disabled["allowed_total"] == 0

            # 2. HYBRID with OpenJarvis ENABLED:
            #    - Deterministic "open chrome" runs locally -> allowed_total stays 0
            #    - Reasoning task delegates strictly via OpenJarvis (no Brain vision_inference)
            reset_inference_stats()
            client.post(
                "/v1/settings",
                headers=headers,
                json={
                    "execution_mode": "hybrid",
                    "openjarvis_enabled": True,
                    "openjarvis_agent": "openjarvis:simple",
                    "provider": "fake:demo",
                    "mode": "dry-run",
                },
            )
            client.post("/v1/run", headers=headers, json={"text": "open chrome"})
            for _ in range(40):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)
            assert get_inference_stats()["allowed_total"] == 0

            client.post("/v1/run", headers=headers, json={"text": "Analyze this architecture note"})
            for _ in range(50):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)
            stats_oj = get_inference_stats()
            assert stats_oj["allowed_by_key"].get("openjarvis_inference:fake", 0) >= 1
            assert stats_oj["allowed_by_key"].get("vision_inference:fake", 0) == 0

            # 3. OPENJARVIS MODE: runs strictly through selected OpenJarvis agent, 0 Brain vision calls
            reset_inference_stats()
            client.post(
                "/v1/settings",
                headers=headers,
                json={
                    "execution_mode": "openjarvis",
                    "openjarvis_enabled": True,
                    "openjarvis_agent": "openjarvis:orchestrator",
                    "provider": "fake:demo",
                    "mode": "dry-run",
                },
            )
            client.post("/v1/run", headers=headers, json={"text": "What can you help me with?"})
            for _ in range(50):
                if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                    break
                time.sleep(0.05)
            stats_mode_oj = get_inference_stats()
            assert stats_mode_oj["allowed_by_key"].get("openjarvis_inference:fake", 0) >= 1
            assert stats_mode_oj["allowed_by_key"].get("vision_inference:fake", 0) == 0

            hist = client.get("/v1/history", headers=headers).json()["items"]
            by_txt = {h["text"]: h for h in hist}
            assert by_txt["open notepad"]["engine"] == "local"
            assert by_txt["Explain quantum computing in 2 sentences"]["status"] == "blocked"
            assert by_txt["Explain quantum computing in 2 sentences"]["engine"] == "policy"
            assert by_txt["open chrome"]["engine"] == "local"
            assert by_txt["Analyze this architecture note"]["engine"] == "openjarvis"
            assert by_txt["What can you help me with?"]["engine"] == "openjarvis"
    finally:
        bridge.close()


def test_priority2_all_deterministic_apps_and_local_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    reset_inference_stats()
    app, bridge = create_desktop_app("p2-local-ops")
    try:
        headers = {"Authorization": "Bearer p2-local-ops"}
        with TestClient(app) as client:
            client.post(
                "/v1/settings",
                headers=headers,
                json={"execution_mode": "local", "openjarvis_enabled": False, "mode": "dry-run"},
            )
            target_file = tmp_path / "p2_note.txt"
            commands = [
                "open notepad",
                "open chrome",
                "open edge",
                "open vscode",
                "open explorer",
                "open settings",
                'type "Hello Priority 2"',
                "press ctrl+s",
                "open edge with https://example.com",
                f'create file "{target_file}" with "hello"',
                f'read file "{target_file}"',
            ]
            for cmd in commands:
                r = client.post("/v1/run", headers=headers, json={"text": cmd})
                assert r.status_code == 200 and r.json()["ok"] is True
                for _ in range(40):
                    if client.get("/v1/state", headers=headers).json()["status"] == "idle":
                        break
                    time.sleep(0.04)

            assert get_inference_stats()["allowed_total"] == 0
            hist = client.get("/v1/history", headers=headers).json()["items"]
            assert len(hist) >= len(commands)
            assert all(it["engine"] == "local" and it["provider"] == "local:none" for it in hist)
    finally:
        bridge.close()

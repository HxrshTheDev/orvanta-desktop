"""Section 20 Hardening Tests: Browser Session/Safety, beforeunload Preservation, Scroll Detection, Voice Separation & Inventory."""

from __future__ import annotations

import asyncio
import http.server
import json
from pathlib import Path
import socketserver
import sys
import threading
import time

import pytest
from starlette.testclient import TestClient
import websockets

from skydive_agent.action_protocol import TypedAction, UnifiedActionPipeline
from skydive_agent.audio.stt import GeminiTranscription, OpenAITranscription
from skydive_agent.audio.tts import SpeechSynthesizer, enumerate_installed_voices, voice_pipeline_architecture
from skydive_agent.browser_session import (
    BrowserSessionManager,
    filter_verified_search_results,
    hostname_matches_domain,
)
from skydive_agent.capabilities import CapabilityContext, get_default_registry
from skydive_agent.capabilities.inventory import build_capability_inventory
from skydive_agent.decide.local import LocalDecider
from skydive_agent.desktop_bridge import create_desktop_app
from skydive_agent.inference_policy import (
    InferenceBlockedError,
    get_inference_stats,
    inference_scope,
    reset_inference_stats,
)
from skydive_agent.local_engine import parse_local_plan
from skydive_agent.safety.gate import SafetyGate
from skydive_agent.safety.killswitch import KillSwitch
from skydive_agent.skills_system import SkillManager


class _DummyExec:
    live = True

    async def execute(self, cmd, frame):
        raise AssertionError("Not expected to execute raw verb")


def test_20ab_cdp_localhost_only_and_safe_result_identification() -> None:
    mgr = BrowserSessionManager()
    # Strictly refuse non-localhost hosts (no network exposure)
    bad_remote = mgr.attach_existing_cdp(port=9222, host="0.0.0.0")
    assert not bad_remote["ok"] and "localhost" in bad_remote["error"].lower()
    bad_ext = mgr.attach_existing_cdp(port=9222, host="192.168.1.50")
    assert not bad_ext["ok"]

    # Domain boundary checks
    assert hostname_matches_domain("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "youtube.com") is True
    assert hostname_matches_domain("https://music.youtube.com/", "youtube.com") is True
    assert hostname_matches_domain("https://youtube.com.example.com/", "youtube.com") is False
    assert hostname_matches_domain("https://evil-youtube.com/", "youtube.com") is False
    assert hostname_matches_domain("https://user:pass@youtube.com/", "youtube.com") is False

    # Filter deceptive domains, ads, and footer links; pick organic YouTube result
    raw_links = [
        {"text": "Sponsored Watch Videos", "url": "https://www.googleadservices.com/pagead/aclk?sa=L", "is_ad": True},
        {"text": "YouTube Mirror Fake", "url": "https://youtube.com.example.com/free", "is_ad": False},
        {"text": "Privacy Policy", "url": "https://policies.google.com/privacy", "is_footer": True},
        {"text": "YouTube", "url": "https://www.google.com/url?q=https://www.youtube.com/", "is_ad": False},
    ]
    verified, rejected = filter_verified_search_results(raw_links, expected_domain="youtube.com")
    assert len(verified) == 1
    assert verified[0].hostname == "www.youtube.com"
    assert verified[0].url == "https://www.youtube.com/"
    assert len(rejected) == 3


def test_20c_close_warning_preservation_and_no_extra_skydive_confirm(tmp_path: Path) -> None:
    reg = get_default_registry()
    assert reg.get("app.close").requires_confirmation is False
    assert reg.get("app.close").destructive is False
    assert reg.get("browser.close_tab").requires_confirmation is False
    assert reg.get("browser.close_tab").destructive is False

    # Verify beforeunload handler over real localhost CDP mock server
    received_dialog_decisions: list[bool] = []

    async def _run_cdp_close_test() -> None:
        async def _ws_handler(ws):
            async for raw in ws:
                msg = json.loads(raw)
                mid = msg["id"]
                method = msg["method"]
                if method == "Page.enable":
                    await ws.send(json.dumps({"id": mid, "result": {}}))
                elif method == "Page.close":
                    # Simulate browser triggering unsaved-changes beforeunload dialog
                    await ws.send(
                        json.dumps(
                            {
                                "method": "Page.javascriptDialogOpening",
                                "params": {"type": "beforeunload", "message": "Leave site? Unsaved changes."},
                            }
                        )
                    )
                elif method == "Page.handleJavaScriptDialog":
                    received_dialog_decisions.append(bool(msg["params"]["accept"]))
                    await ws.send(json.dumps({"id": mid, "result": {}}))
                    # Tab stays open; return Page.close completion false / wait close

        async with websockets.serve(_ws_handler, "127.0.0.1", 0) as ws_srv:
            ws_port = ws_srv.sockets[0].getsockname()[1]

            class _JsonHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path == "/json/version":
                        body = json.dumps({"Browser": "Chrome/132.0"}).encode()
                    else:
                        body = json.dumps(
                            [{"id": "tab1", "type": "page", "webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/devtools/page/tab1"}]
                        ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    return

            srv = socketserver.TCPServer(("127.0.0.1", 0), _JsonHandler)
            http_port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                mgr = BrowserSessionManager(data_dir=tmp_path)
                att = mgr.attach_existing_cdp(port=http_port, host="127.0.0.1")
                assert att["ok"] and att["method"] == "attached_cdp"
                res = await mgr.cdp_close_tab_preserving_beforeunload(wait_s=0.6)
                assert res["beforeunload_preserved"] is True
                assert res["closed"] is False
                # accept=False MUST be sent (Stay on page -> never discard user work!)
                assert received_dialog_decisions == [False]
            finally:
                srv.shutdown()
                srv.server_close()

    asyncio.run(_run_cdp_close_test())


def test_20d_scroll_detection_boundaries_unsupported_and_cancel(tmp_path: Path) -> None:
    async def _run_scroll_suite() -> None:
        scroll_state = {"page_y": 0, "panel_y": 0}

        async def _ws_handler(ws):
            async for raw in ws:
                msg = json.loads(raw)
                mid = msg["id"]
                if msg["method"] == "Runtime.evaluate":
                    expr = msg["params"]["expression"]
                    if '"#nested-panel"' in expr:
                        before = scroll_state["panel_y"]
                        scroll_state["panel_y"] = min(600, max(0, before + 180))
                        val = {
                            "ok": True,
                            "scrollable": True,
                            "beforeY": before,
                            "afterY": scroll_state["panel_y"],
                            "maxY": 600,
                            "changed": scroll_state["panel_y"] != before,
                        }
                    elif '"#non-scrollable"' in expr:
                        val = {"ok": False, "scrollable": False, "error": "container_not_scrollable"}
                    else:
                        before = scroll_state["page_y"]
                        delta = -450 if "scrollBy(0, -450)" in expr else 450
                        scroll_state["page_y"] = min(900, max(0, before + delta))
                        val = {
                            "ok": True,
                            "scrollable": True,
                            "beforeY": before,
                            "afterY": scroll_state["page_y"],
                            "maxY": 900,
                            "changed": scroll_state["page_y"] != before,
                        }
                    await ws.send(json.dumps({"id": mid, "result": {"result": {"value": val}}}))

        async with websockets.serve(_ws_handler, "127.0.0.1", 0) as ws_srv:
            ws_port = ws_srv.sockets[0].getsockname()[1]

            class _JsonHandler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps(
                        {"Browser": "Chrome/132.0"}
                        if self.path == "/json/version"
                        else [{"id": "t1", "type": "page", "webSocketDebuggerUrl": f"ws://127.0.0.1:{ws_port}/page/t1"}]
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    return

            srv = socketserver.TCPServer(("127.0.0.1", 0), _JsonHandler)
            http_port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                mgr = BrowserSessionManager(data_dir=tmp_path)
                assert mgr.attach_existing_cdp(port=http_port)["ok"]
                # Page scroll down + up + boundary
                r_down = await mgr.cdp_scroll(dy=450)
                assert r_down["changed"] is True and r_down["afterY"] == 450
                r_down2 = await mgr.cdp_scroll(dy=450)
                assert r_down2["afterY"] == 900
                r_bottom = await mgr.cdp_scroll(dy=450)
                assert r_bottom["boundary_reached"] == "bottom"
                r_up = await mgr.cdp_scroll(dy=-450)
                assert r_up["changed"] is True and r_up["afterY"] == 450
                # Nested container
                r_panel = await mgr.cdp_scroll(dy=180, container_selector="#nested-panel")
                assert r_panel["changed"] is True and r_panel["afterY"] == 180
                # Unsupported non-scrollable container fails honestly
                r_noscr = await mgr.cdp_scroll(dy=180, container_selector="#non-scrollable")
                assert r_noscr["scrollable"] is False and r_noscr["ok"] is False
            finally:
                srv.shutdown()
                srv.server_close()

    asyncio.run(_run_scroll_suite())

    # Cancellation during continuous scrolling stops immediately via KillSwitch
    ks = KillSwitch()
    ks.trigger("test stop")
    ctx = CapabilityContext(data_dir=tmp_path, dry_run=False, kill_switch=ks)
    res = get_default_registry().get("scroll.continuous").handler({"direction": "down", "duration_s": 5.0}, ctx)
    assert not res.ok and res.error == "cancelled"


def test_20ef_local_mode_blocks_cloud_stt_allows_local_asr_and_voice_truth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    reset_inference_stats()

    with inference_scope(execution_mode="local", openjarvis_enabled=False, caller_kind="test"):
        oai_stt = OpenAITranscription("gpt-4o-mini-transcribe", "sk-test", "https://api.openai.com/v1")
        with pytest.raises(InferenceBlockedError):
            asyncio.run(oai_stt.transcribe(b"\x00\x00" * 1600, 16000))
        gem_stt = GeminiTranscription("gemini-3.5-flash", "AIza-test", "https://generativelanguage.googleapis.com/v1beta")
        with pytest.raises(InferenceBlockedError):
            asyncio.run(gem_stt.transcribe(b"\x00\x00" * 1600, 16000))

    assert get_inference_stats()["allowed_total"] == 0

    # Truthful voice pipeline separation + SAPI5 voice enumeration on Windows
    arch = voice_pipeline_architecture()
    assert arch["conversational_intelligence"]["separate_from_asr"] is True
    assert arch["conversational_intelligence"]["blocked_in_local_mode"] is True
    if sys.platform == "win32":
        voices = enumerate_installed_voices()
        assert isinstance(voices, list)
        assert len(voices) >= 1
        assert all(v["neural"] is False for v in voices)

    tts = SpeechSynthesizer(enabled=True)
    try:
        tts.speak("Testing Skydive voice interruption check.")
        time.sleep(0.05)
        tts.stop()
        assert tts.is_speaking is False
    finally:
        tts.close()


def test_20g_capability_inventory_distinct_counts_and_every_published_example_parses(tmp_path: Path) -> None:
    reg = get_default_registry()
    inv = build_capability_inventory(reg)
    # Genuine capabilities counted separately from aliases and phrase variations
    assert inv["genuine_capability_count"] == len(reg.list_all())
    assert inv["alias_count"] >= inv["genuine_capability_count"]
    assert inv["genuine_capability_count"] < inv["example_phrase_count"] + inv["alias_count"]

    sm = SkillManager(data_dir=tmp_path)
    # Every published example across all capabilities and built-in skills MUST parse deterministically
    for spec in reg.list_all():
        for ex in spec.examples:
            res = parse_local_plan(ex, task_id="ex-check", data_dir=tmp_path, skill_manager=sm)
            assert res.kind == "actions", f"Example {ex!r} for {spec.capability_id} failed to parse: {res}"

    for sk in sm.list_skills():
        for cmd in sk.get("commands", []):
            for ex in cmd.get("examples", []):
                res = parse_local_plan(ex, task_id="sk-ex", data_dir=tmp_path, skill_manager=sm)
                assert res.kind == "actions", f"Skill example {ex!r} failed: {res}"

    # Verify HTTP API endpoints expose inventory, voice voices, and browser session
    app, _ = create_desktop_app("tok20")
    client = TestClient(app)
    hdr = {"Authorization": "Bearer tok20"}
    assert client.get("/v1/capabilities/inventory", headers=hdr).json()["genuine_capability_count"] == inv["genuine_capability_count"]
    assert client.get("/v1/voice/voices", headers=hdr).json()["ok"] is True
    assert client.get("/v1/browser/session", headers=hdr).status_code == 200

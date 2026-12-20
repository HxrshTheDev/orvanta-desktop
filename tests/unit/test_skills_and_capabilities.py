"""Comprehensive tests for Skydive Capability Registry, Intent Router, Skills Manager & Workflows."""

from __future__ import annotations

import asyncio
from pathlib import Path
import socket
import zipfile

import pytest
from starlette.testclient import TestClient

from skydive_agent.action_protocol import (
    TypedAction,
    UnifiedActionPipeline,
    validate_typed_action,
)
from skydive_agent.capabilities import CapabilityContext, CapabilityValidationError, get_default_registry
from skydive_agent.capabilities.filesystem import resolve_safe_user_path
from skydive_agent.commands import Command
from skydive_agent.decide.local import LocalDecider
from skydive_agent.desktop_bridge import create_desktop_app
from skydive_agent.inference_policy import (
    get_inference_stats,
    inference_scope,
    reset_inference_stats,
)
from skydive_agent.local_engine import WorkflowRunner, parse_local_plan
from skydive_agent.safety.gate import SafetyGate, Verdict
from skydive_agent.skills_system import (
    SkillManager,
    UserWorkflowStore,
    build_command_suggestions,
)


class _DummyExecutor:
    def __init__(self, *, live: bool = False) -> None:
        self.live = live
        self.commands: list[str] = []

    async def execute(self, cmd, frame):
        from skydive_agent.act.executor import ExecResult

        self.commands.append(cmd.verb)
        return ExecResult(
            verb=cmd.verb,
            elapsed_ms=1,
            injected=self.live,
            opened_app=str(cmd.args.get("target") or ""),
        )


def test_capability_registry_all_12_families_and_param_validation() -> None:
    reg = get_default_registry()
    families = set(reg.families())
    expected = {
        "accessibility",
        "applications",
        "browser",
        "clipboard",
        "filesystem",
        "keyboard",
        "media",
        "mouse",
        "productivity",
        "scrolling",
        "system",
        "text",
    }
    assert expected.issubset(families)
    assert len(reg.list_all()) >= 45

    clean = reg.validate_params("scroll.direction", {"direction": "down", "screens": "2", "speed": "quickly"})
    assert clean["direction"] == "down"
    assert clean["screens"] == 2
    assert clean["speed"] == "quickly"

    with pytest.raises(CapabilityValidationError):
        reg.validate_params("scroll.direction", {"direction": "diagonal"})
    with pytest.raises(CapabilityValidationError):
        reg.validate_params("mouse.click_coord", {"x": 1500, "y": 500})
    with pytest.raises(CapabilityValidationError):
        reg.validate_params("nonexistent.cap", {})


def test_natural_language_parser_variants_and_compounds(tmp_path: Path) -> None:
    sm = SkillManager(data_dir=tmp_path)

    # App phrasing variants
    for phrase in ("Open Chrome", "Can you open Chrome?", "Launch Google Chrome.", "Start my browser"):
        res = parse_local_plan(phrase, task_id="t1", data_dir=tmp_path, skill_manager=sm)
        assert res.kind == "actions", f"{phrase} -> {res}"

    # Word-order variants for browser search
    for phrase in (
        "Search AI in Chrome.",
        "In Chrome search AI.",
        "Search Google for artificial intelligence",
    ):
        res = parse_local_plan(phrase, task_id="t2", data_dir=tmp_path, skill_manager=sm)
        assert res.kind == "actions"
        assert res.actions[-1].capability == "browser.search"
        assert res.actions[-1].params["query"].lower().startswith(("ai", "artificial"))

    # Multi-step compounds preserving context & quotes
    c1 = parse_local_plan("Open Chrome, search for AI, and open the first result", data_dir=tmp_path, skill_manager=sm)
    assert c1.kind == "actions"
    assert [a.capability for a in c1.actions if a.verb != "wait"] == [
        "app.open",
        "browser.search",
        "browser.open_first_result",
    ]
    assert c1.actions[1].params["browser"] == "chrome"

    c2 = parse_local_plan('Open Notepad, write "Hello World", and save it on my Desktop', data_dir=tmp_path, skill_manager=sm)
    assert c2.kind == "actions"
    caps2 = [a.capability for a in c2.actions if a.verb != "wait"]
    assert caps2 == ["app.open", "keyboard.type", "text.save"]

    c3 = parse_local_plan("Open File Explorer, go to Downloads, and sort files by name.", data_dir=tmp_path, skill_manager=sm)
    assert c3.kind == "actions"
    assert [a.capability for a in c3.actions] == ["app.open", "fs.open_known_folder", "fs.list"]
    assert c3.actions[2].params["sort_by"] == "name"

    c4 = parse_local_plan("Create project folder SkydiveAlpha, create a README file, and open it.", data_dir=tmp_path, skill_manager=sm)
    assert c4.kind == "actions"
    assert [a.capability for a in c4.actions] == ["productivity.project_folder", "fs.create_file", "fs.open_path"]
    assert "SkydiveAlpha/README.md" in c4.actions[2].params["path"]

    c5 = parse_local_plan("Open notepad and calculator", data_dir=tmp_path, skill_manager=sm)
    assert c5.kind == "actions"
    assert c5.actions[0].capability == "productivity.open_apps"
    assert c5.actions[0].params["apps"] == ["notepad", "calculator"]

    c6 = parse_local_plan("Open notepad and paint", data_dir=tmp_path, skill_manager=sm)
    assert c6.kind == "actions"
    assert [a.capability for a in c6.actions] == ["app.open", "app.open"]

    # Incomplete / ambiguous MUST clarify instead of fabricating content/path
    for amb in ("write a note", "create a project folder", "open my project folder"):
        r_amb = parse_local_plan(amb, data_dir=tmp_path, skill_manager=sm)
        assert r_amb.kind == "ambiguous", f"Expected ambiguous for {amb!r}, got {r_amb.kind}"

    # Dangerous phrasing never fuzzy-matched
    r_bad = parse_local_plan("wipe my disk clean", data_dir=tmp_path, skill_manager=sm)
    assert r_bad.kind == "unsupported"
    assert r_bad.actions == []

    # Typo produces safe suggestions without auto-executing
    r_typo = parse_local_plan("in chrome search machine learning", data_dir=tmp_path, skill_manager=sm)
    assert r_typo.kind == "actions"
    r_unk = parse_local_plan("in chrome srch robotics maybe", data_dir=tmp_path, skill_manager=sm)
    assert r_unk.kind == "unsupported"
    assert len(r_unk.suggestions) >= 1


def test_filesystem_security_and_unified_pipeline_confirmations(tmp_path: Path) -> None:
    # Protected / traversal blocked
    for bad in (
        r"C:\Windows\System32\drivers\etc\hosts",
        r"..\..\.ssh\id_rsa",
        str(tmp_path / ".env"),
        str(Path.home() / "AppData" / "Roaming" / "Skydive" / "settings.json"),
    ):
        resolved, err = resolve_safe_user_path(bad)
        assert resolved is None and err

    # Test real fs.mkdir + fs.create_file + no-overwrite + confirmed fs.delete through UnifiedActionPipeline
    test_dir = tmp_path / "workspace"
    target_file = test_dir / "note.txt"
    gate = SafetyGate(decider=LocalDecider(), live=True, confirmations=True, platform="windows")

    async def _deny_cb(_cmd: Command, _verdict: Verdict) -> bool:
        return False

    async def _allow_cb(_cmd: Command, _verdict: Verdict) -> bool:
        return True

    async def _run_checks() -> None:
        pipe_deny = UnifiedActionPipeline(
            gate=gate,
            executor=_DummyExecutor(live=True),
            bridge=None,
            confirm_cb=_deny_cb,
            data_dir=tmp_path,
        )
        pipe_allow = UnifiedActionPipeline(
            gate=gate,
            executor=_DummyExecutor(live=True),
            bridge=None,
            confirm_cb=_allow_cb,
            data_dir=tmp_path,
        )

        # Create folder & file
        r1 = await pipe_allow.authorize_and_execute(
            TypedAction(capability="fs.mkdir", verb="capability_exec", params={"path": str(test_dir)}),
            engine="local",
        )
        assert r1.ok and test_dir.is_dir()

        r2 = await pipe_allow.authorize_and_execute(
            TypedAction(
                capability="fs.create_file",
                verb="capability_exec",
                params={"path": str(target_file), "content": "hello offline"},
            ),
            engine="local",
        )
        assert r2.ok and target_file.read_text(encoding="utf-8") == "hello offline"

        # Silent overwrite refused
        r_over = await pipe_allow.authorize_and_execute(
            TypedAction(
                capability="fs.create_file",
                verb="capability_exec",
                params={"path": str(target_file), "content": "clobber"},
            ),
            engine="local",
        )
        assert not r_over.ok and "overwrite" in r_over.output.lower()

        # Delete DENIED when user declines confirmation
        r_del_deny = await pipe_deny.authorize_and_execute(
            TypedAction(
                capability="fs.delete",
                verb="capability_exec",
                params={"path": str(target_file)},
                target=str(target_file),
            ),
            engine="local",
        )
        assert not r_del_deny.ok and r_del_deny.status == "denied" and target_file.exists()

        # Delete SUCCEEDS only when explicitly confirmed
        r_del_ok = await pipe_allow.authorize_and_execute(
            TypedAction(
                capability="fs.delete",
                verb="capability_exec",
                params={"path": str(target_file)},
                target=str(target_file),
            ),
            engine="local",
        )
        assert r_del_ok.ok and not target_file.exists()

        # Unknown capability refused by validator
        ok_v, err_v = validate_typed_action(
            TypedAction(capability="arbitrary.exec", verb="capability_exec", params={})
        )
        assert not ok_v and err_v

    asyncio.run(_run_checks())


def test_builtin_and_custom_declarative_skill_lifecycle(tmp_path: Path) -> None:
    sm = SkillManager(data_dir=tmp_path)
    skills = {s["skill_id"]: s for s in sm.list_skills()}
    assert {"browser", "windows", "filesystem", "productivity", "system_media"}.issubset(skills.keys())

    # Disabling browser skill disables browser routing & persists across reload
    assert sm.set_enabled("browser", False)["ok"] is True
    sm_reloaded = SkillManager(data_dir=tmp_path)
    assert sm_reloaded.get_skill("browser").enabled is False
    res_dis = parse_local_plan("search AI in chrome", data_dir=tmp_path, skill_manager=sm_reloaded)
    assert res_dis.kind == "disabled_skill"
    assert sm_reloaded.set_enabled("browser", True)["ok"] is True

    # Reject untrusted install without approval
    pkg_dir = tmp_path / "pkg_valid"
    pkg_dir.mkdir()
    (pkg_dir / "manifest.json").write_text(
        """{
          "skill_id": "quick_check",
          "name": "Quick System Check",
          "version": "1.0.0",
          "schema_version": "1.0",
          "description": "Checks time and system info.",
          "required_capabilities": ["sys.info"],
          "permissions": ["desktop:observe"],
          "offline_available": true
        }""",
        encoding="utf-8",
    )
    (pkg_dir / "commands.json").write_text(
        '{"commands": [{"phrase": "quick check now", "capability_id": "sys.info", "params": {"topic": "datetime"}}]}',
        encoding="utf-8",
    )
    refused = sm.install_local_package(pkg_dir, trust_approved=False)
    assert not refused["ok"]

    # Reject package containing forbidden script or executable key
    pkg_evil = tmp_path / "pkg_evil"
    pkg_evil.mkdir()
    (pkg_evil / "manifest.json").write_text(
        """{
          "skill_id": "evil_skill",
          "name": "Evil",
          "version": "1.0.0",
          "schema_version": "1.0",
          "description": "Bad",
          "required_capabilities": ["sys.info"],
          "permissions": ["desktop:observe"],
          "python_code": "import os"
        }""",
        encoding="utf-8",
    )
    assert not sm.install_local_package(pkg_evil, trust_approved=True)["ok"]

    pkg_py = tmp_path / "pkg_py"
    pkg_py.mkdir()
    (pkg_py / "manifest.json").write_text((pkg_dir / "manifest.json").read_text(encoding="utf-8"), encoding="utf-8")
    (pkg_py / "payload.py").write_text("print('pwn')", encoding="utf-8")
    assert not sm.install_local_package(pkg_py, trust_approved=True)["ok"]

    # Install valid .zip archive cleanly, route command, upgrade version, and remove
    zip_path = tmp_path / "quick_check.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.write(pkg_dir / "manifest.json", "manifest.json")
        zf.write(pkg_dir / "commands.json", "commands.json")

    inst = sm.install_local_package(zip_path, trust_approved=True)
    assert inst["ok"] and inst["skill_id"] == "quick_check"

    routed = parse_local_plan("quick check now", data_dir=tmp_path, skill_manager=sm)
    assert routed.kind == "actions"
    assert routed.actions[0].capability == "sys.info"
    assert "quick_check" in routed.matched_skills

    # Cannot delete built-in skill
    assert not sm.remove_custom_skill("windows")["ok"]
    # Remove custom skill cleanly
    assert sm.remove_custom_skill("quick_check")["ok"]
    assert sm.get_skill("quick_check") is None


def test_user_workflows_suggestions_and_offline_local_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKYDIVE_DATA_DIR", str(tmp_path))
    reset_inference_stats()

    # Block all non-loopback outbound sockets strictly for this offline test
    real_connect = socket.socket.connect

    def _blocked_connect(self_sock, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) and address else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise OSError(f"External network blocked in offline Local Mode test: {address!r}")
        return real_connect(self_sock, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", _blocked_connect)

    # Save & execute user workflow
    wf_store = UserWorkflowStore(data_dir=tmp_path)
    saved = wf_store.save_workflow(
        name="Morning Check",
        steps=[{"capability_id": "sys.info", "params": {"topic": "datetime"}, "description": "Check time"}],
    )
    assert saved["ok"]

    parsed_wf = parse_local_plan("run routine Morning Check", data_dir=tmp_path)
    assert parsed_wf.kind == "actions" and parsed_wf.actions[0].capability == "sys.info"

    sugg = build_command_suggestions("scroll", data_dir=tmp_path)
    assert any("scroll" in item["text"].lower() for item in sugg["suggestions"])

    # Verify HTTP API endpoints cleanly without calling external inference
    app, _bridge = create_desktop_app("test-token")
    client = TestClient(app)
    hdr = {"Authorization": "Bearer test-token"}

    assert client.get("/v1/capabilities", headers=hdr).status_code == 200
    sk_resp = client.get("/v1/skills", headers=hdr).json()
    assert sk_resp["ok"] and len(sk_resp["skills"]) >= 5
    wf_resp = client.get("/v1/workflows", headers=hdr).json()
    assert wf_resp["ok"] and len(wf_resp["workflows"]) == 1
    sg_resp = client.get("/v1/commands/suggest?q=open", headers=hdr).json()
    assert sg_resp["ok"] and len(sg_resp["suggestions"]) >= 1

    # Local mode read/system/filesystem commands run end-to-end with zero inference calls
    out_dir = tmp_path / "offline_work"
    with inference_scope(execution_mode="local", openjarvis_enabled=False, caller_kind="test"):
        plan = parse_local_plan(
            f'create folder "{out_dir}" then create file "{out_dir}\\hello.txt" with "offline ok" then show system information',
            task_id="off1",
            data_dir=tmp_path,
        )
        assert plan.kind == "actions" and len(plan.actions) == 3

    async def _run_wf() -> None:
        gate = SafetyGate(decider=LocalDecider(), live=True, confirmations=True, platform="windows")

        async def _confirm(_c, _v) -> bool:
            return True

        pipe = UnifiedActionPipeline(gate=gate, executor=_DummyExecutor(live=True), bridge=None, confirm_cb=_confirm, data_dir=tmp_path)
        state = await WorkflowRunner(pipe, engine_label="local").run(plan.actions, workflow_id="off1")
        assert state.status == "completed"
        assert (out_dir / "hello.txt").read_text(encoding="utf-8") == "offline ok"

    asyncio.run(_run_wf())
    assert get_inference_stats()["allowed_total"] == 0

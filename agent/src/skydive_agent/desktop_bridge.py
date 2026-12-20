"""Windows Desktop Companion bridge server (HTTP + WebSocket on 127.0.0.1).

Connects the Tauri desktop UI cleanly to the Python agent brain (`Brain`,
`SafetyGate`, `Executor`, `Capturer`, `win_uia`, voice STT/TTS, providers,
and deciders). All secrets stay in memory/Windows Credential Manager and are
never written to disk or returned to the frontend.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
import platform
import secrets
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import __version__
from .act.backend import make_input_backend
from .act.executor import ExecResult, Executor
from .act.focus import make_front_app
from .act.interrupt import UserInputMonitor
from .act.win_uia import active_window_info, inspect_foreground_elements
from .audio import local_speech
from .audio.sources import read_wav, resample, select_input_device, write_wav
from .audio.stt import MissingSTTKey, SpeechOff, make_stt
from .audio.tts import SpeechSynthesizer
from .audio.vad import PttSilenceDetector
from .audio.utterance import clean_transcript, is_stop
from .brain.loop import Brain, BrainConfig
from .capture.backends import make_backend
from .capture.capturer import Capturer
from .capture.displays import list_displays, pick_display
from .capture.gate import ChangeGate
from .capture.ring import FrameRing
from .clock import SessionClock
from .commands import Command, describe_command
from .config import Config, DEFAULT_KEY_ENVS, load_config, split_spec
from .decide import get_decider
from .inference_policy import (
    DEFAULT_EXECUTION_MODE,
    InferenceBlockedError,
    clear_app_inference_policy,
    get_inference_stats,
    inference_scope,
    migrate_execution_settings,
    normalize_execution_mode,
    set_app_inference_policy,
)
from .providers import get_provider
from .redact import error_text, redact
from .safety.gate import SafetyGate
from .safety.killswitch import KillSwitch
from .tasks import TaskStore

def get_data_dir() -> Path:
    override = os.environ.get("SKYDIVE_DATA_DIR", "").strip()
    if override:
        return Path(override)
    return Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "Skydive"


def _settings_file() -> Path:
    return get_data_dir() / "settings.json"


def _history_file() -> Path:
    return get_data_dir() / "history.json"


MODES = ("dry-run", "drive", "background", "guide")

PROVIDER_CATALOG: list[dict[str, Any]] = [
    {
        "vendor": "fake",
        "label": "Demo (Offline, No Key)",
        "default_model": "fake:demo",
        "models": ["fake:demo"],
        "requires_key": False,
        "supports_vision": True,
        "local": True,
    },
    {
        "vendor": "openai",
        "label": "OpenAI",
        "default_model": "openai:gpt-4.1",
        "models": ["openai:gpt-4.1", "openai:gpt-4o", "openai:gpt-4.1-mini", "openai:o4-mini"],
        "requires_key": True,
        "env_var": "OPENAI_API_KEY",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "anthropic",
        "label": "Anthropic Claude",
        "default_model": "anthropic:claude-sonnet-4-5",
        "models": ["anthropic:claude-sonnet-4-5", "anthropic:claude-opus-4-5", "anthropic:claude-haiku-4-5"],
        "requires_key": True,
        "env_var": "ANTHROPIC_API_KEY",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "gemini",
        "label": "Google Gemini",
        "default_model": "gemini:gemini-2.5-flash",
        "models": ["gemini:gemini-2.5-flash", "gemini:gemini-2.5-pro", "gemini:gemini-2.0-flash"],
        "requires_key": True,
        "env_var": "GEMINI_API_KEY",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "openrouter",
        "label": "OpenRouter",
        "default_model": "openrouter:google/gemini-2.5-flash",
        "models": [
            "openrouter:google/gemini-2.5-flash",
            "openrouter:anthropic/claude-sonnet-4.5",
            "openrouter:openai/gpt-4o",
        ],
        "requires_key": True,
        "env_var": "OPENROUTER_API_KEY",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "nvidia",
        "label": "NVIDIA NIM",
        "default_model": "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
        "models": [
            "nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b",
            "nvidia:meta/llama-3.2-90b-vision-instruct",
            "nvidia:moonshotai/kimi-k2.6",
        ],
        "requires_key": True,
        "env_var": "NVIDIA_API_KEY",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "deepseek",
        "label": "DeepSeek",
        "default_model": "deepseek:deepseek-chat",
        "models": ["deepseek:deepseek-chat", "deepseek:deepseek-reasoner"],
        "requires_key": True,
        "env_var": "DEEPSEEK_API_KEY",
        "supports_vision": False,
        "local": False,
    },
    {
        "vendor": "ollama",
        "label": "Ollama (Local)",
        "default_model": "ollama:qwen2.5vl:7b",
        "models": ["ollama:qwen2.5vl:7b", "ollama:llama3.2-vision", "ollama:qwen2.5:7b"],
        "requires_key": False,
        "base_url": "http://localhost:11434/v1",
        "supports_vision": True,
        "local": True,
    },
    {
        "vendor": "lmstudio",
        "label": "LM Studio (Local)",
        "default_model": "lmstudio:local-model",
        "models": ["lmstudio:local-model"],
        "requires_key": False,
        "base_url": "http://localhost:1234/v1",
        "supports_vision": True,
        "local": True,
    },
    {
        "vendor": "openai-compatible",
        "label": "Custom (OpenAI-Compatible)",
        "default_model": "openai-compatible:local-model",
        "models": ["openai-compatible:local-model"],
        "requires_key": True,
        "env_var": "OPENAI_COMPATIBLE_API_KEY",
        "base_url": "http://localhost:8000/v1",
        "supports_vision": True,
        "local": False,
    },
    {
        "vendor": "chatgpt",
        "label": "Codex / ChatGPT CLI",
        "default_model": "chatgpt:",
        "models": ["chatgpt:"],
        "requires_key": False,
        "supports_vision": True,
        "local": False,
    },
]

DEFAULT_SETTINGS: dict[str, Any] = {
    "provider": "fake:demo",
    "decider": "local",
    "mode": "dry-run",
    "stt": "parakeet:v3",
    "stt_language": "en",
    "tts_enabled": False,
    "shortcut": "CommandOrControl+Space",
    "excluded_apps": ["keepass.exe", "1password.exe", "bitwarden.exe"],
    "confirmations": True,
    "max_turns": 15,
    "fps": 2.0,
    "max_edge": 1280,
    "display": 0,
    "nvidia_url": "https://integrate.api.nvidia.com/v1",
    "openai_compatible_url": "http://localhost:8000/v1",
    "ollama_url": "http://localhost:11434/v1",
    "lmstudio_url": "http://localhost:1234/v1",
    "openjarvis_enabled": True,
    "execution_mode": DEFAULT_EXECUTION_MODE,
    "openjarvis_agent": "openjarvis:orchestrator",
    "agent_profile": DEFAULT_EXECUTION_MODE,
    "openjarvis_memory_enabled": False,
    "openjarvis_traces_enabled": True,
}


def load_desktop_settings() -> dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    sf = _settings_file()
    if sf.is_file():
        try:
            loaded = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k in DEFAULT_SETTINGS:
                    if k in loaded:
                        data[k] = loaded[k]
        except Exception:
            pass
    return migrate_execution_settings(data)


def save_desktop_settings(settings: dict[str, Any]) -> dict[str, Any]:
    data_dir = get_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    clean = dict(DEFAULT_SETTINGS)
    for k in DEFAULT_SETTINGS:
        if k in settings:
            clean[k] = settings[k]
    if clean.get("mode") not in MODES:
        clean["mode"] = "dry-run"
    clean = migrate_execution_settings(clean)
    _settings_file().write_text(json.dumps(clean, indent=2), encoding="utf-8")
    return clean


def load_history() -> list[dict[str, Any]]:
    hf = _history_file()
    if hf.is_file():
        try:
            items = json.loads(hf.read_text(encoding="utf-8"))
            if isinstance(items, list):
                return items[:100]
        except Exception:
            pass
    return []


def append_history(entry: dict[str, Any]) -> list[dict[str, Any]]:
    data_dir = get_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    items = load_history()
    items.insert(0, entry)
    items = items[:100]
    _history_file().write_text(json.dumps(items, indent=2), encoding="utf-8")
    return items


class ObservableExecutor(Executor):
    """Wraps Executor to emit real action events to the Desktop UI."""

    def __init__(self, backend, clock, killswitch, live: bool, emit_cb, background_uia: bool = False):
        super().__init__(backend, clock, killswitch, live=live)
        self._emit_cb = emit_cb
        self._background_uia = background_uia

    async def execute(self, cmd: Command, frame) -> ExecResult:
        t0 = time.monotonic()
        desc = describe_command(cmd)
        if cmd.verb in ("click", "double", "move", "drag", "scroll", "type", "press", "open", "el_press", "el_type", "el_focus"):
            await self._emit_cb("plan.step", {"text": f"Running: {desc}"})
        if self._background_uia and self.live and cmd.verb in ("click", "double", "move", "drag", "scroll"):
            res = ExecResult(cmd)
            res.error = (
                f"background mode cannot inject pointer {cmd.verb} without taking focus; "
                "use element actions (el_press/el_type/el_focus) or switch to Drive mode"
            )
            await self._emit_cb(
                "action.event",
                {
                    "verb": cmd.verb,
                    "description": desc,
                    "args": cmd.args,
                    "injected": False,
                    "error": res.error,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                },
            )
            return res

        res = await super().execute(cmd, frame)
        await self._emit_cb(
            "action.event",
            {
                "verb": cmd.verb,
                "description": desc,
                "args": cmd.args,
                "injected": res.injected,
                "opened_app": res.opened_app,
                "error": res.error,
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
            },
        )
        return res


class DesktopBridge:
    """Manages the active Brain lifecycle, screen capture, voice PTT, and WS clients."""

    def __init__(self, token: str):
        self.token = token
        self.started_at = time.monotonic()
        self.settings = load_desktop_settings()
        self.history = load_history()
        self.clients: set[WebSocket] = set()
        self.status: str = "idle"
        self.active_task_id: str | None = None
        self.active_task_text: str = ""
        self._task_handle: asyncio.Task | None = None
        self._killswitch = KillSwitch()
        self._executor: Executor | None = None
        self._capturer: Capturer | None = None
        self._ring: FrameRing | None = None
        self._clock: SessionClock | None = None
        self._pending_confirms: dict[str, asyncio.Future[bool]] = {}
        self._tts = SpeechSynthesizer(enabled=bool(self.settings.get("tts_enabled")))
        self._mic_recording = False
        self._mic_chunks: list[bytes] = []
        self._mic_rate = 16000
        self._mic_stream: Any = None
        self._mic_vad: PttSilenceDetector | None = None
        self._ptt_stopping = False
        self._ptt_lock = asyncio.Lock()
        self._interrupt_monitor: Any = None
        self._last_esc_t = 0.0
        self._lock = asyncio.Lock()
        self._oj_runtime: Any = None
        self._sync_inference_policy()

    def _sync_inference_policy(self) -> None:
        set_app_inference_policy(
            execution_mode=str(self.settings.get("execution_mode") or DEFAULT_EXECUTION_MODE),
            openjarvis_enabled=bool(self.settings.get("openjarvis_enabled", True)),
            enforced=True,
        )

    def _get_openjarvis_runtime(self):
        from .openjarvis_bridge import openjarvis_available
        from .openjarvis_bridge.runtime import OpenJarvisRuntime

        if not self.settings.get("openjarvis_enabled", True) or not openjarvis_available():
            return None
        if self._oj_runtime is None:
            self._oj_runtime = OpenJarvisRuntime()
        return self._oj_runtime

    def build_agent_config(self) -> Config:
        cfg = load_config()
        cfg.provider = str(self.settings.get("provider") or "fake:demo")
        cfg.decider = str(self.settings.get("decider") or "local")
        cfg.stt = str(self.settings.get("stt") or "parakeet:v3")
        cfg.stt_language = str(self.settings.get("stt_language") or "en")
        cfg.confirmations = bool(self.settings.get("confirmations", True))
        cfg.max_turns = int(self.settings.get("max_turns") or 15)
        cfg.fps = float(self.settings.get("fps") or 2.0)
        cfg.max_edge = int(self.settings.get("max_edge") or 1280)
        cfg.display = int(self.settings.get("display") or 0)
        cfg.exclude_bundle_ids = list(self.settings.get("excluded_apps") or [])
        if self.settings.get("nvidia_url"):
            cfg.base_urls["nvidia"] = str(self.settings["nvidia_url"])
        if self.settings.get("openai_compatible_url"):
            cfg.base_urls["openai-compatible"] = str(self.settings["openai_compatible_url"])
        if self.settings.get("ollama_url"):
            cfg.base_urls["ollama"] = str(self.settings["ollama_url"])
        if self.settings.get("lmstudio_url"):
            cfg.base_urls["lmstudio"] = str(self.settings["lmstudio_url"])
        return cfg

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        if not self.clients:
            return
        payload = json.dumps({"type": event_type, "ts": time.time(), "data": data})
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def current_state(self) -> dict[str, Any]:
        win = active_window_info()
        provider = str(self.settings.get("provider") or "fake:demo")
        vendor, _ = split_spec(provider)
        return {
            "status": self.status,
            "mode": self.settings.get("mode", "dry-run"),
            "provider": provider,
            "is_demo": vendor == "fake",
            "decider": self.settings.get("decider", "local"),
            "stt": self.settings.get("stt", "parakeet:v3"),
            "tts_enabled": bool(self.settings.get("tts_enabled", False)),
            "mic_active": self._mic_recording,
            "screen_sharing": self._capturer is not None,
            "active_task_id": self.active_task_id,
            "active_task_text": self.active_task_text,
            "active_window": win.to_dict(),
            "key_status": self._key_presence_map(),
            "openjarvis_enabled": bool(self.settings.get("openjarvis_enabled", True)),
            "execution_mode": str(self.settings.get("execution_mode") or DEFAULT_EXECUTION_MODE),
            "openjarvis_agent": str(self.settings.get("openjarvis_agent") or "openjarvis:orchestrator"),
            "agent_profile": str(self.settings.get("agent_profile") or DEFAULT_EXECUTION_MODE),
        }

    def _key_presence_map(self) -> dict[str, bool]:
        from .providers.nvidia import resolve_nvidia_keys

        out: dict[str, bool] = {}
        for vendor, env_names in DEFAULT_KEY_ENVS.items():
            out[vendor] = any(bool(os.environ.get(name, "").strip()) for name in env_names)
        if not out.get("nvidia"):
            out["nvidia"] = bool(resolve_nvidia_keys())
        return out

    async def _set_status(self, status: str) -> None:
        self.status = status
        await self.broadcast("state", self.current_state())

    def _ensure_capturer(self, cfg: Config) -> tuple[SessionClock, FrameRing, Capturer]:
        if self._capturer is not None and self._ring is not None and self._clock is not None:
            return self._clock, self._ring, self._capturer
        clock = SessionClock()
        ring = FrameRing()
        backend = make_backend("auto", cfg.exclude_bundle_ids)
        display = pick_display(cfg.display)
        capturer = Capturer(
            backend,
            display,
            clock,
            ring,
            fps=cfg.fps,
            max_edge=cfg.max_edge,
            jpeg_quality=cfg.jpeg_quality,
            gate=ChangeGate(cfg.change_threshold, cfg.heartbeat_s),
        ).start()
        self._clock = clock
        self._ring = ring
        self._capturer = capturer
        return clock, ring, capturer

    def _restart_capturer(self, cfg: Config) -> None:
        if self._capturer is not None:
            try:
                self._capturer.stop()
            except Exception:
                pass
            self._capturer = None
            self._ring = None
            self._clock = None
        self._ensure_capturer(cfg)

    async def observe(self, include_image: bool = True) -> dict[str, Any]:
        cfg = self.build_agent_config()
        _, ring, _ = self._ensure_capturer(cfg)
        frame = await ring.wait_first(timeout=3.0)
        win, elems, _ = await asyncio.to_thread(inspect_foreground_elements, 60, 7)
        pw_count = sum(1 for el in elems if el.is_password)
        excluded = {a.strip().lower() for a in cfg.exclude_bundle_ids}
        proc_l = win.process_name.lower()
        stem_l = proc_l[:-4] if proc_l.endswith(".exe") else proc_l
        is_excluded = bool(proc_l and (proc_l in excluded or stem_l in excluded))
        safe_elems = [] if is_excluded else [el.to_dict() for el in elems]
        return {
            "active_window": win.to_dict(),
            "excluded": is_excluded,
            "elements": safe_elems,
            "redacted_password_count": pw_count,
            "frame_b64": frame.b64() if (include_image and frame is not None) else None,
            "width": frame.width if frame is not None else 0,
            "height": frame.height if frame is not None else 0,
            "displays": [asdict(d) for d in list_displays()],
        }

    async def start_task(self, text: str, mode: str | None = None) -> dict[str, Any]:
        cleaned = text.strip()
        if not cleaned:
            return {"ok": False, "error": "empty command"}
        if mode and mode in MODES:
            self.settings["mode"] = mode
            save_desktop_settings(self.settings)

        async with self._lock:
            if self._task_handle is not None and not self._task_handle.done():
                await self.stop_task("replaced by new user task")
            task_id = uuid.uuid4().hex[:12]
            self.active_task_id = task_id
            self.active_task_text = cleaned
            self._killswitch = KillSwitch()
            self._task_handle = asyncio.create_task(self._execute_task(task_id, cleaned))
            return {"ok": True, "task_id": task_id}

    async def _execute_task(self, task_id: str, text: str) -> None:
        started_t = time.monotonic()
        mode = str(self.settings.get("mode") or "dry-run")
        cfg = self.build_agent_config()
        steps_count = 0
        self._sync_inference_policy()
        exec_mode = normalize_execution_mode(
            self.settings.get("execution_mode") or self.settings.get("agent_profile"),
            openjarvis_enabled=bool(self.settings.get("openjarvis_enabled", True)),
        )
        oj_enabled = bool(self.settings.get("openjarvis_enabled", True))
        oj_agent = str(self.settings.get("openjarvis_agent") or "openjarvis:orchestrator")
        active_profile = str(self.settings.get("agent_profile") or exec_mode)
        active_engine = "local" if exec_mode == "local" else ("openjarvis" if exec_mode == "openjarvis" else "hybrid")
        await self._set_status("planning")
        await self.broadcast("task.started", {"task_id": task_id, "text": text, "mode": mode, "execution_mode": exec_mode})

        async def emit_event(kind: str, payload: dict[str, Any]) -> None:
            nonlocal steps_count
            if kind == "action.event":
                steps_count += 1
            await self.broadcast(kind, {"task_id": task_id, **payload})

        async def confirm_cb(cmd: Command, verdict) -> bool:
            cid = uuid.uuid4().hex[:10]
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            self._pending_confirms[cid] = fut
            win = active_window_info()
            await self._set_status("confirming")
            await self.broadcast(
                "confirm.request",
                {
                    "confirm_id": cid,
                    "task_id": task_id,
                    "reason": f"{describe_command(cmd)}: {verdict.reason}",
                    "target_app": win.process_name or win.title or "Unknown",
                },
            )
            try:
                approved = await asyncio.wait_for(fut, timeout=120.0)
            except TimeoutError:
                approved = False
            finally:
                self._pending_confirms.pop(cid, None)
                if not self._killswitch.stopped:
                    await self._set_status("executing")
            return approved

        def _on_kill() -> None:
            self._tts.stop()
            if self._executor is not None:
                self._executor.release_all()
            if self._task_handle is not None and not self._task_handle.done():
                loop.call_soon_threadsafe(self._task_handle.cancel)

        try:
            loop = asyncio.get_running_loop()
            clock, ring, _ = self._ensure_capturer(cfg)
            decider = get_decider("local" if exec_mode == "local" else cfg.decider, cfg)
            live = mode in ("drive", "background")
            backend = make_input_backend(live=live)
            executor = ObservableExecutor(
                backend,
                clock,
                self._killswitch,
                live=live,
                emit_cb=emit_event,
                background_uia=(mode == "background"),
            )
            self._executor = executor
            gate = SafetyGate(
                decider=decider,
                live=live,
                confirm=confirm_cb,
                confirmations=cfg.confirmations,
                fast_path=cfg.risk_fast_path,
                platform="windows",
            )

            def _emit_async(kind: str, payload: dict[str, Any]) -> None:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(lambda: asyncio.create_task(self.broadcast(kind, payload)))

            if live and self._interrupt_monitor is None:
                try:
                    self._interrupt_monitor = UserInputMonitor(self._killswitch, on_kill=_on_kill)
                    self._interrupt_monitor.start()
                except Exception:
                    self._interrupt_monitor = None
            elif self._interrupt_monitor is not None:
                self._interrupt_monitor.killswitch = self._killswitch

            # Step 1: LOCAL & HYBRID local deterministic path (strict zero-inference scope)
            if exec_mode in ("local", "hybrid"):
                with inference_scope(
                    execution_mode=exec_mode,
                    openjarvis_enabled=oj_enabled,
                    caller_kind="local_fastpath",
                    task_id=task_id,
                ):
                    from .action_protocol import UnifiedActionPipeline
                    from .local_engine import WorkflowRunner, parse_local_plan
                    from .skills_system import SkillManager, record_recent_command

                    _data_dir = get_data_dir
                    sm = SkillManager(data_dir=_data_dir())
                    local_plan = parse_local_plan(
                        text,
                        task_id=task_id,
                        data_dir=_data_dir(),
                        skill_manager=sm,
                    )
                    if local_plan.kind == "disabled_skill":
                        summary = local_plan.message or "The required skill is disabled in Skills Manager."
                        await self.broadcast("plan.step", {"task_id": task_id, "text": f"[SKILL] {summary}", "is_error": True})
                        await self.broadcast("assistant.say", {"task_id": task_id, "text": summary, "final": True})
                        entry = {
                            "task_id": task_id,
                            "text": text,
                            "mode": mode,
                            "provider": "local:none",
                            "execution_mode": exec_mode,
                            "agent_profile": active_profile,
                            "engine": "local",
                            "status": "disabled_skill",
                            "summary": redact(summary),
                            "turns": 0,
                            "commands": 0,
                            "duration_s": round(time.monotonic() - started_t, 2),
                            "timestamp": time.time(),
                        }
                        self.history = append_history(entry)
                        await self.broadcast("task.finished", {"ok": False, **entry})
                        await self.broadcast("history.update", {"items": self.history})
                        return

                    if local_plan.kind == "info":
                        summary = local_plan.message
                        await self.broadcast("plan.step", {"task_id": task_id, "text": f"[local] {summary}"})
                        await self.broadcast("assistant.say", {"task_id": task_id, "text": summary, "final": True})
                        entry = {
                            "task_id": task_id,
                            "text": text,
                            "mode": mode,
                            "provider": "local:none",
                            "execution_mode": exec_mode,
                            "agent_profile": active_profile,
                            "engine": "local",
                            "status": "done",
                            "summary": redact(summary),
                            "turns": 1,
                            "commands": 0,
                            "duration_s": round(time.monotonic() - started_t, 2),
                            "timestamp": time.time(),
                        }
                        self.history = append_history(entry)
                        await self.broadcast("task.finished", {"ok": True, **entry})
                        await self.broadcast("history.update", {"items": self.history})
                        return

                    if local_plan.kind == "actions":
                        await self._set_status("executing")
                        if local_plan.matched_skills:
                            await self.broadcast(
                                "plan.step",
                                {
                                    "task_id": task_id,
                                    "text": f"[LOCAL] Skill activated: {', '.join(local_plan.matched_skills)}",
                                },
                            )
                        pipeline = UnifiedActionPipeline(
                            gate=gate,
                            executor=executor,
                            bridge=self,
                            ring=ring,
                            killswitch=self._killswitch,
                            confirm_cb=confirm_cb,
                            emit_cb=emit_event,
                            data_dir=_data_dir(),
                        )
                        runner = WorkflowRunner(pipeline, engine_label="local")

                        async def _on_wf_step(step_dict: dict[str, Any]) -> None:
                            is_err = not bool(step_dict.get("ok"))
                            await self.broadcast(
                                "plan.step",
                                {
                                    "task_id": task_id,
                                    "text": f"[LOCAL] Step {int(step_dict['step_index']) + 1}/{len(local_plan.actions)} ({step_dict.get('capability', '')}): {step_dict['output']}",
                                    "is_error": is_err,
                                },
                            )

                        wf_state = await runner.run(local_plan.actions, workflow_id=task_id, emit_step=_on_wf_step)
                        ok = wf_state.status == "completed"
                        final_status = "done" if ok else ("stopped" if wf_state.status == "cancelled" else wf_state.status)
                        summary = wf_state.summary or f"Local workflow {wf_state.status}"
                        record_recent_command(text, data_dir=_data_dir(), ok=ok)
                        for sk_id in (local_plan.matched_skills or ["local"]):
                            sm.record_execution(
                                skill_id=sk_id,
                                capability_id=local_plan.actions[-1].capability if local_plan.actions else "local",
                                command_text=text,
                                ok=ok,
                                status=wf_state.status,
                            )
                        if summary:
                            await self.broadcast("assistant.say", {"task_id": task_id, "text": summary, "final": True})
                            self._tts.speak(summary)
                        entry = {
                            "task_id": task_id,
                            "text": text,
                            "mode": mode,
                            "provider": "local:none",
                            "execution_mode": exec_mode,
                            "agent_profile": active_profile,
                            "engine": "local",
                            "skills": list(local_plan.matched_skills),
                            "status": final_status,
                            "summary": redact(summary),
                            "turns": wf_state.completed_steps,
                            "commands": wf_state.completed_steps,
                            "workflow_state": wf_state.to_dict(),
                            "duration_s": round(time.monotonic() - started_t, 2),
                            "timestamp": time.time(),
                        }
                        self.history = append_history(entry)
                        await self.broadcast("task.finished", {"ok": ok, **entry})
                        await self.broadcast("history.update", {"items": self.history})
                        return

                    if exec_mode == "local" or local_plan.kind == "ambiguous":
                        summary = local_plan.message or "Command is not supported in Local mode."
                        if local_plan.suggestions and local_plan.kind == "unsupported":
                            summary += "\nDid you mean: " + " | ".join(local_plan.suggestions[:4])
                        await self.broadcast(
                            "plan.step",
                            {"task_id": task_id, "text": f"[LOCAL] {summary}", "is_error": (local_plan.kind == "unsupported")},
                        )
                        await self.broadcast(
                            "assistant.say",
                            {"task_id": task_id, "text": summary, "suggestions": list(local_plan.suggestions), "final": True},
                        )
                        entry = {
                            "task_id": task_id,
                            "text": text,
                            "mode": mode,
                            "provider": "local:none",
                            "execution_mode": exec_mode,
                            "agent_profile": active_profile,
                            "engine": "local",
                            "suggestions": list(local_plan.suggestions),
                            "status": "clarification_needed" if local_plan.kind == "ambiguous" else "unsupported",
                            "summary": redact(summary),
                            "turns": 1,
                            "commands": 0,
                            "duration_s": round(time.monotonic() - started_t, 2),
                            "timestamp": time.time(),
                        }
                        self.history = append_history(entry)
                        await self.broadcast("task.finished", {"ok": False, **entry})
                        await self.broadcast("history.update", {"items": self.history})
                        return

            # Step 2: Reasoning path in HYBRID / OPENJARVIS — strictly requires OpenJarvis enabled (zero hidden default-agent fallback)
            oj_runtime = self._get_openjarvis_runtime() if oj_enabled else None
            if not oj_enabled or oj_runtime is None:
                summary = (
                    "OpenJarvis integration is disabled or unavailable; "
                    f"non-local AI inference blocked in {exec_mode.upper()} mode (no hidden default-agent fallback)."
                )
                await self.broadcast("plan.step", {"task_id": task_id, "text": f"[policy] {summary}", "is_error": True})
                await self.broadcast("assistant.say", {"task_id": task_id, "text": summary, "final": True})
                entry = {
                    "task_id": task_id,
                    "text": text,
                    "mode": mode,
                    "provider": "local:none",
                    "execution_mode": exec_mode,
                    "agent_profile": active_profile,
                    "engine": "policy",
                    "status": "blocked",
                    "summary": summary,
                    "turns": 0,
                    "commands": 0,
                    "duration_s": round(time.monotonic() - started_t, 2),
                    "timestamp": time.time(),
                }
                self.history = append_history(entry)
                await self.broadcast("task.finished", {"ok": False, **entry})
                await self.broadcast("history.update", {"items": self.history})
                return

            from .openjarvis_bridge.runtime import run_openjarvis_task

            with inference_scope(
                execution_mode=exec_mode,
                openjarvis_enabled=True,
                caller_kind="openjarvis",
                task_id=task_id,
            ):
                provider = get_provider(cfg.provider, cfg)
                await self._set_status("executing")
                if exec_mode == "hybrid":
                    await self.broadcast(
                        "plan.step",
                        {"task_id": task_id, "text": f"[hybrid] Delegating contextual request to {oj_agent}"},
                    )
                oj_res = await run_openjarvis_task(
                    runtime=oj_runtime,
                    bridge=self,
                    text=text,
                    task_id=task_id,
                    agent_profile=oj_agent,
                    mode=mode,
                    cfg=cfg,
                    provider=provider,
                    gate=gate,
                    executor=executor,
                    ring=ring,
                    killswitch=self._killswitch,
                    emit_async=_emit_async,
                    memory_enabled=bool(self.settings.get("openjarvis_memory_enabled", False)),
                    traces_enabled=bool(self.settings.get("openjarvis_traces_enabled", True)),
                )
            status_val = str(oj_res.get("status") or "done")
            ok = status_val == "done"
            summary = str(oj_res.get("summary") or f"Task ended with status: {status_val}")
            if ok and summary:
                self._tts.speak(summary)
                await self.broadcast("assistant.say", {"task_id": task_id, "text": summary, "final": True})
            entry = {
                "task_id": task_id,
                "text": text,
                "mode": mode,
                "provider": cfg.provider,
                "execution_mode": exec_mode,
                "agent_profile": oj_agent,
                "engine": "openjarvis",
                "status": status_val,
                "summary": redact(summary),
                "turns": int(oj_res.get("turns") or 1),
                "commands": int(oj_res.get("commands") or 0),
                "trace_id": oj_res.get("trace_id"),
                "duration_s": float(oj_res.get("duration_s") or round(time.monotonic() - started_t, 2)),
                "timestamp": time.time(),
            }
            self.history = append_history(entry)
            await self.broadcast("task.finished", {"ok": ok, **entry})
            await self.broadcast("history.update", {"items": self.history})
            return
        except asyncio.CancelledError:
            if self._executor is not None:
                self._executor.release_all()
            entry = {
                "task_id": task_id,
                "text": text,
                "mode": mode,
                "provider": "local:none" if active_engine == "local" else cfg.provider,
                "agent_profile": active_profile,
                "engine": active_engine,
                "status": "stopped",
                "summary": "Stopped by user",
                "turns": 0,
                "commands": steps_count,
                "duration_s": round(time.monotonic() - started_t, 2),
                "timestamp": time.time(),
            }
            self.history = append_history(entry)
            await self.broadcast("task.finished", {"ok": False, **entry})
            await self.broadcast("history.update", {"items": self.history})
        except Exception as exc:
            msg = error_text(exc)
            if self._executor is not None:
                self._executor.release_all()
            entry = {
                "task_id": task_id,
                "text": text,
                "mode": mode,
                "provider": "local:none" if active_engine == "local" else cfg.provider,
                "agent_profile": active_profile,
                "engine": active_engine,
                "status": "error",
                "summary": msg,
                "turns": 0,
                "commands": steps_count,
                "duration_s": round(time.monotonic() - started_t, 2),
                "timestamp": time.time(),
            }
            self.history = append_history(entry)
            await self.broadcast("task.finished", {"ok": False, "error": msg, **entry})
            await self.broadcast("history.update", {"items": self.history})
        finally:
            self.active_task_id = None
            self.active_task_text = ""
            await self._set_status("idle")

    async def stop_task(self, reason: str = "stopped by user") -> dict[str, Any]:
        self._killswitch.trigger(reason)
        self._tts.stop()
        for cid, fut in list(self._pending_confirms.items()):
            if not fut.done():
                fut.set_result(False)
        if self._executor is not None:
            self._executor.release_all()
        if self._task_handle is not None and not self._task_handle.done():
            self._task_handle.cancel()
            try:
                await asyncio.wait_for(self._task_handle, timeout=2.0)
            except (asyncio.CancelledError, TimeoutError):
                pass
        await self._set_status("idle")
        return {"ok": True, "reason": reason}

    def resolve_confirm(self, confirm_id: str, approved: bool) -> bool:
        fut = self._pending_confirms.get(confirm_id)
        if fut is not None and not fut.done():
            fut.set_result(bool(approved))
            return True
        return False

    async def start_ptt(self) -> dict[str, Any]:
        if self._mic_recording:
            return {"ok": True, "already": True}
        try:
            import sounddevice as sd
        except Exception as exc:
            msg = f"microphone backend unavailable: {exc}"
            await self.broadcast("error", {"message": msg})
            return {"ok": False, "error": msg}

        try:
            dev_idx, dev_name = select_input_device(sd)
        except Exception as exc:
            msg = f"microphone enumeration failed: {exc}"
            await self.broadcast("error", {"message": msg})
            return {"ok": False, "error": msg}

        if dev_idx is None:
            msg = "No physical input microphone detected (virtual/loopback devices excluded)."
            await self.broadcast("error", {"message": msg})
            return {"ok": False, "error": msg}

        self._mic_chunks = []
        self._mic_recording = True
        self._ptt_stopping = False
        loop = asyncio.get_running_loop()

        def open_stream_with_rate(target_rate: int):
            vad = PttSilenceDetector(rate=target_rate, trailing_silence_s=1.4)
            self._mic_vad = vad
            self._mic_rate = target_rate
            blocksize = max(160, int(target_rate * 0.03))

            def callback(indata, frames, time_info, status):
                if not self._mic_recording:
                    return
                chunk = bytes(indata)
                self._mic_chunks.append(chunk)
                if vad.feed(chunk) and not self._ptt_stopping:
                    self._ptt_stopping = True
                    loop.call_soon_threadsafe(
                        lambda: asyncio.create_task(self.stop_ptt_and_transcribe(auto_run=True))
                    )

            stream = sd.RawInputStream(
                samplerate=target_rate,
                channels=1,
                dtype="int16",
                blocksize=blocksize,
                device=dev_idx,
                callback=callback,
            )
            stream.start()
            return stream

        try:
            try:
                stream = open_stream_with_rate(16000)
            except Exception:
                dev_info = sd.query_devices(dev_idx)
                native_rate = int(dev_info.get("default_samplerate") or 44100)
                stream = open_stream_with_rate(native_rate)
            self._mic_stream = stream
            await self._set_status("listening")
            return {"ok": True, "device": dev_name, "samplerate": self._mic_rate}
        except Exception as exc:
            self._mic_recording = False
            self._mic_vad = None
            msg = f"microphone error ({dev_name or dev_idx}): {exc}"
            await self.broadcast("error", {"message": msg})
            return {"ok": False, "error": msg}

    async def stop_ptt_and_transcribe(self, auto_run: bool = True) -> dict[str, Any]:
        async with self._ptt_lock:
            if not self._mic_recording and not self._mic_chunks and self._mic_stream is None:
                return {"ok": True, "text": "", "already_stopped": True}
            self._mic_recording = False
            self._ptt_stopping = False
            if self._mic_stream is not None:
                try:
                    self._mic_stream.stop()
                    self._mic_stream.close()
                except Exception:
                    pass
                self._mic_stream = None
            pcm = b"".join(self._mic_chunks)
            self._mic_chunks = []
            vad = self._mic_vad
            self._mic_vad = None
            if vad is not None and not vad.speech_started and len(pcm) >= self._mic_rate * 2 * 0.15:
                # Even if VAD never tripped threshold (very soft mic), still pass audio to STT
                pass
            return await self.transcribe_pcm(pcm, self._mic_rate, auto_run=auto_run)

    async def transcribe_pcm(self, pcm: bytes, rate: int = 16000, auto_run: bool = True) -> dict[str, Any]:
        await self._set_status("idle")
        if len(pcm) < rate * 2 * 0.15:
            msg = "No speech captured — microphone recorded silence."
            await self.broadcast("error", {"message": msg})
            return {"ok": True, "text": "", "silence": True}
        cfg = self.build_agent_config()
        try:
            stt = make_stt(cfg.stt, cfg)
            pcm_16k = resample(pcm, rate, 16000) if rate != 16000 else pcm
            raw_text = await stt.transcribe(pcm_16k, 16000)
            text = clean_transcript(raw_text)
        except (MissingSTTKey, SpeechOff, local_speech.LocalSpeechError) as exc:
            await self.broadcast("error", {"message": str(exc)})
            return {"ok": False, "error": str(exc)}
        except Exception as exc:
            msg = error_text(exc)
            await self.broadcast("error", {"message": msg})
            return {"ok": False, "error": msg}

        await self.broadcast("speech.final", {"text": text})
        if not text:
            msg = "No speech recognized — speak louder or check Settings > Voice."
            await self.broadcast("error", {"message": msg})
            return {"ok": True, "text": "", "silence": True}
        if is_stop(text):
            await self.stop_task("voice stop command")
            return {"ok": True, "text": text, "stopped": True}
        if auto_run:
            await self.start_task(text)
        return {"ok": True, "text": text}

    async def test_provider(self, provider_spec: str | None = None) -> dict[str, Any]:
        cfg = self.build_agent_config()
        spec = provider_spec or cfg.provider
        t0 = time.monotonic()
        exec_mode = str(self.settings.get("execution_mode") or DEFAULT_EXECUTION_MODE)
        oj_enabled = bool(self.settings.get("openjarvis_enabled", True))
        try:
            with inference_scope(
                execution_mode=exec_mode,
                openjarvis_enabled=oj_enabled,
                caller_kind="provider_test",
            ):
                prov = get_provider(spec, cfg)
                from .providers.base import Message

                chunks: list[str] = []
                async for delta in prov.stream(
                    [Message(role="user", content="Reply with OK.")],
                    max_tokens=16,
                ):
                    chunks.append(delta)
            latency_ms = int((time.monotonic() - t0) * 1000)
            return {
                "ok": True,
                "provider": spec,
                "supports_vision": bool(getattr(prov, "supports_images", False)),
                "latency_ms": latency_ms,
                "reply_preview": "".join(chunks).strip()[:80],
            }
        except InferenceBlockedError as exc:
            return {
                "ok": False,
                "provider": spec,
                "blocked": True,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": str(exc),
            }
        except Exception as exc:
            return {
                "ok": False,
                "provider": spec,
                "latency_ms": int((time.monotonic() - t0) * 1000),
                "error": error_text(exc),
            }

    async def doctor(self) -> dict[str, Any]:
        cfg = self.build_agent_config()
        displays = [asdict(d) for d in list_displays()]
        mics: list[str] = []
        try:
            import sounddevice as sd

            for dev in sd.query_devices():
                if dev.get("max_input_channels", 0) > 0:
                    mics.append(str(dev.get("name")))
        except Exception:
            pass
        from .browser_support import discover_browsers

        win = active_window_info()
        local_stt_problem = local_speech.problem(cfg.stt) if local_speech.is_local(cfg.stt) else None
        try:
            from .openjarvis_bridge import get_openjarvis_status

            oj_status = get_openjarvis_status(self.settings)
        except Exception as exc:
            oj_status = {"available": False, "enabled": False, "error": error_text(exc), "agents": []}
        return {
            "ok": True,
            "windows_version": platform.platform(),
            "python_version": platform.python_version(),
            "agent_version": __version__,
            "displays": displays,
            "microphones": mics[:10],
            "uia_available": sys.platform == "win32",
            "active_window": win.to_dict(),
            "provider": cfg.provider,
            "decider": cfg.decider,
            "stt": cfg.stt,
            "local_stt_problem": local_stt_problem,
            "keys_configured": self._key_presence_map(),
            "openjarvis": oj_status,
            "browsers": discover_browsers(),
            "inference_policy": get_inference_stats(),
        }

    def close(self) -> None:
        clear_app_inference_policy()
        if getattr(self, "_oj_runtime", None) is not None:
            try:
                self._oj_runtime.close()
            except Exception:
                pass
            self._oj_runtime = None
        self._tts.close()
        self._mic_recording = False
        if self._mic_stream is not None:
            try:
                self._mic_stream.stop()
                self._mic_stream.close()
            except Exception:
                pass
            self._mic_stream = None
        if self._capturer is not None:
            try:
                self._capturer.stop()
            except Exception:
                pass
        if self._interrupt_monitor is not None and hasattr(self._interrupt_monitor, "stop"):
            try:
                self._interrupt_monitor.stop()
            except Exception:
                pass


def create_desktop_app(token: str) -> tuple[Starlette, DesktopBridge]:
    bridge = DesktopBridge(token)

    def _authorized(req_headers, query_params) -> bool:
        auth = req_headers.get("authorization", "")
        if auth.startswith("Bearer "):
            candidate = auth[7:]
            if hmac.compare_digest(candidate, token):
                return True
        qtok = query_params.get("token", "")
        if qtok and hmac.compare_digest(qtok, token):
            return True
        return False

    def unauthorized() -> JSONResponse:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    async def health(request: Request) -> JSONResponse:
        return JSONResponse(
            {
                "ok": True,
                "version": __version__,
                "python": platform.python_version(),
                "platform": sys.platform,
                "pid": os.getpid(),
                "uptime_s": round(time.monotonic() - bridge.started_at, 1),
            }
        )

    async def get_state(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        return JSONResponse(bridge.current_state())

    async def get_catalog(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        providers = [
            p for p in PROVIDER_CATALOG
            if not (sys.platform == "win32" and p.get("vendor") == "chatgpt")
        ]
        try:
            from .openjarvis_bridge.runtime import available_openjarvis_agents

            agents = available_openjarvis_agents()
        except Exception:
            agents = [{"id": "skydive", "label": "Default Skydive Agent", "backend": "skydive", "supports_tools": True}]
        return JSONResponse({"providers": providers, "modes": list(MODES), "agents": agents})

    async def get_settings(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        return JSONResponse({"settings": bridge.settings, "keys_configured": bridge._key_presence_map()})

    async def update_settings(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        prev_excluded = list(bridge.settings.get("excluded_apps") or [])
        merged = {**bridge.settings, **body}
        # Keep execution_mode, openjarvis_agent, and legacy agent_profile synchronized
        if "execution_mode" not in body and "agent_profile" in body:
            ap = str(body.get("agent_profile") or "").strip().lower()
            if ap == "local":
                merged["execution_mode"] = "local"
            elif ap.startswith("openjarvis:"):
                merged["execution_mode"] = "openjarvis"
                merged["openjarvis_agent"] = str(body["agent_profile"])
            elif ap == "hybrid":
                merged["execution_mode"] = "hybrid"
        bridge.settings = save_desktop_settings(merged)
        bridge._sync_inference_policy()
        bridge._tts.enabled = bool(bridge.settings.get("tts_enabled", False))
        if list(bridge.settings.get("excluded_apps") or []) != prev_excluded and bridge._capturer is not None:
            bridge._restart_capturer(bridge.build_agent_config())
        await bridge.broadcast("state", bridge.current_state())
        return JSONResponse({"ok": True, "settings": bridge.settings})

    async def apply_secrets(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        secrets_map = body.get("secrets", {})
        if not isinstance(secrets_map, dict):
            return JSONResponse({"error": "invalid secrets payload"}, status_code=400)
        allowed_envs = {env for envs in DEFAULT_KEY_ENVS.values() for env in envs}
        for env_name, val in secrets_map.items():
            if env_name not in allowed_envs:
                continue
            cleaned_val = str(val).strip().strip("\"'").strip() if val is not None else ""
            if cleaned_val:
                os.environ[env_name] = cleaned_val
            else:
                os.environ.pop(env_name, None)
        await bridge.broadcast("state", bridge.current_state())
        return JSONResponse({"ok": True, "keys_configured": bridge._key_presence_map()})

    async def provider_test(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        res = await bridge.test_provider(body.get("provider"))
        return JSONResponse(res)

    async def doctor_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        return JSONResponse(await bridge.doctor())

    async def observe_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        inc = request.query_params.get("image", "1") != "0"
        return JSONResponse(await bridge.observe(include_image=inc))

    async def history_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        return JSONResponse({"items": bridge.history})

    async def run_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        res = await bridge.start_task(str(body.get("text", "")), body.get("mode"))
        return JSONResponse(res)

    async def stop_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        res = await bridge.stop_task(str(body.get("reason", "stopped by user")))
        return JSONResponse(res)

    async def transcribe_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        b64 = str(body.get("wav_b64") or "")
        if not b64:
            return JSONResponse({"ok": False, "error": "missing wav_b64"}, status_code=400)
        import tempfile

        raw = base64.b64decode(b64)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tf.write(raw)
            tmp_path = Path(tf.name)
        try:
            pcm, rate = read_wav(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        res = await bridge.transcribe_pcm(pcm, rate, auto_run=bool(body.get("auto_run", False)))
        return JSONResponse(res)

    async def voice_models_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        runtime = local_speech.runtime_available()
        py_ok = local_speech.python_supported()
        models = {
            spec: {
                "ready": py_ok and runtime and local_speech.installed(spec),
                "size_mb": round(sum(sz for _, sz, _ in m.files.values()) / (1024 * 1024), 1),
            }
            for spec, m in local_speech.MODELS.items()
        }
        return JSONResponse({"ok": True, "python_supported": py_ok, "runtime_available": runtime, "models": models})

    async def voice_model_install_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        spec = str(body.get("model") or "").strip()
        if spec not in local_speech.MODELS:
            return JSONResponse({"ok": False, "error": f"unknown local speech model {spec!r}"}, status_code=400)
        if not local_speech.python_supported():
            return JSONResponse({"ok": False, "error": local_speech.UNSUPPORTED}, status_code=400)
        if not local_speech.runtime_available():
            return JSONResponse({"ok": False, "error": local_speech.NO_RUNTIME}, status_code=400)
        try:
            folder = await asyncio.to_thread(local_speech.install, spec)
            return JSONResponse({"ok": True, "model": spec, "folder": str(folder)})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": error_text(exc)}, status_code=500)

    async def oj_status_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        try:
            from .openjarvis_bridge import get_openjarvis_status

            return JSONResponse({"ok": True, **get_openjarvis_status(bridge.settings)})
        except Exception as exc:
            return JSONResponse({"ok": False, "available": False, "error": error_text(exc)})

    async def oj_traces_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        rt = bridge._get_openjarvis_runtime()
        if rt is None:
            return JSONResponse({"ok": False, "items": [], "error": "OpenJarvis is disabled or unavailable"})
        limit = int(request.query_params.get("limit", "20"))
        return JSONResponse({"ok": True, "items": rt.list_recent_traces(limit=limit)})

    async def oj_memory_list_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        rt = bridge._get_openjarvis_runtime()
        if rt is None or not bridge.settings.get("openjarvis_memory_enabled", False):
            return JSONResponse({"ok": True, "enabled": False, "items": [], "count": 0})
        mem = rt.get_memory()
        q = request.query_params.get("q", "").strip()
        if q:
            hits = mem.retrieve(q, top_k=10)
            items = [{"content": h.content, "source": h.source, "score": h.score, "metadata": h.metadata} for h in hits]
        else:
            items = mem.list_recent(limit=20)
        return JSONResponse({"ok": True, "enabled": True, "items": items, "count": mem.count()})

    async def oj_memory_ingest_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        if not bridge.settings.get("openjarvis_memory_enabled", False):
            return JSONResponse({"ok": False, "error": "Enable OpenJarvis memory in Settings first."}, status_code=400)
        rt = bridge._get_openjarvis_runtime()
        if rt is None:
            return JSONResponse({"ok": False, "error": "OpenJarvis is disabled or unavailable"}, status_code=400)
        body = await request.json()
        if not body.get("consent"):
            return JSONResponse({"ok": False, "error": "Explicit user consent is required."}, status_code=400)
        mem = rt.get_memory()
        try:
            if body.get("path"):
                res = mem.ingest_consented_path(str(body["path"]))
                return JSONResponse(res)
            text_val = str(body.get("text") or "").strip()
            if not text_val:
                return JSONResponse({"ok": False, "error": "Provide 'text' or 'path'."}, status_code=400)
            doc_id = mem.store(text_val, source=str(body.get("source") or "user"))
            return JSONResponse({"ok": True, "doc_id": doc_id, "count": mem.count()})
        except Exception as exc:
            return JSONResponse({"ok": False, "error": error_text(exc)}, status_code=400)

    async def oj_memory_clear_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        rt = bridge._get_openjarvis_runtime()
        if rt is None:
            return JSONResponse({"ok": True, "count": 0})
        mem = rt.get_memory()
        mem.clear()
        return JSONResponse({"ok": True, "count": mem.count()})

    async def capabilities_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .capabilities import get_default_registry

        reg = get_default_registry()
        family = request.query_params.get("family", "").strip() or None
        caps = [c.to_public_dict() for c in reg.list_all(family=family)]
        return JSONResponse({"ok": True, "families": reg.families(), "capabilities": caps})

    async def skills_list_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .skills_system import SkillManager

        sm = SkillManager(data_dir=get_data_dir())
        return JSONResponse({"ok": True, "skills": sm.list_skills(), "history": sm.get_execution_history(limit=25)})

    async def skills_toggle_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        skill_id = str(body.get("skill_id") or "").strip()
        enabled = bool(body.get("enabled", True))
        from .skills_system import SkillManager

        sm = SkillManager(data_dir=get_data_dir())
        res = sm.set_enabled(skill_id, enabled)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def skills_install_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        source_path = str(body.get("source_path") or "").strip()
        trust_approved = bool(body.get("trust_approved", False))
        from .skills_system import SkillManager

        sm = SkillManager(data_dir=get_data_dir())
        res = sm.install_local_package(source_path, trust_approved=trust_approved)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def skills_remove_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        skill_id = str(body.get("skill_id") or "").strip()
        from .skills_system import SkillManager

        sm = SkillManager(data_dir=get_data_dir())
        res = sm.remove_custom_skill(skill_id)
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def workflows_list_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .skills_system import UserWorkflowStore

        store = UserWorkflowStore(data_dir=get_data_dir())
        return JSONResponse({"ok": True, "workflows": store.list_workflows()})

    async def workflows_save_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        from .skills_system import UserWorkflowStore

        store = UserWorkflowStore(data_dir=get_data_dir())
        res = store.save_workflow(
            name=str(body.get("name") or ""),
            steps=list(body.get("steps") or []),
            description=str(body.get("description") or ""),
        )
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    async def workflows_delete_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        from .skills_system import UserWorkflowStore

        store = UserWorkflowStore(data_dir=get_data_dir())
        res = store.delete_workflow(str(body.get("workflow_id") or ""))
        return JSONResponse(res, status_code=200 if res.get("ok") else 404)

    async def commands_suggest_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        q = str(request.query_params.get("q") or "")
        from .skills_system import build_command_suggestions

        return JSONResponse({"ok": True, **build_command_suggestions(q, data_dir=get_data_dir())})

    async def capabilities_inventory_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .capabilities.inventory import build_capability_inventory

        return JSONResponse({"ok": True, **build_capability_inventory()})

    async def voice_voices_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .audio.tts import voice_pipeline_architecture

        return JSONResponse({"ok": True, **voice_pipeline_architecture()})

    async def voice_speak_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        body = await request.json()
        text_val = str(body.get("text") or "").strip()
        if not text_val:
            return JSONResponse({"ok": False, "error": "text is required"}, status_code=400)
        was_enabled = bridge._tts.enabled
        bridge._tts.enabled = True
        spoken = bridge._tts.speak(text_val)
        return JSONResponse({"ok": spoken, "speaking": bridge._tts.is_speaking, "was_enabled": was_enabled})

    async def voice_stop_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        bridge._tts.stop()
        return JSONResponse({"ok": True, "speaking": bridge._tts.is_speaking})

    async def browser_session_ep(request: Request) -> JSONResponse:
        if not _authorized(request.headers, request.query_params):
            return unauthorized()
        from .browser_session import get_browser_session_manager

        port = int(request.query_params.get("port") or "0") or None
        return JSONResponse({"ok": True, **get_browser_session_manager().status(explicit_port=port)})

    async def ws_endpoint(ws: WebSocket) -> None:
        if not _authorized(ws.headers, ws.query_params):
            await ws.close(code=4401)
            return
        await ws.accept()
        bridge.clients.add(ws)
        await ws.send_text(json.dumps({"type": "state", "ts": time.time(), "data": bridge.current_state()}))
        await ws.send_text(json.dumps({"type": "history.update", "ts": time.time(), "data": {"items": bridge.history}}))
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                kind = msg.get("type")
                data = msg.get("data") or {}
                if kind == "run_task":
                    await bridge.start_task(str(data.get("text", "")), data.get("mode"))
                elif kind == "stop":
                    await bridge.stop_task(str(data.get("reason", "stopped by user")))
                elif kind == "confirm.reply":
                    bridge.resolve_confirm(str(data.get("confirm_id", "")), bool(data.get("approved", False)))
                elif kind == "set_mode":
                    mode = str(data.get("mode", "dry-run"))
                    if mode in MODES:
                        bridge.settings["mode"] = mode
                        save_desktop_settings(bridge.settings)
                        await bridge.broadcast("state", bridge.current_state())
                elif kind == "observe":
                    obs = await bridge.observe(include_image=bool(data.get("include_image", True)))
                    await ws.send_text(json.dumps({"type": "observation.update", "ts": time.time(), "data": obs}))
                elif kind == "ptt.start":
                    await bridge.start_ptt()
                elif kind == "ptt.stop":
                    await bridge.stop_ptt_and_transcribe(auto_run=bool(data.get("auto_run", True)))
        except WebSocketDisconnect:
            pass
        finally:
            bridge.clients.discard(ws)

    routes = [
        Route("/v1/health", health, methods=["GET"]),
        Route("/v1/state", get_state, methods=["GET"]),
        Route("/v1/providers/catalog", get_catalog, methods=["GET"]),
        Route("/v1/settings", get_settings, methods=["GET"]),
        Route("/v1/settings", update_settings, methods=["POST"]),
        Route("/v1/secrets/apply", apply_secrets, methods=["POST"]),
        Route("/v1/provider/test", provider_test, methods=["POST"]),
        Route("/v1/doctor", doctor_ep, methods=["GET"]),
        Route("/v1/observe", observe_ep, methods=["GET"]),
        Route("/v1/history", history_ep, methods=["GET"]),
        Route("/v1/run", run_ep, methods=["POST"]),
        Route("/v1/stop", stop_ep, methods=["POST"]),
        Route("/v1/voice/transcribe", transcribe_ep, methods=["POST"]),
        Route("/v1/voice/models", voice_models_ep, methods=["GET"]),
        Route("/v1/voice/models/install", voice_model_install_ep, methods=["POST"]),
        Route("/v1/openjarvis/status", oj_status_ep, methods=["GET"]),
        Route("/v1/openjarvis/traces", oj_traces_ep, methods=["GET"]),
        Route("/v1/openjarvis/memory", oj_memory_list_ep, methods=["GET"]),
        Route("/v1/openjarvis/memory/ingest", oj_memory_ingest_ep, methods=["POST"]),
        Route("/v1/openjarvis/memory/clear", oj_memory_clear_ep, methods=["POST"]),
        Route("/v1/capabilities", capabilities_ep, methods=["GET"]),
        Route("/v1/capabilities/inventory", capabilities_inventory_ep, methods=["GET"]),
        Route("/v1/skills", skills_list_ep, methods=["GET"]),
        Route("/v1/skills/toggle", skills_toggle_ep, methods=["POST"]),
        Route("/v1/skills/install", skills_install_ep, methods=["POST"]),
        Route("/v1/skills/remove", skills_remove_ep, methods=["POST"]),
        Route("/v1/workflows", workflows_list_ep, methods=["GET"]),
        Route("/v1/workflows/save", workflows_save_ep, methods=["POST"]),
        Route("/v1/workflows/delete", workflows_delete_ep, methods=["POST"]),
        Route("/v1/commands/suggest", commands_suggest_ep, methods=["GET"]),
        Route("/v1/voice/voices", voice_voices_ep, methods=["GET"]),
        Route("/v1/voice/speak", voice_speak_ep, methods=["POST"]),
        Route("/v1/voice/stop", voice_stop_ep, methods=["POST"]),
        Route("/v1/browser/session", browser_session_ep, methods=["GET"]),
        WebSocketRoute("/v1/desktop/ws", ws_endpoint),
    ]
    app = Starlette(routes=routes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:1420", "http://tauri.localhost", "tauri://localhost", "https://tauri.localhost"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app, bridge


def run_desktop_bridge(host: str = "127.0.0.1", port: int = 8766, token: str | None = None) -> int:
    tok = token or os.environ.get("SKYDIVE_BRIDGE_TOKEN") or secrets.token_urlsafe(32)
    app, bridge = create_desktop_app(tok)
    print(f"skydive desktop bridge listening on http://{host}:{port}", flush=True)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        bridge.close()
    return 0

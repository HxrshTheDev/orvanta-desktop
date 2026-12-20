"""Unified typed action protocol and shared authorization/execution pipeline.

Both deterministic local commands and OpenJarvis agent tool calls MUST construct
a validated TypedAction and submit it through UnifiedActionPipeline so
SafetyGate, confirmations, KillSwitch, and timeouts authorize the exact typed
action and parameters uniformly.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .commands import MAX_TYPE_CHARS, Command, describe_command, parse_line, quote
from .open_links import link_error
from .redact import redact
from .safety.gate import SafetyGate, Verdict
from .safety.killswitch import KillSwitch

_BLOCKED_PATH_FRAGMENTS = (
    "\\windows\\system32",
    "\\windows\\syswow64",
    "\\program files",
    "\\.ssh",
    "\\.aws",
    "\\.gnupg",
    "\\.hermes",
    "\\appdata\\roaming\\skydive",
    "\\appdata\\local\\skydive",
)

_SENSITIVE_FILENAMES = frozenset({".env", ".netrc", ".npmrc", ".pypirc", "id_rsa", "id_ed25519"})
_SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12", ".kdbx")


def is_protected_fs_path(path: str | Path) -> bool:
    """Return True when *path* targets OS, credential, or Skydive internal storage."""
    resolved = Path(path).expanduser().resolve()
    norm = str(resolved).replace("/", "\\").lower()
    name = resolved.name.lower()
    if name in _SENSITIVE_FILENAMES or name.startswith(".env."):
        return True
    if name.endswith(_SENSITIVE_SUFFIXES):
        return True
    return any(frag in norm for frag in _BLOCKED_PATH_FRAGMENTS)


CAPABILITY_PERMISSIONS: dict[str, str] = {
    "desktop.observe": "desktop:observe",
    "desktop.input": "desktop:act",
    "desktop.open": "desktop:open",
    "browser.open": "browser:launch",
    "fs.read": "fs:read",
    "fs.write": "fs:write",
    "memory.read": "memory:read",
    "memory.write": "memory:write",
}


def _resolve_capability_spec(capability_id: str):
    try:
        from .capabilities import get_default_registry

        return get_default_registry().get(capability_id)
    except Exception:
        return None


DESKTOP_VERBS = frozenset(
    {
        "click",
        "double",
        "move",
        "drag",
        "scroll",
        "type",
        "press",
        "hold",
        "release",
        "wait",
        "open",
        "el_press",
        "el_type",
        "el_focus",
    }
)


@dataclass
class TypedAction:
    """Canonical validated action representation shared across engines."""

    capability: str
    verb: str
    params: dict[str, Any]
    target: str = ""
    permission: str = ""
    requires_confirmation: bool = False
    cancellation_id: str = ""
    timeout_s: float = 15.0
    destructive: bool = False
    idempotency_key: str = ""
    action_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self) -> None:
        if not self.permission:
            if self.capability in CAPABILITY_PERMISSIONS:
                self.permission = CAPABILITY_PERMISSIONS[self.capability]
            else:
                spec = _resolve_capability_spec(self.capability)
                self.permission = spec.required_permission if spec is not None else f"{self.capability}:exec"
        if self.timeout_s <= 0 or self.timeout_s > 120.0:
            self.timeout_s = 15.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ActionResult:
    """Observable outcome from executing one TypedAction through UnifiedActionPipeline."""

    action_id: str
    ok: bool
    status: str  # executed | simulated | denied | cancelled | timed_out | error
    output: str
    error: str | None = None
    verdict_action: str = "allow"
    verdict_reason: str = ""
    engine: str = "local"
    duration_ms: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def format_command_line(verb: str, params: dict[str, Any]) -> str:
    """Format validated action parameters into a canonical Skydive line command."""
    if verb in ("click", "double", "move", "hold"):
        return f"{verb} {int(params['x'])} {int(params['y'])}"
    if verb == "drag":
        return f"drag {int(params['x1'])} {int(params['y1'])} {int(params['x2'])} {int(params['y2'])}"
    if verb == "scroll":
        x = int(params.get("x", 500))
        y = int(params.get("y", 500))
        dx = int(params.get("dx", 0))
        dy = int(params.get("dy", -120))
        return f"scroll {x} {y} {dx} {dy}"
    if verb == "type":
        return f"type {quote(str(params['text']))}"
    if verb == "press":
        keys = params["keys"]
        joined = "+".join(str(k) for k in keys) if isinstance(keys, (list, tuple)) else str(keys).strip()
        return f"press {joined}"
    if verb == "wait":
        if "ms" in params:
            ms = int(params["ms"])
        else:
            ms = int(round(float(params.get("seconds", 1.0)) * 1000))
        ms = max(0, min(ms, 10_000))
        return f"wait {ms}"
    if verb == "open":
        return f"open {quote(str(params.get('target') or params.get('text') or ''))}"
    if verb == "el_press":
        return f"press #{int(params['el'])}"
    if verb == "el_focus":
        return f"focus #{int(params['el'])}"
    if verb == "el_type":
        return f"type #{int(params['el'])} {quote(str(params.get('text', '')))}"
    raise ValueError(f"Unsupported desktop verb: {verb!r}")


def validate_typed_action(action: TypedAction) -> tuple[bool, str | None]:
    """Validate structured fields and bounds before SafetyGate authorization."""
    spec = _resolve_capability_spec(action.capability)
    if action.capability not in CAPABILITY_PERMISSIONS and spec is None:
        return False, f"Unknown capability: {action.capability!r}"
    if not action.action_id or not action.verb:
        return False, "Action missing action_id or verb"
    if action.verb == "capability_exec":
        if spec is None:
            return False, f"Capability {action.capability!r} is not registered"
        try:
            from .capabilities import get_default_registry

            get_default_registry().validate_params(spec.capability_id, action.params)
        except Exception as exc:
            return False, redact(str(exc))
        for pkey in ("path", "src", "dst"):
            if pkey in action.params and action.params[pkey]:
                raw_p = str(action.params[pkey]).strip()
                if "\x00" in raw_p or ".." in raw_p.replace("\\", "/").split("/"):
                    return False, f"Invalid {pkey}: path traversal refused"
                if Path(raw_p).is_absolute() and is_protected_fs_path(raw_p):
                    return False, f"Protected path blocked: {Path(raw_p).name}"
        return True, None
    if action.verb in ("click", "double", "move", "hold"):
        try:
            x, y = int(action.params["x"]), int(action.params["y"])
        except Exception:
            return False, "Coordinates x and y must be integers"
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            return False, f"Coordinates ({x}, {y}) out of normalized 0..1000 bounds"
    elif action.verb == "type":
        txt = str(action.params.get("text", ""))
        if not txt:
            return False, "Empty text for type action"
        if len(txt) > MAX_TYPE_CHARS:
            return False, f"Text exceeds {MAX_TYPE_CHARS} characters"
    elif action.verb == "wait":
        secs = float(action.params.get("seconds", float(action.params.get("ms", 1000)) / 1000.0))
        if not (0.01 <= secs <= 10.0):
            return False, "Wait duration must be between 0.01s and 10s"
    elif action.verb in ("fs_read", "fs_write"):
        raw_path = str(action.params.get("path") or action.target or "").strip()
        if not raw_path or "\x00" in raw_path:
            return False, "Invalid filesystem path"
        if is_protected_fs_path(raw_path):
            return False, f"Protected path blocked: {Path(raw_path).name}"
        if action.verb == "fs_write":
            content = action.params.get("content")
            if not isinstance(content, str):
                return False, "fs_write requires string content"
            if len(content.encode("utf-8", errors="replace")) > 256_000:
                return False, "fs_write content exceeds 256 KB limit"
    elif action.verb == "browser_open":
        url = str(action.params.get("url") or "").strip()
        if url:
            err = link_error(url)
            if err:
                return False, err
    return True, None


class UnifiedActionPipeline:
    """Single authorization and execution pipeline shared by all engines."""

    def __init__(
        self,
        *,
        gate: SafetyGate,
        executor: Any,
        bridge: Any,
        ring: Any = None,
        killswitch: KillSwitch | None = None,
        confirm_cb: Callable[[Command, Verdict], Awaitable[bool]] | None = None,
        cancellation_check: Callable[[], bool] | None = None,
        emit_cb: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
        capability_registry: Any = None,
        data_dir: Path | None = None,
    ) -> None:
        self.gate = gate
        self.executor = executor
        self.bridge = bridge
        self.ring = ring
        self.killswitch = killswitch or KillSwitch()
        self.confirm_cb = confirm_cb
        self.cancellation_check = cancellation_check
        self.emit_cb = emit_cb
        self._capability_registry = capability_registry
        self._data_dir = data_dir

    def _is_cancelled(self) -> bool:
        return bool(self.killswitch.stopped or (self.cancellation_check is not None and self.cancellation_check()))

    async def _emit(self, kind: str, payload: dict[str, Any]) -> None:
        if self.emit_cb is not None:
            await self.emit_cb(kind, payload)
        elif self.bridge is not None and hasattr(self.bridge, "broadcast"):
            await self.bridge.broadcast(kind, payload)

    async def authorize_and_execute(self, action: TypedAction, *, engine: str = "local") -> ActionResult:
        t0 = time.monotonic()
        if self._is_cancelled():
            return ActionResult(
                action_id=action.action_id,
                ok=False,
                status="cancelled",
                output="Aborted: emergency stop or task cancellation active.",
                error="cancelled",
                verdict_action="deny",
                verdict_reason="cancelled",
                engine=engine,
                duration_ms=0,
            )

        valid, err_msg = validate_typed_action(action)
        if not valid:
            return ActionResult(
                action_id=action.action_id,
                ok=False,
                status="denied",
                output=f"Validation refused: {err_msg}",
                error=err_msg,
                verdict_action="deny",
                verdict_reason=str(err_msg),
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

        frame = self.ring.newest() if self.ring is not None else None
        live = bool(getattr(self.executor, "live", False))

        if action.verb in DESKTOP_VERBS:
            try:
                raw_cmd = format_command_line(action.verb, action.params)
                cmd = parse_line(raw_cmd)
                if cmd.verb == "error":
                    raise ValueError(str(cmd.args.get("reason") or f"invalid command {raw_cmd!r}"))
            except Exception as exc:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="denied",
                    output=redact(f"Invalid command parameters: {exc}"),
                    error=redact(str(exc)),
                    verdict_action="deny",
                    verdict_reason="parse error",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )

            verdict = await self.gate.check(cmd, frame)
            desc = describe_command(cmd)
            if verdict.action == "deny" or (verdict.action == "confirm" and live) or (action.requires_confirmation and verdict.action != "allow" and live):
                reason = verdict.reason or f"blocked by SafetyGate ({verdict.action})"
                await self._emit(
                    "plan.step",
                    {"task_id": action.cancellation_id, "text": redact(f"[{engine}] Refused {desc}: {reason}"), "is_error": True},
                )
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="denied",
                    output=f"Denied by Skydive SafetyGate ({desc}): {reason}",
                    error=reason,
                    verdict_action=verdict.action,
                    verdict_reason=reason,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )

            try:
                res = await asyncio.wait_for(self.executor.execute(cmd, frame), timeout=action.timeout_s)
            except TimeoutError:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="timed_out",
                    output=f"Action timed out after {action.timeout_s:.1f}s: {desc}",
                    error="timeout",
                    verdict_action=verdict.action,
                    verdict_reason=verdict.reason,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )

            if res.error:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="error",
                    output=redact(res.error),
                    error=redact(res.error),
                    verdict_action=verdict.action,
                    verdict_reason=verdict.reason,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            detail = f"[{engine}] Executed: {desc}" if live else f"[{engine}] Dry-run simulated: {desc}"
            if res.opened_app:
                detail += f" (opened {res.opened_app})"
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed" if live else "simulated",
                output=detail,
                verdict_action=verdict.action,
                verdict_reason=verdict.reason,
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
                metadata={"opened_app": res.opened_app, "injected": res.injected},
            )

        if action.verb == "desktop_observe":
            try:
                obs = await asyncio.wait_for(self.bridge.observe(include_image=False), timeout=action.timeout_s)
            except TimeoutError:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="timed_out",
                    output=f"Screen observation timed out after {action.timeout_s:.1f}s",
                    error="timeout",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            if obs.get("error"):
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="error",
                    output=str(obs["error"]),
                    error=str(obs["error"]),
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            if obs.get("excluded"):
                aw = obs.get("active_window") or {}
                name = aw.get("process_name") or aw.get("title") or "protected app"
                return ActionResult(
                    action_id=action.action_id,
                    ok=True,
                    status="executed",
                    output=f"Screen observation redacted: protected app '{name}' is focused.",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"excluded": True},
                )
            import json

            summary = {
                "width": obs.get("width"),
                "height": obs.get("height"),
                "active_window": obs.get("active_window"),
                "elements": (obs.get("elements") or [])[:40],
            }
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed",
                output=redact(json.dumps(summary)),
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
                metadata={"element_count": len(summary["elements"])},
            )

        if action.verb == "fs_read":
            target = Path(str(action.params.get("path") or action.target)).expanduser().resolve()
            if not target.is_file():
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="error",
                    output=f"File not found: {target}",
                    error="not_found",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            limit = max(100, min(int(action.params.get("max_chars", 4000)), 16000))
            txt = target.read_text(encoding="utf-8", errors="replace")[:limit]
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed",
                output=redact(txt),
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
                metadata={"path": str(target)},
            )

        if action.verb == "fs_write":
            target = Path(str(action.params.get("path") or action.target)).expanduser().resolve()
            content = str(action.params.get("content") or "")
            exists = target.exists()
            needs_confirm = bool(exists or action.destructive or action.requires_confirmation)
            if needs_confirm and self.gate.confirmations and live:
                confirm_fn = self.confirm_cb or self.gate.confirm
                if confirm_fn is None:
                    return ActionResult(
                        action_id=action.action_id,
                        ok=False,
                        status="denied",
                        output=f"Denied fs_write to {target}: confirmation required but unavailable.",
                        error="not confirmed",
                        verdict_action="confirm",
                        verdict_reason="confirmation callback unavailable",
                        engine=engine,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                    )
                verb_label = "overwrite" if exists else "write"
                synthetic_cmd = Command(verb="type", args={"text": f"{verb_label} file {target}"}, raw=f'type "write {target.name}"')
                approved = await confirm_fn(
                    synthetic_cmd,
                    Verdict("confirm", f"{verb_label} local file {target.name}"),
                )
                if not approved:
                    return ActionResult(
                        action_id=action.action_id,
                        ok=False,
                        status="denied",
                        output=f"Denied by user confirmation: {verb_label} {target}",
                        error="not confirmed",
                        verdict_action="deny",
                        verdict_reason="not confirmed",
                        engine=engine,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                    )
            if not live:
                return ActionResult(
                    action_id=action.action_id,
                    ok=True,
                    status="simulated",
                    output=f"[{engine}] Dry-run simulated fs_write to {target} ({len(content)} chars)",
                    verdict_action="allow" if not needs_confirm else "confirm",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"path": str(target), "bytes": len(content.encode("utf-8"))},
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            await self._emit(
                "action.event",
                {
                    "task_id": action.cancellation_id,
                    "verb": "fs_write",
                    "description": f"Write file {target.name}",
                    "args": {"path": str(target)},
                    "injected": True,
                    "error": None,
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                },
            )
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed",
                output=f"[{engine}] Wrote {len(content)} chars to {target}",
                verdict_action="allow",
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
                metadata={"path": str(target), "bytes": len(content.encode("utf-8"))},
            )

        if action.verb == "browser_open":
            from .browser_support import launch_browser_safe

            browser_name = str(action.params.get("browser") or "edge")
            url = str(action.params.get("url") or "").strip() or None
            cmd_target = url or browser_name
            cmd = parse_line(f"open {quote(cmd_target)}")
            verdict = await self.gate.check(cmd, frame)
            if verdict.action == "deny" or (verdict.action == "confirm" and live):
                reason = verdict.reason or "blocked by SafetyGate"
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="denied",
                    output=f"Denied browser launch ({cmd_target}): {reason}",
                    error=reason,
                    verdict_action=verdict.action,
                    verdict_reason=reason,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            if not live:
                kind_note = "network navigation" if url else "local browser launch"
                return ActionResult(
                    action_id=action.action_id,
                    ok=True,
                    status="simulated",
                    output=f"[{engine}] Dry-run simulated {kind_note}: {browser_name}" + (f" -> {url}" if url else ""),
                    verdict_action=verdict.action,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    metadata={"requires_network": bool(url)},
                )
            res = await asyncio.to_thread(launch_browser_safe, browser_name, url)
            if not res.get("ok"):
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="error",
                    output=str(res.get("error") or "browser launch failed"),
                    error=str(res.get("error") or "browser launch failed"),
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="executed",
                output=f"[{engine}] Launched {res['browser']} ({res['launched']})" + (f" -> {url}" if url else ""),
                verdict_action=verdict.action,
                engine=engine,
                duration_ms=int((time.monotonic() - t0) * 1000),
                metadata=res,
            )

        if action.verb == "capability_exec":
            from .capabilities import CapabilityContext, get_default_registry
            from .capabilities.core_types import get_skydive_data_dir as default_data_dir

            reg = self._capability_registry or get_default_registry()
            spec = reg.get(action.capability)
            if spec is None or spec.handler is None:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="denied",
                    output=f"Capability {action.capability!r} is unavailable.",
                    error="capability_unavailable",
                    verdict_action="deny",
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
            validated_params = reg.validate_params(spec.capability_id, action.params)

            # Delegate desktop-equivalent checks through SafetyGate so existing safety rules always govern
            gate_cmd = None
            if spec.capability_id == "keyboard.type":
                gate_cmd = parse_line(f"type {quote(str(validated_params.get('text') or ''))}")
            elif spec.capability_id == "keyboard.shortcut":
                from .capabilities.keyboard import canonicalize_shortcut

                keys = canonicalize_shortcut(str(validated_params.get("keys") or ""))
                if keys:
                    gate_cmd = parse_line(f"press {'+'.join(keys)}")
            elif spec.capability_id == "app.open":
                gate_cmd = parse_line(f"open {quote(str(validated_params.get('app') or ''))}")

            verdict_action = "allow"
            verdict_reason = ""
            if gate_cmd is not None and gate_cmd.verb != "error":
                v = await self.gate.check(gate_cmd, frame)
                verdict_action = v.action
                verdict_reason = v.reason
                if v.action == "deny":
                    return ActionResult(
                        action_id=action.action_id,
                        ok=False,
                        status="denied",
                        output=f"Denied by Skydive SafetyGate ({spec.name}): {v.reason}",
                        error=v.reason or "denied",
                        verdict_action="deny",
                        verdict_reason=v.reason,
                        engine=engine,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                    )
                if v.action == "confirm" and live:
                    if self.confirm_cb is None:
                        return ActionResult(
                            action_id=action.action_id,
                            ok=False,
                            status="denied",
                            output=f"Denied by Skydive SafetyGate ({spec.name}): confirmation required ({v.reason})",
                            error=v.reason or "confirmation_required",
                            verdict_action="confirm",
                            verdict_reason=v.reason,
                            engine=engine,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    approved = await self.confirm_cb(gate_cmd, v)
                    if not approved:
                        return ActionResult(
                            action_id=action.action_id,
                            ok=False,
                            status="denied",
                            output=f"Cancelled by user during confirmation ({spec.name}).",
                            error="user_denied",
                            verdict_action="confirm",
                            verdict_reason="user declined confirmation",
                            engine=engine,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                        )
                    verdict_action = "allow"
                    verdict_reason = "confirmed by user"

            needs_confirm = bool(action.requires_confirmation or spec.requires_confirmation or spec.destructive)
            if needs_confirm and live and verdict_reason != "confirmed by user":
                confirm_reason = f"{spec.name} ({action.target or spec.capability_id})"
                if self.confirm_cb is None:
                    return ActionResult(
                        action_id=action.action_id,
                        ok=False,
                        status="denied",
                        output=f"Confirmation required before executing {confirm_reason}.",
                        error="confirmation_required",
                        verdict_action="confirm",
                        verdict_reason=confirm_reason,
                        engine=engine,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                    )
                pseudo_cmd = Command(spec.capability_id, dict(validated_params), 0)
                pseudo_verdict = Verdict("confirm", confirm_reason)
                approved = await self.confirm_cb(pseudo_cmd, pseudo_verdict)
                if not approved:
                    return ActionResult(
                        action_id=action.action_id,
                        ok=False,
                        status="denied",
                        output=f"User declined {confirm_reason}.",
                        error="user_denied",
                        verdict_action="confirm",
                        verdict_reason="user declined confirmation",
                        engine=engine,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                    )
                verdict_action = "allow"
                verdict_reason = "confirmed by user"

            # Dry-run safety rule: read/observe capabilities execute safely; mutating ops run with dry_run=True
            is_read_only = spec.required_permission in ("desktop:observe", "fs:read", "memory:read")
            ctx = CapabilityContext(
                data_dir=self._data_dir or default_data_dir(),
                task_id=action.cancellation_id,
                execution_mode=engine,
                dry_run=(not live) and (not is_read_only),
                kill_switch=self.killswitch,
                safety_gate=self.gate,
                executor=self.executor,
                ring=self.ring,
            )
            try:
                outcome = await asyncio.wait_for(asyncio.to_thread(spec.handler, validated_params, ctx), timeout=action.timeout_s)
            except TimeoutError:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="timed_out",
                    output=f"Capability {spec.capability_id} timed out after {action.timeout_s:.1f}s",
                    error="timeout",
                    verdict_action=verdict_action,
                    verdict_reason=verdict_reason,
                    engine=engine,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )

            elapsed_ms = int((time.monotonic() - t0) * 1000)
            await self._emit(
                "action.done",
                {
                    "task_id": action.cancellation_id,
                    "verb": spec.capability_id,
                    "description": f"{spec.name}" + (f" ({action.target})" if action.target else ""),
                    "args": validated_params,
                    "injected": not outcome.dry_run,
                    "error": outcome.error,
                    "elapsed_ms": elapsed_ms,
                },
            )
            if outcome.clarification_needed:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="clarification_needed",
                    output=outcome.summary,
                    error=outcome.error or "clarification_needed",
                    verdict_action=verdict_action,
                    verdict_reason=verdict_reason,
                    engine=engine,
                    duration_ms=elapsed_ms,
                    metadata={"detail": outcome.detail, "options": outcome.options, "capability": spec.capability_id},
                )
            if not outcome.ok:
                return ActionResult(
                    action_id=action.action_id,
                    ok=False,
                    status="cancelled" if outcome.error == "cancelled" else "error",
                    output=redact(outcome.summary),
                    error=redact(outcome.error or outcome.summary),
                    verdict_action=verdict_action,
                    verdict_reason=verdict_reason,
                    engine=engine,
                    duration_ms=elapsed_ms,
                    metadata={"detail": outcome.detail, "capability": spec.capability_id},
                )
            prefix = f"[{engine.upper()}]"
            return ActionResult(
                action_id=action.action_id,
                ok=True,
                status="simulated" if outcome.dry_run else "executed",
                output=f"{prefix} {outcome.summary}",
                verdict_action=verdict_action,
                verdict_reason=verdict_reason,
                engine=engine,
                duration_ms=elapsed_ms,
                metadata={"detail": outcome.detail, "capability": spec.capability_id, "verified": outcome.verified},
            )

        return ActionResult(
            action_id=action.action_id,
            ok=False,
            status="error",
            output=f"Unsupported action verb: {action.verb!r}",
            error="unsupported_verb",
            engine=engine,
            duration_ms=int((time.monotonic() - t0) * 1000),
        )

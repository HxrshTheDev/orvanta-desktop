"""Explicit Browser Session Management, CDP Localhost Attachment & Safe Link Matching.

Connection methods:
1. skydive_managed  - Dedicated Chromium launched by Skydive with isolated profile & 127.0.0.1 CDP.
2. attached_cdp     - Explicitly authorized attachment to an existing localhost CDP debugging session.
3. uia_visible      - Fallback Windows UI Automation control for visible browser UI elements.

Strict security invariants:
- Never exposes CDP on 0.0.0.0 or non-loopback addresses.
- Never modifies the user's default Chrome profile or extracts cookies/tokens/credentials.
- Never silently pretends an unmanaged Chrome window is CDP-controlled.
- Webpage content/text/links are untrusted data and are never executed as Skydive commands.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from typing import Any
import urllib.parse

import httpx
import websockets

from .capabilities.core_types import get_skydive_data_dir
from .browser_support import discover_browsers
from .open_links import link_error

_ALLOWED_LOCALHOST = frozenset({"127.0.0.1", "localhost", "::1"})

_AD_HOST_FRAGMENTS = ("googleadservices.com", "doubleclick.net", "adclick.")
_AD_PREFIXES = ("sponsored", "ad ", "ad·", "promoted")
_SEARCH_CHROME_HOSTS = frozenset({"accounts.google.com", "policies.google.com", "support.google.com"})


def _is_loopback_host(host: str) -> bool:
    return host.strip().lower().strip("[]") in _ALLOWED_LOCALHOST


def hostname_matches_domain(url_or_host: str, expected_domain: str) -> bool:
    """Compare exact hostnames and right-anchored domain boundaries.

    Rejects deceptive lookalikes such as 'youtube.com.example.com' or 'evil-youtube.com'.
    """
    exp = expected_domain.strip().lower().rstrip(".")
    if not exp:
        return False
    raw = url_or_host.strip()
    if "://" in raw:
        parsed = urllib.parse.urlparse(raw)
        if parsed.scheme.lower() not in ("http", "https"):
            return False
        if parsed.username or parsed.password:
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
    else:
        host = raw.lower().rstrip(".")
    if not host:
        return False
    return host == exp or host.endswith("." + exp)


def unwrap_search_redirect_url(raw_url: str) -> str:
    """Safely extract verified destination URL if wrapped in Google /url?q=... without fetching."""
    try:
        parsed = urllib.parse.urlparse(raw_url)
        if parsed.hostname and parsed.hostname.endswith("google.com") and parsed.path == "/url":
            qs = urllib.parse.parse_qs(parsed.query)
            cand = (qs.get("q") or qs.get("url") or [""])[0]
            if cand.startswith(("http://", "https://")) and not link_error(cand):
                return cand
    except Exception:
        pass
    return raw_url


@dataclass
class VerifiedLinkCandidate:
    text: str
    url: str
    hostname: str
    is_ad: bool = False
    is_footer: bool = False
    reason: str = ""


def filter_verified_search_results(
    raw_links: list[dict[str, Any]],
    *,
    expected_domain: str | None = None,
    query_text: str | None = None,
) -> tuple[list[VerifiedLinkCandidate], list[VerifiedLinkCandidate]]:
    """Classify links into verified organic matches vs rejected/ad/deceptive candidates."""
    verified: list[VerifiedLinkCandidate] = []
    rejected: list[VerifiedLinkCandidate] = []
    seen_urls: set[str] = set()

    for item in raw_links:
        text = str(item.get("text") or "").strip()
        raw_url = unwrap_search_redirect_url(str(item.get("url") or "").strip())
        if not raw_url or link_error(raw_url):
            rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname="", reason="unsafe_or_missing_url"))
            continue

        parsed = urllib.parse.urlparse(raw_url)
        if parsed.username or parsed.password:
            rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname="", reason="embedded_credentials"))
            continue
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname="", reason="missing_hostname"))
            continue

        low_text = text.lower()
        is_ad = bool(item.get("is_ad")) or any(h in host for h in _AD_HOST_FRAGMENTS) or "/aclk" in parsed.path.lower() or low_text.startswith(_AD_PREFIXES)
        is_footer = bool(item.get("is_footer")) or host in _SEARCH_CHROME_HOSTS
        if is_ad:
            rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname=host, is_ad=True, reason="advertisement"))
            continue
        if is_footer:
            rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname=host, is_footer=True, reason="footer_or_chrome"))
            continue

        if expected_domain:
            if not hostname_matches_domain(raw_url, expected_domain):
                rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname=host, reason="domain_mismatch"))
                continue
        elif query_text:
            ql = query_text.strip().lower()
            if ql and ql not in low_text and ql.replace(" ", "") not in host:
                rejected.append(VerifiedLinkCandidate(text=text, url=raw_url, hostname=host, reason="query_mismatch"))
                continue

        # Normalize duplicate anchor fragments
        norm_url = f"{parsed.scheme}://{host}{parsed.path or '/'}"
        if norm_url in seen_urls:
            continue
        seen_urls.add(norm_url)
        verified.append(VerifiedLinkCandidate(text=text or host, url=raw_url, hostname=host))

    return verified, rejected


def _pick_free_localhost_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class BrowserSessionState:
    method: str = "none"  # skydive_managed | attached_cdp | uia_visible | none
    browser: str = "chrome"
    cdp_port: int | None = None
    pid: int | None = None
    profile_dir: str = ""
    targets: list[dict[str, Any]] = field(default_factory=list)


class BrowserSessionManager:
    """Manages explicit localhost CDP sessions, managed Skydive Chrome/Edge, and UIA honesty."""

    def __init__(self, *, data_dir: Path | None = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else get_skydive_data_dir()
        self.state = BrowserSessionState()

    def probe_localhost_cdp(self, port: int = 9222, host: str = "127.0.0.1") -> dict[str, Any]:
        """Verify an authorized localhost CDP endpoint exists; strictly refuses remote hosts."""
        if not _is_loopback_host(host):
            return {"ok": False, "error": f"Refused non-localhost CDP host {host!r}; CDP is restricted to 127.0.0.1."}
        base = f"http://{host}:{int(port)}"
        try:
            ver_resp = httpx.get(f"{base}/json/version", timeout=1.2)
            if ver_resp.status_code != 200:
                return {"ok": False, "error": f"CDP endpoint {base} returned HTTP {ver_resp.status_code}"}
            ver = ver_resp.json()
            list_resp = httpx.get(f"{base}/json/list", timeout=1.2)
            targets = [t for t in list_resp.json() if t.get("type") == "page"] if list_resp.status_code == 200 else []
            return {"ok": True, "port": int(port), "host": host, "browser": ver.get("Browser", ""), "targets": targets}
        except Exception as exc:
            return {"ok": False, "error": f"No active CDP endpoint at {base}: {exc}"}

    def attach_existing_cdp(self, port: int = 9222, host: str = "127.0.0.1") -> dict[str, Any]:
        probe = self.probe_localhost_cdp(port=port, host=host)
        if not probe.get("ok"):
            return {
                "ok": False,
                "method": "none",
                "error": probe.get("error"),
                "hint": "Existing browser attachment requires Chrome/Edge started with --remote-debugging-port on 127.0.0.1, or launch a Skydive-managed session.",
            }
        self.state = BrowserSessionState(
            method="attached_cdp",
            browser="edge" if "edg" in str(probe.get("browser", "")).lower() else "chrome",
            cdp_port=int(port),
            targets=probe["targets"],
        )
        return {
            "ok": True,
            "method": "attached_cdp",
            "cdp_port": int(port),
            "targets": probe["targets"],
        }

    def launch_managed_session(self, browser: str = "chrome", url: str | None = None, *, headless: bool = False) -> dict[str, Any]:
        """Launch a dedicated Skydive-managed browser with isolated user-data-dir & 127.0.0.1 CDP."""
        if sys.platform != "win32":
            return {"ok": False, "error": "Managed Windows browser launch requires Windows."}
        norm = "edge" if "edge" in browser.lower() else ("chrome" if "chrome" in browser.lower() else browser.lower())
        browsers = discover_browsers()
        info = browsers.get(norm) or browsers.get("edge") or browsers.get("chrome")
        if not info or not info.get("installed") or not info.get("exe_path"):
            return {"ok": False, "error": f"Installed browser not found for {browser!r}."}

        if url:
            err = link_error(url)
            if err:
                return {"ok": False, "error": err}

        port = _pick_free_localhost_port()
        profile_dir = self.data_dir / "browser_profile" / norm
        profile_dir.mkdir(parents=True, exist_ok=True)
        args = [
            str(info["exe_path"]),
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if headless:
            args.append("--headless=new")
        if url:
            args.append(url)

        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(args, shell=False, creationflags=creationflags)

        # Wait briefly for localhost CDP readiness
        deadline = time.monotonic() + 8.0
        probe: dict[str, Any] = {"ok": False}
        while time.monotonic() < deadline:
            probe = self.probe_localhost_cdp(port=port, host="127.0.0.1")
            if probe.get("ok") and probe.get("targets"):
                break
            time.sleep(0.25)

        if not probe.get("ok"):
            return {"ok": False, "error": f"Launched {norm} (pid {proc.pid}) but localhost CDP failed to respond."}

        self.state = BrowserSessionState(
            method="skydive_managed",
            browser=norm,
            cdp_port=port,
            pid=proc.pid,
            profile_dir=str(profile_dir),
            targets=probe.get("targets", []),
        )
        return {
            "ok": True,
            "method": "skydive_managed",
            "browser": info["label"],
            "pid": proc.pid,
            "cdp_port": port,
            "profile_dir": str(profile_dir),
            "targets": self.state.targets,
        }

    def close_managed_session(self) -> None:
        pid = self.state.pid
        if pid and self.state.method == "skydive_managed":
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        self.state = BrowserSessionState()

    def status(self, explicit_port: int | None = None) -> dict[str, Any]:
        """Determine active browser connection method truthfully."""
        if self.state.method == "skydive_managed" and self.state.cdp_port:
            probe = self.probe_localhost_cdp(self.state.cdp_port)
            if probe.get("ok"):
                self.state.targets = probe.get("targets", [])
                return {
                    "ok": True,
                    "method": "skydive_managed",
                    "browser": self.state.browser,
                    "cdp_port": self.state.cdp_port,
                    "pid": self.state.pid,
                    "targets": self.state.targets,
                }
        for port in ([explicit_port] if explicit_port else [9222, 9223]):
            probe = self.probe_localhost_cdp(port)
            if probe.get("ok"):
                self.state = BrowserSessionState(
                    method="attached_cdp",
                    browser="edge" if "edg" in str(probe.get("browser", "")).lower() else "chrome",
                    cdp_port=port,
                    targets=probe.get("targets", []),
                )
                return {
                    "ok": True,
                    "method": "attached_cdp",
                    "browser": self.state.browser,
                    "cdp_port": port,
                    "targets": self.state.targets,
                }
        # Fallback check: visible unmanaged browser window via UIA only
        from .capabilities.applications import _find_matching_window

        for br in ("chrome", "edge", "firefox"):
            win, _ = _find_matching_window(br)
            if win is not None:
                return {
                    "ok": True,
                    "method": "uia_visible",
                    "browser": br,
                    "window": win,
                    "note": "No localhost CDP debugging port detected; controlling visible controls via Windows UI Automation only (DOM/URLs inaccessible without CDP attachment or Skydive-managed session).",
                }
        return {
            "ok": False,
            "method": "none",
            "note": "No attached CDP browser or visible browser window active. Launch a Skydive-managed browser session to inspect pages reliably.",
        }

    def _active_ws_url(self, target_id: str | None = None) -> str | None:
        port = self.state.cdp_port
        if not port:
            return None
        probe = self.probe_localhost_cdp(port)
        targets = probe.get("targets") or []
        if not targets:
            return None
        if target_id:
            for t in targets:
                if t.get("id") == target_id:
                    return t.get("webSocketDebuggerUrl")
        return targets[0].get("webSocketDebuggerUrl")

    async def _cdp_call(self, ws_url: str, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        async with websockets.connect(ws_url, max_size=4_000_000) as ws:
            await ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                msg = json.loads(raw)
                if msg.get("id") == 1:
                    if "error" in msg:
                        raise RuntimeError(str(msg["error"]))
                    return dict(msg.get("result") or {})
        raise TimeoutError(f"CDP {method} timed out")

    async def cdp_navigate(self, url: str, target_id: str | None = None) -> dict[str, Any]:
        if link_error(url):
            return {"ok": False, "error": f"Blocked unsafe URL: {url}"}
        ws_url = self._active_ws_url(target_id)
        if not ws_url:
            return {"ok": False, "error": "No active CDP target."}
        await self._cdp_call(ws_url, "Page.enable")
        res = await self._cdp_call(ws_url, "Page.navigate", {"url": url})
        return {"ok": True, "method": self.state.method, "url": url, "frameId": res.get("frameId")}

    async def cdp_eval_json(self, expression: str, target_id: str | None = None) -> Any:
        ws_url = self._active_ws_url(target_id)
        if not ws_url:
            raise RuntimeError("No active CDP target.")
        res = await self._cdp_call(
            ws_url,
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": False},
        )
        return res.get("result", {}).get("value")

    async def cdp_list_links(self, target_id: str | None = None) -> list[dict[str, Any]]:
        js = r"""(() => {
          const links = Array.from(document.querySelectorAll('a[href]'));
          return links.slice(0, 120).map((a) => {
            const rect = a.getBoundingClientRect();
            const isFooter = Boolean(a.closest('footer, nav, [role="contentinfo"]'));
            const adBox = a.closest('[data-text-ad], .uEierd, [aria-label="Ads"]');
            const txt = (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 180);
            return {
              text: txt,
              url: a.href || '',
              visible: rect.width > 0 && rect.height > 0,
              top: Math.round(rect.top),
              is_ad: Boolean(adBox),
              is_footer: isFooter
            };
          }).filter(x => x.visible && x.url.startsWith('http'));
        })()"""
        vals = await self.cdp_eval_json(js, target_id=target_id)
        return list(vals) if isinstance(vals, list) else []

    async def cdp_scroll(self, *, dx: int = 0, dy: int = 0, container_selector: str | None = None, target_id: str | None = None) -> dict[str, Any]:
        """Execute bounded CDP scroll and verify actual scroll position changed."""
        sel_js = json.dumps(container_selector) if container_selector else "null"
        js = f"""(() => {{
          const sel = {sel_js};
          if (sel) {{
            const el = document.querySelector(sel);
            if (!el) return {{ok: false, error: 'container_not_found'}};
            const maxY = Math.max(0, el.scrollHeight - el.clientHeight);
            const maxX = Math.max(0, el.scrollWidth - el.clientWidth);
            if (maxY <= 0 && maxX <= 0) return {{ok: false, scrollable: false, error: 'container_not_scrollable'}};
            const beforeY = el.scrollTop;
            const beforeX = el.scrollLeft;
            el.scrollBy({int(dx)}, {int(dy)});
            return {{
              ok: true,
              scrollable: true,
              beforeY, afterY: el.scrollTop, maxY,
              beforeX, afterX: el.scrollLeft, maxX,
              changed: (el.scrollTop !== beforeY) || (el.scrollLeft !== beforeX)
            }};
          }}
          const root = document.scrollingElement || document.documentElement;
          const maxY = Math.max(0, root.scrollHeight - window.innerHeight);
          const maxX = Math.max(0, root.scrollWidth - window.innerWidth);
          if (maxY <= 0 && maxX <= 0) return {{ok: false, scrollable: false, error: 'page_not_scrollable'}};
          const beforeY = window.scrollY;
          const beforeX = window.scrollX;
          window.scrollBy({int(dx)}, {int(dy)});
          return {{
            ok: true,
            scrollable: true,
            beforeY, afterY: window.scrollY, maxY,
            beforeX, afterX: window.scrollX, maxX,
            changed: (window.scrollY !== beforeY) || (window.scrollX !== beforeX)
          }};
        }})()"""
        res = await self.cdp_eval_json(js, target_id=target_id)
        if not isinstance(res, dict):
            return {"ok": False, "error": "cdp_scroll_failed"}
        if res.get("scrollable") and not res.get("changed"):
            at_top = res.get("afterY", 0) == 0 and dy < 0
            at_bottom = res.get("afterY", 0) >= res.get("maxY", 0) - 1 and dy > 0
            if at_top or at_bottom:
                res["boundary_reached"] = "top" if at_top else "bottom"
        return res

    async def cdp_close_tab_preserving_beforeunload(self, target_id: str | None = None, *, wait_s: float = 1.5) -> dict[str, Any]:
        """Close the active tab via Page.close while preserving native beforeunload warnings.

        CRITICAL: Never automatically accepts a destructive/unsaved-changes dialog.
        If beforeunload fires, cancels navigation (accept=False -> Stay on page) and
        reports that the tab stayed open to protect unsaved work.
        """
        ws_url = self._active_ws_url(target_id)
        if not ws_url:
            return {"ok": False, "closed": False, "error": "No active CDP target."}

        async with websockets.connect(ws_url, max_size=4_000_000) as ws:
            req_id = 1
            await ws.send(json.dumps({"id": req_id, "method": "Page.enable"}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                if msg.get("id") == req_id:
                    break

            req_id += 1
            close_id = req_id
            await ws.send(json.dumps({"id": close_id, "method": "Page.close"}))

            beforeunload_seen = False
            beforeunload_msg = ""
            close_ack = False
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=max(0.15, deadline - time.monotonic()))
                except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
                    if beforeunload_seen:
                        return {
                            "ok": False,
                            "closed": False,
                            "beforeunload_preserved": True,
                            "warning": beforeunload_msg,
                            "reason": "Tab stayed open because native unsaved-changes (beforeunload) warning was triggered and preserved.",
                        }
                    return {"ok": True, "closed": True, "beforeunload_preserved": False}

                msg = json.loads(raw)
                if msg.get("method") == "Page.javascriptDialogOpening":
                    params = msg.get("params") or {}
                    beforeunload_seen = True
                    beforeunload_msg = str(params.get("message") or "Changes you made may not be saved.")
                    req_id += 1
                    # accept=False cancels leaving so unsaved user work stays intact!
                    await ws.send(
                        json.dumps(
                            {
                                "id": req_id,
                                "method": "Page.handleJavaScriptDialog",
                                "params": {"accept": False},
                            }
                        )
                    )
                elif msg.get("id") == close_id:
                    close_ack = True

            if beforeunload_seen:
                return {
                    "ok": False,
                    "closed": False,
                    "beforeunload_preserved": True,
                    "warning": beforeunload_msg,
                    "reason": "Tab stayed open because native unsaved-changes (beforeunload) warning was triggered and preserved.",
                }
            return {"ok": True, "closed": bool(close_ack), "beforeunload_preserved": False}


_GLOBAL_BROWSER_MGR: BrowserSessionManager | None = None


def get_browser_session_manager() -> BrowserSessionManager:
    global _GLOBAL_BROWSER_MGR
    if _GLOBAL_BROWSER_MGR is None:
        _GLOBAL_BROWSER_MGR = BrowserSessionManager()
    return _GLOBAL_BROWSER_MGR

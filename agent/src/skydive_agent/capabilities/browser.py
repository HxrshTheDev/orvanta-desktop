"""Family B: Browser Automation with Explicit Session Management, Safe Result Matching & Native Close Warning Preservation."""

from __future__ import annotations

import asyncio
import time
from typing import Any
import urllib.parse

from ..browser_session import filter_verified_search_results, get_browser_session_manager
from .applications import _find_matching_window, _focus_hwnd
from .core_types import CapabilityContext, CapabilityOutcome
from .keyboard import _send_keys
from .registry import CapabilitySpec, ParamRule

_BROWSER_APP_NAMES = ("chrome", "edge", "msedge", "firefox")


def _run_coro(coro):
    return asyncio.run(coro)


def _pick_browser_id(preferred: str = "") -> str:
    from ..browser_support import discover_browsers

    pref = preferred.strip().lower()
    if pref in ("msedge", "microsoft edge"):
        pref = "edge"
    if pref in ("google chrome",):
        pref = "chrome"
    installed = [bid for bid, b in discover_browsers().items() if isinstance(b, dict) and b.get("installed")]
    if pref:
        return pref
    if installed:
        return str(installed[0])
    return "edge"


def _focus_active_browser(preferred: str = "") -> tuple[bool, dict[str, Any] | None]:
    order = [preferred] if preferred else list(_BROWSER_APP_NAMES)
    for b in order:
        if not b:
            continue
        win, _ = _find_matching_window(b)
        if win is not None:
            _focus_hwnd(win["hwnd"])
            time.sleep(0.1)
            return True, win
    return False, None


def _handle_session_status(params: dict[str, Any], _ctx: CapabilityContext) -> CapabilityOutcome:
    mgr = get_browser_session_manager()
    port = int(params.get("port") or 0) or None
    st = mgr.status(explicit_port=port)
    method = st.get("method", "none")
    summary = f"Browser connection method: {method}"
    if st.get("cdp_port"):
        summary += f" (localhost CDP port {st['cdp_port']})"
    elif st.get("note"):
        summary += f" — {st['note']}"
    return CapabilityOutcome(ok=bool(st.get("ok")), summary=summary, detail=st, verified=True, error=None if st.get("ok") else "no_session")


def _handle_attach_cdp(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    port = int(params.get("port") or 9222)
    host = str(params.get("host") or "127.0.0.1").strip()
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would attach to localhost CDP {host}:{port}", dry_run=True)
    res = get_browser_session_manager().attach_existing_cdp(port=port, host=host)
    if not res.get("ok"):
        return CapabilityOutcome(ok=False, summary=str(res.get("error") or "CDP attachment failed"), detail=res, error="cdp_attach_failed")
    return CapabilityOutcome(
        ok=True,
        summary=f"Attached to existing browser via localhost CDP port {port} ({len(res.get('targets', []))} tab(s))",
        detail=res,
        verified=True,
    )


def _handle_launch_managed(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    browser = str(params.get("browser") or "chrome")
    url = str(params.get("url") or "").strip() or None
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would launch Skydive-managed {browser} session", dry_run=True)
    res = get_browser_session_manager().launch_managed_session(browser=browser, url=url)
    if not res.get("ok"):
        return CapabilityOutcome(ok=False, summary=str(res.get("error") or "Managed launch failed"), detail=res, error="managed_launch_failed")
    return CapabilityOutcome(
        ok=True,
        summary=f"Launched Skydive-managed {res.get('browser')} (127.0.0.1 CDP port {res.get('cdp_port')})",
        detail=res,
        verified=True,
    )


def _handle_open_url(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    from ..browser_support import launch_browser_safe
    from ..open_links import link_error

    raw_url = str(params.get("url") or "").strip()
    if not raw_url:
        return CapabilityOutcome(ok=False, summary="Specify a website URL.", error="missing_url")
    if "://" not in raw_url and "." in raw_url:
        raw_url = f"https://{raw_url}"
    err = link_error(raw_url)
    if err:
        return CapabilityOutcome(ok=False, summary=f"Blocked unsafe URL: {err}", error="invalid_url")

    browser_id = _pick_browser_id(str(params.get("browser") or ""))
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would open {raw_url} in {browser_id}",
            detail={"browser": browser_id, "url": raw_url},
            dry_run=True,
        )

    mgr = get_browser_session_manager()
    st = mgr.status()
    if st.get("method") in ("skydive_managed", "attached_cdp") and (not params.get("browser") or st.get("browser") == browser_id):
        try:
            nav = _run_coro(mgr.cdp_navigate(raw_url))
            if nav.get("ok"):
                return CapabilityOutcome(ok=True, summary=f"Navigated {st['method']} session to {raw_url}", detail=nav, verified=True)
        except Exception:
            pass

    res = launch_browser_safe(browser_id, raw_url)
    if not res.get("ok"):
        return CapabilityOutcome(ok=False, summary=str(res.get("error") or "Browser launch failed"), error="launch_failed")
    return CapabilityOutcome(
        ok=True,
        summary=f"Opened {raw_url} in {res.get('browser', browser_id)} (os_launch)",
        detail={**res, "method": "os_launch"},
        verified=True,
    )


def _handle_browser_search(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    query = str(params.get("query") or "").strip()
    if not query:
        return CapabilityOutcome(ok=False, summary="Provide a search query.", clarification_needed=True, error="missing_query")
    exact = bool(params.get("exact"))
    q_str = f'"{query}"' if exact and not (query.startswith('"') and query.endswith('"')) else query
    search_url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(q_str)
    browser_id = _pick_browser_id(str(params.get("browser") or ""))
    if ctx.dry_run:
        return CapabilityOutcome(
            ok=True,
            summary=f"[dry-run] Would search Google for {q_str} in {browser_id}",
            detail={"browser": browser_id, "query": q_str, "url": search_url},
            dry_run=True,
        )

    mgr = get_browser_session_manager()
    st = mgr.status()
    if st.get("method") in ("skydive_managed", "attached_cdp") and (not params.get("browser") or st.get("browser") == browser_id):
        try:
            nav = _run_coro(mgr.cdp_navigate(search_url))
            if nav.get("ok"):
                return CapabilityOutcome(
                    ok=True,
                    summary=f"Searched Google for {q_str} via {st['method']}",
                    detail={**nav, "query": q_str},
                    verified=True,
                )
        except Exception:
            pass

    from ..browser_support import launch_browser_safe

    res = launch_browser_safe(browser_id, search_url)
    if not res.get("ok"):
        return CapabilityOutcome(ok=False, summary=str(res.get("error") or "Search launch failed"), error="launch_failed")
    return CapabilityOutcome(
        ok=True,
        summary=f"Searched Google for {q_str} in {res.get('browser', browser_id)} (os_launch)",
        detail={**res, "query": q_str, "url": search_url, "method": "os_launch"},
        verified=True,
    )


def _handle_close_tab(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    """Close ordinary tab WITHOUT extra Skydive prompt while preserving native beforeunload warnings."""
    browser_pref = str(params.get("browser") or "")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would trigger native browser tab close (preserving beforeunload)", dry_run=True)

    mgr = get_browser_session_manager()
    st = mgr.status()
    if st.get("method") in ("skydive_managed", "attached_cdp"):
        try:
            res = _run_coro(mgr.cdp_close_tab_preserving_beforeunload())
            if res.get("beforeunload_preserved"):
                return CapabilityOutcome(
                    ok=False,
                    summary=str(res.get("reason") or "Native unsaved-changes warning preserved."),
                    detail=res,
                    verified=True,
                    error="beforeunload_preserved",
                )
            if res.get("closed"):
                return CapabilityOutcome(ok=True, summary=f"Closed browser tab via {st['method']}", detail=res, verified=True)
        except Exception as exc:
            return CapabilityOutcome(ok=False, summary=f"CDP tab close failed safely: {exc}", error="cdp_close_error")

    ok_win, win = _focus_active_browser(browser_pref)
    if not ok_win or win is None:
        return CapabilityOutcome(ok=False, summary="No open browser window found.", error="browser_not_running")

    _send_keys(["control", "w"])
    time.sleep(0.35)
    try:
        from ..act.win_uia import inspect_foreground_elements

        _, elems, _ = inspect_foreground_elements(max_elements=35, hwnd=win["hwnd"])
        labels = " ".join((e.name or "").lower() for e in elems)
        if any(tok in labels for tok in ("leave site", "changes you made may not be saved", "stay on page")):
            return CapabilityOutcome(
                ok=False,
                summary="Tab stayed open: native unsaved-changes dialog detected and preserved (not discarded).",
                detail={"window": win, "closed": False, "beforeunload_preserved": True},
                verified=True,
                error="beforeunload_preserved",
            )
    except Exception:
        pass
    return CapabilityOutcome(
        ok=True,
        summary=f"Sent native Ctrl+W close to {win['process']} (no Skydive confirmation override; native warnings preserved)",
        detail={"window": win, "closed": True, "method": "uia_visible"},
        verified=True,
    )


def _handle_browser_tab_nav(action: str, params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if action == "close_tab":
        return _handle_close_tab(params, ctx)
    browser_pref = str(params.get("browser") or "")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would perform browser.{action}", dry_run=True)

    ok_win, win = _focus_active_browser(browser_pref)
    if not ok_win or win is None:
        return CapabilityOutcome(ok=False, summary="No open Chrome, Edge, or Firefox window found.", error="browser_not_running")

    shortcuts: dict[str, list[str]] = {
        "refresh": ["control", "r"],
        "back": ["option", "left"],
        "forward": ["option", "right"],
        "home": ["option", "home"],
        "new_tab": ["control", "t"],
        "next_tab": ["control", "tab"],
        "prev_tab": ["control", "shift", "tab"],
        "reopen_tab": ["control", "shift", "t"],
        "bookmarks_view": ["control", "shift", "o"],
        "bookmark_add": ["control", "d"],
        "downloads_open": ["control", "j"],
        "focus_address": ["control", "l"],
    }
    if action == "duplicate_tab":
        _send_keys(["option", "d"])
        time.sleep(0.08)
        _send_keys(["option", "return"])
        return CapabilityOutcome(ok=True, summary=f"Duplicated active tab in {win['process']}", detail=win, verified=True)

    keys = shortcuts.get(action)
    if not keys:
        return CapabilityOutcome(ok=False, summary=f"Unknown browser navigation action: {action}", error="unknown")
    _send_keys(keys)
    return CapabilityOutcome(ok=True, summary=f"Executed {action.replace('_', ' ')} in {win['process']}", detail=win, verified=True)


def _handle_browser_open_first_result(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    expected_domain = str(params.get("expected_domain") or "").strip().lower() or None
    query_text = str(params.get("query") or "").strip() or None
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would verify organic search result hostname before opening", dry_run=True)

    mgr = get_browser_session_manager()
    st = mgr.status()
    if st.get("method") in ("skydive_managed", "attached_cdp"):
        try:
            raw_links = _run_coro(mgr.cdp_list_links())
            verified, rejected = filter_verified_search_results(
                raw_links, expected_domain=expected_domain, query_text=query_text
            )
            if not verified:
                return CapabilityOutcome(
                    ok=False,
                    summary="No verified organic matching result link found (ads, footer, and mismatched hostnames excluded).",
                    detail={"rejected_count": len(rejected), "method": st["method"]},
                    error="no_verified_result",
                )
            chosen = verified[0]
            nav = _run_coro(mgr.cdp_navigate(chosen.url))
            return CapabilityOutcome(
                ok=bool(nav.get("ok")),
                summary=f"Navigated via {st['method']} to verified host {chosen.hostname}: {chosen.text[:60]}",
                detail={"chosen": {"text": chosen.text, "url": chosen.url, "hostname": chosen.hostname}, "method": st["method"]},
                verified=bool(nav.get("ok")),
                error=nav.get("error"),
            )
        except Exception as exc:
            return CapabilityOutcome(ok=False, summary=f"CDP link verification failed: {exc}", error="cdp_error")

    ok_win, win = _focus_active_browser(str(params.get("browser") or ""))
    if not ok_win or win is None:
        return CapabilityOutcome(
            ok=False,
            summary="No CDP session or visible browser window active. Launch a Skydive-managed browser session for DOM/URL link verification.",
            error="browser_not_running",
        )

    from ..act.win_uia import act_on_element, inspect_foreground_elements

    _, elems, _ = inspect_foreground_elements(max_elements=100, hwnd=win["hwnd"])
    skip_words = frozenset({"skip to main content", "accessibility help", "sign in", "images", "videos", "news", "shopping", "more", "tools", "settings", "privacy", "terms", "sponsored"})
    candidates = [
        e for e in elems
        if e.control_type == "Hyperlink"
        and e.enabled
        and len((e.name or "").strip()) > 4
        and e.y > 140
        and not (e.name or "").strip().lower().startswith(("sponsored", "ad ", "ad·"))
        and (e.name or "").strip().lower() not in skip_words
    ]
    if expected_domain:
        candidates = [e for e in candidates if expected_domain.split(".")[0] in (e.name or "").lower()]
    if not candidates:
        return CapabilityOutcome(
            ok=False,
            summary="Unmanaged Chrome UIA cannot verify link destination URLs or match organic domain links here. Attach CDP or run 'launch managed browser' for full link verification.",
            detail={"method": "uia_visible"},
            error="no_result_link_found",
        )
    first = candidates[0]
    res = act_on_element(first.idx, "click")
    return CapabilityOutcome(
        ok=bool(res.get("ok")),
        summary=f"Activated visible UIA hyperlink ({first.name[:70]}) [method=uia_visible]" if res.get("ok") else str(res.get("error")),
        detail={"element": first.name, "method": "uia_visible", **res},
        verified=bool(res.get("ok")),
        error=res.get("error"),
    )


def _handle_browser_read_page(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would inspect visible non-sensitive browser text", dry_run=True)
    mgr = get_browser_session_manager()
    st = mgr.status()
    if st.get("method") in ("skydive_managed", "attached_cdp"):
        try:
            title_url = _run_coro(mgr.cdp_eval_json("({title: document.title, url: location.href})"))
            links = _run_coro(mgr.cdp_list_links())
            return CapabilityOutcome(
                ok=True,
                summary=f"Read {len(links)} visible link(s) from {title_url.get('url', '')} [{st['method']}]",
                detail={"method": st["method"], "page": title_url, "links": links[:25]},
                verified=True,
            )
        except Exception:
            pass
    ok_win, win = _focus_active_browser("")
    if not ok_win or win is None:
        return CapabilityOutcome(ok=False, summary="No open browser window found.", error="browser_not_running")
    from ..act.win_uia import inspect_foreground_elements

    _, elems, _ = inspect_foreground_elements(max_elements=70, hwnd=win["hwnd"])
    snippets = [
        f"{e.name}" + (f": {e.value}" if e.value else "")
        for e in elems
        if (e.name or e.value) and not e.is_password
    ][:30]
    return CapabilityOutcome(
        ok=True,
        summary=f"Read {len(snippets)} visible accessible items from {win['title']} [method=uia_visible]",
        detail={"method": "uia_visible", "window": win, "items": snippets},
        verified=True,
    )


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="browser.session_status",
            name="Inspect Browser Session Connection",
            family="browser",
            description="Report whether Skydive is connected via Skydive-managed CDP, attached localhost CDP, or visible UIA only.",
            patterns=("check browser session", "browser connection status"),
            aliases=("browser_session", "browser_status"),
            params=(ParamRule("port", "int", required=False, default=0, min_value=0, max_value=65535),),
            required_permission="desktop:observe",
            examples=("check browser session",),
            handler=_handle_session_status,
        ),
        CapabilitySpec(
            capability_id="browser.attach",
            name="Attach to Localhost Chromium CDP",
            family="browser",
            description="Attach strictly to an existing localhost Chromium remote debugging endpoint without touching cookies/credentials.",
            patterns=("attach to chrome", "attach browser on port <port>"),
            aliases=("attach_browser", "attach_cdp"),
            params=(
                ParamRule("port", "int", required=False, default=9222, min_value=1, max_value=65535),
                ParamRule("host", "string", required=False, default="127.0.0.1"),
            ),
            required_permission="browser:launch",
            examples=("attach to chrome",),
            handler=_handle_attach_cdp,
        ),
        CapabilitySpec(
            capability_id="browser.launch_managed",
            name="Launch Skydive-Managed Browser Session",
            family="browser",
            description="Launch an isolated Skydive-managed Chrome/Edge session with localhost CDP.",
            patterns=("launch managed browser", "open managed chrome"),
            aliases=("launch_managed_browser", "open_managed_chrome"),
            params=(
                ParamRule("browser", "string", required=False, default="chrome"),
                ParamRule("url", "url", required=False, default="", max_length=512),
            ),
            required_permission="browser:launch",
            offline_available=True,
            examples=("launch managed browser",),
            handler=_handle_launch_managed,
        ),
        CapabilitySpec(
            capability_id="browser.open_url",
            name="Open Website URL",
            family="browser",
            description="Open a validated HTTP/HTTPS website via active CDP session or installed browser launch.",
            patterns=("open <url>", "go to <url>", "navigate to <url>"),
            aliases=("open_url", "navigate", "goto"),
            params=(
                ParamRule("url", "url", required=True, max_length=512),
                ParamRule("browser", "string", required=False, default=""),
            ),
            required_permission="browser:launch",
            offline_available=False,
            examples=("open https://example.com", "go to github.com"),
            handler=_handle_open_url,
        ),
        CapabilitySpec(
            capability_id="browser.search",
            name="Web Search",
            family="browser",
            description="Search Google in the active CDP session or selected installed browser.",
            patterns=("search for <query>", "search <query> in chrome", "search google for <query>"),
            aliases=("search_web", "google_search"),
            params=(
                ParamRule("query", "string", required=True, max_length=300),
                ParamRule("browser", "string", required=False, default=""),
                ParamRule("exact", "bool", required=False, default=False),
            ),
            required_permission="browser:launch",
            offline_available=False,
            examples=("search AI in chrome", "search google for Python tutorials"),
            handler=_handle_browser_search,
        ),
        CapabilitySpec(
            capability_id="browser.refresh",
            name="Refresh Page",
            family="browser",
            description="Reload the active browser tab.",
            patterns=("refresh page", "reload page"),
            aliases=("refresh_page", "reload_tab"),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("refresh page",),
            handler=lambda p, c: _handle_browser_tab_nav("refresh", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.back",
            name="Browser Back",
            family="browser",
            description="Navigate backward in the active browser tab.",
            patterns=("go back", "browser back"),
            aliases=("browser_back",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("go back",),
            handler=lambda p, c: _handle_browser_tab_nav("back", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.forward",
            name="Browser Forward",
            family="browser",
            description="Navigate forward in the active browser tab.",
            patterns=("go forward", "browser forward"),
            aliases=("browser_forward",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("go forward",),
            handler=lambda p, c: _handle_browser_tab_nav("forward", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.home",
            name="Browser Homepage",
            family="browser",
            description="Open the browser homepage (Alt+Home).",
            patterns=("open homepage", "go home"),
            aliases=("browser_home",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("open homepage",),
            handler=lambda p, c: _handle_browser_tab_nav("home", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.new_tab",
            name="Open New Tab",
            family="browser",
            description="Open a new tab in the active browser.",
            patterns=("open new tab", "new tab"),
            aliases=("new_tab",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("new tab",),
            handler=lambda p, c: _handle_browser_tab_nav("new_tab", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.close_tab",
            name="Close Current Tab",
            family="browser",
            description="Close the active tab natively while preserving unsaved-changes beforeunload dialogs.",
            patterns=("close tab", "close current tab"),
            aliases=("close_tab",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            requires_confirmation=False,
            destructive=False,
            examples=("close current tab",),
            handler=lambda p, c: _handle_browser_tab_nav("close_tab", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.next_tab",
            name="Next Tab",
            family="browser",
            description="Switch to the next browser tab (Ctrl+Tab).",
            patterns=("next tab", "switch to next tab"),
            aliases=("next_tab",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("next tab",),
            handler=lambda p, c: _handle_browser_tab_nav("next_tab", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.prev_tab",
            name="Previous Tab",
            family="browser",
            description="Switch to the previous browser tab (Ctrl+Shift+Tab).",
            patterns=("previous tab", "switch to previous tab"),
            aliases=("prev_tab",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("previous tab",),
            handler=lambda p, c: _handle_browser_tab_nav("prev_tab", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.duplicate_tab",
            name="Duplicate Tab",
            family="browser",
            description="Duplicate the current browser tab.",
            patterns=("duplicate tab",),
            aliases=("duplicate_tab",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("duplicate tab",),
            handler=lambda p, c: _handle_browser_tab_nav("duplicate_tab", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.bookmarks_view",
            name="View Bookmarks",
            family="browser",
            description="Open the Browser Bookmark Manager (Ctrl+Shift+O).",
            patterns=("view bookmarks", "open bookmarks"),
            aliases=("view_bookmarks",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("view bookmarks",),
            handler=lambda p, c: _handle_browser_tab_nav("bookmarks_view", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.bookmark_add",
            name="Add Bookmark",
            family="browser",
            description="Bookmark the active browser page (Ctrl+D).",
            patterns=("add bookmark", "bookmark this page"),
            aliases=("add_bookmark",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("bookmark this page",),
            handler=lambda p, c: _handle_browser_tab_nav("bookmark_add", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.downloads_open",
            name="Open Browser Downloads",
            family="browser",
            description="Open browser downloads view (Ctrl+J).",
            patterns=("open browser downloads", "show downloads in browser"),
            aliases=("browser_downloads",),
            params=(ParamRule("browser", "string", required=False, default=""),),
            required_permission="desktop:act",
            examples=("open browser downloads",),
            handler=lambda p, c: _handle_browser_tab_nav("downloads_open", p, c),
        ),
        CapabilitySpec(
            capability_id="browser.open_first_result",
            name="Open Verified Organic Search Result",
            family="browser",
            description="Verify organic link destination hostname (excluding ads/deceptive domains) and navigate.",
            patterns=("open the first result", "click verified result <expected_domain>"),
            aliases=("open_first_result", "click_verified_result"),
            params=(
                ParamRule("browser", "string", required=False, default=""),
                ParamRule("expected_domain", "string", required=False, default="", max_length=120),
                ParamRule("query", "string", required=False, default="", max_length=120),
            ),
            required_permission="desktop:act",
            offline_available=False,
            examples=("open the first result",),
            handler=_handle_browser_open_first_result,
        ),
        CapabilitySpec(
            capability_id="browser.read_visible_text",
            name="Read Visible Page Text",
            family="browser",
            description="Read visible links/controls via CDP or UIA while redacting passwords.",
            patterns=("read page text", "read visible browser text"),
            aliases=("read_page_text",),
            required_permission="desktop:observe",
            examples=("read page text",),
            handler=_handle_browser_read_page,
        ),
    ]

"""Family I: Opt-In Win32 Clipboard Capabilities (never monitors clipboard continuously)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Any

from .core_types import CapabilityContext, CapabilityOutcome
from .keyboard import _send_keys
from .registry import CapabilitySpec, ParamRule

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def _win32_read_clipboard() -> str:
    if sys.platform != "win32":
        return ""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.GetClipboardData.restype = wintypes.HGLOBAL

    if not user32.OpenClipboard(None):
        raise OSError("Could not open Windows clipboard")
    try:
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return ""
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _win32_write_clipboard(text: str) -> None:
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]

    raw = (text + "\x00").encode("utf-16-le")
    if not user32.OpenClipboard(None):
        raise OSError("Could not open Windows clipboard")
    try:
        user32.EmptyClipboard()
        if not text:
            return
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
        if not hmem:
            raise MemoryError("GlobalAlloc failed")
        ptr = kernel32.GlobalLock(hmem)
        ctypes.memmove(ptr, raw, len(raw))
        kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            raise OSError("SetClipboardData failed")
    finally:
        user32.CloseClipboard()


def _win32_clipboard_format() -> str:
    if sys.platform != "win32":
        return "unknown"
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    if not user32.OpenClipboard(None):
        return "unavailable"
    try:
        if user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return "text"
        if user32.IsClipboardFormatAvailable(2):  # CF_BITMAP
            return "image"
        if user32.IsClipboardFormatAvailable(15):  # CF_HDROP
            return "files"
        return "empty"
    finally:
        user32.CloseClipboard()


def _handle_copy_text(params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    text = str(params.get("text") or "")
    if not text:
        return CapabilityOutcome(ok=False, summary="Supply text, URL, or path to copy.", error="missing_text")
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would copy {len(text)} char(s) to clipboard", dry_run=True)
    writer = ctx.clipboard_write_override or _win32_write_clipboard
    writer(text)
    return CapabilityOutcome(ok=True, summary=f"Copied {len(text)} char(s) to clipboard", verified=True)


def _handle_read_clipboard(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would read clipboard with explicit confirmation", dry_run=True)
    reader = ctx.clipboard_read_override or _win32_read_clipboard
    val = reader()
    preview = val[:240]
    return CapabilityOutcome(
        ok=True,
        summary=f"Read {len(val)} char(s) from clipboard",
        detail={"text": val[:4000], "preview": preview},
        verified=True,
    )


def _handle_clear_clipboard(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary="[dry-run] Would clear clipboard after confirmation", dry_run=True)
    writer = ctx.clipboard_write_override or _win32_write_clipboard
    writer("")
    return CapabilityOutcome(ok=True, summary="Clipboard cleared", verified=True)


def _handle_clipboard_format(_params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.clipboard_read_override is not None:
        val = ctx.clipboard_read_override()
        fmt = "text" if val else "empty"
    else:
        fmt = _win32_clipboard_format()
    return CapabilityOutcome(ok=True, summary=f"Clipboard format: {fmt}", detail={"format": fmt}, verified=True)


def _handle_selection_clipboard(op: str, _params: dict[str, Any], ctx: CapabilityContext) -> CapabilityOutcome:
    if ctx.dry_run:
        return CapabilityOutcome(ok=True, summary=f"[dry-run] Would {op} clipboard selection", dry_run=True)
    _send_keys(["control", "c" if op == "copy_selection" else "v"])
    return CapabilityOutcome(ok=True, summary=f"Sent {'Ctrl+C' if op == 'copy_selection' else 'Ctrl+V'}", verified=True)


def get_capability_specs() -> list[CapabilitySpec]:
    return [
        CapabilitySpec(
            capability_id="clipboard.copy_text",
            name="Copy Text to Clipboard",
            family="clipboard",
            description="Copy supplied text, URL, or file path directly to the Windows clipboard.",
            patterns=("copy text <text>", "copy url <text>", "copy path <text>"),
            aliases=("copy_text", "copy_url", "copy_path"),
            params=(ParamRule("text", "string", required=True, max_length=16000),),
            required_permission="desktop:act",
            examples=('copy url "https://example.com"',),
            handler=_handle_copy_text,
        ),
        CapabilitySpec(
            capability_id="clipboard.copy_selection",
            name="Copy Selected Text",
            family="clipboard",
            description="Copy the user's currently selected text (Ctrl+C).",
            patterns=("copy selection", "copy selected text"),
            aliases=("copy_selection",),
            required_permission="desktop:act",
            examples=("copy selected text",),
            handler=lambda p, c: _handle_selection_clipboard("copy_selection", p, c),
        ),
        CapabilitySpec(
            capability_id="clipboard.paste",
            name="Paste From Clipboard",
            family="clipboard",
            description="Paste clipboard content into focused window (Ctrl+V) or supplied text.",
            patterns=("paste", "paste text"),
            aliases=("paste",),
            required_permission="desktop:act",
            examples=("paste",),
            handler=lambda p, c: _handle_selection_clipboard("paste", p, c),
        ),
        CapabilitySpec(
            capability_id="clipboard.read",
            name="Read Clipboard",
            family="clipboard",
            description="Read current clipboard text on explicit user request (requires confirmation).",
            patterns=("read clipboard", "what is in my clipboard"),
            aliases=("read_clipboard",),
            required_permission="desktop:observe",
            requires_confirmation=True,
            examples=("read clipboard",),
            handler=_handle_read_clipboard,
        ),
        CapabilitySpec(
            capability_id="clipboard.clear",
            name="Clear Clipboard",
            family="clipboard",
            description="Clear clipboard contents (requires confirmation).",
            patterns=("clear clipboard",),
            aliases=("clear_clipboard",),
            required_permission="desktop:act",
            requires_confirmation=True,
            destructive=True,
            examples=("clear clipboard",),
            handler=_handle_clear_clipboard,
        ),
        CapabilitySpec(
            capability_id="clipboard.format",
            name="Check Clipboard Format",
            family="clipboard",
            description="Check whether the clipboard contains text, image, files, or is empty.",
            patterns=("check clipboard format",),
            aliases=("clipboard_format",),
            required_permission="desktop:observe",
            examples=("check clipboard format",),
            handler=_handle_clipboard_format,
        ),
    ]

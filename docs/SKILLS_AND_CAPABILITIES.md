# ORVANTA Universal Command Engine & Extensible Skills Ecosystem

> Powered by the Skydive (`skydive_agent`) × OpenJarvis runtime engine.

ORVANTA routes local commands and enabled declarative skills through a centralized `CapabilityRegistry`, natural-language `intent_router`, and the shared `UnifiedActionPipeline` (`SafetyGate` + `KillSwitch` + `ObservableExecutor`).

## Core Modules

- **Capability Registry (`agent/src/skydive_agent/capabilities/`)**:
  - `applications`: Open, graceful `WM_CLOSE`, focus/switch, minimize/maximize/restore, show desktop, list running/installed apps, locate registered app paths.
  - `browser`: Validated URL opening, Google search, tab navigation, bookmarks/downloads shortcuts, first-result hyperlink click via UIA, visible accessible text reading (never touches cookies or tokens).
  - `scrolling`: Directional scrolling (`up`/`down`/`left`/`right`), speed (`slightly`/`slowly`/`normal`/`quickly`), pages, top/bottom, focus-monitored bounded continuous scrolling, scroll-to-element.
  - `mouse`: UIA-first element click/activate with ambiguity clarification, plus normalized `0..1000` coordinate fallback.
  - `keyboard` & `text`: Foreground-window-verified typing, validated shortcuts, select all, save, find, newline, confirmed clear field.
  - `filesystem`: Traversal-checked user path resolution, protected OS/credential guards, no silent overwrites, folder/file creation/read/append/list/sort/search/properties/duplicates/recent files, confirmed copy/move/rename/delete/organize Downloads.
  - `system`, `clipboard`, `accessibility`, `productivity`, `media`: OS/CPU/RAM/disk/battery/network/time info, Windows utility launchers, confirmed WorkStation lock, Win32 audio keys, PNG screenshots, opt-in Win32 clipboard (`read`/`clear` require confirmation), UIA tree inspection, project folders, multi-app workspaces, media keys.
- **Declarative Skills (`agent/src/skydive_agent/skills_system/` & `builtin_skills/`)**:
  - Five built-in declarative packs: `browser`, `windows`, `filesystem`, `productivity`, `system_media`.
  - Schema-enforced `manifest.json`, `commands.json`, `workflows.json` — rejects executable script keys (`code`, `exec`, `eval`, `python_code`, `shell`), `.py`/`.bat`/`.ps1` files, archive zip-slip paths, undeclared capabilities/permissions, and installs without explicit `trust_approved=True`.
  - Enable/disable toggles and custom packages stored isolated under `%APPDATA%\Skydive\skills\`.
- **Mode Separation (`inference_policy.py`)**:
  - `LOCAL`: Zero cloud, local LLM, OpenJarvis, or vision inference calls.
  - `HYBRID` (default): Deterministic capabilities + enabled skills first; delegates to OpenJarvis only when enabled (zero hidden NVIDIA fallback).
  - `OPENJARVIS`: Agent reasoning orchestrated through the shared `UnifiedActionPipeline`.

# ORVANTA Desktop (`orvanta-desktop`)

<p align="left">
  <img src="app/assets/skydive-icon.png" alt="ORVANTA / Skydive Desktop Icon" width="64" />
</p>

**ORVANTA Desktop** is an open-source, local-first **Windows 10/11 desktop automation and AI agent platform** built on the **Skydive × OpenJarvis** execution architecture (`Tauri v2` + `Rust` + `React/TypeScript` + `Python 3.13`).

It combines deterministic offline computer control, declarative extensible skills, Windows UI Automation, localhost Chrome DevTools Protocol (CDP) browser management, optional Windows SAPI5 spoken feedback, and optional AI/OpenJarvis reasoning behind one unified `SafetyGate`.

> **Compatibility Note:** Internal Python module names (`skydive_agent`), the Rust crate (`skydive-desktop`), environment variables (`SKYDIVE_DATA_DIR`), and user data paths (`%APPDATA%\Skydive`) are preserved to keep existing user settings, Windows Credential Manager entries, and portable bundles backward-compatible.

---

## Key Capabilities & Feature Matrix

| Area | Status | Notes |
|---|---|---|
| **Local Mode (`LOCAL`) Deterministic Engine** | Tested (headless CI + offline subprocess) | Executes 87 registered capabilities across 12 families with `0` cloud/LLM inference calls (`inference_policy.py`). Offline local ONNX ASR remains allowed. |
| **Hybrid & OpenJarvis Orchestration** | Tested (unit/integration + mock tool gate) | Default `HYBRID` mode runs deterministic local capabilities first; delegates contextual tasks to vendored Apache-2.0 OpenJarvis (`orchestrator`, `native_react`, `simple`) only when enabled. |
| **Browser Session & Result Safety** | Tested (mock CDP + real Chrome CDP live gate) | Explicitly tracks `skydive_managed`, localhost-only `attached_cdp`, or `uia_visible`; validates exact hostnames, blocks deceptive domains (`youtube.com.example.com`), preserves `beforeunload` warnings, and never touches cookies/tokens. |
| **Scroll Detection & Verification** | Tested (UIA pattern + mock/real Chrome CDP) | Checks `IUIAutomationScrollPattern`, CDP `scrollBy`/`scrollTop`, and viewport movement before reporting success; supports nested containers & KillSwitch cancellation. |
| **Declarative Skills Manager** | Tested (headless CI + portable build) | 5 built-in declarative packs (`browser`, `windows`, `filesystem`, `productivity`, `system_media`) + custom trust-gated `.zip`/folder JSON skills with script rejection (`eval`/`exec`/`.py` blocked). |
| **Emergency KillSwitch & Confirmations** | Tested (Rust hook + E2E) | Global low-level double-`Esc` (`WH_KEYBOARD_LL`) + live UI confirmation cards for destructive filesystem/system operations (`fs.delete`, `app.open` dangerous args, `sys.lock`, `clipboard.clear`). |
| **Portable Windows Bundle & Installers** | Tested (NSIS & WiX build + stripped-`PATH` smoke) | Self-contained Python `3.13.5` embeddable runtime (`brain\python.exe`), `Skydive.exe`, NSIS `-setup.exe`, and `.msi` installers requiring no host Python, Rust, or Node.js. |
| **Voice Dictation & SAPI5 TTS** | Partially hardware-dependent | Registry SAPI5 enumeration (`TTS_MS_*`), STA-safe playback interruption, RMS VAD auto-stop, and `FakeSTT` are unit-tested; live physical mic transcription & SAPI audio depend on local hardware/packs. |
| **Cloud AI Providers (NVIDIA NIM, OpenRouter, etc.)** | External API / Key Required | Requires valid user API credentials in Windows Credential Manager (`Settings -> AI Model Provider`) or environment variables. |

---

## Interface Overview

The Tauri v2 floating companion runs in **Compact Bar** (status badge, Push-to-Talk mic `Ctrl+Space`, command input with non-auto-executing suggestions, Execute/Stop controls) and **Expanded Workspace** (`Timeline`, `Screen & UI`, `Skills`, `History`, `Settings`).

_UI screenshots are welcomed from contributors — see [docs/GOOD_FIRST_ISSUES.md](docs/GOOD_FIRST_ISSUES.md)._

---

## Execution Modes (`inference_policy.py`)

- **`LOCAL` Mode:** Strictly blocks all cloud LLMs, local LLMs, cloud STT, vision calls, and OpenJarvis inference at the dispatch boundary (`allowed_total == 0`). Works completely offline for local apps, filesystems, windows, accessibility inspection, system utilities, and saved routines, plus local offline ASR.
- **`HYBRID` Mode (Default):** Recognizes and executes deterministic commands and enabled skills locally first (zero AI calls); delegates complex contextual tasks to OpenJarvis **only** when OpenJarvis is enabled (never falls back silently to hidden inference).
- **`OPENJARVIS` Mode:** Executes tasks via the selected OpenJarvis agent (`openjarvis:orchestrator`, `openjarvis:react`, `openjarvis:simple`) while routing every action through Skydive's shared `UnifiedActionPipeline` and `SafetyGate`.

---

## Architecture Overview

```text
ORVANTA Desktop (Tauri v2 / Rust: app/desktop/src)
  ├── Global Hotkeys (Ctrl+Space), System Tray, Double-Esc KillSwitch (WH_KEYBOARD_LL)
  ├── Windows Credential Manager (Skydive/api/<vendor>)
  └── React + TypeScript Floating UI (app/frontend/src)
        │  Authenticated 127.0.0.1 HTTP + WebSocket Bridge
        ▼
Python Agent Brain (agent/src/skydive_agent/desktop_bridge.py)
  ├── inference_policy.py  ──► Enforces LOCAL / HYBRID / OPENJARVIS
  ├── intent_router.py     ──► Normalizes & plans compound workflows
  ├── capabilities/        ──► 87 validated capabilities (12 families)
  ├── skills_system/       ──► Declarative SkillManager & builtin_skills/
  ├── browser_session.py   ──► Managed/localhost CDP + safe URL filtering
  ├── action_protocol.py   ──► TypedAction + UnifiedActionPipeline + SafetyGate
  └── openjarvis_bridge/   ──► In-process OpenJarvis runtime (agent/src/openjarvis)
```

---

## Supported Capability Families & Skills Ecosystem

`CapabilityRegistry` ([capabilities/](agent/src/skydive_agent/capabilities/)) currently registers **87 distinct capabilities** across **12 families** (counted separately from `134` aliases and phrase variants):
- `applications`, `browser`, `scrolling`, `mouse`, `keyboard`, `text`, `filesystem`, `system`, `clipboard`, `accessibility`, `productivity`, `media`

Five built-in declarative packs ship in [agent/src/skydive_agent/builtin_skills/](agent/src/skydive_agent/builtin_skills/): `browser`, `windows`, `filesystem`, `productivity`, `system_media`. Custom declarative skills (`.zip` or folder containing `manifest.json`, `commands.json`, `workflows.json`) require explicit user trust approval and reject executable scripts or unsafe permissions. See [docs/SKILLS_AND_CAPABILITIES.md](docs/SKILLS_AND_CAPABILITIES.md).

---

## Installation & Quick Start

### End Users (Windows 10/11 x64)
1. Download the NSIS installer (`Skydive_0.1.0_x64-setup.exe`), WiX `.msi`, or portable `dist\Skydive\` archive (once published under Releases).
2. No Python, Rust, or Node.js installation is required.
3. Optional: Configure AI provider keys under **Settings** (stored in Windows Credential Manager) or switch execution mode to **LOCAL** for zero-key deterministic operation.

### Developers (Building From Source)

Prerequisites: **Windows 10 (`19041+`) / Windows 11 x64**, **WebView2**, **Python `3.11–3.13` x64**, **`uv`**, **Node.js `20+`**, **Rust `>= 1.77` + VS C++ Build Tools**:

```powershell
# 1. Install Python & frontend dependencies
.\scripts\setup.ps1

# 2. Verify host environment
.\scripts\doctor.ps1

# 3. Launch in development mode (Vite :1420 + Tauri + Python brain)
.\scripts\dev.ps1

# 4. Build standalone portable bundle + NSIS/MSI installers
.\scripts\build.ps1
```

---

## Testing

```powershell
# Headless unit, safety, policy, skill & mock CDP tests (no API keys needed)
agent\.venv\Scripts\python.exe -m pytest tests\unit -v

# Rust desktop host tests
cargo test --manifest-path app\desktop\Cargo.toml

# Frontend TypeScript check & Vite build
npm --prefix app\frontend run build

# Interactive Windows desktop E2E tests (run on an unlocked desktop session)
agent\.venv\Scripts\python.exe -m pytest tests\e2e -k "not test_04" -v
agent\.venv\Scripts\python.exe -m pytest tests\e2e -k test_04 -v
```

---

## Contributing & Community

We welcome external contributors! Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request:
- Browse starter tasks in [docs/GOOD_FIRST_ISSUES.md](docs/GOOD_FIRST_ISSUES.md)
- Respect our [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) and [SUPPORT.md](SUPPORT.md)
- Sign off commits with **DCO** (`git commit -s` — documented contributor requirement; contributors retain copyright in original contributions with no CLA required)
- Report security vulnerabilities privately per [SECURITY.md](SECURITY.md)

---

## Licensing & Upstream Attribution

This repository contains components under compatible permissive licenses — **not** every vendored or upstream file is governed solely by a single root copyright notice:

| Component / Path | License | Copyright / Notice | Location |
|---|---|---|---|
| **Root Project & Original ORVANTA / Skydive Additions** (`capabilities/`, `skills_system/`, `intent_router.py`, `desktop_bridge.py`, UI/Rust upgrades) | **MIT License** | Retains root `Copyright (c) 2026 Skydive Contributors` (`LICENSE`); ORVANTA original contributions licensed under MIT | [LICENSE](LICENSE) |
| **Freefall-derived Python Agent Modules** (`107` shared-ancestry modules in `agent/src/skydive_agent/`) | **MIT License** | Retains upstream attribution (`Copyright (c) 2026 Freefall contributors`) | [THIRD_PARTY_LICENSES/Freefall-MIT.txt](THIRD_PARTY_LICENSES/Freefall-MIT.txt) |
| **Open-Skydive-derived Architecture & Code** (`86` overlapping modules & desktop companion base) | **MIT License** | Retains upstream attribution (`Copyright (c) 2026 Freefall contributors`, `Copyright (c) 2026 Open Skydive contributors`) | [THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt](THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt) |
| **Vendored OpenJarvis Core Primitives** (`agent/src/openjarvis/`) | **Apache License 2.0** | Upstream Apache-2.0 copyright & license preserved verbatim (`commit 4faf0f1`) | [agent/src/openjarvis/LICENSE](agent/src/openjarvis/LICENSE) |
| **Third-Party Python / Node / Rust Packages** | MIT, BSD-2/3, Apache-2.0, PSF-2.0, ISC, MPL-2.0 (`certifi`) | Retained by respective upstream authors (0 GPL/LGPL dependencies audited) | [NOTICE.md](NOTICE.md) |

ORVANTA does not claim copyright ownership of upstream Freefall, Open-Skydive, or OpenJarvis code. See [NOTICE.md](NOTICE.md), [CHANGELOG.md](CHANGELOG.md), and technical docs in [docs/](docs/).

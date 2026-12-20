# Changelog — ORVANTA Desktop (`orvanta-desktop`)

## [Unreleased / Initial ORVANTA Repository Preparation]

### Branding & Repository Preparation
- Prepared **ORVANTA** public GitHub documentation (`README.md`, `SECURITY.md`, `NOTICE.md`, `CHANGELOG.md`, `.env.example`, selective root-anchored `.gitignore`) while keeping internal module/crate compatibility identifiers (`skydive_agent`, `skydive-desktop`, `%APPDATA%\Skydive`) and existing `LICENSE` (`Copyright (c) 2026 Skydive Contributors`) intact.
- Preserved verbatim upstream MIT & Apache-2.0 licenses in `THIRD_PARTY_LICENSES/Freefall-MIT.txt`, `THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt`, and `agent/src/openjarvis/LICENSE`.
- Disabled automatic `%USERPROFILE%\.hermes\.env` loading by default in `providers/nvidia.py` (opt-in via `SKYDIVE_ALLOW_HERMES_ENV=1` only).
- Sanitized local developer username references from documentation and unit tests and verified `configs/default.toml` contains non-secret defaults only.

### Desktop Engine, Skills & Hardening Highlights (Skydive × OpenJarvis Architecture)
- **Global Inference Policy (`inference_policy.py`) & Typed Action Protocol (`action_protocol.py`)**: Enforced `local`, `hybrid` (default), and `openjarvis` execution policies across all inference boundaries with `UnifiedActionPipeline` (`SafetyGate`, `KillSwitch`, `ObservableExecutor`).
- **Universal Command Engine & Extensible Skills (`capabilities/`, `intent_router.py`, `skills_system/`, `builtin_skills/`)**:
  - Added 87 registered capabilities across 12 families (`applications`, `browser`, `scrolling`, `mouse`, `keyboard`, `text`, `filesystem`, `system`, `clipboard`, `accessibility`, `productivity`, `media`) with programmatic `build_capability_inventory()`.
  - Added 5 built-in declarative skill packs (`browser`, `windows`, `filesystem`, `productivity`, `system_media`), custom declarative skill install/enable/remove manager with script-rejection checks, saved user workflows, and React **Skills** + input autocomplete UI.
- **Browser Session Management, Scroll Detection & Voice Separation**:
  - Added `BrowserSessionManager` (`skydive_managed`, localhost `attached_cdp`, `uia_visible` fallback), domain-boundary/ad/footer filtering, and `beforeunload`/native-unsaved warning preservation without extra Skydive close prompts.
  - Added UIA `ScrollPattern` + CDP scroll + viewport verification, boundary reporting, and KillSwitch interruption.
  - Separated ASR (`onnx-asr`/loopback/cloud STT) from conversational inference in `LOCAL` mode and added Registry SAPI5 enumeration + STA-thread-safe Windows TTS interruption.
- **Portable Windows x64 Packaging**: Bundled Python 3.13.5 embeddable runtime + wheels into `dist\Skydive\` portable package and NSIS/MSI installers requiring zero host Python, Rust, or Node.js installation.

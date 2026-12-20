# ORVANTA Desktop (`orvanta-desktop`)

**Local-First Windows 10/11 Desktop Automation & AI Agent Platform** powered by the **Skydive × OpenJarvis** execution engine, combining deterministic offline computer control, declarative extensible skills, Windows UI Automation, localhost CDP browser session management, and optional cloud/OpenJarvis reasoning inside a native **Tauri v2 (Rust + React/TypeScript)** desktop host.

> Internal modules retain compatibility identifiers (`skydive_agent`, `skydive-desktop`, `%APPDATA%\Skydive`) to preserve existing settings, credentials, and packaged runtime portability.

---

## Core Architecture

- **Desktop Client (`app/desktop`, `app/frontend`)**:
  - Frameless, always-on-top dark glassmorphic floating command bar, expandable activity timeline, and interactive **Skills Manager** tab
  - System tray integration, global voice push-to-talk hotkey (`Ctrl+Space`), and global low-level double-`Esc` emergency killswitch (`WH_KEYBOARD_LL`)
  - Windows Credential Manager (`CredWriteW`/`CredReadW`) secret storage and self-contained portable **Python 3.13.5** embeddable runtime (`brain\python.exe`) over authenticated localhost IPC (`127.0.0.1`)
- **Universal Command Engine & Extensible Skills (`agent/src/skydive_agent`)**:
  - **Centralized Inference Policy (`inference_policy.py`)**: Enforces `local` (zero LLM/cloud inference; offline deterministic execution + local ASR permitted), `hybrid` (default: deterministic skills/capabilities first, delegating reasoning to OpenJarvis only when enabled), and `openjarvis` modes directly at every provider boundary
  - **Capability Registry & Intent Router (`capabilities/`, `intent_router.py`)**: Typed `TypedAction` protocol across 12 capability families (Applications & Windows, Browser CDP/UIA, Scroll Pattern Detection, Mouse/UIA, Keyboard & Text, Safe Filesystem, Windows System, Opt-In Clipboard, Accessibility, Productivity, Media) submitted through `UnifiedActionPipeline` (`SafetyGate` + `KillSwitch` + `ObservableExecutor`)
  - **Declarative Skills (`skills_system/`, `builtin_skills/`)**: Five built-in declarative packs (`browser`, `windows`, `filesystem`, `productivity`, `system_media`) plus trust-gated custom JSON skill packages (no executable script injection)
  - **Safe Browser & Scroll Control (`browser_session.py`, `capabilities/scrolling.py`)**: Explicit separation of `skydive_managed`, localhost-only `attached_cdp`, and visible UIA control; organic domain boundary checks; native close `beforeunload` & unsaved-dialog preservation; UIA `ScrollPattern` / CDP / viewport movement verification
  - **OpenJarvis Subsystem (`agent/src/openjarvis/`, `agent/src/skydive_agent/openjarvis_bridge/`)**: Optional Apache-2.0 OpenJarvis runtime (`orchestrator`, `native_react`, `simple`), isolated SQLite FTS5 memory, and redacted local traces routed exclusively through Skydive's `SafetyGate`
  - **Modular Voice (`audio/`)**: `sounddevice` push-to-talk with RMS silence VAD auto-stop, offline ONNX STT (`onnx-asr`), loopback `whisper-local`, and STA-safe Windows SAPI5 spoken feedback with instant interruption

---

## Building & Running From Source (Windows 10/11 x64)

### Prerequisites
- Python 3.11–3.13 x64 & [`uv`](https://docs.astral.sh/uv/)
- Rust toolchain (`x86_64-pc-windows-msvc`) & Visual Studio C++ Build Tools
- Node.js 20+ & npm

### Commands

```powershell
# 1. Setup virtual environments and dependencies
.\scripts\setup.ps1

# 2. Verify environment diagnostics
.\scripts\doctor.ps1

# 3. Run in development mode
.\scripts\dev.ps1

# 4. Run tests
agent\.venv\Scripts\python.exe -m pytest tests\unit -v
cargo test --manifest-path app\desktop\Cargo.toml

# 5. Build portable bundle & Windows NSIS/MSI installers
.\scripts\build.ps1
```

No global Python, Rust, or Node.js installation is required on target user machines running the portable bundle or Windows installer.

---

## Documentation & Licensing

- [Skills & Capabilities Architecture](docs/SKILLS_AND_CAPABILITIES.md)
- [OpenJarvis Integration Architecture](docs/OPENJARVIS_INTEGRATION.md)
- [Python Runtime Portability](docs/PYTHON_PORTABILITY.md)
- [Windows Installation & Troubleshooting](docs/WINDOWS_INSTALLATION.md)
- [Security Policy](SECURITY.md)
- [Root License](LICENSE) (`MIT License`, `Copyright (c) 2026 Skydive Contributors`)
- [Third-Party Notices & Attribution](NOTICE.md) and verbatim upstream licenses under [THIRD_PARTY_LICENSES/](THIRD_PARTY_LICENSES/) ([Freefall MIT](THIRD_PARTY_LICENSES/Freefall-MIT.txt), [Open-Skydive MIT](THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt), and [OpenJarvis Apache-2.0](agent/src/openjarvis/LICENSE)) — upstream-derived components retain their original licenses and copyright notices.
- [Changelog](CHANGELOG.md)

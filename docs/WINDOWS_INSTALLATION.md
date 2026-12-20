# ORVANTA Desktop — Windows Installation & Operation Guide

## System Requirements

- **OS**: Windows 10 (build 19041+) or Windows 11 x64
- **WebView2**: Microsoft Edge WebView2 Runtime (pre-installed on Windows 11)
- **Target machine runtime**: No Python, Rust, or Node.js installation is required for the NSIS/MSI installer or portable `dist\Skydive\` bundle; Skydive bundles an isolated Python 3.13.5 Windows x64 embeddable runtime under `brain\`. (Microsoft Visual C++ 2015–2022 x64 Redistributable is only needed if `msvcp140.dll` is absent and local ONNX speech recognition is used.)
- **For building from source**:
  - Python 3.11–3.13 x64
  - [`uv`](https://docs.astral.sh/uv/) Python package manager
  - Rust toolchain (`rustc` / `cargo` via `rustup`, `x86_64-pc-windows-msvc` + Visual Studio C++ Build Tools)
  - Node.js 20+ & npm (with `@tauri-apps/cli` installed by `npm install` in `app\frontend`)

## Quick Setup (From Source)

```powershell
# 1. Verify prerequisites and install Python & frontend dependencies
.\scripts\setup.ps1

# 2. Check system readiness (displays, microphones, UI Automation, Python)
.\scripts\doctor.ps1

# 3. Launch in development mode
.\scripts\dev.ps1
```

## Production Build & Windows Installer

```powershell
.\scripts\build.ps1
```

This creates:
- `dist\Skydive\Skydive.exe` + `dist\Skydive\brain\` (standalone portable bundle with isolated Python 3.13.5 embeddable runtime and preinstalled wheels)
- `app\desktop\target\release\bundle\nsis\Skydive_0.1.0_x64-setup.exe` (NSIS current-user installer installing `Skydive.exe`, Start Menu & Desktop shortcuts, and uninstaller)
- `app\desktop\target\release\bundle\msi\Skydive_0.1.0_x64_en-US.msi` (Windows MSI installer)

See [PYTHON_PORTABILITY.md](PYTHON_PORTABILITY.md) for the bundled Python runtime layout and isolation guarantees.

## Configuration & Security

- **API Keys**: Saved in **Windows Credential Manager** (`Skydive/api/<vendor>`) from **Settings → AI Model Provider**. Keys are never written to JSON/TOML files or logs.
- **Offline Demo Mode**: Select `fake:demo` to test screen observation, planning timeline, and dry-run previews without an API key.
- **Local Models**: Supports Ollama (`http://localhost:11434/v1`) and LM Studio (`http://localhost:1234/v1`).
- **Execution Modes**:
  - `dry-run` (default): Captures screen, runs AI planner and safety checks, injects zero input.
  - `drive`: Executes real Windows `SendInput` mouse/keyboard actions and safe application launches.
  - `background`: Executes Windows UI Automation patterns (`Invoke`, `SetValue`, `Toggle`, `Select`) without moving the pointer when supported by the target app.
  - `guide`: Explains steps without acting.
- **Emergency Stop**: Press `Esc` twice anywhere on Windows (captured via `WH_KEYBOARD_LL`) or click **Stop**. All held modifier keys and mouse buttons are immediately released.
- **Limitations**:
  - Windows User Interface Privilege Isolation (UIPI) prevents non-elevated processes from sending input or receiving `Esc` hooks while an Administrator-elevated window has focus.
  - Per-window screenshot exclusion masks windows by process name (`keepass.exe`, `1password.exe`, `bitwarden.exe`).

# Contributing to ORVANTA Desktop (`orvanta-desktop`)

Welcome! ORVANTA Desktop is a local-first **Windows 10/11** desktop automation and AI agent platform built on the **Skydive × OpenJarvis** architecture (`Tauri v2` + `Rust` + `React/TypeScript` + `Python 3.13`).

We welcome bug fixes, deterministic desktop capabilities, declarative skills, browser/scrolling tests, accessibility improvements, and documentation updates.

---

## Supported Development Environment

Based strictly on [scripts/setup.ps1](scripts/setup.ps1) and [docs/WINDOWS_INSTALLATION.md](docs/WINDOWS_INSTALLATION.md):

- **OS:** Windows 10 (Build `19041+`) or Windows 11 x64
- **Microsoft Edge WebView2 Runtime** (pre-installed on Windows 11)
- **Python:** `3.11`–`3.13` x64 (tested on Python `3.13.5`) + [`uv`](https://docs.astral.sh/uv/) (`winget install astral-sh.uv`)
- **Node.js:** `20+` and `npm`
- **Rust toolchain:** Rust `>= 1.77` (`rustup`, `x86_64-pc-windows-msvc`) + Visual Studio C++ Build Tools (for native compilation)

---

## Getting Started & Local Setup

Clone the repository and run the setup script (this creates `agent\.venv` and installs `app\frontend\node_modules` including `@tauri-apps/cli`):

```powershell
# 1. Automated setup (Windows PowerShell 5.1+)
.\scripts\setup.ps1

# 2. Verify host readiness (displays, microphones, UIA, Python, browsers)
.\scripts\doctor.ps1
```

### Manual Step-by-Step Setup (Equivalent)

```powershell
# Python environment
uv venv agent\.venv --python python
uv pip install --python agent\.venv\Scripts\python.exe -e "agent[dev,local-stt]"

# Node.js frontend
npm --prefix app\frontend install

# Rust check
cargo check --manifest-path app\desktop\Cargo.toml
```

---

## Running & Building

- **Development Mode** (Vite `:1420` + Tauri Rust host + Python brain):
  ```powershell
  .\scripts\dev.ps1
  ```
- **Production Portable Bundle + Windows Installers** (NSIS `.exe` + WiX `.msi` using embedded Python `3.13.5`):
  ```powershell
  .\scripts\build.ps1
  ```
- **Bundled Portable Diagnostics**:
  ```powershell
  .\scripts\doctor.ps1 -BundledOnly
  ```

---

## Testing Guide

### 1. Headless CI / Unit Tests (Safe Without API Keys or Live GUI)

```powershell
# Python unit, safety, policy, skill, and mock CDP tests
agent\.venv\Scripts\python.exe -m pytest tests\unit -v

# Rust host tests (CredMan normalization & double-Esc KillSwitch hook)
cargo test --manifest-path app\desktop\Cargo.toml

# Frontend TypeScript check + production Vite build
npm --prefix app\frontend run build
```

### 2. Interactive Desktop / Hardware Tests (Local Unlocked Desktop Only)

Interactive tests launch real apps (`Notepad.exe`, browsers), inject Win32 `SendInput`, inspect live UI Automation, and test microphone/voice pipelines:

```powershell
agent\.venv\Scripts\python.exe -m pytest tests\e2e -k "not test_04" -v
agent\.venv\Scripts\python.exe -m pytest tests\e2e -k test_04 -v
```

> **Note:** On Windows Python 3.13, `test_04_execute_harmless_mouse_action` is run separately when combined with `test_02` due to single-process Tcl/Tk teardown behavior.

**Requirement for New Capabilities & Skills:**
Every new capability or declarative skill PR **must** include:
1. Parser / intent-routing tests (phrasing variants, incomplete/ambiguous prompts, and negative/destructive rejection checks).
2. Capability schema validation & execution tests (failure states, boundaries, cancellation).
3. `SafetyGate` / `UnifiedActionPipeline` confirmation & protected-path verification.

---

## Architecture & Coding Conventions

- **`agent/src/skydive_agent/`**: Python brain (`desktop_bridge.py`), centralized `inference_policy.py`, shared `action_protocol.py` (`TypedAction` + `UnifiedActionPipeline`), `capabilities/`, `intent_router.py`, `skills_system/`, declarative `builtin_skills/`, `browser_session.py`, `safety/` (`SafetyGate`, `KillSwitch`), and `audio/`.
- **`agent/src/openjarvis/`** & **`openjarvis_bridge/`**: Vendored Apache-2.0 OpenJarvis runtime primitives wrapped safely behind Skydive's `SafetyGate` and SQLite FTS5 store.
- **`app/desktop/src/`**: Rust Tauri v2 desktop host, tray/shortcut registration (`Ctrl+Space`), `WH_KEYBOARD_LL` double-`Esc` hook, Windows Credential Manager bridge (`credman.rs`), and brain process supervisor (`brain_proc.rs`).
- **`app/frontend/src/`**: React 19 + TypeScript UI (`App.tsx`, `SettingsPanel.tsx`, `SkillsPanel.tsx`, `ObservationPanel.tsx`, `ConfirmCard.tsx`).

### Stability & Naming Constraints

Do **not** rename internal Python package identifiers (`skydive_agent`), Rust crate names (`skydive-desktop`), environment variables (`SKYDIVE_DATA_DIR`), or `%APPDATA%\Skydive` paths without an approved migration plan. Preserve existing upstream headers and `THIRD_PARTY_LICENSES/`.

---

## Branch Naming, Commits, and PR Requirements

- **Branch naming:** `feat/<short-topic>`, `fix/<short-topic>`, `docs/<short-topic>`, `test/<short-topic>`, `chore/<short-topic>`
- **Commit format:** [Conventional Commits](https://www.conventionalcommits.org/) with a **Developer Certificate of Origin (DCO)** sign-off (`git commit -s`), currently documented as a contributor requirement rather than an enforced blocking CI check:
  ```text
  feat(skills): add window snapping declarative skill

  Signed-off-by: Your Name <you@example.com>
  ```
- **Pull requests:** Complete [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md). Do not open PRs directly pushing to `main`; wait for CI checks and maintainer review (`@HxrshTheDev`).

---

## Security & Privacy Expectations

- **Never bypass `SafetyGate` or `UnifiedActionPipeline`.**
- **Never invoke AI inference in `LOCAL` mode** (`inference_policy.py` must keep `allowed_total == 0`). Offline local ASR remains permitted.
- **Never commit secrets, `.env` files, Credential Manager dumps, SQLite DBs, cookies, or personal Windows paths.**
- **Custom skills must stay purely declarative** (`manifest.json`, `commands.json`, `workflows.json`) with zero executable scripts or `eval`/`exec`.
- Report security issues privately per [SECURITY.md](SECURITY.md).

---

## Contributor Licensing & DCO Policy

- Contributions to ORVANTA's original/root codebase are accepted under the repository's **MIT License** ([LICENSE](LICENSE)), unless targeting upstream-attributed components (such as vendored Apache-2.0 files in `agent/src/openjarvis/`), which follow their respective component license.
- **Contributors retain copyright** in their original contributions. We do **not** require a Contributor License Agreement (CLA) or copyright assignment.
- Using `git commit -s` (`Signed-off-by`) certifies the **Developer Certificate of Origin (DCO 1.1)** — confirming you wrote or have the right to submit the code under the applicable open-source license. Note: DCO sign-off is currently a **documented contributor requirement** rather than an enforced automated CI check.

---

## Recommended GitHub `main` Branch Protection Settings (Single-Maintainer)

Configure these repository rules on GitHub (`Settings -> Branches`):
- Require a pull request before merging onto `main`
- Require passing CI status checks (`Secret Scan (Gitleaks)`, `Python Unit Tests & Compile Check (Windows Headless)`, `Frontend TypeScript Check & Vite Build`, `Rust Desktop Host Check & Unit Tests`)
- Block force pushes (`Allow force pushes`: off)
- Block branch deletion (`Allow deletions`: off)
- **Do not enable "Require review from Code Owners" yet**: in a single-maintainer project (`@HxrshTheDev`), GitHub prevents the sole owner from approving their own pull requests. Enable Code Owner approval once additional maintainers join.

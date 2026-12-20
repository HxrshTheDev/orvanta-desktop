# ORVANTA (Skydive × OpenJarvis) Integration Architecture

## 1. Existing Skydive Baseline (Phase 1)
- **Workspace**: Repository root (`agent/`, `app/`, `configs/`, `docs/`, `scripts/`, `tests/`).
- **Desktop Host**: Tauri v2 + Rust (`app/desktop/src/main.rs`, `hooks.rs`, `credman.rs`, `brain_proc.rs`), spawning portable Python 3.13.5 embeddable runtime (`dist\Skydive\brain\python.exe`).
- **Frontend**: React + TypeScript (`app/frontend/src/App.tsx`, `SettingsPanel.tsx`, `lib/ipc.ts`, `types.ts`) over authenticated localhost HTTP + WebSocket (`/v1/desktop/ws`).
- **Python Brain**: `skydive_agent.desktop_bridge.DesktopBridge` coordinating `get_provider()`, `SafetyGate`, `ObservableExecutor(Executor)`, `KillSwitch` (`Esc ×2`), local/cloud STT, TTS, and `Brain`.
- **Verified Baseline**: `pytest tests` = 26 passed; `cargo test` = 3 passed; `npm --prefix app\frontend run build` = exit 0.

## 2. OpenJarvis Audit & Dependency/License Compatibility (Phase 2)
- **Upstream**: `https://github.com/open-jarvis/OpenJarvis.git` (`Apache-2.0`, commit `4faf0f1`), Python `>=3.11,<3.14`.
- **Telemetry & Bloat Avoidance**: Upstream root `pyproject.toml` lists heavy/telemetry dependencies (`datasets`, `pyarrow`, `nvidia-ml-py`, `python-telegram-bot`, `posthog`, `ddgs`, `lxml`), which are lazy/optional at module level.
- **Rust Extension Finding**: Upstream `SQLiteMemory` (`openjarvis.tools.storage.sqlite`) requires compiled `openjarvis_rust` PyO3 extension (`MemoryBackendUnavailable`), while Python 3.13.5's stdlib `sqlite3` already includes `ENABLE_FTS5`.
- **Resolution**: Include only the verified pure-Python Apache-2.0 core packages (`core`, `agents` subset, `engine`, `intelligence`, `prompt`, `memory`, `traces`, `security`, `tools` subset + `tools/storage` chunking/ingestion) in `agent/src/openjarvis/`, and provide a pure-Python `sqlite3` FTS5 `MemoryBackend` in `skydive_agent.openjarvis_bridge` with zero external native dependencies or PostHog telemetry.

## 3. Clean Integration Architecture (Phase 3)
**Chosen Pattern — Option A (In-Process Modular SDK Adapter Inside Skydive Python Brain):**
- **No second daemon/process**: Avoids extra process supervision, port allocation, auth tokens, and cold-start overhead.
- **Architecture Boundary**:
  - `DesktopBridge` remains the single HTTP/WS gateway and owner of `settings.json`, `history.json`, Credential Manager secrets (`Skydive/api/<vendor>`), `KillSwitch`, `SafetyGate`, and `ObservableExecutor`.
  - `skydive_agent/openjarvis_bridge/`:
    - `runtime.py`: Lazily initializes isolated `EventBus`, isolated SQLite FTS5 `MemoryBackend` (`%APPDATA%\Skydive\openjarvis\memory.db`), and `TraceStore` (`%APPDATA%\Skydive\openjarvis\traces.db`). Never crashes `DesktopBridge` if disabled or unavailable.
    - `engine.py`: `SkydiveInferenceEngine(InferenceEngine)` wrapping Skydive's verified `get_provider(spec, cfg)` (reusing NVIDIA NIM `401`/`429` key rotation, OpenRouter, custom OpenAI-compatible, Ollama, LM Studio) + native OpenAI tool-calling when configured on HTTP endpoints, without touching or logging API keys.
    - `tools.py`: `SkydiveTool` adapters + `build_skydive_tools(...)` wrapping Skydive computer-use verbs (`click`, `double`, `move`, `drag`, `scroll`, `type`, `press`, `hold`, `release`, `wait`, `open`, `el_press`, `el_type`, `el_focus`, `observe_screen`, plus safe `file_read` inside non-protected paths and optional `memory_search`/`memory_store`). Every mutating/computer-use call creates a `Command`, checks `KillSwitch`, evaluates `SafetyGate.decide(cmd, frame)` + `confirm_cb`, and executes through `ObservableExecutor.execute(cmd, frame)`.
    - `runner.py`: Runs verified OpenJarvis agents (`simple`, `orchestrator`, `react`) inside `TraceCollector` with real-time `EventBus` -> `DesktopBridge` WebSocket timeline bridging (`plan.step`, `action.event`, `assistant.say`).
- **Fallback Guarantee**: Setting `openjarvis_enabled = false` or `agent_backend = "skydive"` preserves the original Skydive `Brain` loop bit-for-bit.

## 4. Typed Action Protocol, Global Inference Policy & Workflow Hardening (Sections 11 & 22)
- **Centralized Inference Policy** (`skydive_agent/inference_policy.py`):
  - Enforces global execution modes (`local`, `hybrid`, `openjarvis`; default `hybrid`) directly inside `get_provider()`, `get_decider()`, `sse_json`/`post_json`, `Brain.run`/turns, `ProviderGrounder`, and `SkydiveInferenceEngine` (zero hidden default-agent fallback when OpenJarvis is disabled).
  - `local`: Blocks all cloud, local LLM, OpenJarvis, decider, vision, and screenshot-analysis inference calls (`allowed_total == 0`).
  - `hybrid`: Attempts deterministic local parsing first (`local_fastpath` zero-inference scope); delegates non-local reasoning only to OpenJarvis when `openjarvis_enabled = true`.
  - `openjarvis`: Routes strictly through the configured OpenJarvis agent (`openjarvis:orchestrator`, `openjarvis:react`, `openjarvis:simple`) with zero duplicate `Brain` calls.
- **Single Typed Action Pipeline** (`skydive_agent/action_protocol.py`):
  - Every executable operation across Local Mode and OpenJarvis creates a `TypedAction` (`action_id`, `capability`, `verb`, `params`, `target`, `permission`, `requires_confirmation`, `cancellation_id`, `timeout_s`, `destructive`, `idempotency_key`) and submits it through `UnifiedActionPipeline` (`SafetyGate.check` + UI confirmations + `KillSwitch` + bounded timeouts).
- **Exact Routing Modes** (`agent_profile` in `%APPDATA%\Skydive\settings.json`):
  - `skydive`: Existing vision-guided `Brain` loop.
  - `local`: Deterministic parser + `WorkflowRunner` (`skydive_agent/local_engine.py`). Never initializes or invokes `get_provider()`. Asks for clarification on ambiguous commands and refuses unsupported/fuzzy destructive requests.
  - `hybrid`: Runs recognized safe deterministic commands/workflows cleanly via `local`, clarifies ambiguous commands, refuses fuzzy destructive wording, and delegates contextual tasks to OpenJarvis (`openjarvis:orchestrator`). Tags every history entry with `engine` (`local` / `openjarvis` / `skydive`).
  - `openjarvis:orchestrator` / `openjarvis:react` / `openjarvis:simple`: Uses OpenJarvis agent orchestration routed through `UnifiedActionPipeline`.
- **Workflow Reliability & Browser Portability**:
  - `WorkflowRunner` tracks `WorkflowExecutionState` (`pending`, `running`, `completed`, `partial`, `failed`, `cancelled`), allows bounded retries only on non-destructive read/observe actions (never retrying destructive commands on timeout), supports idempotent resumption, and stops cleanly on `KillSwitch`.
  - `skydive_agent/browser_support.py` discovers installed Chrome, Microsoft Edge, and Firefox via Windows registry App Paths without bundling Chromium or reading cookies/passwords/tokens, distinguishing offline local launch from network-dependent URL navigation.

## 5. Security, Configuration & Troubleshooting
- **Settings** (`%APPDATA%\Skydive\settings.json`):
  - `openjarvis_enabled` (`true` by default; disables subsystem and forces `skydive` when `false`)
  - `agent_profile`: `"skydive"` (default), `"openjarvis:orchestrator"`, `"openjarvis:react"`, or `"openjarvis:simple"`
  - `openjarvis_memory_enabled` (`false` by default; isolated FTS5 DB at `%APPDATA%\Skydive\openjarvis\memory.db`, requires `consent: true` on `/v1/openjarvis/memory/ingest`)
  - `openjarvis_traces_enabled` (`true` by default; redacted SQLite FTS5 trace DB at `%APPDATA%\Skydive\openjarvis\traces.db`, capped at 200 traces)
- **Protected Paths & Secret Hygiene**:
  - `file_read_safe` and `ingest_consented_path` block Windows system folders (`System32`/`SysWOW64`), `.env`, `.hermes`, `.ssh`, `.aws`, `.gnupg`, `.pem`/`.key`/`.pfx`, and Skydive `AppData` directories, and run all text/traces/memory through `skydive_agent.redact.redact()`.
  - `OPENJARVIS_HOME` defaults inside Skydive's `%APPDATA%\Skydive\openjarvis\` directory; PostHog telemetry is disabled and not bundled.
- **Endpoints (Bearer Token Required)**:
  - `GET /v1/openjarvis/status`
  - `GET /v1/openjarvis/traces`
  - `GET /v1/openjarvis/memory`
  - `POST /v1/openjarvis/memory/ingest`
  - `POST /v1/openjarvis/memory/clear`

## 6. Rollback Procedure
- Restore `agent\src`, `agent\pyproject.toml`, `app\desktop\src`, `app\frontend\src`, `scripts`, `tests`, and `NOTICE.md` from the pre-integration snapshot, remove `agent\src\openjarvis` and `agent\src\skydive_agent\openjarvis_bridge`, and re-run `scripts\build.ps1`. User `%APPDATA%\Skydive\settings.json`, `history.json`, and Windows Credential Manager secrets remain untouched.

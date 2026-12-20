# Security Policy — ORVANTA Desktop (`orvanta-desktop`)

## Security Architecture & Boundaries

ORVANTA treats all external webpages, AI model outputs, and custom skill files as untrusted data and enforces strict local security controls:

1. **Unified Authorization Pipeline (`UnifiedActionPipeline` + `SafetyGate`)**:
   - Every local deterministic command, declarative skill action, workflow step, and OpenJarvis agent tool call must emit a schema-validated `TypedAction` checked by `SafetyGate` before execution.
   - Destructive file operations (`fs.delete`, `fs.move`, `fs.rename`, `fs.organize_downloads`), explicit overwrites, sensitive text inputs, and system lock actions require explicit confirmation when running live.
   - Ordinary explicit tab/app close actions trigger native closing while preserving `beforeunload` and unsaved-work prompts (never clicking Discard/Leave automatically).

2. **Credential Protection**:
   - API keys are stored in Windows Credential Manager (`Skydive/api/<vendor>`) and are never logged, persisted to git-tracked configs (`configs/default.toml` holds non-secret defaults only), injected into prompts, or exposed to searchable memory (`skydive_agent.redact.redact()`).
   - Filesystem tools and consented OpenJarvis document ingestion explicitly reject traversal (`..`), Windows system directories (`System32`, `SysWOW64`, `Program Files`), `.env` files, SSH/AWS/GPG key folders, and application data directories.

3. **Local Mode Inference Guarantee (`inference_policy.py`)**:
   - In `LOCAL` mode, all cloud LLM providers, local LLMs, cloud STT, vision calls, and OpenJarvis inference pathways are blocked at the invocation boundary (`allowed_total == 0`). Offline local ASR remains permitted.

4. **Browser & CDP Restrictions (`browser_session.py`)**:
   - Chrome DevTools Protocol (CDP) connections are strictly restricted to loopback (`127.0.0.1` / `localhost`).
   - Managed browser sessions use isolated profiles under `%APPDATA%\Skydive\browser_profile\` and never extract cookies, credentials, or session tokens.
   - Result link verification enforces exact hostname and domain boundaries to block deceptive lookalikes (e.g., `youtube.com.example.com`).

5. **Declarative Skills Only**:
   - Custom skill packages must be strictly declarative (`manifest.json`, `commands.json`, `workflows.json`). Packages containing executable code keys (`code`, `exec`, `eval`, `python_code`, `shell`), script binaries (`.py`, `.bat`, `.ps1`, `.exe`), zip-slip paths, or unapproved permissions are rejected before installation.

## Reporting a Vulnerability

Please do **not** open public GitHub issues containing exploit details or exposed credentials.
Inspect/rotate any exposed API keys immediately in Windows Credential Manager (`Settings -> API Keys`) or your provider dashboard, and report security findings privately to the repository maintainer.

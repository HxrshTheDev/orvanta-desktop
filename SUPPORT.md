# Support — ORVANTA Desktop (`orvanta-desktop`)

## Before Asking for Help

Run ORVANTA's diagnostic check from the project root (or portable bundle directory) and inspect the output:

```powershell
# From source checkout
.\scripts\doctor.ps1

# Or validating only the packaged portable bundle
.\scripts\doctor.ps1 -BundledOnly
```

Verify:
- `ok: true` and `uia_available: true`
- `browsers`: confirms installed Chrome/Edge paths without reading cookies/tokens
- `openjarvis`: reports active execution mode (`local`, `hybrid`, or `openjarvis`)
- `inference_policy`: confirms `allowed_total: 0` in `LOCAL` mode

## Common Questions

- **Want 100% offline / zero-API-key execution?** Switch execution mode to **LOCAL** in Settings. Deterministic desktop/file/system capabilities and offline local ONNX STT work without any LLM API keys.
- **Browser page link matching reports `uia_visible` limitation?** ORVANTA refuses to pretend an unmanaged Chrome window is DOM-controlled. Launch a Skydive-managed browser (`launch managed browser`) or explicitly attach a localhost CDP session (`--remote-debugging-port=9222` on `127.0.0.1`).
- **Missing API keys in NVIDIA / OpenRouter?** Keys are stored in Windows Credential Manager (`Skydive/api/<vendor>`) or explicitly set environment variables (`NVIDIA_API_KEY`, `OPENROUTER_API_KEY`). Automatic scanning of `%USERPROFILE%\.hermes\.env` is disabled by default unless opted in with `SKYDIVE_ALLOW_HERMES_ENV=1`.

## Where to File Issues

- **Bug Report:** Open an issue using the [Bug Report template](.github/ISSUE_TEMPLATE/bug_report.yml) (redact all keys, tokens, and usernames before attaching logs).
- **Feature Request:** Use the [Feature Request template](.github/ISSUE_TEMPLATE/feature_request.yml).
- **New Declarative Skill Idea:** Use the [New Skill template](.github/ISSUE_TEMPLATE/new_skill.yml).
- **Security Vulnerability:** Do **not** open a public issue. Follow [SECURITY.md](SECURITY.md) to use GitHub Private Security Advisories.

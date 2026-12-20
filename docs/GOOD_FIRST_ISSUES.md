# Initial Good First Issues & Contributor Backlog (`orvanta-desktop`)

Prepared starter backlog for new contributors to **ORVANTA Desktop**. Check open GitHub Issues before claiming an item to avoid duplicates.

| # | Proposed Issue Title | Priority Tasks & Scope | Suggested Labels |
|---|---|---|---|
| 1 | Expand deterministic command aliases in `intent_router.py` | Add clean non-destructive natural-language phrasing variants (e.g., `"open calculator app"`, `"mute my speakers"`, `"check disk space"`) backed by unit parser tests. | `good first issue`, `enhancement` |
| 2 | Add declarative desktop productivity skills | Author new validated JSON skill packs (e.g., quick window snap presets or developer workspace launcher) under `builtin_skills/` without code execution. | `good first issue`, `enhancement`, `help wanted` |
| 3 | Expand Chromium CDP & domain-verification edge-case tests | Add unit tests for internationalized domains (`xn--`), redirect query unwrapping, port conflicts, and deceptive subdomains in `tests/unit/test_section20_hardening.py`. | `testing`, `good first issue` |
| 4 | Expand scrolling capability & boundary unit tests | Test `inspect_and_scroll_uia`, nested container selectors, horizontal scroll boundaries, and `scroll.continuous` timing bounds with deterministic mocks. | `testing`, `good first issue` |
| 5 | Extend Windows UI Automation control coverage in `act/win_uia.py` | Improve accessible role discovery for `ComboBox`, `TabItem`, `Slider`, and `TreeItem` elements while maintaining password-field redaction. | `enhancement`, `help wanted` |
| 6 | Improve Windows accessibility fallback & focus diagnostics | Surface clearer UI messages when an elevated UIPI window blocks `SendInput` or when UIA returns zero enabled controls. | `enhancement`, `good first issue` |
| 7 | Add microphone device & WASAPI diagnostics to `scripts/doctor.ps1` / `audio/sources.py` | Report usable non-loopback capture device count, sample rate checks, and clear troubleshooting hints when mic permission is disabled in Windows Settings. | `enhancement`, `testing` |
| 8 | Improve parser & workflow error messages with actionable suggestions | Ensure unsupported or incomplete commands suggest valid examples cleanly without executing anything automatically. | `good first issue`, `bug` |
| 9 | Expand reusable user workflow templates | Add safe multi-step workflow templates in `builtin_skills/*/workflows.json` (e.g., inspect Downloads, system health check) with schema tests. | `good first issue`, `enhancement` |
| 10 | Improve contributor & UI screenshots documentation in `docs/` | Document declarative custom skill creation walkthroughs and add troubleshooting guides for local ONNX speech models. | `good first issue`, `documentation` |

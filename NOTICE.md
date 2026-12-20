# Third-Party Notices and Attribution

**ORVANTA Desktop** (`orvanta-desktop`, built on the Skydive × OpenJarvis runtime) incorporates and adapts upstream open-source components. Upstream-derived components retain their respective original licenses, copyright notices, and attribution requirements; ORVANTA does not claim copyright ownership of upstream code.

1. **Freefall** (`https://github.com/walidboulanouar/freefall`, **MIT License**)
   - Core desktop agent loop, provider adapters, fast decision engine, safety gate, Windows `SendInput`/hook backends, screen capture, audio/STT, and MCP server (`107` modules sharing Freefall ancestry in `agent/src/skydive_agent/`).
   - Full verbatim MIT license & copyright (`Copyright (c) 2026 Freefall contributors`): [THIRD_PARTY_LICENSES/Freefall-MIT.txt](THIRD_PARTY_LICENSES/Freefall-MIT.txt)
2. **Open Skydive** (`https://github.com/Anil-matcha/open-skydive`, **MIT License**)
   - Cross-platform computer-use protocol design and floating desktop companion architecture (`86` overlapping Python modules and Tauri desktop shell ancestry).
   - Full verbatim MIT license & copyrights (`Copyright (c) 2026 Freefall contributors` and `Copyright (c) 2026 Open Skydive contributors`): [THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt](THIRD_PARTY_LICENSES/Open-Skydive-MIT.txt)
3. **OpenJarvis** (`https://github.com/open-jarvis/OpenJarvis.git`, **Apache License 2.0**, upstream commit `4faf0f1`)
   - Vendored slim core primitives (`core`, `agents` subset `simple`/`orchestrator`/`native_react`, `engine`, `intelligence`, `prompt`, `memory`, `traces`, `security`, `tools` subset, and `tools.storage` ingestion) located at `agent/src/openjarvis/`.
   - Preserves upstream Apache-2.0 license verbatim at [agent/src/openjarvis/LICENSE](agent/src/openjarvis/LICENSE). Heavy/telemetry dependencies (`posthog`, `datasets`, `pyarrow`, `nvidia-ml-py`, `telegram`) are excluded.

## Dependency License Summary

Audited across runtime dependencies:
- **Python runtime packages (`agent/pyproject.toml` & installed wheels)**: Permissive **MIT**, **BSD-2-Clause / BSD-3-Clause**, **Apache-2.0**, **PSF / PSF-2.0**, **MPL-2.0** (`certifi`), and **0BSD/Zlib/CC0-1.0** (`numpy` bundled libs). The Windows x64 embeddable Python runtime (`python-3.13.5-embed-amd64.zip`, downloaded at build time and excluded from git) is distributed under **PSF-2.0**.
- **Frontend packages (`app/frontend/package.json`)**: **MIT**, **ISC** (`lucide-react`), and **Apache-2.0** (`@tauri-apps/api`, `typescript`).
- **Rust crates (`app/desktop/Cargo.lock`, 383 external crates via `cargo metadata`)**: Permissive open-source licenses (`MIT`, `Apache-2.0`, `BSD`, `ISC`, `MPL-2.0`, `Zlib`, `Unicode-3.0`). Zero GPL/LGPL/proprietary crate dependencies detected.

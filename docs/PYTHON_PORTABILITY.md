# ORVANTA (Skydive Runtime) — Python Runtime Portability (Windows x64)

## Problem Solved

Previously, staging `agent\.venv` copied a `uv` virtual environment whose `pyvenv.cfg` referenced `home = C:\Program Files\Python313` and whose `site-packages` contained an editable `.pth` pointing back to the developer source checkout.

## Current Portable Runtime Architecture

Both the portable bundle (`dist\Skydive\`) and the Windows NSIS/MSI installers package an isolated, self-contained **Python 3.13.5 Windows x64 embeddable distribution**:

```text
Skydive/
├── Skydive.exe
└── brain/
    ├── python.exe
    ├── python313.dll
    ├── python313.zip          # Python 3.13.5 standard library
    ├── python313._pth         # Explicit relative module search paths + import site
    ├── vcruntime140.dll
    ├── vcruntime140_1.dll
    ├── libcrypto-3.dll / libssl-3.dll / libffi-8.dll / sqlite3.dll
    └── Lib/site-packages/     # Non-editable skydive_agent + wheels + comtypes.gen
```

### Key Configuration Details

1. **`python313._pth`**:
   ```text
   python313.zip
   .
   Lib\site-packages
   import site
   ```
   Enabling `import site` allows `pywin32.pth` (`win32`, `win32\lib`, `pythonwin`) and `.dist-info/INSTALLER` metadata (checked by `local_speech.runtime_available()`) to work identically to a full installation.

2. **Supervisor Isolation (`app/desktop/src/brain_proc.rs`)**:
   - Resolves `brain\python.exe` relative to `std::env::current_exe()`.
   - Sets working directory to the application directory.
   - Clears `PYTHONHOME` and `PYTHONPATH` (unless running from a dev repo checkout) and sets `PYTHONNOUSERSITE=1`, `PYTHONUTF8=1`, `PYTHONUNBUFFERED=1`.
   - Redirects stderr to `%APPDATA%\Skydive\brain-startup.log` for startup failure diagnostics without blocking stdio pipes.

3. **Native Extensions & COM Cache**:
   - `scripts/build.ps1` downloads `python-3.13.5-embed-amd64.zip` with SHA-256 verification (`7D2650FD9D1B9D002D4A315D5F354247FD6A44F30517C7EF577B08F57A0FB6D9`), installs `.\agent[local-stt]` non-editably with `uv pip install --target`, and pre-generates `comtypes.gen.UIAutomationClient` inside `brain\Lib\site-packages\comtypes\gen`.
   - `scripts/doctor.ps1` automatically tests the bundled `brain\python.exe` with stripped `PATH` (`C:\Windows\System32;C:\Windows`) and cleared `PYTHONPATH`/`PYTHONHOME` when `dist\Skydive\brain\python.exe` or `%LOCALAPPDATA%\Skydive\brain\python.exe` is present.

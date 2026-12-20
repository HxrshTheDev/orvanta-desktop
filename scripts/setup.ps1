#Requires -Version 5.1
<#
.SYNOPSIS
  Verifies all Windows prerequisites and sets up the Skydive Python brain and frontend dependencies.
#>
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Skydive Windows Setup ===" -ForegroundColor Cyan

# 1. Windows version check
$os = Get-CimInstance Win32_OperatingSystem
$build = [int]$os.BuildNumber
Write-Host "OS: $($os.Caption) (Build $build, $($os.OSArchitecture))"
if ($build -lt 19041) {
    Write-Error "Windows 10 build 19041 or Windows 11 x64 is required (found build $build)."
}

# 2. WebView2 check
$wv2 = Get-ItemProperty -Path "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" -ErrorAction SilentlyContinue
if (-not $wv2 -or -not $wv2.pv) {
    Write-Error "Microsoft Edge WebView2 Runtime is missing. Install from https://developer.microsoft.com/en-us/microsoft-edge/webview2/"
}
Write-Host "WebView2: $($wv2.pv)"

# 3. Python 3.11-3.13 check
$pyExe = $null
foreach ($candidate in @(
    "C:\Program Files\Python313\python.exe",
    "C:\Program Files\Python312\python.exe",
    "C:\Program Files\Python311\python.exe"
)) {
    if (Test-Path $candidate) { $pyExe = $candidate; break }
}
if (-not $pyExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $pyExe = $cmd.Source }
}
if (-not $pyExe) {
    Write-Error "Python 3.11-3.13 is required. Install Python 3.13 from https://www.python.org/downloads/windows/"
}
$pyVer = & $pyExe --version
Write-Host "Python: $pyVer ($pyExe)"

# 4. uv check
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if (-not $uvCmd) {
    Write-Error "uv is required. Install with: winget install astral-sh.uv"
}
Write-Host "uv: $(& uv --version)"

# 5. Rust check
$cargoCmd = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargoCmd) {
    Write-Error "Rust toolchain is required. Install from https://rustup.rs/"
}
Write-Host "Rust: $(& rustc --version)"

# 6. Node.js check
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    Write-Error "Node.js 20+ is required. Install from https://nodejs.org/"
}
Write-Host "Node.js: $(& node --version)"

# 7. Python venv + dependencies
Write-Host "`nInstalling Python agent dependencies..." -ForegroundColor Cyan
if (-not (Test-Path "agent\.venv\Scripts\python.exe")) {
    uv venv agent\.venv --python "$pyExe"
}
uv pip install --python agent\.venv\Scripts\python.exe -e "agent[dev,local-stt]"

# 8. Frontend dependencies & local Tauri CLI
Write-Host "`nInstalling frontend npm dependencies..." -ForegroundColor Cyan
Push-Location app\frontend
try {
    npm install
} finally {
    Pop-Location
}

Write-Host "`nSetup complete! Run .\scripts\dev.ps1 for dev mode or .\scripts\build.ps1 for portable + installer builds." -ForegroundColor Green

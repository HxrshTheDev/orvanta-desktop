#Requires -Version 5.1
<#
.SYNOPSIS
  Diagnoses Windows environment, bundled portable Python runtime (when built),
  development Python venv, UI Automation, displays, and microphones.
#>
param(
    [switch]$BundledOnly
)
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

Write-Host "=== Skydive Doctor ===" -ForegroundColor Cyan

$bundledPy = Join-Path $Root "dist\Skydive\brain\python.exe"
$installedPy = Join-Path $env:LOCALAPPDATA "Skydive\brain\python.exe"
$devPy = Join-Path $Root "agent\.venv\Scripts\python.exe"

$py = $null
$mode = $null
$needPyPath = $false

if (Test-Path $bundledPy) {
    $py = $bundledPy
    $mode = "portable-bundle"
} elseif (Test-Path $installedPy) {
    $py = $installedPy
    $mode = "installed-bundle"
} elseif (-not $BundledOnly -and (Test-Path $devPy)) {
    $py = $devPy
    $mode = "dev-venv"
    $needPyPath = $true
} else {
    Write-Error "No Skydive Python runtime found. Run .\scripts\build.ps1 (for portable bundle) or .\scripts\setup.ps1 (for dev)."
}

Write-Host "Runtime mode: $mode ($py)"

$oldPath = $env:PATH
$oldPyPath = $env:PYTHONPATH
$oldPyHome = $env:PYTHONHOME
try {
    if (-not $needPyPath) {
        $env:PATH = "C:\Windows\System32;C:\Windows"
        $env:PYTHONPATH = ""
        $env:PYTHONHOME = ""
    } else {
        $env:PYTHONPATH = Join-Path $Root "agent\src"
    }
    & $py -c @"
import asyncio, json, sys
from skydive_agent.desktop_bridge import DesktopBridge
b = DesktopBridge('doctor-check')
res = asyncio.run(b.doctor())
b.close()
res['python_executable'] = sys.executable
res['python_prefix'] = sys.prefix
res['runtime_mode'] = '$mode'
print(json.dumps(res, indent=2))
"@
    if ($LASTEXITCODE -ne 0) { throw "Doctor check failed with exit code $LASTEXITCODE" }
} finally {
    $env:PATH = $oldPath
    $env:PYTHONPATH = $oldPyPath
    $env:PYTHONHOME = $oldPyHome
}

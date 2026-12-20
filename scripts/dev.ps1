#Requires -Version 5.1
<#
.SYNOPSIS
  Starts Skydive in development mode (Vite frontend dev server + Tauri desktop app + Python brain).
#>
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

if (-not (Test-Path "agent\.venv\Scripts\python.exe")) {
    Write-Error "Python venv missing. Run .\scripts\setup.ps1 first."
}
if (-not (Test-Path "app\frontend\node_modules")) {
    Write-Error "Frontend node_modules missing. Run .\scripts\setup.ps1 first."
}

Write-Host "Starting Skydive Desktop (dev mode)..." -ForegroundColor Cyan
$vite = Start-Process -FilePath "npm.cmd" -ArgumentList "run", "dev" -WorkingDirectory (Join-Path $Root "app\frontend") -PassThru -WindowStyle Hidden
try {
    # Wait briefly for Vite dev server on :1420
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $resp = Invoke-WebRequest -Uri "http://localhost:1420" -UseBasicParsing -TimeoutSec 1
            if ($resp.StatusCode -eq 200) { $ready = $true; break }
        } catch {
            Start-Sleep -Milliseconds 300
        }
    }
    if (-not $ready) {
        Write-Error "Frontend dev server failed to start on http://localhost:1420"
    }
    Push-Location app\desktop
    try {
        cargo run
    } finally {
        Pop-Location
    }
} finally {
    if ($vite -and -not $vite.HasExited) {
        Stop-Process -Id $vite.Id -Force -ErrorAction SilentlyContinue
    }
}

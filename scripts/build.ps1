#Requires -Version 5.1
<#
.SYNOPSIS
  Builds the Skydive portable Windows distribution (`dist\Skydive\Skydive.exe`)
  with an isolated, self-contained Python 3.13.5 embeddable runtime and
  produces the Windows NSIS (.exe) and MSI (.msi) installers.
#>
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$EmbedVersion = "3.13.5"
$EmbedUrl = "https://www.python.org/ftp/python/$EmbedVersion/python-$EmbedVersion-embed-amd64.zip"
$EmbedSha256 = "7D2650FD9D1B9D002D4A315D5F354247FD6A44F30517C7EF577B08F57A0FB6D9"
$CacheDir = Join-Path $Root "agent\.cache"
$EmbedZip = Join-Path $CacheDir "python-$EmbedVersion-embed-amd64.zip"

Write-Host "=== Building Skydive Production Release ===" -ForegroundColor Cyan

# 1. Build production frontend assets
Push-Location app\frontend
try {
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "Frontend build failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

# 2. Prepare self-contained Python 3.13.5 embeddable runtime + agent wheels
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$needDownload = -not (Test-Path $EmbedZip)
if (-not $needDownload) {
    $actualHash = (Get-FileHash $EmbedZip -Algorithm SHA256).Hash
    if ($actualHash -ne $EmbedSha256) { $needDownload = $true }
}
if ($needDownload) {
    $tempZip = Join-Path $env:TEMP "python-$EmbedVersion-embed-amd64.zip"
    if ((Test-Path $tempZip) -and ((Get-FileHash $tempZip -Algorithm SHA256).Hash -eq $EmbedSha256)) {
        Copy-Item $tempZip $EmbedZip -Force
    } else {
        Write-Host "Downloading official Python $EmbedVersion Windows x64 embeddable runtime..." -ForegroundColor Cyan
        curl.exe -L -f --connect-timeout 15 --max-time 180 -o $EmbedZip $EmbedUrl
        if ($LASTEXITCODE -ne 0) { throw "Failed to download Python embeddable runtime" }
        $actualHash = (Get-FileHash $EmbedZip -Algorithm SHA256).Hash
        if ($actualHash -ne $EmbedSha256) {
            Remove-Item $EmbedZip -Force -ErrorAction SilentlyContinue
            throw "SHA-256 mismatch for python-$EmbedVersion-embed-amd64.zip: got $actualHash"
        }
    }
}

$distDir = Join-Path $Root "dist\Skydive"
New-Item -ItemType Directory -Force -Path $distDir | Out-Null
$brainDist = Join-Path $distDir "brain"
if (Test-Path $brainDist) { Remove-Item -Recurse -Force $brainDist }
New-Item -ItemType Directory -Force -Path "$brainDist\Lib\site-packages" | Out-Null

Expand-Archive -Path $EmbedZip -DestinationPath $brainDist -Force

# Configure python313._pth for isolated site-packages without host Python dependencies
@"
python313.zip
.
Lib\site-packages
import site
"@ | Set-Content -Path (Join-Path $brainDist "python313._pth") -Encoding Ascii

# Install skydive-agent + runtime dependencies (including local-stt) cleanly into Lib\site-packages
$devPy = Join-Path $Root "agent\.venv\Scripts\python.exe"
$uvArgs = @("pip", "install", "--target", (Join-Path $brainDist "Lib\site-packages"), ".\agent[local-stt]")
if (Test-Path $devPy) {
    $uvArgs = @("pip", "install", "--python", $devPy, "--target", (Join-Path $brainDist "Lib\site-packages"), ".\agent[local-stt]")
} else {
    $uvArgs = @("pip", "install", "--python-version", "3.13", "--target", (Join-Path $brainDist "Lib\site-packages"), ".\agent[local-stt]")
}
& uv @uvArgs
if ($LASTEXITCODE -ne 0) { throw "uv pip install into portable runtime failed with exit code $LASTEXITCODE" }

# Pre-generate UIAutomation COM typelib cache inside bundled site-packages
$bundledPy = Join-Path $brainDist "python.exe"
$oldPath = $env:PATH
$oldPyPath = $env:PYTHONPATH
$oldPyHome = $env:PYTHONHOME
try {
    $env:PATH = "C:\Windows\System32;C:\Windows"
    $env:PYTHONPATH = ""
    $env:PYTHONHOME = ""
    & $bundledPy -c "import comtypes.client; comtypes.client.GetModule('UIAutomationCore.dll'); from skydive_agent.desktop_bridge import DesktopBridge; from skydive_agent.openjarvis_bridge import openjarvis_available; assert openjarvis_available(), 'OpenJarvis bridge missing in portable bundle'; b = DesktopBridge('build-check'); b.close(); print('Portable brain + OpenJarvis smoke check OK')"
    if ($LASTEXITCODE -ne 0) { throw "Portable Python runtime smoke check failed" }
} finally {
    $env:PATH = $oldPath
    $env:PYTHONPATH = $oldPyPath
    $env:PYTHONHOME = $oldPyHome
}

# 3. Build Tauri Windows binary & NSIS/MSI installers
$localTauri = Join-Path $Root "app\frontend\node_modules\.bin\tauri.cmd"
$tauriExe = $null
$tauriPrefix = @()
$tauriCmd = Get-Command cargo-tauri -ErrorAction SilentlyContinue
if ($tauriCmd) {
    $tauriExe = $tauriCmd.Source
    $tauriPrefix = @("tauri")
} elseif (Test-Path $localTauri) {
    $tauriExe = $localTauri
}

function Invoke-Tauri($Arguments) {
    if ($tauriPrefix.Count -gt 0) {
        & cargo @($tauriPrefix + $Arguments)
    } else {
        & $tauriExe @Arguments
    }
}

Push-Location app\desktop
try {
    if ($tauriExe) {
        $nsisOut = Join-Path $Root "app\desktop\target\release\nsis\x64\nsis-output.exe"
        $nsisBundleDir = Join-Path $Root "app\desktop\target\release\bundle\nsis"
        $nsisFinal = Join-Path $nsisBundleDir "Skydive_0.1.0_x64-setup.exe"
        $msiFinal = Join-Path $Root "app\desktop\target\release\bundle\msi\Skydive_0.1.0_x64_en-US.msi"

        Remove-Item $nsisOut, $nsisFinal, $msiFinal -Force -ErrorAction SilentlyContinue
        Invoke-Tauri @("build", "--bundles", "nsis")
        if ($LASTEXITCODE -ne 0) {
            # Some AV real-time scanners briefly hold nsis-output.exe right as makensis finishes,
            # causing tauri-bundler's immediate rename to fail with Access Denied (os error 5).
            if (Test-Path $nsisOut) {
                Write-Host "Waiting for AV scan lock release on nsis-output.exe..." -ForegroundColor Yellow
                New-Item -ItemType Directory -Force -Path $nsisBundleDir | Out-Null
                $copied = $false
                for ($i = 0; $i -lt 10; $i++) {
                    Start-Sleep -Seconds 1
                    try {
                        Copy-Item $nsisOut $nsisFinal -Force
                        $copied = $true
                        break
                    } catch {
                    }
                }
                if (-not $copied) { throw "tauri nsis build failed and nsis-output.exe remained locked" }
            } else {
                throw "tauri nsis build failed with exit code $LASTEXITCODE"
            }
        }

        Invoke-Tauri @("bundle", "--bundles", "msi")
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $msiFinal)) {
            throw "tauri msi bundle failed with exit code $LASTEXITCODE"
        }
    } else {
        Write-Host "Tauri CLI not installed; building release executable with cargo build --release..." -ForegroundColor Yellow
        cargo build --release
        if ($LASTEXITCODE -ne 0) { throw "cargo build --release failed with exit code $LASTEXITCODE" }
    }
} finally {
    Pop-Location
}

$exe = Join-Path $Root "app\desktop\target\release\Skydive.exe"
if (-not (Test-Path $exe)) {
    $exe = Join-Path $Root "app\desktop\target\release\skydive-desktop.exe"
}
if (-not (Test-Path $exe)) {
    Write-Error "Expected binary not found in app\desktop\target\release\"
}

Copy-Item $exe (Join-Path $distDir "Skydive.exe") -Force

Write-Host "`nBuild succeeded!" -ForegroundColor Green
Write-Host "Executable: $exe"
Write-Host "Portable bundle: $distDir\Skydive.exe"
$bundleDir = Join-Path $Root "app\desktop\target\release\bundle"
if (Test-Path $bundleDir) {
    Get-ChildItem -Path $bundleDir -Recurse -File | ForEach-Object {
        Write-Host "Installer: $($_.FullName)"
    }
}

<#
.SYNOPSIS
  Build standalone Windows executable (SOK-OpenScribe-<ver>-Windows-x64.exe) using PyInstaller.
#>
param(
    [string]$SyncPortalDir = ""
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path $PSScriptRoot -Parent
$DistDir = Join-Path $RepoDir "dist"
Set-Location $RepoDir

$Ver = python -c 'import re; print(re.search(r"APP_VERSION\s*=\s*\"([^\"]+)\"", open("openscribe/config.py").read()).group(1))'
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

$Logo = Join-Path $RepoDir "openscribe\static\assets\sok-logo-512.png"
if (Test-Path $Logo) {
    python -c "from PIL import Image; Image.open(r'$Logo').save(r'$DistDir\icon.ico', format='ICO', sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)])"
}

python -m PyInstaller --noconfirm --clean "$RepoDir\openscribe.spec"

$Built = Join-Path $DistDir "SOK-OpenScribe.exe"
$Target = Join-Path $DistDir "SOK-OpenScribe-$Ver-Windows-x64.exe"
Move-Item -Force $Built $Target

if ($SyncPortalDir) {
    New-Item -ItemType Directory -Force -Path $SyncPortalDir | Out-Null
    Copy-Item -Force $Target $SyncPortalDir
}
Write-Host "Built Windows desktop app: $Target" -ForegroundColor Green

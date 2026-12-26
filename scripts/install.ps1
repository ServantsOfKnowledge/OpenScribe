<#
.SYNOPSIS
  SOK OpenScribe Quick Installer for Windows 10/11 (PowerShell).
.DESCRIPTION
  Installs SOK OpenScribe into %LOCALAPPDATA%\OpenScribe without cloning Git.
  Supports webcams, HTTP/IP cameras, PTP/IP, and smartphone LAN cameras (https://<ip>:8443/camera).
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File install.ps1 -PortalUrl https://portal.example.com -Code ABCD-EFGH-JKLM
#>
param(
    [string]$PortalUrl = "",
    [string]$Code = "",
    [string]$Wheel = "",
    [string]$Bundle = "",
    [string]$StationName = "",
    [int]$Port = 8001,
    [int]$HttpsPort = 8443,
    [string]$InstallDir = "$env:LOCALAPPDATA\OpenScribe",
    [switch]$Mantapa,
    [string]$MantapaUrl = "",
    [switch]$RequireApprovedAuth,
    [switch]$Autostart,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$AppVersion = "0.3.0"
if (-not $StationName) { $StationName = "$($env:COMPUTERNAME.ToLower()).local" }
$PortalUrl = $PortalUrl.TrimEnd("/")

function Find-Python {
    foreach ($cmd in @("py -3.12", "py -3.11", "py -3", "python")) {
        try {
            $exe = $cmd.Split(" ")[0]
            if (Get-Command $exe -ErrorAction SilentlyContinue) {
                $ver = & cmd /c "$cmd -c `"import sys; print(1 if sys.version_info >= (3,11) else 0)`"" 2>$null
                if ($ver -eq "1") { return $cmd }
            }
        } catch {}
    }
    return $null
}

Write-Host "=== SOK OpenScribe Quick Installer (Windows) ===" -ForegroundColor Cyan
$pyCmd = Find-Python
if (-not $pyCmd) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "Installing Python 3.12 via winget..."
        winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        $pyCmd = Find-Python
    }
}
if (-not $pyCmd) {
    throw "Python 3.11+ is required. Install Python from https://www.python.org/downloads/ (check 'Add Python to PATH') and re-run."
}

$DataDir = Join-Path $InstallDir "data"
$BooksDir = Join-Path $InstallDir "scribe_books"
$VenvDir = Join-Path $InstallDir ".venv"
$PkgDir = Join-Path $InstallDir "tmp_pkg"
New-Item -ItemType Directory -Force -Path $InstallDir, $DataDir, $BooksDir, $PkgDir | Out-Null

$installSource = ""
if ($Wheel) {
    if ($Wheel -match "^https?://") {
        $dst = Join-Path $PkgDir "openscribe.whl"
        Invoke-WebRequest -Uri $Wheel -OutFile $dst
        $installSource = $dst
    } else { $installSource = $Wheel }
} elseif ($Bundle) {
    $tarFile = $Bundle
    if ($Bundle -match "^https?://") {
        $tarFile = Join-Path $PkgDir "openscribe-bundle.tar.gz"
        Invoke-WebRequest -Uri $Bundle -OutFile $tarFile
    }
    $srcDir = Join-Path $PkgDir "src"
    New-Item -ItemType Directory -Force -Path $srcDir | Out-Null
    tar -xzf $tarFile -C $srcDir
    $installSource = $srcDir
} elseif ($PortalUrl) {
    $qs = if ($Code) { "?code=$([uri]::EscapeDataString($Code))" } else { "" }
    $whlUrl = "$PortalUrl/packages/openscribe-$AppVersion-py3-none-any.whl$qs"
    $whlOut = Join-Path $PkgDir "openscribe-$AppVersion-py3-none-any.whl"
    Write-Host "Downloading OpenScribe package from $PortalUrl..."
    Invoke-WebRequest -Uri $whlUrl -OutFile $whlOut
    $installSource = $whlOut
} else {
    $hereWhl = Get-ChildItem -Path $PSScriptRoot -Filter "openscribe-*.whl" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hereWhl) { $installSource = $hereWhl.FullName }
    elseif (Test-Path (Join-Path (Split-Path $PSScriptRoot -Parent) "pyproject.toml")) {
        $installSource = Split-Path $PSScriptRoot -Parent
    } else {
        throw "Provide -PortalUrl and -Code, or -Wheel <path>."
    }
}

if (-not (Test-Path $VenvDir)) {
    Invoke-Expression "$pyCmd -m venv `"$VenvDir`""
}
$VenvPy = Join-Path $VenvDir "Scripts\python.exe"
$VenvPip = Join-Path $VenvDir "Scripts\pip.exe"
& $VenvPip install --upgrade pip | Out-Null
& $VenvPip install --upgrade $installSource

$envPath = Join-Path $InstallDir "openscribe.env"
@(
    "OPENSCRIBE_DATA=$DataDir"
    "OPENSCRIBE_LOCAL_BOOKS=$BooksDir"
    "OPENSCRIBE_SCANNER=$StationName"
    "OPENSCRIBE_HOST=0.0.0.0"
    "OPENSCRIBE_PORT=$Port"
    "OPENSCRIBE_HTTPS_PORT=$HttpsPort"
    "OPENSCRIBE_SOK_PORTAL_ENABLED=$(if ($Mantapa) {'1'} else {'0'})"
    "OPENSCRIBE_SOK_PORTAL_URL=$MantapaUrl"
    "OPENSCRIBE_REQUIRE_APPROVED_AUTH=$(if ($RequireApprovedAuth) {'1'} else {'0'})"
) | Set-Content -Path $envPath -Encoding UTF8

$startCmd = Join-Path $InstallDir "Start OpenScribe.cmd"
@"
@echo off
for /f "usebackq tokens=1,* delims==" %%A in ("$envPath") do set "%%A=%%B"
start "" "http://127.0.0.1:$Port"
"$VenvPy" -m openscribe
"@ | Set-Content -Path $startCmd -Encoding ASCII

$bgVbs = Join-Path $InstallDir "Start OpenScribe Background.vbs"
@"
Set sh = CreateObject("WScript.Shell")
sh.Run """$VenvPy"" -m openscribe", 0, False
"@ | Set-Content -Path $bgVbs -Encoding ASCII

$desktopDir = [Environment]::GetFolderPath("Desktop")
$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut((Join-Path $desktopDir "SOK OpenScribe.lnk"))
$sc.TargetPath = $startCmd
$sc.WorkingDirectory = $InstallDir
$sc.Save()

if ($Autostart) {
    $startupDir = [Environment]::GetFolderPath("Startup")
    $asc = $wsh.CreateShortcut((Join-Path $startupDir "SOK OpenScribe.lnk"))
    $asc.TargetPath = "wscript.exe"
    $asc.Arguments = "`"$bgVbs`""
    $asc.WorkingDirectory = $InstallDir
    $asc.Save()
}

Remove-Item -Recurse -Force $PkgDir -ErrorAction SilentlyContinue

if ($NoStart) {
    Write-Host "Installed to $InstallDir (-NoStart specified)."
    exit 0
}

Get-Content $envPath | ForEach-Object {
    if ($_ -match "^([^=]+)=(.*)$") { [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process") }
}
Start-Process -FilePath $VenvPy -ArgumentList "-m openscribe" -WorkingDirectory $InstallDir -WindowStyle Hidden

$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/auth/status" -TimeoutSec 2
        $ready = $true
        break
    } catch { Start-Sleep -Seconds 1 }
}

if (-not $ready) {
    throw "OpenScribe failed to respond on http://127.0.0.1:$Port within 30s."
}

if ($PortalUrl -and $Code) {
    Write-Host "Enrolling station with Portal $PortalUrl..."
    try {
        $body = @{ url = $PortalUrl; code = $Code } | ConvertTo-Json
        Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/auth/enroll" `
            -Headers @{ "X-OpenScribe" = "1" } -ContentType "application/json" -Body $body | Out-Null
        Write-Host "Enrolled with OpenScribe-Portal!" -ForegroundColor Green
    } catch {
        Write-Warning "Auto-enroll skipped (already enrolled or code invalid): $_"
    }
}

Write-Host ""
Write-Host "=== SOK OpenScribe Installed & Running ===" -ForegroundColor Green
Write-Host "  Station UI        : http://127.0.0.1:$Port"
Write-Host "  Mobile Camera URL : https://<this-pc-ip>:$HttpsPort/camera"
Write-Host "  Desktop Shortcut  : $desktopDir\SOK OpenScribe.lnk"
Start-Process "http://127.0.0.1:$Port"

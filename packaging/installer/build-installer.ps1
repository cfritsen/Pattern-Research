# Builds Setup.exe with Inno Setup (step 8). Run from anywhere in PowerShell:   .\packaging\installer\build-installer.ps1
# Needs: Inno Setup 6.3+ or 7 installed (https://jrsoftware.org/isdl.php), a finished build (.\packaging\build.ps1) and
# packaging\service\WinSW-x64.exe. The version comes from packaging\version.txt.
param([string]$OutDir = "")   # optional: write Setup.exe here instead of dist\installer (e.g. when Windows Sandbox has dist\installer open)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")
# Inno Setup 7 or 6, installed for all users (Program Files), for this user only (AppData\Local\Programs) or 32-bit.
$roots = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, "$env:LOCALAPPDATA\Programs") | Where-Object { $_ }
$iscc = foreach ($v in "7", "6") { foreach ($r in $roots) { "$r\Inno Setup $v\ISCC.exe" } }
$iscc = $iscc | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) {
    $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    if ($cmd) { $iscc = $cmd.Source }
}
if (-not $iscc) { throw "Inno Setup (ISCC.exe) was not found. Install Inno Setup from https://jrsoftware.org/isdl.php and run this again." }
Write-Host "Using $iscc"
foreach ($need in @("dist\PatternResearch\PatternResearch.exe", "dist\PatternResearch\PatternResearchViewer.exe",
                    "packaging\app.ico", "packaging\service\WinSW-x64.exe")) {
    if (-not (Test-Path $need)) { throw "Missing $need. Run .\packaging\build.ps1 first (it makes the program and the icon); WinSW-x64.exe is downloaded by hand." }
}
$version = (Get-Content packaging\version.txt -Raw).Trim()
$isccArgs = @("/DAppVersion=$version")
if ($OutDir) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null; $isccArgs += "/O$((Resolve-Path $OutDir).Path)" }
& $iscc @isccArgs packaging\installer\PatternResearch.iss
if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed (exit code $LASTEXITCODE)" }
Write-Host ""
if ($OutDir) { Write-Host "Built: $OutDir\PatternResearch-Setup-$version.exe" } else { Write-Host "Built: dist\installer\PatternResearch-Setup-$version.exe" }

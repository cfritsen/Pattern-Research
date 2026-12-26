# Builds the Pattern Research program folder (step 1 of the build; the installer comes later).
# Run from anywhere in PowerShell:   .\packaging\build.ps1
# It uses the project's own virtual environment (.venv), so a plain "python" on the PATH is not needed
# (on this PC "python" is the Microsoft Store shortcut, which is why it must not be used).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = Join-Path (Get-Location) ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "No .venv found at $py. Create it first (python -m venv .venv) or edit this script." }

function Run($what, [scriptblock]$cmd) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit code $LASTEXITCODE)" }
}

Run "Installing the build requirements" { & $py -m pip install -r packaging\requirements-app.txt pyinstaller }
Run "Installing patternlab (editable)"  { & $py -m pip install -e . }
Run "Making the program icon"           { & $py packaging\make_icon.py }
Run "PyInstaller"                       { & $py -m PyInstaller packaging\pattern_research.spec --noconfirm --distpath dist --workpath build }

Write-Host ""
Write-Host "Built: dist\PatternResearch\PatternResearch.exe"
Write-Host "Check it (use your existing data for the test):"
Write-Host '  $env:PATTERNLAB_HOME = "F:\Development\Pattern-Research"'
Write-Host "  dist\PatternResearch\PatternResearch.exe --smoke"
Write-Host "  dist\PatternResearch\PatternResearch.exe --run-stage m1 --help"

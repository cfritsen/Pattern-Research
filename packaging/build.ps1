# Builds the Pattern Research program folder (step 1 of the build; the installer comes later).
# Run from the project folder in PowerShell:   .\packaging\build.ps1
$ErrorActionPreference = "Stop"
python -m pip install -r packaging\requirements-app.txt pyinstaller
python -m pip install -e .
python -m PyInstaller packaging\pattern_research.spec --noconfirm --distpath dist --workpath build
Write-Host ""
Write-Host "Built: dist\PatternResearch\PatternResearch.exe"
Write-Host "Check it:  dist\PatternResearch\PatternResearch.exe --smoke"
Write-Host "           dist\PatternResearch\PatternResearch.exe --run-stage m1 --help"

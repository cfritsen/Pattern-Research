<#
Creates the viewer shortcuts for the CURRENT user (no admin rights needed), step 5 piece 4:
  - Startup folder: starts the viewer at login, hidden in the system tray (--tray)
  - Start Menu: "Pattern Research", opens the window
Run from the project folder:
    powershell -ExecutionPolicy Bypass -File packaging\service\install-shortcuts.ps1 [-AppDir <folder>]
The installer will later create these for every user; this script is for testing the compiled build.
#>
param([string]$AppDir = (Join-Path (Resolve-Path "$PSScriptRoot\..\..").Path "dist\PatternResearch"))
$ErrorActionPreference = "Stop"
$exe = Join-Path $AppDir "PatternResearchViewer.exe"
if (-not (Test-Path $exe)) { throw "Not found: $exe. Build first (packaging\build.ps1) or pass -AppDir." }
$shell = New-Object -ComObject WScript.Shell
function New-Shortcut($path, $arguments) {
    $s = $shell.CreateShortcut($path)
    $s.TargetPath = $exe
    $s.Arguments = $arguments
    $s.WorkingDirectory = $AppDir
    $s.IconLocation = "$exe,0"
    $s.Description = "Pattern Research"
    $s.Save()
    Write-Host "Created $path"
}
New-Shortcut (Join-Path ([Environment]::GetFolderPath("Startup")) "Pattern Research.lnk") "--tray"
New-Shortcut (Join-Path ([Environment]::GetFolderPath("Programs")) "Pattern Research.lnk") ""

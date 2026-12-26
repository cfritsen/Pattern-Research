<# Stops and removes the Pattern Research background server service. Run from an ADMINISTRATOR PowerShell.
   It never touches the data folder or your data.
       powershell -ExecutionPolicy Bypass -File packaging\service\uninstall-service.ps1 [-AppDir <folder>] #>
param([string]$AppDir = (Join-Path (Resolve-Path "$PSScriptRoot\..\..").Path "dist\PatternResearch"))
$ErrorActionPreference = "Stop"
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw "Run this from an Administrator PowerShell." }
$wrapper = Join-Path $AppDir "PatternResearchServer.exe"
if (Test-Path $wrapper) {
    & $wrapper stop 2>$null | Out-Null
    & $wrapper uninstall
} else {
    # the wrapper file is gone (a rebuild of the program folder deletes it), but the service entry can still exist: remove it directly
    Write-Host "Wrapper not found at $wrapper; removing the service entry with sc.exe instead."
    sc.exe stop PatternResearchServer 2>$null | Out-Null
    sc.exe delete PatternResearchServer 2>$null | Out-Null
}
Get-NetFirewallRule -DisplayName "Pattern Research Server" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
Remove-Item $wrapper, (Join-Path $AppDir "PatternResearchServer.xml") -Force -ErrorAction SilentlyContinue
Write-Host "Service removed. Your data was not touched."

<#
Installs the Pattern Research background server as a Windows service (step 5, piece 3). Run from an ADMINISTRATOR
PowerShell, from the project folder:

    powershell -ExecutionPolicy Bypass -File packaging\service\install-service.ps1

Before the first run, download WinSW's v2.12.0 release build for 64-bit Windows (WinSW-x64.exe) from
https://github.com/winsw/winsw/releases/tag/v2.12.0 and save it as packaging\service\WinSW-x64.exe.

  -AppDir    the compiled program folder (default: dist\PatternResearch)
  -DataHome  where the service keeps its data (default: C:\ProgramData\PatternResearch). To test on the data you
             already have, pass the project folder, for example -DataHome F:\Development\Pattern-Research
#>
param(
    [string]$AppDir = (Join-Path (Resolve-Path "$PSScriptRoot\..\..").Path "dist\PatternResearch"),
    [string]$DataHome = (Join-Path $env:ProgramData "PatternResearch")
)
$ErrorActionPreference = "Stop"
try { Start-Transcript -Path (Join-Path $env:TEMP "PatternResearch-service-install.log") -Force | Out-Null } catch { }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an Administrator PowerShell (installing a service needs admin rights)."
}
$exe = Join-Path $AppDir "PatternResearch.exe"
if (-not (Test-Path $exe)) { throw "Not found: $exe. Build first (packaging\build.ps1) or pass -AppDir." }
$wrapperSrc = Join-Path $PSScriptRoot "WinSW-x64.exe"
if (-not (Test-Path $wrapperSrc)) {
    throw "Not found: $wrapperSrc. Download WinSW-x64.exe from https://github.com/winsw/winsw/releases/tag/v2.12.0 and save it there."
}
# a server that is already running (from a terminal, or the window hosting its own) would make the service fail to start
try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:5151/api/ping" -TimeoutSec 2
    if ($r.app -eq "pattern-research" -and -not (Get-Service PatternResearchServer -ErrorAction SilentlyContinue)) {
        throw "A Pattern Research server is already running on port 5151. Stop it (Ctrl+C in its terminal, or Quit from the tray) and run this again."
    }
} catch [System.Net.WebException] { } catch [System.InvalidOperationException] { }

# the data folder: both the service account (LocalService) and normal users may read and write it
New-Item -ItemType Directory -Force -Path $DataHome | Out-Null
icacls $DataHome /grant "*S-1-5-19:(OI)(CI)M" "*S-1-5-32-545:(OI)(CI)M" | Out-Null

# the wrapper and its settings sit next to the program, as WinSW requires (same base name)
$wrapper = Join-Path $AppDir "PatternResearchServer.exe"
$xmlOut = Join-Path $AppDir "PatternResearchServer.xml"
if (Get-Service PatternResearchServer -ErrorAction SilentlyContinue) {
    Write-Host "Service already installed; reinstalling."
    if (Test-Path $wrapper) {
        & $wrapper stop 2>$null | Out-Null
        & $wrapper uninstall | Out-Null
    } else {
        # the wrapper file is gone (a rebuild of the program folder deletes it); remove the stale service entry directly
        sc.exe stop PatternResearchServer 2>$null | Out-Null
        sc.exe delete PatternResearchServer 2>$null | Out-Null
    }
    Start-Sleep -Seconds 2
}
# Windows Firewall: let computers on a PRIVATE (home) network reach the server on port 5151. Whether the server
# listens on the network at all is the "Network access" setting; other computers also need the access code.
$ruleName = "Pattern Research Server"
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Action Allow -Protocol TCP -LocalPort 5151 `
    -Profile Private -Program $exe | Out-Null
Copy-Item $wrapperSrc $wrapper -Force
(Get-Content (Join-Path $PSScriptRoot "PatternResearchServer.xml") -Raw).Replace("__DATA_HOME__", $DataHome.TrimEnd("\")) |
    Set-Content $xmlOut -Encoding UTF8
& $wrapper install
# Let the person using this PC start and stop THIS service without admin rights (the tray's Quit stops it, opening
# the program starts it). Adds one entry for interactive users: start, stop, pause/continue, interrogate. Nothing else.
$sddl = ((& sc.exe sdshow PatternResearchServer) | Where-Object { $_ }) -join ""
$ace = "(A;;RPWPDTLO;;;IU)"
if ($sddl -notlike "*$ace*") {
    if ($sddl -match "S:") { $sddl = $sddl.Replace("S:", "$ace" + "S:") } else { $sddl += $ace }
    & sc.exe sdset PatternResearchServer $sddl | Out-Null
}
& $wrapper start
Start-Sleep -Seconds 8
Get-Service PatternResearchServer | Format-Table Name, Status, StartType -AutoSize
try {
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:5151/api/ping" -TimeoutSec 5
    Write-Host "Server answers (pid $($r.pid)). Data folder: $DataHome. Log: $DataHome\data\logs"
    $ips = Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -match '^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)' }
    foreach ($ip in $ips) { Write-Host "From another computer at home (needs the access code): http://$($ip.IPAddress):5151" }
} catch {
    Write-Host "The service is installed but the server does not answer yet. Check $DataHome\data\logs (server.log and the wrapper's log)."
}

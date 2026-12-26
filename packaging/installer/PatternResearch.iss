; Inno Setup script for Pattern Research (step 8). Needs Inno Setup 6.3 or newer (7 is fine). Build it with
; packaging\installer\build-installer.ps1 (which passes the version and checks the inputs).
;
; What the installer does:
;   - installs the program under Program Files (admin rights are needed for the install only)
;   - creates C:\ProgramData\PatternResearch (the data folder; ordinary users and the service may write there)
;   - installs and starts the Windows service "Pattern Research Server" (before-login updates), with the firewall rule
;     for the home network and the right for the logged-in user to start and stop that one service
;   - Start Menu shortcut for everyone; a Startup shortcut for everyone that opens the tray icon at login (--tray)
;   - an upgrade over an existing install stops the program first, replaces the program files, keeps ALL data
;   - uninstall removes the program, the service, the rule and the shortcuts, and ASKS before deleting data (default: keep)

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#define AppName "Pattern Research"
#define DataDirName "PatternResearch"

[Setup]
; AppId identifies this program to Windows for upgrades and uninstall. NEVER change it.
AppId={{98467D86-8D8A-4CBB-998D-48A145B79B1F}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Pattern Research
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist\installer
OutputBaseFilename=PatternResearch-Setup-{#AppVersion}
SetupIconFile=..\app.ico
UninstallDisplayIcon={app}\PatternResearchViewer.exe
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
SetupLogging=yes
CloseApplications=no

[Files]
; the build folder, without anything a test run left in it (data, the service wrapper and its settings, which the
; install script creates next to the program)
Source: "..\..\dist\PatternResearch\*"; DestDir: "{app}"; Excludes: "data\*,PatternResearchServer.exe,PatternResearchServer.xml"; Flags: recursesubdirs ignoreversion createallsubdirs
; the service pieces, used by the install and uninstall scripts
Source: "..\service\WinSW-x64.exe"; DestDir: "{app}\service"; Flags: ignoreversion
Source: "..\service\PatternResearchServer.xml"; DestDir: "{app}\service"; Flags: ignoreversion
Source: "..\service\install-service.ps1"; DestDir: "{app}\service"; Flags: ignoreversion
Source: "..\service\uninstall-service.ps1"; DestDir: "{app}\service"; Flags: ignoreversion

[InstallDelete]
; an upgrade starts from a clean program folder, so no file of an older build is left behind
Type: filesandordirs; Name: "{app}\_internal"

[Dirs]
Name: "{commonappdata}\{#DataDirName}"; Permissions: users-modify

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\PatternResearchViewer.exe"; WorkingDir: "{app}"
Name: "{commonstartup}\{#AppName}"; Filename: "{app}\PatternResearchViewer.exe"; Parameters: "--tray"; WorkingDir: "{app}"

[Run]
Filename: "{app}\PatternResearchViewer.exe"; Description: "Open {#AppName} now"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
const
  ServiceName = 'PatternResearchServer';

function PowerShellFile(const ScriptPath, Args: String): Integer;
var
  Code: Integer;
begin
  if not Exec('powershell.exe',
      '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '" ' + Args, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Result := Code;
end;

procedure Sc(const Args: String);
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), Args, '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

procedure KillProgram(const ExeName: String);
var
  Code: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM ' + ExeName, '', SW_HIDE, ewWaitUntilTerminated, Code);
end;

function ServiceExists(): Boolean;
var
  Code: Integer;
begin
  Result := Exec(ExpandConstant('{sys}\sc.exe'), 'query ' + ServiceName, '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
end;

procedure StopEverything();
var
  I: Integer;
begin
  KillProgram('PatternResearchViewer.exe');      // the tray window: nothing is lost by closing it
  Sc('stop ' + ServiceName);
  for I := 1 to 30 do                            // give the service up to 30 seconds to stop
  begin
    Sleep(1000);
  end;
  KillProgram('PatternResearch.exe');            // anything the service left running (a pipeline step)
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if ServiceExists() then
  begin
    if MsgBox('Pattern Research is already installed and its background service is running.' + #13#10 + #13#10 +
              'Setup will stop it to update the program files (a price update that is running will be stopped; it is picked up again afterwards). ' +
              'Your data is not touched.' + #13#10 + #13#10 + 'Continue?', mbConfirmation, MB_YESNO or MB_DEFBUTTON1) <> IDYES then
    begin
      Result := 'Setup was cancelled; nothing was changed.';
      Exit;
    end;
    WizardForm.StatusLabel.Caption := 'Stopping Pattern Research...';
    StopEverything();
  end
  else
    KillProgram('PatternResearchViewer.exe');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    WizardForm.StatusLabel.Caption := 'Installing the background service...';
    Code := PowerShellFile(ExpandConstant('{app}\service\install-service.ps1'),
      '-AppDir "' + ExpandConstant('{app}') + '" -DataHome "' + ExpandConstant('{commonappdata}\{#DataDirName}') + '"');
    if Code <> 0 then
      MsgBox('The program is installed, but the background service could not be set up (code ' + IntToStr(Code) + ').' + #13#10 + #13#10 +
             'Details: ' + ExpandConstant('{tmp}') + '\..\PatternResearch-service-install.log' + #13#10 +
             'You can retry later from an Administrator PowerShell:' + #13#10 +
             'powershell -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\service\install-service.ps1') + '" -AppDir "' +
             ExpandConstant('{app}') + '" -DataHome "' + ExpandConstant('{commonappdata}\{#DataDirName}') + '"',
             mbError, MB_OK);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
  begin
    KillProgram('PatternResearchViewer.exe');
    PowerShellFile(ExpandConstant('{app}\service\uninstall-service.ps1'), '-AppDir "' + ExpandConstant('{app}') + '"');
    KillProgram('PatternResearch.exe');
  end;
  if CurUninstallStep = usPostUninstall then
  begin
    // Task dialog with custom button names. The first button (Keep, reported as IDYES) is the default, so pressing Enter
    // never deletes anything; Delete is the second button (reported as IDNO).
    if TaskDialogMsgBox('Keep or delete your data?',
         'Your Pattern Research data (prices, results, trade log, settings) is in ' +
         ExpandConstant('{commonappdata}\{#DataDirName}') + '.' + #13#10 + #13#10 +
         'Keep it and a later install picks it up again. Delete removes it permanently.',
         mbConfirmation, MB_YESNO, ['Keep', 'Delete'], 0) = IDNO then
      DelTree(ExpandConstant('{commonappdata}\{#DataDirName}'), True, True, True);
  end;
end;

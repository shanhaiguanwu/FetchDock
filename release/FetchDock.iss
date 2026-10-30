#define AppVersion "2.0.2"

[Setup]
AppId={{DF8566FD-944A-4352-B83B-D4CDAFA97068}
AppName=FetchDock
AppVersion={#AppVersion}
AppPublisher=shanhaiguanwu
AppPublisherURL=https://github.com/shanhaiguanwu/Codex_workspace
DefaultDirName={localappdata}\Programs\FetchDock
DefaultGroupName=FetchDock
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
SetupIconFile=..\assets\app-icon.ico
UninstallDisplayIcon={app}\FetchDock.exe
OutputDir=..\.publish\artifacts
OutputBaseFilename=FetchDock-{#AppVersion}-windows-x64-setup
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\.publish\dist\FetchDock\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\FetchDock"; Filename: "{app}\FetchDock.exe"
Name: "{group}\Browser extension setup"; Filename: "{app}\INSTALL.md"
Name: "{autodesktop}\FetchDock"; Filename: "{app}\FetchDock.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\FetchDock.exe"; Description: "Launch FetchDock"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.native-host"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Current, Key, Browser: String;
  I: Integer;
begin
  if CurUninstallStep = usUninstall then
    for I := 0 to 1 do begin
      if I = 0 then Browser := 'Google\Chrome' else Browser := 'Microsoft\Edge';
      Key := 'Software\' + Browser + '\NativeMessagingHosts\com.tdm.downloader';
      if RegQueryStringValue(HKCU, Key, '', Current) and
         (CompareText(Current, ExpandConstant('{app}\.native-host\com.tdm.downloader.json')) = 0) then
        RegDeleteKeyIncludingSubkeys(HKCU, Key);
    end;
end;

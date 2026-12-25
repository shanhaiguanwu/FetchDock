#ifndef AppVersion
#define AppVersion "2.0.16"
#endif

[Setup]
AppId={{DF8566FD-944A-4352-B83B-D4CDAFA97068}
AppName=FetchDock
AppVersion={#AppVersion}
AppPublisher=shanhaiguanwu
AppPublisherURL=https://github.com/shanhaiguanwu/FetchDock
DefaultDirName=D:\Program Files\FetchDock
DisableDirPage=no
DefaultGroupName=FetchDock
PrivilegesRequired=lowest
CreateUninstallRegKey=ShouldRegisterInstall
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
SetupIconFile=..\fetchdock\assets\app-icon.ico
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
Name: "edgeintegration"; Description: "Microsoft Edge"; GroupDescription: "{cm:BrowserIntegration}"; Check: EdgeInstalled
Name: "chromeintegration"; Description: "Google Chrome"; GroupDescription: "{cm:BrowserIntegration}"; Check: ChromeInstalled

[CustomMessages]
english.BrowserIntegration=Set up the FetchDock extension in:
chinesesimplified.BrowserIntegration=选择要设置 FetchDock 扩展的浏览器
english.BrowserGuide=Copy the path before clicking Finish. In Chrome (chrome://extensions/) or Edge (edge://extensions/), turn on Developer mode, click Load unpacked, paste the path, and select the whole browser_ext folder (containing manifest.json).
chinesesimplified.BrowserGuide=先复制路径，再点“完成”。在 Chrome（chrome://extensions/）或 Edge（edge://extensions/）扩展管理页开启开发者/开发人员模式，点击“加载已解压的扩展程序 / 加载解压缩的扩展”，粘贴路径并选择整个 browser_ext 文件夹（内含 manifest.json）。
english.CopyFolderPath=Copy folder path
chinesesimplified.CopyFolderPath=复制文件夹路径
english.BrowserRegisterFailed=Could not register the FetchDock launcher for %1. See INSTALL.md in the installation folder.
chinesesimplified.BrowserRegisterFailed=无法为 %1 注册 FetchDock 启动器。请查看安装目录内的 INSTALL.md。
english.BrowserOpenFailed=Could not start %1. Open %2 in that browser to load the extension.
chinesesimplified.BrowserOpenFailed=无法启动 %1。请在该浏览器打开 %2 以加载扩展。

[Files]
Source: "..\.publish\dist\FetchDock\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "OpenEdgeExtensions.ps1"; Flags: dontcopy

[Icons]
Name: "{group}\FetchDock"; Filename: "{app}\FetchDock.exe"; Check: ShouldRegisterInstall
Name: "{group}\Browser extension setup"; Filename: "{app}\INSTALL.md"; Check: ShouldRegisterInstall
Name: "{autodesktop}\FetchDock"; Filename: "{app}\FetchDock.exe"; Tasks: desktopicon; Check: ShouldRegisterInstall

[Run]
Filename: "{app}\FetchDock.exe"; Description: "Launch FetchDock"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.native-host"
Type: filesandordirs; Name: "{app}\.updates"

[Code]
const
  WM_COPY = $0301;

var
  EdgeExe, ChromeExe: String;
  EdgeReady, ChromeReady: Boolean;
  ExtensionFolderEdit: TNewEdit;

function FindBrowser(const ExeName, AppSubdir: String): String;
var
  Key: String;
begin
  Key := 'Software\Microsoft\Windows\CurrentVersion\App Paths\' + ExeName;
  if RegQueryStringValue(HKCU, Key, '', Result) and FileExists(Result) then
    Exit;
  if RegQueryStringValue(HKLM64, Key, '', Result) and FileExists(Result) then
    Exit;
  if RegQueryStringValue(HKLM32, Key, '', Result) and FileExists(Result) then
    Exit;
  Result := ExpandConstant('{localappdata}\' + AppSubdir + ExeName);
  if FileExists(Result) then
    Exit;
  Result := ExpandConstant('{commonpf64}\' + AppSubdir + ExeName);
  if FileExists(Result) then
    Exit;
  Result := ExpandConstant('{commonpf32}\' + AppSubdir + ExeName);
  if not FileExists(Result) then
    Result := '';
end;

function ShouldRegisterInstall(): Boolean;
begin
  Result := not (WizardSilent() and (ExpandConstant('{param:VERIFYINSTALL|0}') = '1'));
end;

function InitializeSetup(): Boolean;
begin
  if not ShouldRegisterInstall() and (ExpandConstant('{param:DIR|}') = '') then begin
    Log('Verification install requires /DIR to point to an isolated directory.');
    Result := False;
    Exit;
  end;
  EdgeExe := FindBrowser('msedge.exe', 'Microsoft\Edge\Application\');
  ChromeExe := FindBrowser('chrome.exe', 'Google\Chrome\Application\');
  Result := True;
end;

function EdgeInstalled(): Boolean;
begin
  Result := EdgeExe <> '';
end;

function ChromeInstalled(): Boolean;
begin
  Result := ChromeExe <> '';
end;

function RegisterBrowser(const Browser, Name: String): Boolean;
var
  ResultCode: Integer;
begin
  Result := Exec(ExpandConstant('{app}\FetchDockNative.exe'), '--install --browser ' + Browser,
    ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
  if not Result then begin
    Log(Format('Native host registration for %s failed (%d).', [Name, ResultCode]));
    if not WizardSilent() then
      MsgBox(FmtMessage(CustomMessage('BrowserRegisterFailed'), [Name]), mbError, MB_OK);
  end;
end;

procedure OpenBrowserGuide(const Exe, Name, Url: String);
var
  ResultCode: Integer;
begin
  if not Exec(Exe, Url, ExtractFileDir(Exe), SW_SHOWNORMAL, ewNoWait, ResultCode) then
    MsgBox(FmtMessage(CustomMessage('BrowserOpenFailed'), [Name, Url]), mbInformation, MB_OK);
end;

function PowerShellLiteral(Value: String): String;
begin
  StringChangeEx(Value, '''', '''''', True);
  Result := '''' + Value + '''';
end;

procedure OpenEdgeGuide();
var
  Command: String;
  ResultCode: Integer;
begin
  ExtractTemporaryFile('OpenEdgeExtensions.ps1');
  Command := '& ([scriptblock]::Create([IO.File]::ReadAllText(' +
    PowerShellLiteral(ExpandConstant('{tmp}\OpenEdgeExtensions.ps1')) + '))) ' +
    PowerShellLiteral(EdgeExe);
  if not ExecAndLogOutput(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoLogo -NoProfile -NonInteractive -Command "' + Command + '"', '',
    SW_HIDE, ewWaitUntilTerminated, ResultCode, nil) or (ResultCode <> 0) then begin
    Log(Format('Opening the Edge extension management page failed (%d).', [ResultCode]));
    MsgBox(FmtMessage(CustomMessage('BrowserOpenFailed'), ['Microsoft Edge', 'edge://extensions/']),
      mbInformation, MB_OK);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and ShouldRegisterInstall() then begin
    if EdgeInstalled() and WizardIsTaskSelected('edgeintegration') then
      EdgeReady := RegisterBrowser('edge', 'Microsoft Edge');
    if ChromeInstalled() and WizardIsTaskSelected('chromeintegration') then
      ChromeReady := RegisterBrowser('chrome', 'Google Chrome');
  end;
  if (CurStep = ssDone) and not WizardSilent() then begin
    if EdgeReady then
      OpenEdgeGuide();
    if ChromeReady then
      OpenBrowserGuide(ChromeExe, 'Google Chrome', 'chrome://extensions/');
  end;
end;

procedure CopyExtensionFolder(Sender: TObject);
begin
  ExtensionFolderEdit.SelectAll;
  SendMessage(ExtensionFolderEdit.Handle, WM_COPY, 0, 0);
end;

procedure CurPageChanged(CurPageID: Integer);
var
  CopyButton: TNewButton;
  RowTop, RunListTop: Integer;
begin
  if (CurPageID <> wpFinished) or not (EdgeReady or ChromeReady) or (ExtensionFolderEdit <> nil) then
    Exit;

  WizardForm.FinishedLabel.Caption := CustomMessage('BrowserGuide');
  WizardForm.FinishedLabel.AdjustHeight;
  RowTop := WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height + ScaleY(10);

  ExtensionFolderEdit := TNewEdit.Create(WizardForm);
  ExtensionFolderEdit.Parent := WizardForm.FinishedPage;
  ExtensionFolderEdit.Left := WizardForm.FinishedLabel.Left;
  ExtensionFolderEdit.ReadOnly := True;
  ExtensionFolderEdit.Text := ExpandConstant('{app}\browser_ext');

  CopyButton := TNewButton.Create(WizardForm);
  CopyButton.Parent := WizardForm.FinishedPage;
  CopyButton.Caption := CustomMessage('CopyFolderPath');
  CopyButton.Width := WizardForm.CalculateButtonWidth([CopyButton.Caption]);
  CopyButton.Height := WizardForm.NextButton.Height;
  CopyButton.Left := WizardForm.FinishedLabel.Left + WizardForm.FinishedLabel.Width - CopyButton.Width;
  CopyButton.Top := RowTop;
  CopyButton.OnClick := @CopyExtensionFolder;

  ExtensionFolderEdit.Width := CopyButton.Left - ExtensionFolderEdit.Left - ScaleX(6);
  ExtensionFolderEdit.Top := RowTop + (CopyButton.Height - ExtensionFolderEdit.Height) div 2;
  RunListTop := CopyButton.Top + CopyButton.Height + ScaleY(10);
  if WizardForm.RunList.Top < RunListTop then
    WizardForm.RunList.Top := RunListTop;
end;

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

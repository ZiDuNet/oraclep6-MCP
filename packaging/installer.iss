; PrimaPilot installer (Inno Setup 6). Per-user install, no administrator rights.
;   ISCC packaging\installer.iss /DAppVersion=3.0.0
; Signing (optional): ISCC ... /DSIGN "/Sp6sign=signtool sign /fd SHA256 /tr http://timestamp.acs.microsoft.com /td SHA256 /f cert.pfx /p PASSWORD $f"
; Expects packaging\dist\P6MCP (PyInstaller) and the brand files in assets\brand.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef RepoUrl
  #define RepoUrl "https://p6c.pagep.cn"
#endif

[Setup]
AppId={{6F3A2D5E-9B1C-4C8E-A7D2-2E5B8F0C4A91}
AppName=PrimaPilot
AppVersion={#AppVersion}
AppVerName=PrimaPilot {#AppVersion}
AppPublisher=ZiDuNet
AppPublisherURL={#RepoUrl}
AppSupportURL={#RepoUrl}
AppUpdatesURL={#RepoUrl}/download
AppComments=PrimaPilot：面向 Oracle Primavera P6 的一体化 AI 工具套件。保留上游 Apache-2.0 版权，不隶属于 Oracle。
; the folder keeps the name of versions 1.x (P6 MCP): client entries and automatic updates point at it
DefaultDirName={localappdata}\Programs\P6 MCP
DefaultGroupName=PrimaPilot
DisableProgramGroupPage=yes
; an upgrade from the old "MCP for Primavera P6" group (the Inno default would keep that old folder name)
UsePreviousGroup=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=dist
OutputBaseFilename=PrimaPilot-Setup-{#AppVersion}
SetupIconFile=..\assets\brand\ico\p6mcp.ico
UninstallDisplayIcon={app}\p6mcp.ico
; no image at the top right of the inner pages (removed in 3.0.0 at the user's request): hidden in InitializeWizard
UninstallDisplayName=PrimaPilot
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; held while setup runs: both programs exit at once when they see it (runtime.setup_running), so a start
; during an update cannot lock a file setup is replacing
SetupMutex=P6MCP-Setup
; force: a process Windows cannot close politely (a console program such as p6mcp-server.exe) is ended too
CloseApplications=force
RestartApplications=no
; every manual install writes %TEMP%\Setup Log <date> #<n>.txt (a 3.0.0 install that copied no file left no trace);
; automatic updates pass /LOG (updates.py), which writes the log in the updates folder instead
SetupLogging=yes
#ifdef SIGN
SignTool=p6sign
SignedUninstaller=yes
#endif

[Languages]
Name: "zh"; MessagesFile: "ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
zh.RegisterWith=将 PrimaPilot 注册到 %1（之后请重启该客户端）
zh.RunAtStartup=登录 Windows 时启动 PrimaPilot（通知区域）
zh.OpenSettings=打开 PrimaPilot 设置并选择 P6 数据源
zh.SettingsShortcut=PrimaPilot 设置
zh.Privacy=商业版 PrimaPilot 会向配置的服务发送账号、设备、订阅、更新和技能元数据。除非你主动启用远程访问，计划数据保留在本机；工具结果会发送给 MCP 客户端使用的 AI 模型。
en.RegisterWith=Register PrimaPilot with %1 (restart it afterwards)
en.RunAtStartup=Start PrimaPilot when I sign in to Windows (notification area)
en.OpenSettings=Open PrimaPilot Settings to choose a database
en.SettingsShortcut=PrimaPilot Settings
en.Privacy=Commercial PrimaPilot sends account, device, subscription, update and skill metadata to its configured service. Schedule data stays local unless you explicitly use remote access. Tool results go to the AI model used by your MCP client.

[Tasks]
Name: "startup"; Description: "{cm:RunAtStartup}"; Flags: unchecked

[Files]
Source: "dist\P6MCP\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; DestName: "LICENSE.txt"; Flags: ignoreversion
Source: "..\NOTICE"; DestDir: "{app}"; DestName: "NOTICE.txt"; Flags: ignoreversion
Source: "ChineseSimplified.isl"; DestDir: "{app}"; DestName: "ChineseSimplified.isl"; Flags: ignoreversion
Source: "..\assets\brand\ico\p6mcp.ico"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; shortcuts of versions 1.x (P6 MCP): an update would leave them beside the new ones
Type: files; Name: "{group}\P6 MCP Settings.lnk"
Type: files; Name: "{group}\Uninstall P6 MCP.lnk"
Type: files; Name: "{group}\Désinstaller P6 MCP.lnk"
; the Start Menu folder of the old brand name: the new shortcuts go to the PrimaPilot folder
Type: filesandordirs; Name: "{userprograms}\MCP for Primavera P6"

[Icons]
Name: "{group}\{cm:SettingsShortcut}"; Filename: "{app}\p6mcp-settings.exe"; IconFilename: "{app}\p6mcp.ico"
Name: "{autodesktop}\PrimaPilot"; Filename: "{app}\p6mcp-settings.exe"; IconFilename: "{app}\p6mcp.ico"
Name: "{group}\{cm:UninstallProgram,PrimaPilot}"; Filename: "{uninstallexe}"

[Run]
Filename: "{app}\p6mcp-server.exe"; Parameters: "setup startup on"; Flags: runhidden; Tasks: startup
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register claude_desktop"; Description: "{cm:RegisterWith,Claude Desktop}"; Flags: postinstall runhidden; Check: ClientDetected('claude_desktop') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register claude_code"; Description: "{cm:RegisterWith,Claude Code}"; Flags: postinstall runhidden; Check: ClientDetected('claude_code') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register cursor"; Description: "{cm:RegisterWith,Cursor}"; Flags: postinstall runhidden; Check: ClientDetected('cursor') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register vscode"; Description: "{cm:RegisterWith,VS Code}"; Flags: postinstall runhidden; Check: ClientDetected('vscode') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register vscode_insiders"; Description: "{cm:RegisterWith,VS Code Insiders}"; Flags: postinstall runhidden; Check: ClientDetected('vscode_insiders') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register lmstudio"; Description: "{cm:RegisterWith,LM Studio}"; Flags: postinstall runhidden; Check: ClientDetected('lmstudio') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register cline"; Description: "{cm:RegisterWith,Cline}"; Flags: postinstall runhidden; Check: ClientDetected('cline') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register devin"; Description: "{cm:RegisterWith,Devin (Windsurf)}"; Flags: postinstall runhidden; Check: ClientDetected('devin') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register zed"; Description: "{cm:RegisterWith,Zed}"; Flags: postinstall runhidden; Check: ClientDetected('zed') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register continue"; Description: "{cm:RegisterWith,Continue}"; Flags: postinstall runhidden; Check: ClientDetected('continue') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register gemini"; Description: "{cm:RegisterWith,Gemini CLI}"; Flags: postinstall runhidden; Check: ClientDetected('gemini') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register codex"; Description: "{cm:RegisterWith,Codex}"; Flags: postinstall runhidden; Check: ClientDetected('codex') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register workbuddy"; Description: "{cm:RegisterWith,WorkBuddy}"; Flags: postinstall runhidden; Check: ClientDetected('workbuddy') and not IsAutoUpdate
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients register doubao"; Description: "豆包工作 · 启用本机 HTTP，连接器需在豆包中确认"; Flags: postinstall runhidden unchecked; Check: ClientDetected('doubao') and not IsAutoUpdate
; --after-setup: these run while setup still holds its SetupMutex, so the app waits for setup to end (else it exits)
Filename: "{app}\p6mcp-settings.exe"; Parameters: "--after-setup"; Description: "{cm:OpenSettings}"; Flags: postinstall nowait skipifsilent
; an automatic update (/AUTOUPDATE=1, run by the tray app after it quit): start the tray app again
Filename: "{app}\p6mcp-settings.exe"; Parameters: "--minimized --after-setup"; Flags: nowait; Check: IsAutoUpdate

[UninstallRun]
; remove only the p6mcp entries, the P6 skills (and command files of 1.7 and earlier) MCP for Primavera P6 wrote, and the startup entry; settings, backups and logs are kept
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients unregister --detected"; Flags: runhidden; RunOnceId: "UnregisterClients"
Filename: "{app}\p6mcp-server.exe"; Parameters: "clients skills remove --detected"; Flags: runhidden; RunOnceId: "RemoveSkills"
Filename: "{app}\p6mcp-server.exe"; Parameters: "setup startup off"; Flags: runhidden; RunOnceId: "StartupOff"
; remote access: the NPC vkey, relay secrets and OAuth connections of this PC
Filename: "{app}\p6mcp-server.exe"; Parameters: "remote forget"; Flags: runhidden; RunOnceId: "RemoteForget"

[Code]
var
  Detected: TStringList;

function IsAutoUpdate: Boolean;
begin
  { the tray app's silent update: client registrations are left as the user set them }
  Result := ExpandConstant('{param:AUTOUPDATE|0}') = '1';
end;

function ClientDetected(Id: String): Boolean;
var
  Code: Integer;
  ListFile: String;
begin
  if Detected = nil then
  begin
    Detected := TStringList.Create;
    ListFile := ExpandConstant('{tmp}\p6mcp-clients.txt');
    if Exec(ExpandConstant('{cmd}'), '/C ""' + ExpandConstant('{app}\p6mcp-server.exe') +
            '" setup detected-clients > "' + ListFile + '""', '', SW_HIDE, ewWaitUntilTerminated, Code)
       and (Code = 0) and FileExists(ListFile) then
      Detected.LoadFromFile(ListFile);
  end;
  Result := Detected.IndexOf(Id) >= 0;
end;

procedure InitializeWizard;
begin
  WizardForm.WelcomeLabel2.Caption := WizardForm.WelcomeLabel2.Caption + #13#10#13#10 + CustomMessage('Privacy');
  { no image at the top right of the inner pages (Inno would show its own default one): the titles take its width }
  WizardForm.WizardSmallBitmapImage.Visible := False;
  WizardForm.PageNameLabel.Width := WizardForm.MainPanel.ClientWidth - WizardForm.PageNameLabel.Left - ScaleX(16);
  WizardForm.PageDescriptionLabel.Width := WizardForm.MainPanel.ClientWidth - WizardForm.PageDescriptionLabel.Left
                                           - ScaleX(16);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Code: Integer;
begin
  { A manual install must not ask the user to close PrimaPilot first. SetupMutex above prevents the tray app or a
    newly started service from coming back while files are replaced. End the tray app, MCP services started by
    clients, and the bundled NPS client here, before Inno replaces any files. Match the executable path so another
    PrimaPilot installation is never touched. }
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
       '-NoProfile -NonInteractive -Command "Get-Process -Name p6mcp-settings,p6mcp-server,npc -ErrorAction SilentlyContinue | ' +
       'Where-Object { $_.Path -like ''' + ExpandConstant('{app}') + '\*'' } | Stop-Process -Force"',
       '', SW_HIDE, ewWaitUntilTerminated, Code);
  Sleep(1000);  { let Windows release the files }
  Result := '';
end;

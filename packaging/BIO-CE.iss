; Copyright 2026 stickleetoto
; SPDX-License-Identifier: Apache-2.0
;
; Per-user Inno Setup script for BIO Community Edition. Compile through
; packaging\build_windows.ps1, which defines the values checked below.
; Installs to %LOCALAPPDATA%\Programs\BIO-CE without administrator rights.
; Personal data under %LOCALAPPDATA%\BIO-CE is never installed, replaced, or
; removed by Setup (Setup only makes the empty folder when it is missing, D-159);
; uninstall removes it only after an explicit opt-in prompt.

; A packaging fixture without the pinned digest cannot enable handoff.
#ifndef HandoffManifestSHA256
  #define HandoffManifestSHA256 ""
#endif

#ifndef AppVersion
  #error Define AppVersion (for example 0.2.0-rc1).
#endif
#ifndef NumericVersion
  #error Define NumericVersion (for example 0.2.0.1).
#endif
#ifndef PayloadDir
  #error Define PayloadDir (the assembled GUI + MCP payload folder).
#endif
#ifndef OutputDir
  #error Define OutputDir.
#endif
#ifndef IconFile
  #error Define IconFile.
#endif
#ifndef OutputBaseFilename
  #define OutputBaseFilename "BIO-CE-Setup-v" + AppVersion
#endif

[Setup]
AppId={{8A3FE668-FA42-4564-9D91-AC3121E700EA}
AppName=BIO Community Edition
AppVersion={#AppVersion}
AppVerName=BIO Community Edition {#AppVersion}
AppPublisher=stickleetoto
AppCopyright=Copyright 2026 stickleetoto. Apache-2.0.
DefaultDirName={userpf}\BIO-CE
DefaultGroupName=BIO CE
DisableProgramGroupPage=yes
UsePreviousAppDir=yes
DirExistsWarning=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename={#OutputBaseFilename}
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\BIO-CE.exe
UninstallDisplayName=BIO Community Edition
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=auto
; A connected AI host keeps BIO-CE-MCP.exe running. It is a console program without a window, so the
; Restart Manager cannot ask it to close; force closes it (Setup still asks first unless it runs silently,
; and logs it). A write interrupted this way is rolled back by SQLite.
CloseApplications=force
; Must match bio_ce.desktop.INSTANCE_MUTEX_NAME.
AppMutex=BIO-CE-Desktop-SingleInstance
RestartApplications=no
SetupLogging=yes
VersionInfoVersion={#NumericVersion}
VersionInfoProductVersion={#NumericVersion}
VersionInfoTextVersion={#AppVersion}
VersionInfoProductTextVersion={#AppVersion}
VersionInfoCompany=stickleetoto
VersionInfoDescription=BIO Community Edition Setup
VersionInfoCopyright=Copyright 2026 stickleetoto. Apache-2.0.
VersionInfoProductName=BIO Community Edition

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Messages]
english.ConfirmUninstall=Remove %1 from this Windows user?%n%nYour memories, settings, and backups in your AppData\Local\BIO-CE folder are kept unless you choose to remove them in the next step. BIO CE is disconnected from Codex, Claude Code, and the Claude app first: only what BIO CE added to their settings is taken out.
korean.ConfirmUninstall=이 Windows 사용자에서 %1을(를) 제거할까요?%n%nAppData\Local\BIO-CE 폴더의 기억, 설정, 백업은 다음 단계에서 삭제를 직접 선택하지 않는 한 보존됩니다. 먼저 Codex, Claude Code, Claude 앱과의 연결을 해제합니다. AI 도구 설정에서는 BIO CE가 넣은 항목만 뺍니다.

; The finish page says that open AI host conversations need a new start after an update: Setup closes the
; running BIO CE MCP servers, and Codex does not start them again in the same conversation.
english.FinishedLabel=Setup has finished installing [name] on your computer. The application may be launched by selecting the installed shortcuts.%n%nIf you updated an earlier version: start a new conversation in Codex or Claude Code. Conversations that were open during the update can no longer reach BIO CE.
english.FinishedLabelNoIcons=Setup has finished installing [name] on your computer.%n%nIf you updated an earlier version: start a new conversation in Codex or Claude Code. Conversations that were open during the update can no longer reach BIO CE.
korean.FinishedLabel=컴퓨터에 [name] 설치를 완료했습니다. 설치된 바로 가기를 선택하여 응용 프로그램을 시작할 수 있습니다.%n%n이전 버전을 업데이트했다면 Codex와 Claude Code에서 새 대화를 시작하세요. 업데이트 중에 열려 있던 대화는 더 이상 BIO CE에 연결되지 않습니다.
korean.FinishedLabelNoIcons=컴퓨터에 [name] 설치를 완료했습니다.%n%n이전 버전을 업데이트했다면 Codex와 Claude Code에서 새 대화를 시작하세요. 업데이트 중에 열려 있던 대화는 더 이상 BIO CE에 연결되지 않습니다.

[CustomMessages]
english.LaunchApp=Start BIO CE
english.RemoveDataPrompt=Also remove BIO CE local data (memories, settings, and MCP configuration backups)?%n%n%1%n%nThis is not a secure erase and cannot be undone. Choose No to keep your data.
english.RemoveDataFailed=Some BIO CE data could not be removed because it is in use. Close any AI host that uses BIO CE and delete this folder manually:%n%n%1
english.DataDirRefused=Choose a program folder outside the BIO CE data folder:%n%n%1
english.HostsStillConnected=BIO CE could not take its setup out of:%n%n%1%nThey would keep pointing to the removed program and may show start-up errors.%n%nCancel the uninstall so you can disconnect first?%n%nYes: cancel the uninstall.%nNo: uninstall anyway.
english.DisconnectFirst=Open BIO CE, select Connections, and disconnect each host. Then run the uninstall again.
english.OtherToolsBlocked=BIO CE blocked the access of these connections made under "Other AI tool":%n%n%1%nTheir settings still have a "bio-ce" entry. BIO CE never changes other tools' settings files, so remove that entry by hand in each tool's settings.%n%nIf you install BIO CE again and want to keep using one of them, reissue its token on its card instead.
english.HostCodex=Codex (CLI · desktop app)
english.HostClaude=Claude Code
english.HostClaudeDesktop=Claude desktop app
english.PartMcp=MCP server
english.PartHooks=session hooks
english.ShortcutComment=Local BIO CE memory manager
korean.LaunchApp=BIO CE 시작
korean.RemoveDataPrompt=BIO CE 로컬 데이터(기억, 설정, MCP 설정 백업)도 삭제할까요?%n%n%1%n%n안전 삭제가 아니며 되돌릴 수 없습니다. 데이터를 보존하려면 [아니요]를 선택하세요.
korean.RemoveDataFailed=사용 중인 파일이 있어 일부 BIO CE 데이터를 삭제하지 못했습니다. BIO CE를 사용하는 AI 도구를 종료한 뒤 다음 폴더를 직접 삭제하세요:%n%n%1
korean.DataDirRefused=BIO CE 데이터 폴더 밖의 프로그램 폴더를 선택하세요:%n%n%1
korean.HostsStillConnected=다음 AI 도구에서 BIO CE 설정을 빼지 못했습니다:%n%n%1%n삭제된 프로그램을 계속 가리켜 시작 오류가 날 수 있습니다.%n%n먼저 연결을 해제할 수 있도록 제거를 취소할까요?%n%n[예]: 제거 취소%n[아니요]: 그래도 제거
korean.DisconnectFirst=BIO CE를 열고 연결 화면에서 각 AI 도구의 연결을 해제한 뒤 다시 제거하세요.
korean.OtherToolsBlocked=[다른 AI 도구]로 만든 다음 연결의 접근을 막았습니다:%n%n%1%n그 도구들의 설정에는 "bio-ce" 항목이 아직 남아 있습니다. BIO CE는 다른 도구의 설정 파일을 바꾸지 않으므로, 각 도구의 설정에서 그 항목을 직접 지우세요.%n%nBIO CE를 다시 설치해 그중 하나를 계속 쓰려면, 그 연결 카드에서 [토큰 다시 만들기]를 누르세요.
korean.HostCodex=Codex (CLI · 데스크톱 앱)
korean.HostClaude=Claude Code
korean.HostClaudeDesktop=Claude 앱
korean.PartMcp=MCP 서버
korean.PartHooks=세션 훅
korean.ShortcutComment=이 PC의 BIO CE 기억 관리

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[InstallDelete]
; Replace the frozen runtimes wholesale so no stale DLL from an older build remains.
Type: filesandordirs; Name: "{app}\_internal"; Check: IsBioCeInstallDir
Type: filesandordirs; Name: "{app}\MCP\_internal"; Check: IsBioCeInstallDir
; Files left by the unreleased v0.2.0 IExpress developer preview.
Type: files; Name: "{app}\uninstall.ps1"; Check: IsBioCeInstallDir

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
; D-159: Setup (outside any AI app's MSIX package) makes the empty top-level data folder, so a program an AI app
; starts never has to: a packaged AI app would keep a folder its programs make in its own private storage. An
; existing folder is left as it is; uninstall never removes it (the data goes only after the opt-in prompt).
Name: "{localappdata}\BIO-CE"; Flags: uninsneveruninstall

[Icons]
Name: "{autoprograms}\BIO CE\BIO CE"; Filename: "{app}\BIO-CE.exe"; WorkingDir: "{app}"; Comment: "{cm:ShortcutComment}"
Name: "{autodesktop}\BIO CE"; Filename: "{app}\BIO-CE.exe"; WorkingDir: "{app}"; Comment: "{cm:ShortcutComment}"; Tasks: desktopicon

[Registry]
; Remove the uninstall entry written by the unreleased IExpress developer preview.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Uninstall\BIO-CE"; ValueType: none; Flags: deletekey dontcreatekey
; v0.4.4: the language chosen in setup; the app's "auto" language uses it before the Windows language.
Root: HKCU; Subkey: "Software\BIO CE"; ValueType: string; ValueName: "InstallLanguage"; ValueData: "{language}"; Flags: uninsdeletevalue uninsdeletekeyifempty

[Run]
Filename: "{app}\BIO-CE.exe"; Description: "{cm:LaunchApp}"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[Code]
const
  HandoffKey = 'Software\BIO-CE\Handoff';

  Error_File_Not_Found = 2;
  HandoffKeyAccess = $0103;  { KEY_WOW64_64KEY, KEY_QUERY_VALUE and KEY_SET_VALUE }

function OpenHandoffKey(Root: LongInt; SubKey: String; Options, Access: DWORD;
  var Opened: THandle): Integer;
  external 'RegOpenKeyExW@{sys}\advapi32.dll stdcall';
function CloseHandoffKey(Opened: THandle): Integer;
  external 'RegCloseKey@{sys}\advapi32.dll stdcall';

function HandoffKeyExists: Boolean;
var
  Opened: THandle;
  Status: Integer;
begin
  Result := False;
  Status := OpenHandoffKey(HKCU, HandoffKey, 0, HandoffKeyAccess, Opened);
  { A first installation or an upgrade from an older version may have no key. }
  if Status = Error_File_Not_Found then
    Exit;
  if Status <> 0 then
    RaiseException('Unable to access the BIO CE handoff registration.');
  if CloseHandoffKey(Opened) <> 0 then
    RaiseException('Unable to close the BIO CE handoff registration.');
  Result := True;
end;

procedure ClearHandoff;
begin
  if not HandoffKeyExists then
    Exit;
  { Keep every other product and user setting intact. Remove trust first. }
  if RegValueExists(HKCU, HandoffKey, 'ManifestSHA256') then
    if not RegDeleteValue(HKCU, HandoffKey, 'ManifestSHA256') then
      RaiseException('Unable to remove the BIO CE handoff value.');
  if RegValueExists(HKCU, HandoffKey, 'ManifestSHA256') then
    RaiseException('Unable to confirm removal of the BIO CE handoff value.');
  if RegValueExists(HKCU, HandoffKey, 'InstallRoot') then
    if not RegDeleteValue(HKCU, HandoffKey, 'InstallRoot') then
      RaiseException('Unable to remove the BIO CE handoff value.');
  if RegValueExists(HKCU, HandoffKey, 'InstallRoot') then
    RaiseException('Unable to confirm removal of the BIO CE handoff value.');
  if RegValueExists(HKCU, HandoffKey, 'Version') then
    if not RegDeleteValue(HKCU, HandoffKey, 'Version') then
      RaiseException('Unable to remove the BIO CE handoff value.');
  if RegValueExists(HKCU, HandoffKey, 'Version') then
    RaiseException('Unable to confirm removal of the BIO CE handoff value.');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Expected, Installed, RegisteredRoot, RegisteredVersion, RegisteredDigest: String;
begin
  if CurStep = ssInstall then
    ClearHandoff;
  if CurStep <> ssPostInstall then
    Exit;
  Expected := '{#HandoffManifestSHA256}';
  if Expected = '' then
    Exit;
  Installed := ExpandConstant('{app}\handoff-manifest.json');
  if (Length(Expected) <> 64) or (not FileExists(Installed)) then
    RaiseException('Missing BIO CE handoff manifest.');
  if Lowercase(GetSHA256OfFile(Installed)) <> Lowercase(Expected) then
    RaiseException('The BIO CE handoff manifest does not match this installer.');
  if RegWriteStringValue(HKCU, HandoffKey, 'InstallRoot', ExpandConstant('{app}')) then
    if RegWriteStringValue(HKCU, HandoffKey, 'Version', '{#AppVersion}') then
      if RegWriteStringValue(HKCU, HandoffKey, 'ManifestSHA256', Lowercase(Expected)) then
        if RegQueryStringValue(HKCU, HandoffKey, 'InstallRoot', RegisteredRoot) and
           RegQueryStringValue(HKCU, HandoffKey, 'Version', RegisteredVersion) and
           RegQueryStringValue(HKCU, HandoffKey, 'ManifestSHA256', RegisteredDigest) then
          if (RegisteredRoot = ExpandConstant('{app}')) and (RegisteredVersion = '{#AppVersion}') and
             (RegisteredDigest = Lowercase(Expected)) then
            Exit;
  ClearHandoff;
  RaiseException('Unable to register the BIO CE handoff manifest.');
end;

function DataRoot(): String;
begin
  Result := ExpandConstant('{localappdata}\BIO-CE');
end;

function IsBioCeInstallDir(): Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\BIO-CE.exe'));
end;

function IsSameOrInside(const Path, Root: String): Boolean;
var
  P, R: String;
begin
  P := Lowercase(AddBackslash(ExpandFileName(Path)));
  R := Lowercase(AddBackslash(ExpandFileName(Root)));
  Result := Copy(P, 1, Length(R)) = R;
end;

function OverlapsDataRoot(const Dir: String): Boolean;
begin
  Result := IsSameOrInside(Dir, DataRoot()) or IsSameOrInside(DataRoot(), Dir);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = wpSelectDir) and OverlapsDataRoot(WizardDirValue()) then
  begin
    MsgBox(FmtMessage(CustomMessage('DataDirRefused'), [DataRoot()]), mbError, MB_OK);
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if OverlapsDataRoot(ExpandConstant('{app}')) then
    Result := FmtMessage(CustomMessage('DataDirRefused'), [DataRoot()]);
end;

function HostLine(const Name: String; HasMcp, HasHooks: Boolean): String;
var
  Parts: String;
begin
  Result := '';
  if not (HasMcp or HasHooks) then
    Exit;
  Parts := '';
  if HasMcp then
    Parts := CustomMessage('PartMcp');
  if HasHooks then
  begin
    if Parts <> '' then
      Parts := Parts + ', ';
    Parts := Parts + CustomMessage('PartHooks');
  end;
  Result := '- ' + Name + ' (' + Parts + ')' + #13#10;
end;

{ Before anything is removed: ask the installed MCP program (read-only) whether Codex or Claude Code still
  start it. Exit code 100 + mask: 1 Codex MCP, 2 Codex hooks, 4 Claude MCP, 8 Claude hooks, 16 Claude desktop
  app MCP. Any failure to
  check never blocks the uninstall. Silent uninstalls only log the result. }
{ Owner 2026-12-08 (B): disconnect-all also blocks the tokens of the "Other AI tool" connections and writes their
  names (UTF-8, one "- name" line each) to Report. BIO CE never touches those tools' settings files, so the person
  is told to remove their "bio-ce" entries by hand.
  U2 (owner 2026-12-08): the names always go to the uninstall log, one line each; that is all a silent uninstall
  (/SILENT or /VERYSILENT) gives: it never shows the message box, which would wait for a click (and hang CI). The box
  is also a SuppressibleMsgBox answered OK, so /SUPPRESSMSGBOXES never waits on it either. Only the uninstall reaches
  this (InitializeUninstall); installing over an installation never runs disconnect-all (U1). }
procedure TellOtherTools(const Report: String);
var
  Raw: AnsiString;
  Names, Rest, Line: String;
  P: Integer;
begin
  if not FileExists(Report) then
    Exit;
  if LoadStringFromFile(Report, Raw) and (Length(Raw) > 0) then
  begin
    Names := UTF8Decode(Raw);
    Log('BIO CE blocked the tokens of "Other AI tool" connections; their settings keep a bio-ce entry.');
    Rest := Names;
    while Rest <> '' do
    begin
      P := Pos(#13#10, Rest);
      if P = 0 then
      begin
        Line := Rest;
        Rest := '';
      end else
      begin
        Line := Copy(Rest, 1, P - 1);
        Delete(Rest, 1, P + 1);
      end;
      if Line <> '' then
        Log('Blocked the token of the "Other AI tool" connection: ' + Line);
    end;
    if not UninstallSilent() then
      SuppressibleMsgBox(FmtMessage(CustomMessage('OtherToolsBlocked'), [Names]), mbInformation, MB_OK, IDOK);
  end;
  DeleteFile(Report);
end;

function InitializeUninstall(): Boolean;
var
  Code, Mask: Integer;
  Hosts, Report: String;
begin
  Result := True;
  { v0.4.5 (owner decision D22): take BIO CE's setup out of every AI tool that starts this installation first,
    as the Connections page's Disconnect does. It never fails the uninstall; the check below still warns about
    anything left. }
  Report := ExpandConstant('{tmp}\bio-ce-other-tools.txt');
  DeleteFile(Report);
  Exec(ExpandConstant('{app}\MCP\BIO-CE-MCP.exe'),
       'disconnect-all --app-dir "' + ExpandConstant('{app}') + '" --report "' + Report + '"', '', SW_HIDE,
       ewWaitUntilTerminated, Code);
  TellOtherTools(Report);
  if not Exec(ExpandConstant('{app}\MCP\BIO-CE-MCP.exe'),
              'host-check --app-dir "' + ExpandConstant('{app}') + '"', '', SW_HIDE,
              ewWaitUntilTerminated, Code) then
    Exit;
  if (Code < 101) or (Code > 131) then
    Exit;
  Mask := Code - 100;
  Log(Format('BIO CE is still referenced by host settings (mask %d).', [Mask]));
  if UninstallSilent() then
    Exit;
  Hosts := HostLine(CustomMessage('HostCodex'), (Mask and 1) <> 0, (Mask and 2) <> 0)
         + HostLine(CustomMessage('HostClaude'), (Mask and 4) <> 0, (Mask and 8) <> 0)
         + HostLine(CustomMessage('HostClaudeDesktop'), (Mask and 16) <> 0, False);
  if MsgBox(FmtMessage(CustomMessage('HostsStillConnected'), [Hosts]), mbConfirmation,
            MB_YESNO or MB_DEFBUTTON1) = IDYES then
  begin
    MsgBox(CustomMessage('DisconnectFirst'), mbInformation, MB_OK);
    Result := False;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RegisteredRoot: String;
begin
  if CurUninstallStep = usUninstall then
    if RegQueryStringValue(HKCU, HandoffKey, 'InstallRoot', RegisteredRoot) then
    begin
      if CompareText(RegisteredRoot, ExpandConstant('{app}')) = 0 then
        ClearHandoff;
    end
    else if HandoffKeyExists then
      if RegValueExists(HKCU, HandoffKey, 'InstallRoot') then
        RaiseException('Unable to verify the BIO CE handoff installation folder.');
  if (CurUninstallStep = usPostUninstall) and (not UninstallSilent()) and DirExists(DataRoot()) then
  begin
    if MsgBox(FmtMessage(CustomMessage('RemoveDataPrompt'), [DataRoot()]),
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      if not DelTree(DataRoot(), True, True, True) or DirExists(DataRoot()) then
        MsgBox(FmtMessage(CustomMessage('RemoveDataFailed'), [DataRoot()]), mbError, MB_OK);
    end;
  end;
end;

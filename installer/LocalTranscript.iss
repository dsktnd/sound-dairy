; Local Transcript のインストーラー（Inno Setup 6）。日本語を含むため UTF-8（BOM 付き）で保存する。
;   iscc installer\LocalTranscript.iss /DAppVersion=0.2.0 /DSourceDir=build\app /DOutputDir=build\installer
; SourceDir には、画面アプリ（dotnet publish）・engine\（処理エンジン）・models\（同梱する翻訳モデル）を置く。

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\build\app"
#endif
#ifndef OutputDir
  #define OutputDir "..\build\installer"
#endif

[Setup]
AppId={{4A74596A-03B4-4B58-BB16-9B533A5DE49C}
AppName=Local Transcript
AppVersion={#AppVersion}
AppVerName=Local Transcript {#AppVersion}
DefaultDirName={autopf}\LocalTranscript
DefaultGroupName=Local Transcript
DisableProgramGroupPage=yes
; 管理者権限なしで自分用にインストールできる（全ユーザー用も選べる）
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#OutputDir}
OutputBaseFilename=LocalTranscript-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
LZMANumBlockThreads=4
WizardStyle=modern
UninstallDisplayIcon={app}\LocalTranscript.exe
UninstallDisplayName=Local Transcript
InfoBeforeFile={#SourceDir}\THIRD_PARTY_NOTICES.txt
CloseApplications=yes

[Languages]
Name: "japanese"; MessagesFile: "compiler:Languages\Japanese.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Local Transcript"; Filename: "{app}\LocalTranscript.exe"
Name: "{autodesktop}\Local Transcript"; Filename: "{app}\LocalTranscript.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\LocalTranscript.exe"; Description: "{cm:LaunchProgram,Local Transcript}"; Flags: nowait postinstall skipifsilent

[Messages]
FinishedLabel=Local Transcript のインストールが完了しました。%n%n初回起動時に「モデル」タブで文字起こし・要約のモデルを準備してください（一括取得、またはフォルダーから導入）。

[UninstallDelete]
; 記録・履歴・取得したモデル（%LOCALAPPDATA%\LocalTranscript）は利用者のデータなので削除しない。
; インストール先に処理エンジンが作った一時ファイルだけを消す。
Type: filesandordirs; Name: "{app}\engine\__pycache__"

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    MsgBox('記録・履歴・取得したモデルは削除していません。' + #13#10 +
      '不要な場合は次のフォルダーを削除してください:' + #13#10 +
      ExpandConstant('{localappdata}\LocalTranscript'), mbInformation, MB_OK);
end;

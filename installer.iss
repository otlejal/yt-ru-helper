; YT-RU-Helper — установщик для Windows (Inno Setup 6)
; Сборка:  powershell -ExecutionPolicy Bypass -File build_installer.ps1
; Требует предварительно собранный dist\YT-RU-Helper.exe (build.ps1)

#define MyAppName "YT-RU-Helper"
#define MyAppVersion "1.1.0"
#define MyAppPublisher "otlejal"
#define MyAppURL "https://github.com/otlejal/yt-ru-helper"
#define MyAppExeName "YT-RU-Helper.exe"

[Setup]
; AppId — постоянный идентификатор приложения (не менять между версиями!)
AppId={{9B2D3C1E-4A57-4D0E-9E6B-2F5A7C1D8E30}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}/releases
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Setup
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=dist
OutputBaseFilename=YT-RU-Helper-Setup-{#MyAppVersion}
SetupIconFile=assets\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile=LICENSE
MinVersion=10.0

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "YouTube: нужная дорожка, только звук, очередь загрузок"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Comment: "YouTube: нужная дорожка, только звук, очередь загрузок"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; скачанные приложением инструменты (yt-dlp, ffmpeg, aria2c) — в Program Files\...\bin
; или в %LOCALAPPDATA%\YT-RU-Helper\bin, если папка программы была недоступна для записи
Type: filesandordirs; Name: "{app}\bin"
Type: filesandordirs; Name: "{localappdata}\{#MyAppName}\bin"

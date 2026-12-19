; PrismQuant Native Windows 11 Desktop Installer (Inno Setup 6)
; Builds a self-contained, zero-prerequisite Setup .exe for PrismQuant Desktop Preview.

#ifndef MyAppVersion
  #define MyAppVersion "0.40.0-preview"
#endif
#ifndef MyAppTag
  #define MyAppTag "v0.40.0"
#endif
#ifndef MySourceDir
  #define MySourceDir "..\publish-selfcontained"
#endif
#ifndef MyOutputDir
  #define MyOutputDir "out"
#endif
#ifndef MyOutputName
  #define MyOutputName "PrismQuant-Setup-v0.40.0-Preview-win-x64"
#endif

#define MyAppName "PrismQuant"
#define MyAppDisplayName "PrismQuant Workstation (Preview)"
#define MyAppPublisher "Prism Studio (Alan Su)"
#define MyAppURL "https://github.com/Alan-su712/PrismQuant"
#define MyAppExeName "PrismQuant.exe"

[Setup]
AppId={{9B7C5E4D-4F2A-4D88-B9A1-5F26D19E8400}
AppName={#MyAppDisplayName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppTag} Preview (Lumen OS 2.0)
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\..\LICENSE
OutputDir={#MyOutputDir}
OutputBaseFilename={#MyOutputName}
SetupIconFile=..\PrismQuantDesktop\Assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppDisplayName} {#MyAppTag}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=force
RestartApplications=no
VersionInfoVersion=0.40.0.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription=PrismQuant Native Windows 11 Quant Workstation Installer (Preview)
VersionInfoProductName={#MyAppDisplayName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a Desktop shortcut / 创建桌面快捷方式"; GroupDescription: "Additional shortcuts / 附加快捷方式:"

[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppDisplayName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\Assets\app.ico"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\Assets\app.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppDisplayName} / 立即启动 PrismQuant 桌面端"; Flags: nowait postinstall skipifsilent

; Inno Setup — installeur Windows d'ECUTech
; Compilé en CI (voir .github/workflows/windows-build.yml) :
;   ISCC.exe /DMyAppVersion=0.1.0 packaging\ecutech.iss
; Produit  packaging\Output\ECUTech-Setup.exe

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif
#define MyAppName "ECUTech by MSMotorsport06"
#define MyAppExe "ECUTech.exe"

[Setup]
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=MSMotorsport06
DefaultDirName={autopf}\ECUTech
DefaultGroupName=ECUTech
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=ECUTech-Setup
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
PrivilegesRequired=lowest
WizardStyle=modern

[Languages]
Name: "french"; MessagesFile: "compiler:Languages\French.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{group}\ECUTech"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\{cm:UninstallProgram,ECUTech}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\ECUTech"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExe}"; Description: "{cm:LaunchProgram,ECUTech}"; Flags: nowait postinstall skipifsilent

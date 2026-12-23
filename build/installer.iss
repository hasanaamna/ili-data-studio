; Inno Setup script - per-user install, no admin rights, works offline.
; Build:  "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" build\installer.iss   (after PyInstaller)
#define AppName "VDT ILI Data Studio"
#define AppVersion "1.0.0"
[Setup]
AppId={{6F3C2B1E-6C11-4D7B-9A55-0D1A7E5B2C26}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=VDT Pipeline Integrity Solutions Pvt Ltd
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=VDT_ILI_Data_Studio_Setup_{#AppVersion}
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
[Files]
Source: "..\dist\VDT_ILI_Data_Studio\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\docs\VDT_ILI_Data_Studio_User_Manual.pdf"; DestDir: "{app}"; Flags: ignoreversion
[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\VDT_ILI_Data_Studio.exe"
Name: "{group}\User manual"; Filename: "{app}\VDT_ILI_Data_Studio_User_Manual.pdf"
Name: "{userdesktop}\{#AppName}"; Filename: "{app}\VDT_ILI_Data_Studio.exe"; Tasks: desktopicon
[Tasks]
Name: "desktopicon"; Description: "Create a desktop icon"
[Run]
Filename: "{app}\VDT_ILI_Data_Studio.exe"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent

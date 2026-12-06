[Setup]
AppId=OracleWorkbench
AppName=甲骨文工作台
AppVersion=1.3.0
DefaultDirName={localappdata}\Programs\OracleWorkbench
DefaultGroupName=甲骨文工作台
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
DisableDirPage=no
Uninstallable=yes
CreateUninstallRegKey=yes
UninstallDisplayName=甲骨文工作台
OutputDir=..\release
OutputBaseFilename=OracleWorkbench-Setup
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\OracleWorkbench.exe
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\release\OracleWorkbench.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "runtime\*.dll"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\甲骨文工作台"; Filename: "{app}\OracleWorkbench.exe"
Name: "{autodesktop}\甲骨文工作台"; Filename: "{app}\OracleWorkbench.exe"; Tasks: desktopicon
Name: "{autoprograms}\卸载甲骨文工作台"; Filename: "{uninstallexe}"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式"

[Run]
Filename: "{app}\OracleWorkbench.exe"; Description: "打开甲骨文工作台"; Flags: nowait postinstall skipifsilent

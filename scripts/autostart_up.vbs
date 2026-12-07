' Zero-flash hidden launcher for PrismQuant Dashboard + Paper Engine
Dim fso, shell, scriptsDir, repoRoot, psScript
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
scriptsDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptsDir)
psScript = fso.BuildPath(scriptsDir, "autostart_up.ps1")
shell.CurrentDirectory = repoRoot
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & psScript & """", 0, False

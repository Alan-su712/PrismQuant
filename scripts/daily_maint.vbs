' Zero-flash hidden launcher for PrismQuant Daily Maintenance (DuckDB Sync + Soak Collect + Drift Audit)
Dim fso, shell, scriptsDir, repoRoot, psScript
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
scriptsDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptsDir)
psScript = fso.BuildPath(scriptsDir, "daily_maint.ps1")
shell.CurrentDirectory = repoRoot
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & psScript & """", 0, False

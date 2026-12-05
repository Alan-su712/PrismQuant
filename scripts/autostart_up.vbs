' Zero-flash hidden launcher for PrismQuant Dashboard + Paper Engine
Dim shell
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = "F:\PrismQuant"
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File ""F:\PrismQuant\scripts\autostart_up.ps1""", 0, False

# PrismQuant AutoStart Launcher (Dashboard 8770 + Paper Trading Engine)
$ErrorActionPreference = "SilentlyContinue"
$RootDir = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
$LogDir = Join-Path $RootDir ".runtime\quant_system\logs"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$OutLog = Join-Path $LogDir "autostart_up.out.log"
$ErrLog = Join-Path $LogDir "autostart_up.err.log"

# Single-instance guard: skip if 8770 is already listening
$listening = Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    exit 0
}

Set-Location $RootDir
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
& $PythonExe -m prismquant up --port 8770 --no-open --all-markets >> $OutLog 2>> $ErrLog

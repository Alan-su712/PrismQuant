# PrismQuant Daily Unattended Maintenance (DuckDB Sync + Dual-Market Soak Collect + Drift Audit)
# Triggered silently via daily_maint.vbs by Windows Scheduled Task "PrismQuant-DailyMaint".
$ErrorActionPreference = "Continue"

$RootDir = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
$PquantExe = Join-Path $RootDir ".venv\Scripts\pquant.exe"
$LogDir = Join-Path $RootDir ".runtime\quant_system\logs"
$LogFile = Join-Path $LogDir "daily_maint.log"

New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

# Keep log bounded (~400 lines)
if (Test-Path $LogFile) {
    $lines = Get-Content $LogFile -ErrorAction SilentlyContinue
    if ($lines -and $lines.Count -gt 400) {
        $lines | Select-Object -Last 250 | Set-Content $LogFile -Encoding UTF8
    }
}

function Write-Log([string]$msg) {
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    "[$ts] $msg" | Add-Content -Path $LogFile -Encoding UTF8
}

Set-Location $RootDir
Write-Log "=== PrismQuant Daily Maintenance START ==="

# 1. Incremental DuckDB Warehouse Sync (Crypto 1h/4h + TradFi 1d/1h)
$syncJobs = @(
    @("crypto", "1h"),
    @("crypto", "4h"),
    @("tradfi", "1d"),
    @("tradfi", "1h")
)
foreach ($job in $syncJobs) {
    $mkt = $job[0]
    $iv = $job[1]
    $allOut = & $PquantExe data sync --market $mkt --interval $iv --limit 200 2>&1
    $syncRc = $LASTEXITCODE
    $summary = (($allOut | Select-Object -First 3) -join " | ").Trim()
    Write-Log "SYNC [$mkt/$iv] rc=$syncRc :: $summary"
}

# 2. Dual-Market Paper Soak Daily Evidence Collection (Zero fabrication; reads real ledgers only)
$soakPy = @"
import sys
from pathlib import Path
root = Path(r'$RootDir')
sys.path.insert(0, str(root))
from quant_system.ops.soak import collect_dual_market_history, evaluate_soak, load_records, write_record
recs = collect_dual_market_history(root)
for r in recs:
    write_record(r, app_dir=root)
ev = evaluate_soak(load_records(app_dir=root))
print("days=%s trades=%s dd=%s%% ok=%s" % (ev["days"], ev["total_trades"], ev["max_drawdown_pct"], ev["ok"]))
"@
$soakOut = $soakPy | & $PythonExe -P - 2>&1
Write-Log "SOAK_COLLECT rc=$LASTEXITCODE :: $(($soakOut -join ' ').Trim())"

# 3. Crypto Perp Paper-vs-Backtest Drift Audit (auto-fires EDFS P0 if drift breaches)
$driftAll = & $PquantExe perp drift 2>&1
$driftRc = $LASTEXITCODE
$driftOut = $driftAll | Select-String -Pattern "闭环笔数|滑点倍率|漂移判定"
Write-Log "PERP_DRIFT rc=$driftRc :: $(($driftOut -join ' | ').Trim())"

# 4. Schwab OAuth2 7-Day TTL Health Check (non-sensitive countdown only)
$oauthPy = @"
import os, sys
from pathlib import Path
root = Path(r'$RootDir')
os.chdir(str(root))
sys.path.insert(0, str(root))
from quant_system.broker import schwab_oauth
h = schwab_oauth.get_token_health()
print("status=%s hours_remaining=%s expires_utc=%s needs_reauth=%s" % (h.get("status"), h.get("hours_remaining"), h.get("expires_utc"), h.get("needs_reauth")))
"@
$oauthOut = $oauthPy | & $PythonExe -P - 2>&1
Write-Log "SCHWAB_TTL rc=$LASTEXITCODE :: $(($oauthOut -join ' ').Trim())"

Write-Log "=== PrismQuant Daily Maintenance DONE ==="
exit 0

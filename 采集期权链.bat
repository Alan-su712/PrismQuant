@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在只读采集嘉信实时期权链快照（不下单，不花 AI 额度，保存到 .runtime\quant_system\options_snapshots）...
".venv\Scripts\python.exe" -m quant_system collect-options
pause

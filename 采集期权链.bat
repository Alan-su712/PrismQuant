@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 采集 OPRA 期权链
echo 正在只读采集嘉信实时期权链快照（不下单，不花 AI 额度，保存到 .runtime\quant_system\options_snapshots）...
".venv\Scripts\python.exe" -m prismquant collect-options
pause

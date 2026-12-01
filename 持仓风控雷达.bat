@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 持仓风控雷达
echo 正在运行实盘持仓风控雷达（100%% 只读，绝不下单，不花 AI 额度，不保存敏感账号）...
".venv\Scripts\python.exe" -m prismquant risk-radar
echo.
echo 已更新看板快照：.runtime\quant_system\risk_radar.json（打开看板即可可视化查看）
pause

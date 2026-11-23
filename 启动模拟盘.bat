@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 AI Quant 2.0 高弹性美股 20 股波段择时模拟盘（$10,000 本金，3 槽狙击，按 Ctrl+C 可停止）...
".venv\Scripts\python.exe" -m quant_system paper --strategy alpha_stock_swing %*
pause

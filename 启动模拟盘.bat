@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动 AI Quant 2.0 双速模拟盘（核心指数 SPY/QQQ 各50%，每60秒盯盘，按 Ctrl+C 可停止）...
".venv\Scripts\python.exe" -m quant_system paper
pause

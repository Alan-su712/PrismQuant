@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动本机监控看板并打开浏览器...
start "" http://127.0.0.1:8770/
".venv\Scripts\python.exe" -m quant_system dashboard
pause

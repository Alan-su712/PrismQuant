@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动本机监控看板（就绪后将自动打开浏览器）...
".venv\Scripts\python.exe" -m quant_system dashboard --open
pause

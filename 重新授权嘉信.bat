@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在启动嘉信 OAuth 授权向导...
".venv\Scripts\python.exe" -m quant_system connect
pause

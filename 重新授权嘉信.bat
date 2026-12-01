@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 嘉信 OAuth 授权
echo 正在启动嘉信 OAuth 授权向导...
".venv\Scripts\python.exe" -m prismquant connect
pause

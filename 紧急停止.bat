@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 紧急停止 (Kill Switch)
".venv\Scripts\python.exe" -m prismquant kill
echo.
echo [说明] 紧急停止激活后实盘金库内存已清零，恢复需通过看板或 pquant resume 进行 MFA 强认证。
pause

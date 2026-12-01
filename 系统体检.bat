@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 系统体检
echo 正在做上线前体检（只读，不下单，不花 AI 额度）...
".venv\Scripts\python.exe" -m prismquant health
pause

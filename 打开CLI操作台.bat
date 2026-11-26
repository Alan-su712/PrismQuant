@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant CLI V0.9.0 Preview
".venv\Scripts\python.exe" -m prismquant console %*
pause

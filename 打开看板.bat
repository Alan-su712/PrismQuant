@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 终端看板与操作台
echo 正在启动 PrismQuant 本机监控终端与操作台（就绪后将自动打开浏览器）...
".venv\Scripts\python.exe" -m prismquant dashboard --open
pause

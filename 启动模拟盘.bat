@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V0.9.0 Preview · 模拟盘引擎
echo 正在启动 PrismQuant (棱镜量化) V0.9.0 Preview 模拟盘引擎（按 Ctrl+C 可停止）...
".venv\Scripts\python.exe" -m prismquant paper --strategy alpha_stock_swing %*
pause

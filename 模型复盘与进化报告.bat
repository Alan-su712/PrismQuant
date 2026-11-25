@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V0.9.0 Preview · 模型复盘与进化报告
echo ============================================================
echo   PrismQuant (棱镜量化) V0.9.0 Preview · 实测复盘与进化诊断
echo ============================================================
echo.
".venv\Scripts\python.exe" -m prismquant evolve-report
echo.
pause

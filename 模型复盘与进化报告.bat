@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AI Quant 2.0 模型复盘与进化报告
echo ============================================================
echo   AI Quant 2.0 模拟盘实测复盘与迭代进化诊断
echo ============================================================
echo.
".venv\Scripts\python.exe" -m quant_system evolve-report
echo.
pause

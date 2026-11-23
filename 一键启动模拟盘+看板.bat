@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AI Quant 2.0 模拟盘

echo ============================================================
echo   AI Quant 2.0 一键启动：模拟盘引擎 + 本机监控看板
echo ============================================================
echo 说明：将同时打开【本机监控看板】与【双速模拟盘】两个窗口，
echo       运行期间请保持两个窗口开启、电脑不要休眠。按 Ctrl+C 可停止模拟盘。
echo.

netstat -ano | findstr /R /C:":8770 .*LISTENING" >nul 2>&1
if errorlevel 1 goto START_DASH

echo [1/2] 检测到看板端口 8770 已在运行，直接打开浏览器页面...
start "" "http://127.0.0.1:8770/"
goto START_PAPER

:START_DASH
echo [1/2] 正在独立窗口启动本机监控看板 (http://127.0.0.1:8770/)...
start "AI Quant 2.0 Dashboard" "%~dp0打开看板.bat"
ping -n 3 127.0.0.1 >nul

:START_PAPER
echo [2/2] 正在启动高弹性美股 20 股波段择时模拟盘（$10,000 本金，3 槽狙击，每 60 秒盯盘）...
echo.
".venv\Scripts\python.exe" -m quant_system paper --strategy alpha_stock_swing %*
pause

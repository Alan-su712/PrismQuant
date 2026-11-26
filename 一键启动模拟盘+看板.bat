@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V0.9.0 Preview · 模拟盘引擎

echo ============================================================
echo   PrismQuant (棱镜量化) V0.9.0 Preview · 模拟盘与监控终端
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
echo [1/2] 正在独立窗口启动 PrismQuant V0.9.0 Preview 本机监控看板与操作台 (http://127.0.0.1:8770/)...
start "PrismQuant V0.9.0 Preview Dashboard" "%~dp0打开看板.bat"
ping -n 3 127.0.0.1 >nul

:START_PAPER
echo [2/2] 正在启动 PrismQuant V0.9.0 Preview 模拟盘引擎（每 60 秒扫描行情与自进化流形；可在看板右上角「操作台设置」切换模型与渠道）...
echo.
".venv\Scripts\python.exe" -m prismquant paper %*
pause

@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant PrismCore Alpha-X · 7x24 加密合约模拟进化引擎
echo ============================================================
echo   PrismQuant PrismCore Alpha-X · 7x24 加密合约模拟引擎
echo ============================================================
echo 默认配置：读取看板用户自设初始本金（默认 10,000 USDT · 标准稳健档）· Maker 优先挂单 · 1.2R 保本移动止损
echo 按 Ctrl+C 安全退出，实时监控与 MFE/MAE 归因请打开 http://127.0.0.1:8770/
echo.
".venv\Scripts\python.exe" -m prismquant crypto-paper --interval 30 %*
pause

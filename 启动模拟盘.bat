@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V0.9.0 Preview · 模拟盘引擎
echo ============================================================
echo   PrismQuant V0.9.0 Preview · 模拟盘交易引擎
echo ============================================================
echo 说明：自动读取操作台已保存的交易渠道、策略与 2026 AI 模型配置。
echo       按 Ctrl+C 可安全停止模拟盘引擎；实时可视化请打开 http://127.0.0.1:8770/
echo.
".venv\Scripts\python.exe" -m prismquant paper %*
pause

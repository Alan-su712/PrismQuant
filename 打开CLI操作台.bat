@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V4.5 CLI 操作台

echo ============================================================
echo   PrismQuant (棱镜量化) V4.5 · 交互式 CLI 操作台
echo ============================================================
echo.
".venv\Scripts\python.exe" -m prismquant console %*
pause

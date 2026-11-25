@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V0.9.0 Preview · Developer Quant CLI

echo ============================================================
echo   PrismQuant (棱镜量化) V0.9.0 Preview · 开发者量化操作台
echo ============================================================
echo 提示：默认进入专业开发者 REPL 命令行，输入 mode beginner 可切至新手模式。
echo.
".venv\Scripts\python.exe" -m prismquant console %*
pause

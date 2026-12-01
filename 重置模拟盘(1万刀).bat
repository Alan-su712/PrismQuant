@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title PrismQuant · 重置模拟盘 ($10,000)
echo ============================================================
echo   PrismQuant · 重置模拟盘为 $10,000 虚拟本金（旧账本自动归档备份）
echo ============================================================
echo 请先确保已经关闭所有正在运行的模拟盘黑框窗口！
echo.
pause
".venv\Scripts\python.exe" -m prismquant reset-paper
echo.
echo 重置完成！现在双击「一键启动模拟盘+看板.bat」即可用 $10,000 本金开始模拟盘。
pause

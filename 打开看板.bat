@echo off
chcp 65001 >nul
cd /d "%~dp0"
title PrismQuant V4.5 监控看板与操作台
echo 正在启动 PrismQuant (棱镜量化) V4.5 本机监控看板与操作台（就绪后将自动打开浏览器）...
".venv\Scripts\python.exe" -m prismquant dashboard --open
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在做上线前体检（只读，不下单，不花 AI 额度）...
".venv\Scripts\python.exe" -m quant_system health
pause

@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "TASK_NAME=PrismQuant_CollectOptions"
set "WORK_DIR=%~dp0"
if "%WORK_DIR:~-1%"=="\" set "WORK_DIR=%WORK_DIR:~0,-1%"
set "CMD_RUN=cmd /c cd /d \"%WORK_DIR%\" && \".venv\Scripts\python.exe\" -m prismquant collect-options"

echo ============================================================
echo   PrismQuant (棱镜量化) V0.9.0 Preview · 每日 OPRA 期权链定时采集
echo ============================================================
echo 说明：美股周一至周五盘中（北京时间周二至周六 03:45，
echo       冬令时对应美东 14:45，夏令时对应美东 15:45）自动只读采集
echo       嘉信免费实时期权链快照到 .runtime\quant_system\options_snapshots\
echo       绝不下单、不花 AI 额度。电脑需保持开机联网。
echo.
echo   [1] 注册 / 更新每日定时采集任务 (%TASK_NAME%)
echo   [2] 查看当前定时任务状态
echo   [3] 删除定时采集任务
echo   [0] 退出
echo.
set /p CHOICE=请输入选项 (1/2/3/0): 

if "%CHOICE%"=="1" (
    schtasks /Create /TN "%TASK_NAME%" /TR "%CMD_RUN%" /SC WEEKLY /D TUE,WED,THU,FRI,SAT /ST 03:45 /F
    echo.
    echo 已尝试创建任务。如提示权限不足，请右键以管理员身份运行，或继续手动双击 采集期权链.bat。
    pause
    exit /b 0
)
if "%CHOICE%"=="2" (
    schtasks /Query /TN "%TASK_NAME%" /V /FO LIST
    pause
    exit /b 0
)
if "%CHOICE%"=="3" (
    schtasks /Delete /TN "%TASK_NAME%" /F
    pause
    exit /b 0
)
exit /b 0

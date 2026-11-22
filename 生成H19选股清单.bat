@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在基于嘉信最新已收盘日线 + SEC EDGAR 免费公开财报生成 H19 四柱学术因子月度选股观察清单...
echo （全程只读，绝不碰 holdout/，绝不下任何单，首次约需 40-60 秒缓存 SEC 财报）
echo.
".venv\Scripts\python.exe" -m quant_system h19-watchlist --source live --top 20
echo.
echo 已更新看板快照：.runtime\quant_system\h19_watchlist.json（打开看板即可可视化查看）
pause

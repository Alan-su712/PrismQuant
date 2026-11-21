# 由本人在管理员 PowerShell 里手动运行。助手不代跑。
# DailyPaper 不碰嘉信令牌，是否停用由本人决定。本脚本不停用 DailyPaper，也不结束任何进程。

Disable-ScheduledTask -TaskName "AIQuant-V47-Forward"
Disable-ScheduledTask -TaskName "AIQuant-Console"

Write-Output "---- task state ----"
Get-ScheduledTask -TaskName "AIQuant-V47-Forward", "AIQuant-Console", "AIQuant-DailyPaper" |
    ForEach-Object { $_.TaskName + " " + $_.State }

Write-Output "---- processes, not stopped ----"
Get-CimInstance Win32_Process |
    Where-Object { $_.CommandLine -match "serve_console\.py|v47_forward_paper\.py" } |
    ForEach-Object { $_.ProcessId.ToString() + " " + $_.Name }

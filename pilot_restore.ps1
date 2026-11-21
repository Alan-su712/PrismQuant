# 由本人在管理员 PowerShell 里手动运行。助手不代跑。
# DailyPaper 不碰嘉信令牌，是否停用由本人决定。本脚本不改 DailyPaper。

Enable-ScheduledTask -TaskName "AIQuant-V47-Forward"
Enable-ScheduledTask -TaskName "AIQuant-Console"

Write-Output "---- task state ----"
Get-ScheduledTask -TaskName "AIQuant-V47-Forward", "AIQuant-Console", "AIQuant-DailyPaper" |
    ForEach-Object { $_.TaskName + " " + $_.State }

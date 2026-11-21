# 试点令牌政策

本文件不替换 `RUNBOOK_V2.md`。那份手册仍规定网页手动买卖、预期状态和 4 周持有。本文件只规定试点期间谁可以读写嘉信令牌，以及每周对账由谁启动。

## 唯一写入者

试点期间，唯一允许读、改、写令牌文件的代码是 `research/live_pilot/token_provider.py`。读-改-写全程持跨进程文件锁。锁超时就失败，不重试，也不覆盖文件。access token 未过期就直接用。过期才在本模块里向 OAuth 令牌端点刷新，并原子写回。`ReadOnlyGateway` 仍然只有 GET，不调用这里的刷新函数。

失败分成四类：refresh 过期或授权被撤销、网络、锁超时、其他。失败的退出码不是 0，并提示：

需要由本人运行 python console\connect_schwab.py 重新授权

同一次运行里，刷新最多再试 1 次。锁超时不在此列。

v2(c) 的成功记录有两类，`status` 分开计数：本模块在授权失败之后写下的第一次成功取令牌；对账日志里 `kind=reauth_detected` 的记录（本身为成功就计这一条，失败则计其后第一条成功对账）。后台任务用过令牌也不算。重授权记录只存签发或创建时间，没有该字段时只存 refresh 指纹的前 12 位，不存令牌。

## 需要停用的任务和进程

对账工具发现下面任一情况会拒绝运行，但自己不停用：

- 计划任务 `AIQuant-V47-Forward` 状态是 Ready 或 Running。
- 计划任务 `AIQuant-Console` 状态是 Ready 或 Running。
- 有进程的命令行含 `serve_console.py` 或 `v47_forward_paper.py`。

请你本人停用这两项计划任务，并确认没有控制台和前瞻脚本在跑，然后再做只读对账。`AIQuant-DailyPaper` 不读写嘉信令牌，不在这份停用清单里。

这些路径现在仍会经 `schwab_oauth.client()` 刷新并写回同一份令牌文件：`research/schwab_market_data.py`、`console/live_trading.py`、`console/intraday_engine.py`、`console/connect_schwab.py`。所以在它们还可能运行时，不要让对账工具同时取令牌。

## 重新授权

1. 你本人在项目根目录运行 `python console\connect_schwab.py`。
2. 在嘉信页面完成授权。不要把密钥、令牌或回调网址发给任何人，也不要写进仓库。
3. 该脚本成功后会请求 SPY 日线并只打印根数。不要把行情数值抄进研究报告。
4. 然后由你手动运行一次对账工具的取令牌。第一次成功会写下成功记录。助手不代跑。

## 失败之后

看脱敏日志里的类别。授权失败就按上面的步骤重新授权。网络或锁超时不要连着重跑去覆盖令牌文件。先确认没有另一个进程正拿着同一把锁。

## 每周对账

每周一次只读对账由你本人手动运行。不为它建计划任务。确认栏不是「是」时，工具不连接真实账户，也不打开 `%LOCALAPPDATA%\AIQuant\schwab-oauth.dpapi`。

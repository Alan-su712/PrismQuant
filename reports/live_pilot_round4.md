# 试点第四轮

日期：2026-11-10。确认栏：只读连接确认：否。

未改系统设置，没有启动、停止或禁用任务。未连接真实账户。没有读取令牌文件的内容。占位仓位不是策略。

## 1. 两个失败任务

计划任务操作日志这次没有返回记录。下面的结果来自任务状态和脚本自己写下的文件。

### AIQuant-V47-Forward

最近两次都是退出码 1。

| 本地时间 | 记录 |
|---|---|
| 2026-11-09 10:15 | 状态文件里的错误时间是 2026-11-09T02:15:09Z |
| 2026-11-10 08:00 | 上次运行 08:00:00，结果码 1。错误时间 2026-11-10T00:00:04Z |

错误类型是 `OAuthError`。脚本把它包成 `SchwabMarketDataError`，原文只有类型名，没有令牌。抛出点是 `research/schwab_market_data.py:84`，来自同一文件第 68 行的 `session.get`。进程然后在 `research/v47_forward_paper.py:927` 以状态码 1 退出。`_record_error` 在第 704 行把这句话写进 `console/daily_logs/v47_forward_simulation.json`。

它读嘉信行情接口 `https://api.schwabapi.com/marketdata/v1` 的报价和日线。令牌来自 `%LOCALAPPDATA%\AIQuant\schwab-oauth.dpapi`，由 `schwab_oauth.client()` 解密后交给 `schwab-py`。环境变量 `SCHWAB_ACCESS_TOKEN` 只有在这个文件不可用时才作备用。这次审查没有打开该文件。

它写 `console/daily_logs/v47_forward_simulation.json`。成功走到收盘抓取之后，还会写 `console/daily_logs/v47_forward_data/market_closes`。这次两次都在抓行情时失败，状态文件里 `curve` 仍是空的。

不调用 DeepSeek。状态里 `deepseek_called` 为 false。不写 `research/trials.csv`，不写 `adopted_nav.csv` 或其他采用结果。`orders_sent` 为 false。

### AIQuant-DailyPaper

2026-11-10 07:00:00 的结果码是 1。07:00:02 到 07:00:06，`update_equity_data.py` 改写了 `Lean/Data/equity/usa/daily` 和 `factor_files` 里 spy、qqq、iwm、aapl、ibm、bac 的文件，并写了 `Lean/Launcher/config.json`。随后要读的 `Lean/Launcher/bin/Debug/config.json` 不存在，也没有生成新的 `*-adaptive-paper.log`。

据此定位，不是从捕获的异常文本读到的：`daily_paper.py:48` 对第二份配置 `read_text`，文件不存在，类型是 `FileNotFoundError`，最后在 `daily_paper.py:245` 退出码 1。缺文件是因为 Lean 的 `bin` 已在清理时删除，编译产物还没恢复。

2026-11-09 10:15 那次结果码也是 1，但没有对应的 paper 日志，计划任务历史又没读到。那一次的原因未知。

这个任务不调用嘉信接口，也不读嘉信令牌。`update_equity_data.py:31` 向 Yahoo 拉日线，区间从 2021-03-01 起，因此请求本身会覆盖 2025 年以后的日期。这次没有读取那些价格数值。

它写 Lean 的日线和复权文件、`Lean/Launcher/config.json` 里的 `paper-replay-end`、以及成功时的 `console/daily_logs/latest.json`、笔记和回放日志。不调用 DeepSeek。文件头写明不调用外部模型。不写试验台账，不写采用结果。

### 为何「不进入模拟盘」之后任务还在

`research/v47_forward_paper.py` 的文件创建时间是 2026-11-05 18:53:13。项目根目录不是 git 仓库，没有提交说明。文件头写的是嘉信只读前瞻模拟。计划任务描述在系统里是中文，这次读取时编码乱了，不能逐字引用。配置里没有写明为何在「不进入模拟盘」之后仍启用。启用理由未知。

### 会改写令牌文件的路径

文件是 `%LOCALAPPDATA%\AIQuant\schwab-oauth.dpapi`。

| 位置 | 作用 |
|---|---|
| `research/schwab_oauth.py:93` | `_write_store` |
| `research/schwab_oauth.py:101` | `os.replace` 写回该文件 |
| `research/schwab_oauth.py:124` | `save_app_credentials` |
| `research/schwab_oauth.py:140` | `save_token`，没有 access token 就不写 |
| `research/schwab_oauth.py:197` | `client()` 把 `save_token` 交给 `schwab-py`，刷新成功时写回 |
| `console/connect_schwab.py:58` | 重新授权时把 `save_token` 交给库 |
| `research/schwab_market_data.py:68` | 行情 GET 会进入 `client()`，因此可能刷新并写回 |
| `console/live_trading.py:128` | `_client()` 同样进入 `client()` |
| `console/intraday_engine.py:257` | 行情流用 `schwab_oauth.client()` |

`daily_paper.py` 不在这条路径上。`v47_forward_paper.py` 通过行情模块在上面第 68 行间接触发。刷新失败抛 `OAuthError` 时，日志不能证明文件被写过。

## 2. 控制台暴露面

`serve_console.py:41` 是 `127.0.0.1`，第 42 行端口是 8766，第 1056 行绑定这个地址。任务描述仍写 8765，和代码不一致。

仓库里没有把 8766 映射出去的反向代理、ngrok、frp 或 cloudflare 隧道配置。这次监听清单里没有 8765 和 8766。本机有 FlClash 在 `127.0.0.1:7890`，那是本机代理，不是这个控制台的发布入口。

当前监听端口：

| 地址 | 端口 | 进程 |
|---|---:|---|
| 0.0.0.0 | 135 | svchost |
| 192.168.5.13 | 139 | System |
| :: | 445 | System |
| 127.0.0.1 | 1024 | FlClashHelperService |
| 127.0.0.1 | 1025 | jhi_service |
| 127.0.0.1 | 1042 | asus_framework |
| 127.0.0.1 | 1053 | FlClashCore |
| :: | 1072 | services |
| 127.0.0.1 | 4522 | python（`grok_zh.py`，不是控制台） |
| 0.0.0.0 | 5040 | svchost |
| :: | 5357 | System |
| 0.0.0.0 | 5432 | postgres |
| 127.0.0.1 | 7890 | FlClashCore |
| 127.0.0.1 | 9012–9014 | Armoury |
| 127.0.0.1 | 9527、12457、12458 | steam |
| 0.0.0.0 | 27036 | steam |
| 127.0.0.1 | 13030–13032、22112 | ROG / Armoury |
| 127.0.0.1 | 20412、43458 | GameViewerServer |
| 0.0.0.0 | 49664–49667 | 系统服务 |
| :: | 49668 | spoolsv |
| 127.0.0.1 | 49890 | YouTuHelperService |
| 127.0.0.1 | 50100、51100 | Armoury |

没有关闭任何端口。

控制台进程启动时会 import `live_trading` 和 `schwab_oauth`，但这两个模块在导入时不调用 `client()`。令牌不会在启动当下降到内存。第一次进入下面的函数才会解密：`schwab_oauth.py:76` 的 `_read_store`、第 153 行的 `_read_token`、第 171 行的 `client()`。调用方是上面列出的行情、实盘和盘中流。当前没有 `serve_console.py` 在运行。

## 3. QuantDinger

没有 QuantDinger 服务，没有正在运行的 QuantDinger 进程。计划任务里名字带 Quant 的只有已禁用的 QuantAxis 任务，不是 QuantDinger。`AIQuant-*` 三项目前都是 Ready，本次没有改它们。

这份目录下没有找到 `.env` 或 sqlite 数据库，所以没有已落盘的密钥值。代码里定义了券商密钥字段，名称是 `api_key`、`secret_key`、`passphrase`、`api_key_hint`、`encrypted_config`。加密内容若存在，会放在表 `qd_exchange_credentials`。本次没有查到这张表的库文件。

`agent_v1/quick_trade.py:421` 的路径是 `POST /api/agent/v1/quick-trade/orders`。调用方要有 scope `T` 的 agent token。模块说明写明：默认只记纸面订单；实盘还要 token 的 `paper_only=false`，以及环境变量 `AGENT_LIVE_TRADING_ENABLED=true`。

`openapi_brokers.py:424` 的下单路由带 `@login_required`，也就是 QuantDinger 的登录会话，不是匿名开放。本机没有 `app.openapi.blueprint` 和 `app.utils.auth`，蓝图前缀没有挂上，进程也没在听。所以这两条路由现在没有监听地址。

## 4. 对账工具的令牌

`ReadOnlyGateway` 没有取 token 的实现。`research/live_pilot/readonly_api.py:14` 只接收外部传入的 GET 函数。确认栏不是「是」时，第 22 行直接拒绝。它不读令牌文件，不刷新，不写回。

因此它现在不和后台任务共用令牌文件，也没有自己的并发写。风险在别的进程：`v47_forward_paper` 和一旦启动的控制台都会通过 `schwab_oauth.client()` 刷新同一个 `schwab-oauth.dpapi`。`_CLIENT_LOCK` 只在一个进程内有效。两个进程同时读改写，后一次 `os.replace` 会盖住前一次。

建议，本次不改代码：对账工具继续不要调用 `save_token`。以后若要只读账户，用一次性的 access token 快照做 GET，不要把刷新回调接进去。后台前瞻任务和只读对账不要同时刷新这份文件。7 天重登的成败只记在对账工具里，不把这次 `OAuthError` 算成重登记录。

## 5. v2.2

新文件 `research/live_pilot/PROMOTION_V2_2.md`。v1、v2、v2.1 都保留。

任何受限发送口的设计前提是：LLM 输出不得成为下单输入，除非有写死的上下限与人工确认。

7 天重登的成败只由对账工具记录，后台任务的令牌使用不计入。

## 6. 测试

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。63 项，91.908 秒，OK。v1、v2、v2.1 的原有测试仍通过。

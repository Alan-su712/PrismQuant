# 试点第三轮

日期：2026-11-09。确认栏：只读连接确认：否。

未发送任何订单。没有修改或撤销订单。没有连接过真实账户。没有读取账户哈希或占位标的。占位仓位不是策略。实盘盈亏不评价策略。

代码锁不是安全边界。`AIQ_LEGACY_LIVE_UNLOCK`、默认拒绝和只读封装都只是本机程序里的门。任何人改源码、换一个进程，或者在嘉信网页上直接下单，这些锁都不生效。真正的上限是账户里的资金，以及这个嘉信应用被授权能做的事。授权范围若包含下单，程序拒绝并不能代替缩小授权或控制账户资金。

v1 原文、`FROZEN_PROMOTION`、`PROMOTION_V2.md` 和旧 `RUNBOOK.md` 的原有正文都保留。旧手册顶部只加了一行：「已被 RUNBOOK_V2.md 取代，第 6、10 节不再适用」。

## 1. RUNBOOK v2

新文件是 `RUNBOOK_V2.md`。它与 v2 一致：买入 1 股后持有至少 4 周，不在第 7 天卖出，期间不加仓。买入仍由你在网页手动完成。下单前手写预期状态，成交后立即对账。

新文件开头写明替换了旧第 5 节里的 7 日持有句、旧第 6 节整节、旧第 10 节整节。原因是 4 周持有与第 7 天卖出冲突。停止条件、异常处理、熔断与人工平仓、对账检查表都留在新文件里。检查表增加了「与预期状态逐字段一致」。人工平仓只用于停止，不是第 7 天卖出。

## 2. 预期状态对账

工具不生成预期，只读取。没有 `expected_state.json` 时拒绝运行，并提示先手写再下单。字段是：`date`、`account_last4`、`symbol`、`side`、`quantity`、`limit_price`、`expected_positions`、`expected_open_orders`。

比较持仓、未成交订单、数量和标的。有差异就报警并输出差异。同时保留与上一条日志比较的高亮。每条记录有时间、是否与预期一致、token 剩余。库不暴露到期时间，写「未验证」。限价留在预期文件里，不写入 JSONL。账号只留末 4 位。

确认栏为否。四种测试都用临时文件里的回放数据，没有连接：

| 情形 | 结果 |
|---|---|
| 持仓和订单与预期一致 | `consistent_with_expected` 为真，差异为空 |
| 持仓数量不符 | 报警「持仓不符」 |
| 多出一张未成交订单 | 报警「多出订单」 |
| 没有预期文件 | 拒绝，并提示先手写 |

## 3. 只读封装

`research/live_pilot/readonly_api.py` 的 `ReadOnlyGateway` 不保存 schwab-py 客户端。公开方法只有 `get_account` 和 `get_orders`。调用时方法固定为 GET：账户余额与持仓、该账户的订单查询。对象上没有 place、replace、cancel 方法。源码里没有 POST、PUT、DELETE、PATCH，也没有导入下单模块。对账若收到完整客户端对象，直接拒绝。

首次取得账户哈希要调用一次列出账户的接口。这一步由你本人做，工具不做。`RUNBOOK_V2.md` 第 1 节写了 `GET /trader/v1/accounts/accountNumbers`，并要求只记录末 4 位。完整哈希只留在环境变量里。

## 4. 通过标准 v2.1

新文件 `research/live_pilot/PROMOTION_V2_1.md`。`PROMOTION_V2.md` 原文还在。替换原因：尚无订单，仅澄清口径。

a. 4 周起点为买入成交日。

b. 漏掉一周对账记为该周失败，连续计数归零重来；补做的对账不抵消。

c. “逐笔一致”指与下单前预期状态一致。

d. 通过后的含义：仅允许“开始设计受限发送口”，不提高金额，不构成策略验证。

e. 其余条款不变，d 条（实盘熔断演练）仍不计入本阶段。

v1 与 v2 的测试文件没有改，这一轮仍通过。

## 5. 代码审查

只读审查，没有改这些文件。

### DeepSeek 发出的字段

所有调用最后都进 `console/deepseek_service.py` 的 `complete`（192–216 行）。HTTP 正文是 `model`、`temperature`、`max_tokens`、`messages`，结构化时加 `response_format`，以及可选的 `thinking`。请求头有 API 密钥。正文里没有券商账户、持仓股数、账户资金或账号。密钥不写入本报告。

`intraday_engine._review_loop`（619–638 行）把 `_review_inputs` 的结果交给 `intraday_risk_overlay`（363–422 行）。实际放进提示词的字段：

- 候选：`ticker`、`rank_score`、`model_rank_score`、`momentum_6m`、`momentum_12_1`、`fundamentals_verified`
- 公司财报：`latest_filed`、`revenue`、`net_income`、`operating_income`、`diluted_eps`
- 申报：`form`、`filed`、`report_date`
- 新闻：`title`、`source`、`published_at`
- `quantdinger_factors`
- `price_action`：`return_1m`、`return_5m`、`return_15m`、`spread_bps`、`volatility_1m`
- 盘中环境：`as_of`、`model_version`、`signal_as_of`、`sec_configured`、`spy_return_5m`、`qqq_return_5m`

这里的 `revenue`、`net_income` 等是公司报表数字，不是账户金额。提示词里的 `"positions"` 是要求模型返回研究立场的格式，不是券商持仓。`_review_inputs` 虽然组了 `vibe_factors`，`intraday_risk_overlay` 没有把它放进请求。没有账户、持仓股数或账号字段。

`paper_signal`（254–290 行）由 `serve_console.py:765` 调用。发出的是 `ticker`、两个排名分、两个动量、整份 `financials`、最多 3 条 `filings`、最多 3 条 `headlines`。`financials` 来自 `market_intelligence.py:140` 的公司报表，含 `revenue`、`net_income`、`operating_income`、`diluted_eps`、`assets`、`liabilities`、`cash`、`latest_filed`。这个 `cash` 是 SEC 公司现金科目，不是券商账户现金。申报还可带 SEC 档案网址（`market_intelligence.py:173`）。没有券商账号或账户持仓。

`review_model_result`（495–521 行）发出研究摘要：数据等级、时点成分、退市回报是否完整、缺口原因、模型名、留出区间的年化、最大回撤、夏普、成本基点情景、目标年化。这些是回测指标，不是账户资金或账号。

### 开机与计划任务

没有修改系统设置。

计划任务三项都是 Ready，触发器启用：

| 任务 | 触发 | 动作 | 上次运行 |
|---|---|---|---|
| `AIQuant-Console` | 登录时 | `pythonw.exe console\serve_console.py` | 2026-11-09 10:08:08，结果码 0 |
| `AIQuant-DailyPaper` | 每天 | `python.exe console\daily_paper.py` | 2026-11-09 10:15:15，结果码 1；下次 2026-11-10 07:00 |
| `AIQuant-V47-Forward` | 每周 | `.venv-schwab` 的 `pythonw.exe research\v47_forward_paper.py` | 2026-11-09 10:15:15，结果码 1；下次 2026-11-10 08:00 |

所以控制台会被登录计划任务启动。任务说明写着不发送嘉信订单。当前 `serve_console.py` 仍会加载实盘模块，但下单入口在第二轮已经默认拒绝。本次没有停用或改这些任务。

用户启动文件夹里的 `start.exe` 是 TranslucentSM Loader，不是这个控制台。HKCU 和 HKLM 的 Run 里没有 `serve_console` 或本仓库路径。

### 其余券商的下单函数

只列清单，没有改。路径都在 `QuantDinger\backend_api_python\app\` 下。

| 位置 | 名称 |
|---|---|
| `routes\alpaca.py:444` | `place_order` |
| `routes\alpaca.py:531` | `cancel_order` |
| `services\alpaca_trading\client.py:531` | `cancel_order` |
| `routes\ibkr.py:231` | `place_order` |
| `routes\ibkr.py:314` | `cancel_order` |
| `services\ibkr_trading\client.py:474` | `cancel_order` |
| `routes\quick_trade.py:224` | `place_order` |
| `routes\quick_trade.py:1642` | `cancel_order` |
| `routes\agent_v1\quick_trade.py:423` | `place_order` |
| `routes\openapi_brokers.py:426` | `place_order` |
| `routes\openapi_brokers.py:470` | `cancel_order` |
| `services\live_trading\execution.py:93` | `place_order_from_signal` |
| `services\live_trading\adapters.py:82` | `cancel_order` |
| `services\live_trading\contracts.py:64` | `cancel_order` |
| `services\live_trading\binance.py:1048` | `cancel_order` |
| `services\live_trading\binance_spot.py:715` | `cancel_order` |
| `services\live_trading\bitget.py:966` | `cancel_order` |
| `services\live_trading\bitget_classic.py:944` | `cancel_order` |
| `services\live_trading\bitget_spot.py:486` | `cancel_order` |
| `services\live_trading\bitget_spot_classic.py:472` | `cancel_order` |
| `services\live_trading\bitget_reality.py:139` | `cancel_order` |
| `services\live_trading\bybit.py:766` | `cancel_order` |
| `services\live_trading\gate.py:267` | `cancel_order` |
| `services\live_trading\gate.py:586` | `cancel_order` |
| `services\live_trading\gate.py:1024` | `cancel_order` |
| `services\live_trading\htx.py:923` | `cancel_order` |
| `services\live_trading\okx.py:1068` | `cancel_order` |
| `services\strategy_v2\runtime.py:307` | `cancel_order` |

Lean 的示例算法里有 `MarketOrder` 和 `SetHoldings`。那是示例，不是这个嘉信账户的下单入口，本轮不逐个改、也不逐文件展开。

## 6. 测试

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。61 项，91.894 秒，OK。v1 与 v2 的原有测试仍在其中并通过。没有失败项。

# 试点第二轮

日期：2026-11-09。确认栏：只读连接确认：否。

未发送任何订单。没有修改或撤销订单。没有连接过真实账户。占位仓位不是策略。实盘盈亏不评价策略。

账户哈希和占位标的没有写入任何文件。本轮没有读取环境变量里的哈希或标的。没有读取 2025-01-01 之后的行情。v1 通过标准原文、`FROZEN_PROMOTION` 和 `tests/test_live_pilot.py` 没有改。旧报告没有改。已有 tag 没有移动。策略代码没有改。`console/live_trading.py` 仍在，只是默认拒绝。

## 1. 旧下单路径

本轮锁住的是能向嘉信提交、修改或撤销订单的入口。默认抛出「默认拒绝」。解除要同时具备环境变量 `AIQ_LEGACY_LIVE_UNLOCK`（等于代码里的固定字符串）和命令行参数 `--aiq-legacy-live-unlock`。本任务没有设置这个环境变量。固定字符串不写入本报告。错误文本里也没有它。

| 位置 | 作用 | 默认行为 |
|---|---|---|
| `console/live_trading.py:577` | `plan`，手动订单预览 | 进入函数即拒绝 |
| `console/live_trading.py:656` | 手动 `preview_order` | 经 `_broker_preview`，67 行先拒绝 |
| `console/live_trading.py:683` | `submit`，手动提交 | 进入函数即拒绝 |
| `console/live_trading.py:722` | 提交前 `preview_order` | 经 `_broker_preview`，67 行先拒绝 |
| `console/live_trading.py:730` | 手动 `place_order` | 经 `_broker_place`，72 行先拒绝 |
| `console/live_trading.py:796` | `configure_automation` 动作为 enable，即「启用AI自动交易」 | 读账本和连账户之前拒绝 |
| `console/live_trading.py:888` | `process_automation` | 读账本和连账户之前拒绝 |
| `console/live_trading.py:1095` | 自动 `preview_order` | 经 `_broker_preview`，67 行先拒绝 |
| `console/live_trading.py:1112` | 自动 `place_order` | 经 `_broker_place`，72 行先拒绝 |
| `schwab-api/schwab_api/schwab.py:87` | `trade` | 任何网络请求之前拒绝 |
| `schwab-api/schwab_api/schwab.py:239` | `trade_v2` | 同上 |
| `schwab-api/schwab_api/schwab.py:443` | `option_trade_v2` | 同上 |
| `schwab-api/schwab_api/schwab.py:555` | `cancel_order_v2` | 同上 |

`_broker_preview` 在 66 行，`_broker_place` 在 71 行。68 行和 73 行仍是原来的券商调用，但前面一行已经抛错，测试用的假客户端没有被调用。

停止自动交易的 `disable` 没有加这道锁，以便还能关掉。启用和自动下单已锁。

控制台若正在跑盘中循环，`process_automation` 现在会抛错。`intraday_engine.py` 抓住异常后继续行情流，不会提交订单。

### 「启用AI自动交易」是否调用 LLM

启用本身不调用 LLM。`configure_automation` 在动作是 enable 时，要求确认文字为「启用AI自动交易」，并查看运行状态里的 `deepseek_configured`。本轮在这些检查之前就拒绝，所以不会连账户。

决策来源有两条，都不是下单函数当场向模型要买卖：

- 手动预览 `plan` 读取已经落盘的 DeepSeek 评估和本地模型信号（`forward_paper` 的 deepseek 轨道，以及信号文件）。权重对不上或超过 7 日，它原本就拒绝生成订单。
- 自动路径的信号由 `intraday_engine._signals` 组成。本地部分是盘中涨跌、价差和报价新鲜度。模型部分来自 `intraday_engine._review_loop` 调用 `deepseek_service.intraday_risk_overlay`，那才是 LLM 调用。`process_automation` 只消费这些现成信号，自己不调用 LLM。满足条件后它原本会预览并 `place_order`。现在函数入口就拒绝。

### 没有改的其他下单代码

`QuantDinger` 和 `Lean` 里还有别的券商的 `place_order` / `cancel_order`（Alpaca、IBKR、Binance 等）。那不是这条嘉信账户路径，本轮没有改。若要把那些入口也默认拒绝，需要单独决定。

## 2. 测试

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。52 项，94.257 秒，OK。

新增并通过对的是：

- `test_console_entries_refuse_before_any_broker_call`
- `test_schwab_api_order_methods_refuse`
- `test_message_does_not_reveal_the_unlock_value`
- `test_wrong_value_plus_flag_still_refuses`
- `test_connect_refuses_and_cli_does_not_connect`
- `test_replay_appends_redacted_log_and_highlights_changes`
- `test_source_has_no_send_and_imports_no_order_module`
- `test_v1_text_is_unchanged`
- `test_v2_is_separate_and_written_down`

此前一次全量运行在导入 `schwab-api` 时因缺少 `pyotp` 失败。测试改为在导入前放空模块，不安装、不登录。上表这一次是通过的全量结果。没有失败项，所以没有停在测试。

## 3. 只读对账

结果：未连接。

确认栏为否。`research/live_pilot/reconcile.py` 的 `connect_readonly` 直接拒绝，模块里没有发送函数，也不导入下单模块。测试检查了源码。

只读设计不调用列出全部账户的接口。嘉信可以用已经持有的账户哈希查询这一个账户的余额和订单。因此没有遇到「必须先列出全部账户才能工作」而停下来等决定。本轮也没有去调用。

token 剩余有效期：未验证。对账模块不导入令牌库，也没有读本机令牌。

回放演练用常数，不是行情。打印出来的比例是 0.1（1 股 10 美元除以可用资金 100 美元）。比例只在打印里。JSONL 没有报价，也没有比例。账号是 `****1234`。

打印：

```json
{"account": "****1234", "available_funds": "100.00", "connected": false, "highlight": "无上一条", "open_orders": [], "positions": [], "share_of_funds": "0.1", "token_remaining": "未验证"}
{"account": "****1234", "available_funds": "100.00", "connected": false, "highlight": "持仓或未成交订单与上一条不同", "open_orders": [], "positions": [{"quantity": 1, "symbol": "PLACEHOLDER"}], "share_of_funds": "0.1", "token_remaining": "未验证"}
```

第二条相对第一条，持仓从空变成 1 股，所以高亮。日志是追加，不改已有行。演练文件已从临时目录删除，没有写入仓库。

## 4. 通过标准 v2

全文在 `research/live_pilot/PROMOTION_V2.md`，并写入 `gate.py` 的 `FROZEN_PROMOTION_V2`。v1 三句原文仍在 `FROZEN_PROMOTION`。

替换 v1 的原因：连续 4 周与第 7 天卖出冲突；7 天重登与网页手动下单不是同一件事；实盘熔断演练没有对应流程。

生效时间：2026-11-09 17:15:23 +08:00。此前没有本试点的任何订单。

a. 占位仓位：买入 1 股后持有至少 4 周，不在第 7 天卖出，期间不加仓；4 周后是否卖出另行决定，不因盈亏。

b. 每周一次只读对账，连续 4 周逐笔一致、零差异。

c. 4 周内至少一次 7 天重登，由只读工具触发并记录成败。

d. 实盘熔断演练：当前没有发送口，标为“发送口存在后适用”，不计入本阶段通过标准。

e. 无未预期订单或持仓。

f. 金额规则与 v1 相同：不因盈亏提高；提高的唯一条件是存在已通过登记与自查的策略。

这三条现在都还没有开始：没有订单，没有连续 4 周对账，没有由只读工具记录的 7 天重登。d 不计入本阶段。金额上限仍是 100 美元。

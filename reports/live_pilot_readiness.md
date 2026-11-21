# 100 美元小账户上线准备

日期：2026-11-08。本文件只记录检查、文档和演练。

未发送任何真实订单。没有修改、撤销任何订单，也没有运行带 live 开关的命令。占位仓位不是策略。实盘盈亏不评价策略，也不能用来选择策略。

旧策略代码、已有 tag、旧报告都没有改。`console/live_trading.py` 仍是另一条会调用 `place_order` 的路径，本任务没有用它，也没有改它。

上线检查没有全部通过。任务 1 和真实只读行情演练都没有做。现在不要下单。

## 1. 只读检查

只读连接真实账户需要当场确认。这次任务说明里没有这项确认，账户哈希和占位标的也留空。因此没有解密 `%LOCALAPPDATA%\AIQuant\schwab-oauth.dpapi`，没有调用嘉信接口，没有读取账户列表、资金、持仓或最新报价。

| 项 | 结果 |
|---|---|
| 认证流程 | 只做了代码审查。入口是 `console/connect_schwab.py`。应用密钥和令牌用 Windows 用户级 DPAPI 保存在本机，不进项目文件。`research/schwab_oauth.py` 在构造客户端时把读写交给 `schwab-py` 的 `client_from_access_functions`。 |
| access / refresh 到期时间 | 未验证。嘉信开发者门户本次打开返回 Access Denied。第三方库 `schwab-py` 的说明写 access 约 30 分钟、refresh 约 7 日，并称限制在嘉信一侧。那不是官方页面，不能当作已核对的到期时间。真实令牌上的到期时刻没有读。 |
| 到期前提醒 | 实盘未验证。`schwab_oauth.py` 里没有到期检查，也没有提醒。试点门禁另有一条：调用方若传入的 refresh 剩余不足 24 小时，就拒绝并给出重新授权指引。这条只在单元测试里触发过，没有接到真实令牌上。 |
| 授权账户是否只有白名单 | 未执行。白名单环境变量 `AIQ_PILOT_ACCOUNT_HASH` 为空时，`live_pilot/drill.py` 直接退出，退出码 2，输出「拒绝运行：账户白名单为空。」没有列出任何账户。 |
| 可用资金 | 未读取。 |
| 当前持仓是否为空 | 未读取。门禁函数在拿到持仓列表且非空时会拒绝；这次没有向它传入真实持仓。 |
| 占位标的、最新报价、1 股占比 | 未执行。`AIQ_PILOT_SYMBOL` 留空则拒绝运行。没有最新报价，没有计算真实占比。 |
| 整股限价单能否经 API 提交 | 未验证。本地预览 JSON 是限价、数量 1、`EQUITY`。没有向接口提交，也不用拒单来试探。 |
| API 是否支持碎股 | 未验证。官方文档本次没有打开。不得用下单试探。本地门禁直接拒绝非整数 1。 |

账号输出只保留末 4 位。回放演练用的假哈希显示为 `****1234`。真实账户末 4 位未知。

## 2. 风控清单

常量在 `research/live_pilot/gate.py` 的 `_LIMITS`，类型是 `MappingProxyType`。策略配置改不了这张表。`live_send_enabled` 为 False。本模块没有 `place_order`，也没有 HTTP 客户端。

| 规则 | 常量 | 触发测试 | 结果 |
|---|---|---|---|
| 单笔金额 ≤ 账户资金，并且 ≤ 100 美元 | `stage_cap_usd` = 100 | `test_notional_over_funds_refuses`：可用资金 40、限价 80，拒绝。`test_stage_cap_refuses_when_funds_are_larger`：资金 500、限价 101，仍拒绝 | 通过 |
| 单标的 | 预览时比对已记标的；已持有 1 股再买也拒绝 | `test_second_symbol_refuses` | 通过 |
| 日订单数 ≤ 2 | `max_orders_per_day` = 2 | `test_third_order_same_day_refuses` | 通过 |
| 限价偏离最新价 > 1% 拒绝 | `max_limit_deviation` = 0.01 | `test_limit_deviation_over_one_percent_refuses`：10.11 对 10.00。等于 1%（10.10 对 10.00）放行，另有一条测试 | 通过 |
| 总敞口 ≤ 账户资金，并且 ≤ 100 美元 | 成交后股数乘最新价 | `test_exposure_over_funds_refuses`：限价 100、最新价 101、资金 100 | 通过 |
| 熔断默认「停止」 | `circuit_breaker_default` = 停止 | `test_breaker_default_rejects_every_send`：连续两次发送都被拒绝，日志各留一条「订单未离开本机」 | 通过 |

把熔断改成「运行」之后，`test_running_breaker_still_cannot_send` 仍拒绝，原因是 `LIVE_SEND_ENABLED` 为 False。这不是第二套熔断，只是保证本进程没有发送口。

## 3. 测试结果

命令在 `F:\AI Quant`：

```text
python -m unittest discover -s tests -v
```

Python 3.12。43 项，93.194 秒，OK。其中试点门禁 21 项。其余是已有的数据层、市值模式、封存和拆股连续性测试，全部 ok。

`tests/` 里没有单独命名的回放测试文件。封存测试和拆股连续性测试会重读 2024-12-31 及以前的数据，已经包含在这 43 项里。没有运行 `console/daily_paper.py`，也没有跑策略回测。QuantDinger 和 Lean 自带的测试本次没有跑：它们不是这批研究门禁，其中有交易所集成。

没有失败项，所以没有因测试失败而停笔。

## 4. 影子演练

真实只读行情演练没有做。下面是 `--replay` 的实际输出，报价是演练常数 10.00，标的代号是 `PLACEHOLDER`，账户是假哈希的末 4 位。这不是待发送的真实订单。

空身份入口的实际输出：

```text
拒绝运行：账户白名单为空。
```

退出码 2。

回放命令：`python live_pilot\drill.py --replay`，工作目录 `F:\AI Quant\research`，退出码 0。

买入 1 股的预览：

```json
{
  "account": "****1234",
  "dry_run": true,
  "live_send": false,
  "day": "2010-01-04",
  "latest_replay": "10.00",
  "notional": "10.00",
  "order": {
    "orderType": "LIMIT",
    "session": "NORMAL",
    "duration": "DAY",
    "price": "10.00",
    "orderStrategyType": "SINGLE",
    "orderLegCollection": [
      {
        "instruction": "BUY",
        "quantity": 1,
        "instrument": {"symbol": "PLACEHOLDER", "assetType": "EQUITY"}
      }
    ]
  }
}
```

买入后影子对账差异为 0。这是影子账本对自己的预期，不是对真实账户的对账。随后持有：无新订单，影子股数 1。

卖出 1 股的预览：

```json
{
  "account": "****1234",
  "dry_run": true,
  "live_send": false,
  "day": "2010-01-04",
  "latest_replay": "10.00",
  "notional": "10.00",
  "order": {
    "orderType": "LIMIT",
    "session": "NORMAL",
    "duration": "DAY",
    "price": "10.00",
    "orderStrategyType": "SINGLE",
    "orderLegCollection": [
      {
        "instruction": "SELL",
        "quantity": 1,
        "instrument": {"symbol": "PLACEHOLDER", "assetType": "EQUITY"}
      }
    ]
  }
}
```

卖出后影子股数 0，对账差异为 0。

熔断演练：状态是「停止」。两次 `attempt_send` 都返回「拒绝：熔断状态为停止。」日志两条都是「拒绝发送：熔断状态为停止。订单未离开本机。」

令牌演练：把 refresh 到期时间设成当前演练时钟之前 1 秒。系统拒绝，并给出重新授权指引：由你本人运行 `python console/connect_schwab.py`，在嘉信页面重新授权。指引里没有令牌，也没有密钥。本进程不刷新令牌。

`connect_schwab.py` 在授权成功后会请求 SPY 日线，并只打印根数。那一步会读到近期行情。本任务没有运行它。你以后自己运行时，不要把行情数值抄进研究记录。

## 5. 未验证项

- 真实 access token 与 refresh token 的到期时刻。
- 官方页面上的令牌寿命、整股限价是否接受、是否支持碎股。开发者门户本次 Access Denied。
- 到期提醒接到真实令牌之后是否会响。
- 白名单之外是否还有账户。可用资金。持仓是否为空。
- 占位标的的最新报价，以及 1 股金额占账户资金的比例。
- 真实只读行情下的买入、对账、持有、卖出演练。
- 熔断在实盘环境下的那一次演练。7 天重登在实盘环境下的完成记录。
- 连续 4 周的订单一致性与对账零差异。这些都还没有开始。

## 6. 写死的通过标准

下面三句与 `research/live_pilot/gate.py` 里的 `FROZEN_PROMOTION` 相同。单元测试锁定了这三句。之后要改，就是新规则，不能改这三句的原文。

进入下一阶段需同时满足，连续 4 周：订单与预期逐笔一致；对账零差异；熔断在实盘环境下至少演练 1 次且有效；至少完成 1 次 7 天重登；无任何未预期的订单或持仓。

金额不因盈亏提高。提高金额的唯一条件是存在一个已通过登记与自查的策略，并在 RUNBOOK 写明新的金额上限。没有这样的策略，金额保持不变。

占位仓位不是策略。自买入成交日起满 7 个日历日后的下一交易日，用限价单卖出这 1 股。未满 7 日继续持有，不因盈亏卖出，也不加仓。卖出后若仍无已通过登记与自查的策略，不再买入。

当前金额上限是 100 美元。ETF 趋势过滤的登记结论是未通过，不能用来提高金额。

操作步骤在项目根目录的 `RUNBOOK.md`。那份手册由你手动执行。助手不代跑。

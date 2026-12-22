# 执行真实性模型（Execution Realism · v0.41.0）

> 本文说明 Alpha-X / PrismPulse 的**队列感知（Queue-Position Aware）撮合仿真**到底建模了什么、没建模什么，以及它与 CTA 组合回测引擎的边界关系。凡是回测/看板里出现“含排队成交”“真实滑点”的表述，都必须以本文的假设为边界。

## 1. 模型假设

实现：`quant_system/prism_core/alpha_x/queue_sim.py`

- **挂单状态**：`RestingMakerOrder` 记录限价、名义额、前方队列深度 `queue_ahead_usd`、已成交额与状态（OPEN / PARTIAL / FILLED / CANCELLED）。
- **触价判定带相对容差**：`tol = max(1e-12, limit_price × 1e-9)`。浮点比较不依赖精确相等，避免 `bar_low == limit` 这类脆弱判断。
- **触价（Touch）**：只有对应方向的主动成交流（买挂单用主动卖流、卖挂单用主动买流）先消化掉 `queue_ahead_usd`，剩余流量才用于成交；不足时记为 `BAR_TOUCH_QUEUE_BLOCKED`/`QUEUE_AHEAD_CONSUMED`，**不成交**。
- **击穿（Breach）**：价格穿过限价时，前方队列清零，但成交额**受可用主动流量封顶**：
  `filled = min(order_remaining, aggressive_flow)`；部分成交后订单保持 PARTIAL，等待后续流量。
- **击穿但零主动流量**（跳空穿透 / 无成交回报）：保守记为 `BAR_BREACH_HOLD_NO_FLOW`，**不成交**，不虚构成交额。
- **逆向选择惩罚**：击穿成交计入 `adverse_selection_bps = max(默认惩罚, 击穿幅度_bps × 0.25)`；触价成交为 0。逐笔路径 `on_trade_flow` 使用同一套队列与容差规则。
- **汇总指标**：`summarize_fill_events(events)` 输出成交笔数、成交名义额、按成交额加权的逆向选择 bps、“击穿无流量持有”次数、“队列未消化阻塞”次数与 reason 分布。

## 2. 明确**没有**建模的部分（不要据此宣称）

- 盘口各档位的真实深度冲击（每次只用一个聚合 `queue_ahead_usd`，不是 L2 逐档消耗曲线）；
- 撤单竞争、交易所撮合优先级、隐藏单/冰山单；
- 网络延迟、下单/撤单确认延迟与交易所限频；
- 最小下单单位、部分成交的离散手数、自成交防护；
- OHLCV 里的主动流量是**区间总量近似**，不是逐笔真实方向。

因此该模型适合做**压力推演与相对比较**，不能当作真实成交回报的精确预测。

## 3. 与现有回测的关系（v0.41.0）

- **CTA 组合回测与统计保真（`quant_system/backtest/runner.py` / `research_os/cta_engine.py` / `research_os/overfit_metrics.py`）**：
  - 已在 `v0.41.0` 升级为包含手续费、滑点 bps、逐 bar 因果资金费率、t+1 成交假设、**GP-2013 精确闭式动态调仓**（$w_{\text{aim}} = \frac{1}{1 + \phi a}$）、**Man AHL (2015)** 钟形防过热趋势响应、**盯市漂移换手核算（mark-to-market drift turnover）**、**破产熔断停机（bankruptcy halt）**、**DSR 按 $\sqrt{\text{eff\_ppy}}$ 统一频率归一化** 与 **Newey-West HAC 自相关稳健估计**；
  - 上述属于组合层换手成本与统计保真加固，**尚未接入**本文的 `queue_sim.py` 盘口队列模型；
- **零密钥示例与测试**（`examples/quickstart_demo.py`）与 `tests/quant_system/test_queue_realism.py` 使用本文队列仿真模型；
- 在两套引擎完成口径统一之前，文档中不应写“CTA 回测已包含排队成交”。

## 4. 复现

```bash
python examples/quickstart_demo.py
pytest tests/quant_system/test_queue_realism.py tests/quant_system/test_commercial_release_and_kernels_api.py -q
```

## 5. 变更纪律

- 修改任何触价/击穿语义必须同时更新 `tests/quant_system/test_queue_realism.py` 与本文；
- 新增“更真实”的假设（如逐档深度、延迟分布）时，先在本文登记模型与输入来源，再实现；
- 任何宣称带“真实成交”字样前，先对照本文第 2 节确认没有越界。

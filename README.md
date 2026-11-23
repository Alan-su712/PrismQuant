# AI Quant 2.0 使用说明

这是一个本机运行的美股量化系统：**固定规则做决策 + AI 只做风险红黄绿灯 + 硬风控闸门保护**。所有代码只在你自己的电脑上跑，嘉信凭据和 DeepSeek 密钥都加密存放在你的 Windows 用户目录，不在代码和日志里。

## 现在默认跑的是什么策略

默认策略叫 **`core_index`（持有指数）**：SPY 与 QQQ 各 50%，建仓后持仓过夜、不做日内买卖。

为什么是它：我们做了 H1–H35 共 35 次严格登记的研究（横跨 PIT 标普 500、Broad-800 扩展美股、全美股 5,367 只存续池、31 只 ETF、6 套限定风险美股期权架构含 VRP 价差 / 深度实值 LEAPS / 在线因果 GMM 双向凸性 / 机构杠铃凸性，以及 176 万条真实 SEC Form 4 另类数据），全部零未来函数、零调参、零融资、没碰 `holdout/`，**没有任何一个主动策略通过 6 项验收（0/35）**（最强的无幸存偏差策略为 H19 四柱学术因子：年化 14.47%、夏普 0.867、p=0.004，仅通过 2/6；固定 1.4x 270-DTE LEAPS 跨指数观察项为 16.19%/0.818；纯 80% 因果龙头 + 20% SHY 无期权对照夏普 0.900、回撤仅 −23.5%），所以按 `docs/research/STRATEGY_LIBRARY.md` 与 `RESEARCH_STATUS.md` 的原则，默认立场是持有指数。它不是"阿尔法"，只是在没有被验证的主动策略之前，最诚实的起点。

引擎是"双速"的：
- **快层（每 60 秒）**：读嘉信实时报价，盯盘；任何持仓相对成本价跌到 −8% 就立刻止损卖出（不看 AI 灯色）。
- **慢层（每个美东月一次）**：用已收盘的日线决定目标仓位，卖出先于买入，全部到位后当月不再调仓。
- **AI 风险灯（DeepSeek，每 30 分钟刷新）**：红灯不开新仓，黄灯仓位减半，**永远不会拦截卖出/止损**；费用上限 \$10。
- **硬风控**：模拟盘默认虚拟本金 \$10,000（可 `--capital` 自定义；实盘初期试水上限仍锁死 \$100）、仅常规交易时段、仅限价单、点差/报价新鲜度/当日 5% 亏损停机线、紧急停止开关、只做多不做空。

其余模式统一收口在 `quant_system/strategy/registry.py`（**均未通过研究验收，仅供模拟盘前向验证，不解锁实盘闸门**）：
- **`alpha_stock_swing`（一键模拟盘默认激进模式）**：20 只高弹性美股个股（`NVDA/MU/AVGO/AMD/TSM/ARM/ANET/LRCX/KLAC/TSLA/PLTR/APP/COIN/META/NFLX/CRWD/GEV/AMZN/ORCL/GOOGL`），3 槽高集中狙击（33%×3），`QQQ` 熊市盾牌 + 右侧抄底反转 + 强势龙头启动 + 5 重主动逃顶/吊灯移动止盈 + DeepSeek 10 股分批风控；
- 其余观察模式：`causal_leader_80_20`（H35 无期权消融：80% SPY/QQQ + 20% SHY）、`core_satellite_etf`（H20）、`prior_ml_etf`（H21）、`ml_etf_allocator`（H15）、`us_industry_momentum`（H9）、`baa_canary`（H5）、`us_vol_managed_core`（H7）、`etf_dual_momentum`、`intraday`。

## 每天怎么用（双击即可）

0. **`系统体检.bat`**：开盘前先双击一次，只读检查嘉信、AI、新闻、交易时间，不下单。
1. **`重新授权嘉信.bat`**：约每 7 天一次，或提示授权过期时。
2. **`一键启动模拟盘+看板.bat`**（推荐）：双击一次同时拉起模拟盘引擎与本机网页看板（`http://127.0.0.1:8770/`）并自动打开浏览器；如端口已在运行则直接复用。
3. **`启动模拟盘.bat`** / **`打开看板.bat`**：也可按需单独启动模拟盘或单独打开看板。
4. **`持仓风控雷达.bat`**：一键只读体检你的真实嘉信持仓（单票集中度、零现金/融资借贷预警、PDT 限制、实时 30D/90D 隐含波动率曲面倒挂、最新 SEC 8-K、去集中度释放纯自有现金测算；绝不下单、绝不保存账号/哈希）。
5. **`生成H19选股清单.bat`**：每月双击一次，用嘉信最新已收盘日线 + SEC EDGAR 免费公开财报，按冻结 H19 四柱学术因子输出前向观察 Top-20 清单及你当前实盘持仓的打分排名（只读、绝不碰 `holdout/`、绝不下单）。
6. **`采集期权链.bat`** / **`设置每日定时采集期权链.bat`**：每天美股收盘前只读采集嘉信免费实时期权链（IV、偏度、期限结构、Greeks）沉淀到本地 Parquet 数据库（也可通过定时任务脚本开启自动采集）。
7. **`紧急停止.bat`**：任何异常随时点，系统立刻停止开新仓和下单。

## 7 天模拟盘 → 验收 → 实盘

- 先连续跑 7 个日历日（至少 5 个美股交易日、零崩溃、成交与账本逐笔对得上）。
- 运行 `.venv\Scripts\python.exe -m quant_system validate-paper` 检查是否达标。
- 达标后才允许 `live`，还要你亲手输入确认句。**不达标，实盘入口是锁死的。** 实盘初期资金上限 \$100。

## 命令行（可选）

```text
.venv\Scripts\python.exe -m quant_system paper [--strategy core_index|causal_leader_80_20|core_satellite_etf|prior_ml_etf|ml_etf_allocator|us_industry_momentum|baa_canary|us_vol_managed_core|etf_dual_momentum|intraday]
.venv\Scripts\python.exe -m quant_system risk-radar [--deepseek] [--no-8k]            # 100% 只读实盘持仓风控雷达（零下单/零账号落盘）
.venv\Scripts\python.exe -m quant_system h19-watchlist [--source live|pre2025 --top 20] # 生成 H19 四柱月度选股观察清单
.venv\Scripts\python.exe -m quant_system backtest --mode h35|h34|...|h1|intraday      # 只读重算，不写记录
.venv\Scripts\python.exe -m quant_system collect-options [--symbols SPY QQQ IWM ...]  # 只读采集嘉信实时期权链快照
.venv\Scripts\python.exe -m quant_system scan-leaps [--symbols SPY QQQ IWM]           # 只读扫描实时 LEAPS 深度实值看涨替代合约
.venv\Scripts\python.exe -m quant_system scan-8k [--symbols MU NVDA ...] [--deepseek] # 只读读取 SEC 8-K 原文
.venv\Scripts\python.exe -m quant_system paper-options [--symbol SPY --capital 2000]  # 零融资限定风险期权模拟盘
.venv\Scripts\python.exe -m quant_system smoke                                        # 只读查一次 SPY 报价
.venv\Scripts\python.exe -m pytest tests -q                                           # 全部快速测试
```

## 研究纪律

新增假设必须先写登记、再运行一次、结果如实记录；不得调参重跑；`holdout/`（2025 年及以后的数据）从未被打开。**研究预算已用完（0 个剩余），只有你能修改这个数字。** 详见 `docs/research/`。

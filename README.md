<div align="center">

<img src="docs/assets/logo_github.svg" width="92" height="92" alt="PrismQuant Logo" />

# PrismQuant · Lumen OS

### 一套写给独立量化交易者的本地优先研究与执行系统

**A [PRISM Studio](https://github.com/prismquant-studio) project · 研究诚信优先的量化工作台**

**简体中文** · [English](README_EN.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Lumen OS: Pure-Math CTA × Alpha-X](https://img.shields.io/badge/Lumen%20OS-Pure--Math%20CTA%20%C3%97%20Alpha--X-0A9EDC.svg)](ARCHITECTURE.md)
[![AI Agents: MCP + 7 Clients](https://img.shields.io/badge/AI%20Agents-MCP%20%C2%B7%207%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[为什么写 PrismQuant](#为什么写-prismquant) · [揭穿伪 AI 量化：为何个人只适合纯数学 CTA](#为什么-github-上-99-的ai-量化都是玩具而个人只适合纯数学-cta--llm-辅助) · [Lumen OS](#lumen-os把研究台从裸-k-时代拉出来) · [系统全景](#系统全景从研究到下单) · [开源边界与私有指纹](#最重要的一件事个人量化很长我们只开源骨架不公开指纹) · [为何绝不碰中国股市](#最后聊聊为什么我们坚决不碰中国股市) · [快速开始](#快速开始与命令行速查)

</div>

---

## 为什么写 PrismQuant

金融市场从来都是人类历史上算力与信息最不对称的地方。

过去几十年，现代量化交易的游戏规则一直被少数几家顶级对冲基金攥在手里。他们有严格的点时（Point-in-Time）数据库、逐笔盘口还原、协方差收缩矩阵、同机房毫秒级执行节点，还有动辄数十人的风控工程团队。而普通人能接触到的开源量化工具，放眼望去基本只剩两类东西：一类是跑在免费日线上的玩具脚本，写满未来函数，回测曲线画得比尺子还直；另一类是这两年冒出来的大模型套壳应用，接几个 API 装成“华尔街 AI 基金经理”，本质上还是拿技术概念包装出来的焦虑生意。

软件开源运动抹平过操作系统、数据库和云计算的门槛，但在个人量化这件事上，大家手里依然缺一套真正像样的工程底座。

**PrismQuant 想做的事情很简单，也很轴：** 把机构级量化最核心的那套东西——防偷看未来数据的纪律、纯数学的组合风控骨架、真实的盘口微结构执行、本地加密金库，以及面向 AI Coding Agent 的协作接口——全部做成一个跑在你自己电脑上的开源系统。不托管你的密钥，不收订阅费，也不给你画一夜暴富的大饼。

### 我们在仓库里留了一份不太讨喜的档案：公开枪毙 35 个策略

开源量化圈最流行的玩法是把跑烂的策略全删掉，只留一条挑出来的 45 度净值曲线骗 Star。我们反着来，把证伪记录直接摊在仓库里：

- `research/data_layer/guard.py` 在 DuckDB 数据读取层物理锁死了样本外红线（`<= 2024-12-31`），任何脚本想越界偷看 `2025+` 的封存区间都会直接报错熔断。
- 在 [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) 和机读账本 [`falsification_ledger.json`](docs/research/falsification_ledger.json) 里，完整留存了 7,974 行实验记录，涵盖动量、SEC PIT 基本面、9 轮严格 Purged 因果机器学习、176 万条 SEC Form 4 内部人交易与 6 轮期权策略。过完 6 道统计门槛和缩水夏普（DSR）惩罚之后，**35 个预注册假设，0 个全项通过**。
- 在 Polymarket 上，我们实录了 24 MB 真实 L2 盘口，逐笔核对 659 场快盘结算后发现，网上传疯了的“拿币安现货套利 5 分钟预测盘”纯属错觉——底层按 Chainlink 60 秒 TWAP 结算，单点误判率高达 `8.74%`，算上动态费率和高频逆向选择根本是负期望。于是我们直接砍掉了 5m 盲扫，彻底切到慢盘做市与期权曲面定价。

在金融市场里活下来，第一步永远是别自己骗自己。

---

## 为什么 GitHub 上 99% 的「AI 量化」都是玩具，而个人只适合「纯数学 CTA + LLM 辅助」？

如果你最近刷过 GitHub 量化区，大概见过不少动辄几千星的“AI 全自动交易平台”。它们的剧本几乎是一个模子刻出来的：

先套一层很漂亮的前端仪表盘，把币安或者 Yahoo Finance 的几根 K 线塞进大模型，再捏出四五个“角色 Agent”——什么技术派大师、基本面分析师、情绪专家、风控官——让它们互相写小作文吵三轮，最后投票输出一个 `BUY` 或 `SELL`。演示视频看着很唬人，往下翻一翻，很快就能看到熟悉的套路：Pro 会员订阅、VIP 付费社群、交易所返佣链接，或者换个马甲继续卖铲子。

只要你真拿真金白银在实盘里滚过半年，点开这些项目的源码看十分钟，基本就能笑出声来。**GitHub 上 99% 号称“AI 全自动炒股”的项目，本质上都是玩具，甚至是包装精良的收割局。**

原因非常现实，用不着扯什么玄学：

1. **大模型是条件概率文本预测器，干不了金融时序定价的活**  
   金融市场信噪比极低、分布厚尾、体制说变就变。LLM 擅长读懂财报和新闻，但你让它盯着一串 OHLCV 数字判断未来四小时涨跌，它既没有经过盈亏分布的概率校准，也不会解协方差矩阵。同一段行情，换个随机种子、改两句提示词，它上午喊你满仓做多，下午就能劝你反手做空。连结果都无法稳定复现的东西，根本谈不上回测，更别提实盘。
2. **多 Agent 辩论只是在烧 Token，制造专业错觉**  
   同一个底座模型分饰四角互相论证，听着像投委会开会，在统计学上其实就是把相关性 `0.95` 的同源噪音放大四倍。除了把延迟拖到十几秒、把 API 账单烧高，不会凭空变出半点样本外 Alpha。
3. **用自然语言当风控，遇到插针行情就是送人头**  
   凌晨三点市场 15 秒往下砸 8%，流动性瞬间抽空。此时数学状态机和服务端硬止损早该在毫秒内把单子砍出去，而“AI 风控官”还在以每秒十几个字的语速，慢悠悠给你写一段文采斐然的风险提示。
4. **绝口不提盘口微结构和真实交易成本**  
   绝大多数网红项目只拿免费日线裸 K 算“开盘价全仓瞬时成交”，不计点差、不计滑点冲击、不计永续资金费率、不计多币种暴跌时的相关性趋近于 1。这种回测图看着有多漂亮，实盘亏起来就有多干脆。

### 那独立交易者到底该跑什么？

个人做量化，既拼不过自营高频机构的微秒级 FPGA，也买不起华尔街动辄百万美元的另类数据。把预算、延迟、手续费和自身精力全部摆上桌面算总账，**真正适合个人跑通、且经得起时间检验的路子只有一条：纯数学多资产 CTA + 微结构执行状态机，让 LLM 老老实实退居二线做只读辅助。**

在 PrismQuant 里，这三者的边界写得死死的，绝不越界：

- **纯数学 CTA 当决策大脑（`pure_math_cta`）**  
  综合横截面动量（CSMOM）、多周期时序动量（TSMOM）、真实订单流（OFI）与衍生品持仓/费率信号；用 **Ledoit-Wolf 协方差收缩 + 二次规划（QP）** 算出跨资产最优相对权重 $w_i^*$，再按组合真实年化波动率 $\sigma_p = \sqrt{w^{*T}\Sigma_{\text{ann}} w^*}$ 自动执行 **目标波动率自适应杠杆（Volatility Targeting）**，叠加 **HMM 四体制降杠杆** 和回撤平滑缩仓。每一步都是确定性数学，零幻觉，随时可回溯复现。
- **Alpha-X v2 当战术执行官（`ConvexityExecutionFSM`）**  
  改造后的 Alpha-X 不再跟 CTA 抢方向，而是专门负责“怎么把单子接得更漂亮、把命守得更稳”：结合 15m 趋势效率比（KER）、布林挤压与量能脉冲，共振时微调增益，短期拉过头时自动降温并挂深 Maker 限价接针；开仓即挂服务端 ATR 硬止损，盈利达 `1.65R` 自动上移保本，分段锁利并移动跟踪止盈，把逐仓强平线远远推在安全区之外。
- **LLM 只做只读审稿官与科研副驾（严禁碰下单键）**  
  LLM 干它最拿手的活：帮你在 **Lumen OS** 里审阅 80/20 样本外衰退报告、指出换手过拟合漏洞、提炼 SEC 8-K 公告与宏观催化事件，或者通过 **MCP 协议** 帮你写代码、跑回归、做异常巡检。**它永远没有直接扣动实盘扳机的权限。**

数学管方向和仓位，状态机管生死，AI 管科研和提效，人握着最后一把急停钥匙。这就是个人量化唯一站得住脚的分工。

---

## Lumen OS：把研究台从“裸 K 时代”拉出来

**Lumen OS** 是 PrismQuant 内置的一整套独立量化研究操作系统。名字来自光学里的“流明”——棱镜（Prism）把嘈杂的市场白光打散，筛出真正能度量的光通量（Lumen）。

我们受够了市面上只给一根 OHLCV 裸 K 线就让人写因子的简陋工具，所以在 Lumen OS 底层直接建了一座本地 **DuckDB L2/L3 富数据仓**：美股拉取 12 龙头快池 / 50 股机构宽池的高频子柱 BVC、`^VIX`、美债利率与 OPRA 期权 Gamma 敞口（GEX）；加密直采 12 主流币的真实主动买卖额与逐笔 `aggTrades` 成交明细。

整个研究工作台拆成五个严丝合缝的实验室：

1. **Overview · 截面与动量赛马**  
   严格按 **前 80% 样本内研发 / 后 20% 硬锁样本外盲测（OOS）** 切分，让 6 大核心因子（CSMOM、TSMOM、OFI-Mom、OI-FR、Resid-Mom、Micro-Pulse）同场竞技。同屏输出 5 档分组净值（Q5 强组 / Q1 弱组 / 多空对冲 / 截面 + TSMOM CTA）、滚动截面 RankIC 与全池实时排名。
2. **Features · 订单流筹码、逐笔 Footprint 与防泄漏特征筛查**  
   - **真实逐笔 Footprint & 价值区偏移（Value Area Migration）**：实时聚合逐笔成交，拆解前半与后半时段的 `VAL / POC / VAH` 偏移基点、重叠度，自动标记极端单边失衡的**扫止损 / 流动性吸收区**；
   - **多通道 Volume Profile**：自由叠加主动买额、主动卖额、成交笔数与价格停留时长，定位整数关口筹码墙；
   - **防偷看契约 + 树置换筛选**：强制 `TimeSeriesSplit + Embargo 隔离带 + 禁止打乱顺序 + 折内标准化`，算出每维微结构特征的样本外置换重要度与局部依赖图（PDP）。
3. **Factor Lab · 安全 AST 因子验台**  
   直接写数学公式（AST 沙盒安全求值，无 `eval` 隐患），秒出 **0–100 综合体检罗盘** 与 8 项硬指标（Pearson IC、RankIC、RankICIR、自相关修正 `Neff t-stat`、持久度、上涨概率单调性、Q5-Q1 胜率差与收益差）。附带滚动 IC、5 档单调性柱图、三联诊断图、**多因子相关性去重矩阵**（自动揪出 `|r| ≥ 0.70` 冗余对）、**因子库非线性树模型评估器**与 `Saved Runs` 沉淀库。
4. **Regime · 4-State HMM 市场体制识别**  
   自动把行情切成 **上升趋势 / 下跌趋势 / 窄幅震荡 / 高波剧震** 四种状态，直接在 K 线上铺出体制色带，并给出**马尔可夫状态转移概率矩阵**与**分体制策略盈亏拆账**——一眼看穿你的策略到底是在趋势里赚钱，还是在震荡市里被反复打脸。
5. **Strategy · 纯数学 CTA、三级风控桥与 7×24 科研调度台**  
   - **80/20 硬锁盲测对照卡**：自带 DSR 置信度、夏普保持率与回撤熔断记录；
   - **Tier 1 → Tier 2 → Tier 3 三级递进归因**：清清楚楚拆开三笔账——「裸信号」赚了多少、「加上 Ledoit-Wolf + QP + HMM 数学风控桥」压掉了多少回撤和换手、「再扣掉分级手续费、滑点冲击与资金费率」后真实还剩多少；同步对比单标的基准 vs. 多资产池组合与摩擦损耗瀑布；
   - **只读 AI 科研审稿官 & 7×24 全自动调度台**：可一键或按周期跑完 7 步全自动科研流水线，并把优胜配方一键推入独立隔离的 **模拟盘前向影跑（Shadow Paper Track）**，持续监测实盘滑点与仿真之间的真实落差（Reality Gap）。

---

## 系统全景：从研究到下单

Web 终端默认跑在 `http://127.0.0.1:8770/`，支持**简体中文 / 繁體中文 / English** 实时无残影切换，提供瑞士日间与极光暗夜双主题，并支持 **多标签页独立工作区隔离**——浏览器一边开 `?venue=schwab` 盯美股，一边开 `?venue=binance` 跑币安，状态彻底隔离互不干扰。

- **美股传统金融工作区（TradFi）**：对接 Schwab / IBKR / Alpaca / Tradier，内置专业 K 线、信号雷达、`pure_math_cta`、`broad_quant_50`（50 股机构宽基分散）、`intraday_pulse`（1 秒微观脉冲）以及 **前沿实验室 1.0**（十维数学流形、符号自进化 `SE-SymEvo`、三轨赛马 `CSEvo` 与 2008 雷曼黑天鹅压力沙盒）。
- **7×24 加密衍生品工作区（Crypto Omni）**：统一覆盖 Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid，支持加密主流、传统映射永续或联合池；底层搭载 **纯数学 CTA × Alpha-X v2** 双核引擎与 **`PrismChronos` 64B 定长 HLC WAL 确定性内核（本机实测写入约 3.8M 事件/秒、校验约 12.7M 事件/秒，随硬件与负载变化，可由 `pquant chronos-bench` 复测）**。
- **独立下单终端（Trading Terminal）**：左栏交互式多周期 K 线（缩放拖拽、双轴十字光标、倒计时与 SMA/EMA/BOLL/VWAP/MACD/RSI），中栏限价/市价票据与 `Orders / Positions / Fills` 账本，右栏实时盘口与逐笔成交流。支持全市场即时搜索与严格业务域隔离；加密盘口由币安公开 WebSocket 直连（L2 depth10 + aggTrade），美股盘口为 Yahoo/券商 L1 代理报价并明示 `feed_source` 与休市状态（不冒充交易所逐笔 NBBO），实盘入口由 `KILL_SWITCH` + `PrismVault` + 单笔硬上限 + 手输标的二次确认四重门禁把守，且离线/降级报价源直接拒绝实盘委托。
- **预测市场（Prediction Markets · Route A）**：基于 Polymarket 实盘数据教训重构，聚焦 Deribit 期权曲面定价、慢速事件盘 0 费率官方 LP 做市、`PrismMind` 5-Agent 慢盘防幻觉研判与全腿核验组合套利。
- **安全底座、人机共驾与算力微内核**：
  - **PrismVault 零信任金库**：Argon2id + AES-256-GCM 本地加密凭据、TOTP 双因素与防篡改 HMAC 审计链，支持定时自动封存或本机永久解封，一条命令即可清零内存密钥；
  - **原生 MCP Server + 7 大 AI Agent 客户端**：`pquant agent init --client all` 一键导出 Claude Code / Cursor / Codex / Antigravity / OpenCode / Pi / DeepSeek Harness 配置与技能包（默认 Tier-0 只读）；
  - **微内核插件 Harness + CPU/GPU 算力节流阀**：策略与风控钩子全热插拔，自动给本地 Ollama 留出显存安全垫；配套 `pquant net bench` 跨所测速与 `deploy/cloud-executor/` 的**云端执行面部署模板**（当前仓库提供 Docker/Compose 脚手架与本地控制端 HMAC 签名通道，云端执行守护进程尚未随包发布，默认关闭；`<5ms` 为同机房网络选址目标值）。

---

## 最重要的一件事：个人量化很长，我们只开源骨架，不公开指纹

在克隆代码之前，请先认清一件事：

**个人量化从来不是写完一个脚本就能躺着数钱的捷径，它是一场按年计算的马拉松。**

从搭数据仓、洗脏数据、写因子，到在样本外眼睁睁看着自己熬了三周的想法被证伪，再到在模拟盘里熬过几个月的真实滑点与枯燥横盘，最后用极小仓位在实盘里扛过一轮完整的牛熊切换——这个过程枯燥、漫长，没有任何捷径可走。

也正因为如此，PrismQuant 对开源边界划下一条永远不会动摇的红线：

- **我们开源的**：整套本地优先系统架构、Lumen OS 研究操作系统、DuckDB 富数据仓框架、纯数学 CTA × Alpha-X v2 的通用数学骨架、独立下单终端、零信任金库、插件微内核与防泄漏验证工程（不含下列私有资产）。
- **我们绝对不会公开的**：**私人实盘的模型指纹（Model Fingerprints）、历史训练记录与权重检查点（Training Records & Checkpoints）、以及线上实盘的策略参数指纹与专属调优配比（Live Strategy Fingerprints）。**

这不是藏私，而是金融博弈最基本的物理常识：**一个公开挂在 GitHub 上、谁拉下来就能直接印钞的参数指纹，根本不可能存在。** 哪怕它今天真的有效，一旦公开，拥挤交易和对手盘的逆向收割就会在几天之内把它打回负期望。

我们能给你的，不是一串明天就会失效的神秘参数，而是一座经得起实战折腾的造船厂。能不能用它打磨出真正属于你自己的私有 Alpha，终究要靠你自己在漫长的研究周期里一步步跑出来。

---

## 最后聊聊：为什么我们坚决不碰中国股市？

先说结论：**PrismQuant 不支持 A 股，不支持港股，以后也没打算做任何适配。**

说句不好听但绝对实在的话：在当下的交易制度和微结构现实里，拿家用电脑在 A 股搞“个人 AI 量化”，本身就是个伪命题。开源圈里但凡打着“个人 A 股 AI 量化”旗号卖梦想、收会员、晒翻倍曲线的项目，十个里头九个半都在拿未来函数糊弄人，剩下半个是在高摩擦泥潭里自我感动。

这不是情绪上头，是任何认真跑过点时回测和风控的人都会撞上的几堵硬墙：

1. **`T+1` 直接焊死了你的逃生门**  
   量化风控的底线是“错了立刻砍”。美股和加密衍生品都是 `T+0` 双向市场，信号失效或打到止损线，1 秒内平仓走人。A 股的 `T+1` 意味着你上午买完，十分钟后逻辑崩了，**物理上你压根卖不出去**，只能干瞪眼看着账面一路滑坡、硬吃隔夜跳空。连止损的物理权利都被剥夺了，再精密的风险模型都是白扯。
2. **涨跌停板是人工制造的流动性黑洞**  
   平时风平浪静看不出来，真遇上黑天鹅封死一字跌停，前面排着几十万手封单，你的止损单成交概率就是 `0%`。连续几个一字板吃下来，一切基于连续价格假设的 VaR 和最大回撤控制当场报废。
3. **没有对称做空，市场中性策略直接判死刑**  
   纯数学 CTA 和横截面因子最迷人的地方，是做多最强的同时做空最弱的，剥掉大盘贝塔，不管牛熊都有饭吃。在 A 股，普通人根本拿不到稳定便宜的融券券源，转融通和做空机制更是随时可能因为政策窗口期一纸叫停。手脚被绑住一只，量化就退化成了看天吃饭的纯多头赌大盘。
4. **封闭柜台 + 窗口指导 + 托管机房的降维打击**  
   个人程序化被死死关在高资金门槛和券商封闭客户端（QMT / Ptrade 等 Windows 绑死环境）里，撤单频率稍高就吃监管警告，规则说变就变，根本容不下自由的开源跨平台终端。更现实的是，A 股短线定价常年被小作文、游资打板、大股东减持抽血，以及百亿量化私募的**交易所托管机房 + FPGA + 逐笔 Level-2 微秒队列**把持。拿一台家用电脑跑本地大模型轮询去冲这种场子，速度慢几个数量级，做空没工具，止损被 `T+1` 锁死，跟拎着木棍冲装甲师没什么区别。
5. **至于港股**  
   买卖双边刚性印花税加上各种征费和整手门槛，除了几十只头牌大票，其余全是流动性荒漠。双边税费一扣，绝大多数中高频和波段策略的长期数学期望直接变负。

所以，与其在一个结构性对你极其不友好的池子里浪费生命，PrismQuant 选择把每一行代码和每一瓦算力，全部投入真正对个人开发者开放 API、允许 `T+0` 双向自由止损的全球市场：**美股、7×24 加密衍生品，以及链上预测市场**。

---

## ⚡ 5 秒零密钥体验

不用注册券商，也不用填任何 API Key。克隆下来跑一行命令，2 秒内直接验证 PrismQuant 的数学算子、防前视守卫和微结构撮合底座（也可以直接打开带内联图表的 Notebook [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)）：

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

---

## 🗂️ 数据 onboarding（30 秒让 Lumen OS 有数据）

Lumen OS 的五个实验室默认读取本机 DuckDB 富数据仓；**新装环境数据仓为空**，先跑下面任一命令即可：

```bash
# A. 零网络：写入确定性演示数据（合成行情，仅用于体验/联调，禁止作为实盘依据）
pquant data init --demo --market all

# B. 有网络：从统一行情源同步真实富微观 K 线（默认 12 标的 × 1000 根）
pquant data sync --market crypto --interval 15m --limit 1000

# C. 查看数据仓覆盖（标的 / 根数 / 时间跨度 / L1-L3 评级 / 来源）
pquant data status
```

- 数据写入 `.runtime/quant_system/research_os/market_warehouse.duckdb`，可用 `--db` 指定其它路径。
- `data init --demo` 只写合成数据（`source=offline_deterministic_benchmark`），重复执行会替换旧演示行、不会膨胀。
- **保护已有真实数据**：若某标的已有真实行情，`init --demo` 默认跳过；确需覆盖用 `--force`。
- 网络不可达时 `data sync` 逐标的硬截止（20s）并返回清晰错误，不会挂死 CLI。

---

## 快速开始与命令行速查

> 📋 **三语纯文本命令行速查手册（直接用记事本打开复制即用）**：  
> [简体中文 (`docs/commands/COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`docs/commands/COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt) · [English (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt)

### 本地部署（推荐 Python ≥ 3.11）

```bash
git clone https://github.com/your-org/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install --upgrade pip && pip install -e .
# 可选：CPU 加速包（numba HMM 内核；3k 根回测 9.7s → 1.6s，纯本机零 API 成本）
# pip install -e ".[accel-cpu]"

# 0. 数据 onboarding（新装环境数据仓为空）：注入演示数据，或同步真实行情
pquant data init --demo --market all          # 或: pquant data sync --market crypto --limit 1000
pquant data status

# 1. 一键同时拉起 Web 看板 (8770) 与模拟盘引擎
pquant up --port 8770

# 1b. 查看 / 体面停止 pquant up 拉起的服务（状态与日志见 .runtime/quant_system/）
pquant service status
pquant service logs --name dashboard --tail 80
pquant service stop

# 1c. 实盘上线门禁（默认 paper；需 30 天纸交易 soak + 密钥/风控/对账/kill-switch 演练全部通过）
pquant soak status                             # 查看累计纸交易证据
pquant go-live check                           # 上线前门禁；退出码 0=通过

# 2. 双市场多标签页独立访问（互不串台）
#    美股工作区：http://127.0.0.1:8770/?venue=schwab
#    币安工作区：http://127.0.0.1:8770/?venue=binance

# 3. 单独启动纯数学 CTA 美股模拟盘 / 7×24 加密 CTA × Alpha-X v2 模拟盘（$0 免密钥）
pquant paper --strategy pure_math_cta
pquant crypto-paper

# 4. 归档旧账本，以 $10,000 干净重启模拟盘
pquant reset-paper

# 5. 启动原生 MCP Server / 开发者 REPL / 上线前只读体检
pquant mcp
pquant console --lang zh-CN
pquant health
```

<details>
<summary><strong>⚡ 展开查看：Windows 开机自启任务 · 快捷脚本 · Makefile · Docker · 安全金库与运维命令</strong></summary>

#### Windows 开机后台自启（PowerShell 模板）
仓库提供 `scripts/autostart_up.ps1` 启动脚本模板（自动从脚本位置推导安装目录）。如需开机自启，请自行以管理员权限注册计划任务（仓库不随包写入系统计划任务）：
```powershell
# 注册示例：按你的实际安装路径调整 -File 参数
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$PWD\scripts\autostart_up.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $action -Trigger $trigger -Description "PrismQuant dashboard + paper engine"
Get-ScheduledTask -TaskName "PrismQuant-AutoStart"      # 查看状态
Start-ScheduledTask -TaskName "PrismQuant-AutoStart"    # 立即拉起
Stop-ScheduledTask -TaskName "PrismQuant-AutoStart"     # 停止
```

#### Windows 一键批处理（`scripts/windows/`）
- `scripts/windows/start_dashboard.bat` — 启动 Web 监控看板
- `scripts/windows/start_crypto_paper.bat` — 启动加密 `Pure-Math CTA × Alpha-X` 模拟盘
- `scripts/windows/health_check.bat` — 100% 只读体检
- `scripts/windows/emergency_kill.bat` — 紧急一键熔断 (`KILL_SWITCH`)

#### Linux / macOS (`Makefile`)
```bash
chmod +x scripts/prismquant.sh
make setup          # 创建 .venv 并安装可编辑包与测试依赖
make dashboard      # 启动 127.0.0.1:8770 看板
make paper          # 启动美股模拟盘
make crypto         # 启动 7×24 加密模拟盘
make bench          # 运行双自研内核基准
make test           # 运行完整 pytest 回归测试
```

#### Docker Compose
```bash
docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### 安全金库、AI Agent、插件与测速常用命令
```bash
pquant vault --action status         # 查看 PrismVault 状态（含永久解封标识与 HMAC 校验）
pquant vault --action seal           # 立即封存金库、清零内存密钥并强制降级模拟盘
pquant kill && pquant resume         # 激活 / 解除全局 KILL_SWITCH
pquant agent init --client all       # 一键导出 7 大 AI Agent 客户端 MCP 配置与 SKILL.md
pquant plugin list                   # 查看微内核 Harness 插件列表
pquant plugin audit                  # 插件权限审计：信任层级 / 声明权限 / 未声明权限
pquant plugin sandbox --path plugins/example_volatility_guard --method health  # 独立子进程沙箱加载插件（权限必须 ⊆ plugin.json 声明）
pquant compute status                # 查看 CPU/GPU 算力配额与 Ollama 显存护栏
pquant net bench --venue all         # 实测各交易所 RTT 与同机房选址建议
pquant channel-doctor                # 渠道连通性自检：直连/代理分路探测并给出判定（--json 可机读）
pquant release-audit                 # 发布前脱敏审计：扫描专有数据/训练记录/模型指纹/密钥混入
pquant validate-paper                # 校验 90 日历天 / 60 交易日模拟盘验收标准
```

#### 渠道自检与按域名代理分流（可选）

```bash
pquant channel-doctor                           # 嘉信 / 币安 / Yahoo / Bybit / OKX 逐条探测
pquant channel-doctor --host api.binance.com:443 --json
```

当网络环境做不到“全直连”时（例如嘉信可直连、币安被墙、Yahoo 直连 403），可用规则按域名分流，规则二选一：

- 环境变量：`$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"`
- 规则文件 `.runtime/proxy_rules.json`：`{"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}`

`direct` 表示强制直连，`proxy` 表示走当前系统/设置中的代理；规则为空时行为与旧版完全一致（自动读取系统代理，不改变默认路径）。

</details>

---

## 成熟度透明披露

- **已经可以放心用来研究和跑模拟盘的部分**：PIT 样本外防越界数据加载器、H1–H35 证伪账本、**Lumen OS** 五大研究模块与本地 DuckDB L2/L3 富数据仓、**纯数学 CTA × Alpha-X v2** 双市场模拟盘与组合目标波动率自适应杠杆、三语双主题分区看板、多标签独立交易终端、PrismVault 零信任金库、原生 MCP Server + 7 大客户端技能包、插件 Harness、完整 Pytest 回归套件、发布前脱敏审计（`pquant release-audit`）与渠道连通性自检（`pquant channel-doctor`）。
- **涉及真钱的实盘通道（Experimental）**：所有自动实盘执行路径默认物理关闭。在往任何交易所或券商打真钱之前，请至少在纸面模拟盘里连续前向跑满 **30–90 天**，亲眼核对过真实滑点、手续费和回撤曲线再做决定。实盘硬上限、弹窗二次手输标的确认、强平安全距与 API 提币权限拦截默认全部开启。
- **已知未完成项（v0.11.0 如实披露）**：① 新接入的加密交易所中，**仅 Binance/Bybit/OKX 主链路经过实盘对抗验证**；Bitget 报单通道接近可用，但其实盘解锁因无法远程核验提币权限而默认阻断（当前仅纸交易 / 只读）；Gate.io / KuCoin 的实盘建仓已主动禁用（尚未实现交易所侧止损单，避免裸仓）；Hyperliquid 仅只读、Alpaca/Tradier 仅客户端层。② Binance 私有用户数据流（listenKey/userDataStream）**只读传输已实现但默认关闭**（`crypto_private_ws_enabled: true` 开启，快照过期自动回退 REST；只读、不下单），其他交易所的私有 WS 尚未接入；**周期性交易所-本地持仓对账已实现**（默认关闭，配置 `crypto_reconcile_enabled: true` 开启，默认每 30s 一次，严重漂移自动触发 KILL_SWITCH，只告警不下单），私有 WS 成交推送为后续版本。③ `deploy/cloud-executor/` 是部署模板，云端执行守护进程未随包发布，默认关闭。④ Research OS 在无真实 DuckDB 富数据仓时会回退到**合成演示数据**，此时不晋级冠军、不出实盘提案；PrismChronos 的“样本外消融”是**固定种子的合成行情压力测试**，不是真实历史 OOS。⑤ 工作目录 `.prismquant/plugins/` 的用户插件默认不自动执行，需设置 `PRISMQUANT_TRUST_USER_PLUGINS=1` 显式授权。

---

## 工程文档索引

- [系统架构白皮书 (`ARCHITECTURE.md`)](ARCHITECTURE.md)
- [四层工业量化蓝图 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [安全模型与 PrismVault (`SECURITY.md`)](SECURITY.md) · [发布签名与校验 (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md)
- [前端可维护性说明 (`docs/FRONTEND.md`)](docs/FRONTEND.md) · [只读审计脚本 (`scripts/frontend_audit.py`)](scripts/frontend_audit.py) · [扩展性基准 (`scripts/scalability_bench.py`)](scripts/scalability_bench.py)
- [宣称与证据对照表 (`docs/CLAIMS.md`)](docs/CLAIMS.md) — 所有性能/安全/研究数字如何复现、边界在哪
- [执行真实性模型 (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) — 队列感知撮合建模了什么、没建模什么
- [插件沙箱与权限门禁 (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [插件权限模型 (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [模块分层契约 (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md) · [实盘上线 Runbook (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [命令行与使用手册 (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md) · [实盘风控铁律 (`docs/LIVE_TRADING_MANUAL.md`)](docs/LIVE_TRADING_MANUAL.md) · [三语命令速查 (`docs/commands/`)](docs/commands/COMMANDS_ZH_CN.txt)
- [H1–H35 证伪档案 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [机读账本 (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [贡献指南 (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 协议 (`LICENSE`)](LICENSE)

---

## 免责声明

本项目仅用于**量化研究、点时历史回测与个人工程学习**，不构成任何投资建议、收益承诺或金融产品买卖邀约。历史回测、压力推演与模拟盘表现均不代表未来实盘结果；股票、期权、杠杆加密合约与预测市场均存在本金大幅亏损甚至归零的风险。本仓库只开源系统架构与纯数学框架骨架，不包含任何私有实盘参数指纹或盈利保证。使用本软件进行任何实盘或 API 操作所产生的全部风险与法律责任均由使用者自行承担。详见 [`LICENSE`](LICENSE)。

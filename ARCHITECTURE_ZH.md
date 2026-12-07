# PrismQuant Architecture Whitepaper / 系统架构白皮书

> [English](ARCHITECTURE.md) · **简体中文**
>
> **PrismQuant v0.11.0 · Lumen OS 1.0 · Dual-Domain Physical Isolation · Dual Self-Developed Kernels · 10D Experimental Mathematical Manifold · Counterfactual Self-Evolution**  
> **PrismQuant v0.11.0 · Lumen OS 1.0 · 双顶级域物理隔离 · 双自研量化内核 · 十维实验数学流形 · 反事实三核自进化体系**

---

## 1. Executive Overview（架构总览）

**PrismQuant（当前版本 `v0.11.0` · 搭载 Lumen OS 1.0 工作台）**采用**本地优先（Local-First）**与**双顶级域物理隔离（Dual-Domain Physical Isolation）**架构，将 **传统金融（TradFi：美股、ETF、OPRA 期权、SEC 另类数据）** 与 **加密货币（Crypto：现货、U 本位永续合约、7×24 全天候微结构执行）** 以及 **预测市场（Prediction：Polymarket）** 在数据路径、账本状态、自研内核与风控闸门层面彻底解耦。

在软件栈层面，**Lumen OS 1.0** 是 PrismQuant v0.11.0 的统一研究与控制操作面，涵盖 5 模块研究工作台（本地 DuckDB L2/L3 富微观数据仓、Point-in-Time 防未来泄漏闸门、安全 AST 因子工坊、严格因果 4-State HMM 与硬锁 80/20 OOS/Walk-Forward）、Pure-Math CTA × Alpha-X v3 主执行链、8 语种零刷新本地化 Web/CLI 控制台以及 PrismVault 零信任密钥金库与原生 STDIO MCP 接口。

---

## 2. Dual-Domain & Dual-Kernel Architecture（双顶级域物理隔离与双自研内核架构图）

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph UI["Control Plane & Security Boundary (127.0.0.1:8770)"]
        CLI["pquant CLI & Trilingual REPL<br/>(quant_system/__main__.py, cli_console.py)"]
        DASH["Modular DashboardServer + 5-Tab Web Console<br/>Host/Origin/CSRF/CSP Guard<br/>(dashboard/server.py + status_builder + routes_*)"]
        VAULT["Cross-Platform Secret Vault & PrismVault<br/>Windows DPAPI (AQS1) · POSIX AES-256-GCM (PQS2 / PQV2)<br/>(secrets_store.py, security/sovereign_vault.py)"]
    end

    subgraph MATH["1.0 10D Mathematical Manifold & Self-Evolution Engine (quant_system/experimental/)"]
        GA["Group A · Geometry & Contagion<br/>rough_signature · wasserstein_manifold<br/>hawkes_contagion · tda_homology"]
        GB["Group B · Spectral & Robust Opt<br/>koopman_dmd · kalman_state_space<br/>entropic_wdro · rmt_fisher_rao"]
        GC["Group C · 3-Core Self-Evolution<br/>SE-SymEvo (self_evolving_sym)<br/>FACI-AdaHedge (conformal_eah)<br/>CSEvo (csevo_meta_ledger)"]
        V5["Frontier Lab 1.0 & AI Gate<br/>OPRA Dealer GEX & Breeden-Litzenberger RND<br/>Adversarial IC Debate (Bull/Bear/CRO)<br/>8-Gateway LLM Risk Filter"]
    end

    subgraph DOMAINS["Dual-Domain Physical Isolation & Dual Self-Developed Kernels"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (US Equities / Options / SEC)"]
            T_KERN["PrismFlow-TradFi Kernel (quant_system/tradfi_kernel/)<br/>ast_engine.py: (T,N) Tensor AST · PitGate · DAG Cache<br/>manifold_allocator.py: SpectralManifoldAllocator (RMT MP)<br/>strategy_manifest.py: TradFiStrategyManifest · PrismFlowKernel"]
            T_DATA["Research & PIT Layer:<br/>research/pit_factors/ · quant_system/strategy/<br/>quant_system/backtest/ · options/ · altdata/"]
            T_RISK["TradFi Gate & Live Lock:<br/>quant_system/risk/gate.py (check_order)<br/>check_live_gate (90d/60td, <=$100, 1.0x)"]
            T_VENUE["Venues: Charles Schwab OAuth · IBKR Gateway"]
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 Spot / USD-M Perps)"]
            C_KERN["PrismPulse-Crypto Kernel (quant_system/prism_core/pulse_kernel/)<br/>microstructure_book.py: ContKukanovStoikovOFI · RollingVPINTracker<br/>HawkesCascadeEstimator · MicrostructureReflexShield<br/>queue_sim_engine.py: QueueAwarePerpSimulator<br/>reflex_orchestrator.py: PrismPulseOrchestrator · CryptoStrategyManifest"]
            C_CORE["Realtime & Alpha-X Core (quant_system/prism_core/)<br/>RFC 6455 TLS WS (ws_stream.py) · OmniExchangeAdapter<br/>ConvexityExecutionFSM · FuturesPaperBroker"]
            C_RISK["7-Lock Perpetual Risk Guard:<br/>FuturesRiskGuard (futures_risk_guard.py)<br/>ISOLATED · 3x/10x Sandbox (Opt-in <=125x) · STOP_MARKET · 2.2x Liq Buffer"]
            C_VENUE["Venues: Binance · Bybit V5 · OKX V5"]
            C_CORE --> C_KERN --> C_RISK --> C_VENUE
        end
    end

    subgraph RUNTIME["Physical Runtime Ledger Isolation (.runtime/quant_system/)"]
        RT_T[".runtime/quant_system/tradfi/<venue>/"]
        RT_C[".runtime/quant_system/crypto/<venue>/"]
        RT_P[".runtime/quant_system/prediction/ (Polymarket)"]
        KS[".runtime/quant_system/KILL_SWITCH"]
    end

    CLI --> DOMAINS
    DASH --> DOMAINS
    VAULT --> DOMAINS
    MATH --> T_KERN
    MATH --> C_CORE
    TRADFI --> RT_T
    CRYPTO --> RT_C
    KS -.->|"Fail-Closed Circuit Breaker"| T_RISK
    KS -.->|"Fail-Closed Circuit Breaker"| C_RISK
```

### 2.2 ASCII Dual-Track Isolation Blueprint

```text
+---------------------------------------------------------------------------------------------------+
|                        PrismQuant Control Plane (Loopback 127.0.0.1:8770)                         |
| [pquant CLI / REPL] <-> [DashboardServer: Host/Origin/CSRF] <-> [Secrets: DPAPI AQS1 / POSIX PQS1]|
+-------------------------------------------------+-------------------------------------------------+
                                                  |
          +---------------------------------------+---------------------------------------+
          |                                                                               |
          v                                                                               v
+---------------------------------------------------+   +---------------------------------------------------+
|          DOMAIN A: TradFi (US Equities/Opt)       |   |          DOMAIN B: Crypto (7x24 Spot/Perps)       |
|---------------------------------------------------|   |---------------------------------------------------|
| Kernel: PrismFlow-TradFi (tradfi_kernel/)         |   | Kernel: PrismPulse-Crypto (prism_core/pulse_kernel|
|  - Zero-dep (T,N) Tensor AST + DAG Subexpr Cache  |   |  - ContKukanovStoikovOFI + RollingVPINTracker     |
|  - Causal Operator Set + PitGate(lag>=1) Guard    |   |  - HawkesCascadeEstimator + ReflexShield          |
|  - Auto-inferred required_lookback                |   |  - QueueAwarePerpSimulator (Queue Position Fill)  |
|  - SpectralManifoldAllocator (RMT MP Denoiser)    |   |  - PrismPulseOrchestrator (Alpha-X / Carry Budget)|
|  - Unified TradFiStrategyManifest + PrismFlowKernel|  |  - Zero-Dep Pure-Python RFC 6455 TLS 1s WebSocket |
|  - Backed by research/pit_factors/ & options/     |   |  - ConvexityExecutionFSM + FuturesPaperBroker     |
|---------------------------------------------------|   |---------------------------------------------------|
| Risk Guard: quant_system/risk/gate.py             |   | Risk Guard: FuturesRiskGuard (7 Hard Locks)       |
| Live Gate : 90d/60td + <=$100 + Interactive Phrase|   |  ISOLATED | 3x/10x-125x | STOP_MARKET | 2.2x Liq  |
| Venues    : Charles Schwab | IBKR Client Portal   |   | Venues    : Binance | Bybit V5 | OKX V5           |
| Storage   : .runtime/quant_system/tradfi/<venue>/ |   | Storage   : .runtime/quant_system/crypto/<venue>/ |
+---------------------------------------------------+   +---------------------------------------------------+
          ^                                                                               ^
          +---------------------------------------+---------------------------------------+
                                                  |
+---------------------------------------------------------------------------------------------------+
|             1.0 Experimental Math Suite & 3-Core Self-Evolution (experimental/)                     |
|  [10D Manifold] Rough Sig · Sliced-W2 · Hawkes · TDA H0/H1 · Koopman DMD · Student-t Kalman       |
|                 Ledoit-Wolf Entropic WDRO · RMT Fisher-Rao · Dealer GEX & Breeden-Litzenberger RND|
|  [投委会 & 自进化] Bull/Bear/CRO Bayesian+Shannon Debate · SE-SymEvo · FACI-AdaHedge · CSEvo      |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. Deep-Dive: Dual Self-Developed Kernel Breakthroughs（双自研底层内核技术突破）

### 3.1 `PrismFlow-TradFi` (`quant_system/tradfi_kernel/` vs. Microsoft Qlib)

在传统开源量化框架（如 Microsoft Qlib）中，因子表达与回测往往受限于：
1. **重度离线二进制格式绑定**：必须先将行情/基本面编译为私有 `.bin` 列存并依赖固定日历映射，难以与实时券商快照（Schwab / IBKR）及 SEC EDGAR 点时（PIT）动态流无缝统一；
2. **前视偏差隐式风险**：算子窗口、截面标准化与标签对齐若由脚本手工编写，极易在滚动窗口或合并财报 `filing_date` 时引入微弱前视泄漏；
3. **缺少内生谱流形与自进化闭环**：传统框架仅提供静态预测模型训练，缺乏与 RMT 谱去噪、分布鲁棒优化（WDRO）和反事实影子账本（CSEvo）的原生耦合。

**`PrismFlow-TradFi` (`quant_system/tradfi_kernel/`) 的四大核心突破**：
1. **零重依赖 `(T, N)` 张量 AST 表达式引擎（`ast_engine.py`）**：
   - 直接基于 NumPy 稠密 `(T, N)`（时间步 × 资产截面）矩阵构建 `PanelTensorContext`（由 `bars_dict_to_panel()` 无缝将多标的 `Bar` 序列对齐为 `$open/$high/$low/$close/$volume` 张量）；
   - `compile_expression()` 将公式字符串解析为不可变 AST 节点树（`ConstNode`, `FieldNode`, `UnaryOpNode`, `BinOpNode`, `OperatorNode`），内置 `Ref`, `Delta`, `Ret`, `Mean`, `Std`, `EMA`, `WilderRSI`, `TsMax`, `TsMin`, `Slope`, `RollingCorr`, `KaufmanER`, `CSRank`, `CSZScore`, `CSDemean`, `Winsorize` 与 `PitGate` 17 类向量化算子，彻底摆脱私有 `.bin` 文件束缚。
2. **无前视因果算子集、`PitGate(lag >= 1)` 显式滞后守卫 & 自动预热期推导**：
   - 全部 17 类内置算子仅允许向后回看（无负滞后算子）；`PitGate(expr, lag_bars=1)` 在编译期（`min_values=(1,)`）与运行期（`_op_pit_gate`）双层拒绝 `lag_bars < 1`，并由 `OperatorSpec.lookback_fn` 递归计算整棵表达式树的 **`required_lookback`**；
   - `PrismFlowKernel._compile_and_score_panel()` 自动选取所有因子的最大 `required_lookback` 与 `vol_lookback` 作为严格预热屏蔽边界，拦截预热期未满与显式零滞后引入的前视污染。
3. **DAG 规范键（`canonical_key`）子表达式缓存**：
   - `PanelTensorContext.eval_node()` 基于每个 AST 节点的 `canonical_key()` 在单次求值会话中缓存共享子表达式张量，自动消除多因子组合中公共子表达式（如共用的 `Ret($close, 1)`、`CSZScore(...)`）的重复矩阵计算。
4. **RMT Marchenko-Pastur 谱去噪分配器与统一 `TradFiStrategyManifest`**：
   - `SpectralManifoldAllocator`（`manifold_allocator.py`）对 `(W, N)` 收益窗口执行严格保迹（Trace-Preserving）的 **Marchenko-Pastur 随机矩阵特征值去噪**（将满足 $\lambda \le \lambda_+ = (1 + \sqrt{N/W_{\text{eff}}})^2$ 的噪声特征值压缩为其均值，配合凸正定收缩与对角降级兜底），结合 `turnover_penalty` 换手惩罚生成平滑目标权重；
   - `TradFiStrategyManifest` 与 `PrismFlowKernel`（`strategy_manifest.py`，内置 `prismflow_qvm_momentum` 与 `prismflow_lowvol_efficiency`，并已注册进在线策略库 `prismflow_ast_rmt`）使用**同一份 Manifest 契约**同时驱动 `run_vectorized_backtest()`（含真实双边换手成本 `cost_bps` 与 Rank IC 统计）和 `evaluate_live_targets()` 在线调仓，实现研究与实盘“零代码翻译”闭环。
5. **V2 符号因子遗传进化与 DSR 抗过拟合门禁（`symbolic_evolver.py`）**：
   - 扩展 `DecayLinear(x, w)` 与横截面正交残差中性化 `CSNeutralize(x, g)` 算子；
   - `SymbolicAlphaEvolver` 通过语法安全 AST 遗传算子（窗口扰动、同元算子替换、中性化交叉）在严格 Purged 训练/隔离/样本外切分下自动进化挖掘因子，结合 Bailey & López de Prado **Deflated Sharpe Ratio (`DSR`)** 惩罚多重挖掘偏差，并在看板「PrismFlow 因子进化」工作台（`POST /api/tradfi/kernel/evolve`）提供交互式挖掘与实时配权。

### 3.2 `PrismPulse-Crypto` (`quant_system/prism_core/pulse_kernel/` vs. QuantDinger / OHLCV Frameworks)

传统加密开源框架（如基于 CCXT + K 线轮询的 QuantDinger 或通用 OHLCV 回测器）存在三大致命缺陷：
1. **限价单触价假成交幻觉（OHLCV Touch-Fill Illusion）**：仅凭 K 线 High/Low 穿越即判定限价单 100% 成交，忽略了盘口挂单队列排位（Queue Position）、撤单竞争与吃单冲击成本，导致高频/做市策略回测夏普虚高；
2. **微结构毒性流盲区**：在清算级联或大单扫盘（Toxic Flow）发生时盲目挂 Maker 逆势接针，沦为知情交易者的逆向选择牺牲品；
3. **重型异步依赖膨胀与时钟漂移**：强依赖重量级外部异步库或忽略交易所服务器时间偏移（导致 `-1021` / `10002` / `50102` 签名拒单）。

**`PrismPulse-Crypto` (`quant_system/prism_core/pulse_kernel/` + `prism_core/`) 的五大技术突破**：
1. **微结构订单簿失衡 + VPIN 毒性流 + Hawkes 清算级联护盾（`microstructure_book.py`）**：
   - **`ContKukanovStoikovOFI`**：基于 L1 盘口切片（`OrderBookTopSnapshot`）严格按 Cont-Kukanov-Stoikov 规则计算价位变迁驱动的买/卖单边流增量与滚动 $z$-score（`ofi_zscore`）；
   - **`RollingVPINTracker`**：按等成交额分桶（`bucket_notional_usd`，默认 `$50,000` × `20` 桶）实时追踪成交量同步知情交易概率 `vpin_toxicity` 与净买卖失衡 `signed_imbalance`；
   - **`HawkesCascadeEstimator`**：连续时间指数衰变自激 Hawkes 强度估计器 $\lambda(t) = \mu + \sum \alpha e^{-\beta(t-t_i)}$，监测强平/大单脉冲级联密度；
   - **`MicrostructureReflexShield`**：融合 OFI、VPIN、Hawkes 强度与实时点差动态输出 `MicrostructureDiagnostics`（区分 `TOXIC_CASCADE` / `TOXIC_FLOW` / `ILLIQUID_SPREAD` / `BULLISH_OFI` / `BEARISH_OFI` / `BALANCED`），触发 `shield_active` 时自动外扩 Maker 挂单安全偏移 `recommended_maker_offset_bps`。
2. **队列排位感知撮合器 `QueueAwarePerpSimulator`（`queue_sim_engine.py`）**：
   - 追踪每笔静息限价单（`RestingMakerOrder`）的 `queue_ahead_usd` 前排队列深度，仅当实际主动成交量穿过 `limit_price` 且优先消耗完前排队列（`_consume_queue_and_fill()`）后才按真实剩余流比例成交，并计入逆向选择滑点惩罚 `adverse_selection_bps`，彻底终结“触价即 100% 成交”的 OHLCV 假象；
   - 内置分档维持保证金率阶梯 `get_tiered_mmr()` 逐仓强平价计算（`compute_tiered_isolated_liq_price()`）及扣除双边点差与 Maker 费率的资金费率套利净年化拆解（`estimate_funding_carry_apr()`）。
3. **Alpha-X / Funding Carry 全天候动态风险预算编排器（`reflex_orchestrator.py`）**：
   - `PrismPulseOrchestrator` 依据 `CryptoStrategyManifest` 结合实时 `MicrostructureDiagnostics`、15m Kaufman 效率比 `ker_15m`、年化资金费率 `annualized_funding_pct` 与当前回撤比例 `current_dd_pct`，动态输出 `PulseAllocationPlan`（在方向性动量仓位 `directional_budget_pct` 与 Delta 中性资金费率套利 `carry_budget_pct` 之间无缝切换，危机下自动切换 `PAUSE_SHIELD` / `CANCEL_MAKERS_ONLY`）。
4. **零依赖纯 Python RFC 6455 TLS 1s WebSocket（`quant_system/prism_core/realtime/ws_stream.py`）**：
   - 纯标准库 `socket` + `ssl` + `struct` 实现 RFC 6455 帧加掩码/解析、Ping/Pong 保活与时钟漂移校准，亚秒级刷新 Binance / Bybit / OKX `LiveMicroTick` 盘口与 15 秒主动成交 CVD。
5. **Alpha-X 四体制凸性执行与合约模拟账本（`prism_core/alpha_x/` & `crypto_derivs/`）**：
   - `route_regime_signal()` 划分 `SQUEEZE_BREAKOUT`、`LIQUIDATION_REVERSION`、`FUNDING_REVERSAL` 与 `CHOP_NO_TRADE`（震荡或点差超限强制空仓），联动 `ConvexityExecutionFSM` 与 `FuturesPaperBroker` 执行逐仓撮合。
6. **V2 跨三所实时费率套利矩阵与 Almgren-Chriss 最优冲击拆单（`cross_exchange_arb.py` & `almgren_chriss_exec.py`）**：
   - `CrossExchangeOmniArbEngine` 并发拉取 Binance / Bybit / OKX 实时资金费率与标记价，扣除双边手续费与点差摩擦后输出 Delta-Neutral 跨所配对净年化 `net_apr_pct` 与回本周期 `breakeven_hours`；
   - `AlmgrenChrissExecutionPlanner` 结合盘口量加权 **Micro-Price** 与双曲正弦轨迹 $\sinh(\kappa(T-t_k))/\sinh(\kappa T)$ 最小化大单执行冲击，并通过看板「PrismPulse 跨三所套利与微结构拆单台」（`POST /api/crypto/kernel/arb-scan`）实时交互展示。

---

## 4. 10D Experimental Math Suite & 3-Core Self-Evolution 1.0（十维实验数学套件与三核自进化引擎 1.0）

位于 `quant_system/experimental/` 的实验数学引擎在严格因果约束（`as_of <= t`）下协同运行：

### 4.1 十维实验数学流形模块（10D Experimental Mathematical Manifold）

| 分组 | 模块文件 | 核心数学机制 | 量化风控/信号作用 |
| --- | --- | --- | --- |
| **Group A.1** | `rough_signature.py` | 粗糙路径三阶签名、Rough Hurst 估计 & 厄米特 Lévy-Area 复矩阵领滞网络 | 度量价格路径粗糙度与跨标的动态领先-滞后传导冲量 |
| **Group A.2** | `wasserstein_manifold.py` | Sliced-Wasserstein-2 测地距离（$W_2$ 分布漂移） | 检测收益分布体制切换与尾部结构脆弱性 |
| **Group A.3** | `hawkes_contagion.py` | 三核指数自激 Hawkes 过程（$\beta=(0.40, 0.12, 0.04)$，因果 MM/EM 拟合） | 实时估算内生传染分支比 $\eta(t) \in [0, 0.96]$ 与敏感度 $\chi(t)$，超阈值自动降仓 |
| **Group A.4** | `tda_homology.py` | 拓扑数据分析 Vietoris-Rips $H_0 / H_1$ 持续同调（Persistence Diagram） | 识别高维资产相关网络拓扑撕裂与环状结构突变 |
| **Group B.1** | `koopman_dmd.py` | 奇异值分解 Koopman 动力系统谱模态分解（DMD） | 提取线性化系统主模态特征值、增长率与振荡周期 |
| **Group B.2** | `kalman_state_space.py` | 4 维 Joseph 形式 Student-$t$ 鲁棒卡尔曼状态空间滤波 | 抑制厚尾异常脉冲对趋势/速度/加速度状态估计的污染 |
| **Group B.3** | `entropic_wdro.py` | Ledoit-Wolf 收缩相关矩阵 + 熵正则 Wasserstein 分布鲁棒镜面下降 | 在分布模糊球半径约束下求解最坏分布期望收益最优权重 |
| **Lab 1.0 · 1** | `rmt_fisher_rao.py` | Marchenko-Pastur 随机矩阵特征值去噪 + SPD 黎曼 Fisher-Rao 测地距离 | 剥离采样噪声特征根并量化协方差流形跃迁距离 |
| **Lab 1.0 · 2** | `dealer_gex_rnd.py` | OPRA 期权做市商净 Gamma 敞口（GEX）& Breeden-Litzenberger RND | 提取 Zero-Gamma 翻转价、Call/Put 磁吸墙及 30D 左尾崩盘隐含概率 $P_Q(S_T \le 0.90 S_0)$ |
| **Lab 1.0 · 3** | `adversarial_ic_debate.py` | 红蓝对抗投委会（Bull Researcher vs Bear Short-Seller vs CRO） | 对数几率空间 Bayesian 融合 + Shannon 不一致熵 $H(q) \in [0,1]$ 动态定容或 `VETO` |

> 此外，`black_swan_sandbox.py` 提供历史危机情景压力测试沙盒，`leverage_ruin_audit.py` 提供高杠杆爆仓概率蒙特卡洛审计，`overfitting_audit.py` 提供多重检验抗过拟合审计。

### 4.2 三核自进化引擎（Group C: 3-Core Self-Evolving Engines）

1. **`SE-SymEvo` (`quant_system/experimental/self_evolving_sym.py`)**：
   - 基于符号遗传编程（GP）构建候选阿尔法基因表达式；
   - 引入 **影子育苗隔离舱（Shadow Probationary Nursery）**：所有新变异基因先在隔离舱接受严格样本外检验，只有同时跨越最低样本外 $t$-stat 阈值（默认 $\ge 1.6$）与最少无重叠结算步数门槛后，方可晋升至活跃基因池，严防过拟合基因直接污染实盘决策。
2. **`FACI-AdaHedge` (`quant_system/experimental/conformal_eah.py`)**：
   - 结合 Purged-Embargo 交叉验证隔离与自适应学习率在线博弈（AdaHedge）及全自适应保形推理（FACI），为不同子模型专家动态分配对冲权重并提供有限样本覆盖率保障的误差区间下界（LCB）。
3. **`CSEvo` (`quant_system/experimental/csevo_meta_ledger.py`)**：
   - 维护**三轨反事实平行影子账本**（规则基线轨道 `Track A`、拓扑鲁棒 WDRO 轨道 `Track B`、十维流形符号自进化轨道 `Track C`），按真实扣除滑点、手续费与模拟利息后的净值序列进行贝叶斯后验赛马权重分配，确保进化方向永远以净履约现实为唯一裁判。

---

## 5. Physical Runtime Isolation, Dual-Confirmation & 7-Lock Risk Guardrails（物理分轨与安全熔断体系）

### 5.1 物理分轨存储布局 (`quant_system/paths.py`)

所有运行态数据集中于 `.runtime/quant_system/`（完全被 `.gitignore` 与 `.dockerignore` 隔离），按业务域与交易所/券商物理隔离，杜绝跨赛道账本污染：

```text
.runtime/quant_system/
├── KILL_SWITCH                      # 全局紧急停止熔断旗标文件（存在即禁止一切新开仓）
├── user_config.json                 # 运行期配置中心（原子写 + FileLock）
├── tradfi/<venue>/                  # TradFi 物理域隔离目录 (schwab / ibkr)
│   └── ...
├── crypto/<venue>/                  # Crypto 物理域隔离目录 (binance / bybit / okx)
│   ├── scan_<pool_mode>.json        # 扫描矩阵快照 (crypto_major / tradfi_perps / binance_alpha)
│   ├── futures_paper_ledger.json    # U 本位合约逐仓模拟账本
│   ├── alpha_x_state.json           # Alpha-X ConvexityExecutionFSM 模拟状态
│   ├── alpha_x_live_state.json      # Alpha-X 实盘独立状态（与模拟盘物理隔离，强制锚定真实余额上限）
│   ├── attribution_report.json      # 分体制与分标的归因诊断报告
│   └── leverage_stress_audit.json   # 杠杆爆仓压力审计报告
├── prediction/                      # Polymarket 预测市场隔离目录
│   ├── prediction_scan.json
│   └── prediction_paper_ledger.json
└── paper/ | live/ | logs/ | cache/  # 美股基础模拟/实盘账本、JSONL 日志与 SEC/CBOE 缓存
```

### 5.2 用户自主可选安全金库与实盘双保险确认（Opt-In Vault & Live Dual-Confirmation）

1. **用户自主可选开启的四要素零信任金库 (`POST /api/settings` & `secrets_store.py`)**：
   - 是否开启零信任安全金库与离线 TOTP MFA 的选择权完全交由用户：未注册金库时，本地 API 凭据仍受 Windows DPAPI (`AQS1`) / POSIX `AES-256-GCM` (`PQS2`) 基础加密保护；
   - **一旦用户主动完成金库四要素初始化**，`quant_system/secrets_store.py` 立即将所有 `LIVE_TRADING_SECRET_KEYS`（`binance_*` / `bybit_*` / `okx_*` / `schwab_*` / `ibkr_account_id`）独占路由至 `SovereignVault`（`sovereign-vault.pqv`），封存态下彻底屏蔽旧 `.dpapi` 文件与环境变量回退，实现 **CLI/Web 双端统一防绕过**。
2. **CLI 传统证券实盘门禁 (`check_live_gate` in `quant_system/__main__.py`)**：
   - 必须存在且通过 `validate-paper` 验收（`90` 个日历日 + `60` 个美股交易日零崩溃、账本逐笔复算误差 `< $0.01`）；
   - 初始试水资金上限 `<= $100.00` 且强制锁定 `1.0x` 零融资整股；
   - 策略不能处于 `paper_only` 状态；
   - 必须在真实交互式 TTY 终端中手动输入完整确认句：`我确认使用真实资金交易`。
3. **Web 看板双保险与实盘门禁（`POST /api/execution-mode` in `quant_system/dashboard/server.py`）**：
   - 校验 `KILL_SWITCH` 未激活；若用户已启用 `SovereignVault`，同步校验 Authenticator 6 位动态码（`verify_step_up_mfa` 或未解封时带 1-of-3 槽因子 `unseal`）；
   - 校验 `acknowledge_risk === true` 且手动输入确认短语 `确认实盘` / `確認實盤` / `CONFIRM LIVE`；
   - 校验当前激活渠道（Schwab / IBKR / Binance / Bybit / OKX）真实 API 凭据已就绪并通过 `audit_exchange_api_permissions()` 提币权限红灯审计；
   - 自动钳制实盘资金硬上限（TradFi `[$50, $100,000]`，Crypto `[$20, $50,000]`）。

### 5.3 现货硬风控闸门与合约 7 道保命风控锁

- **现货/证券硬风控闸门（`quant_system/risk/gate.py::check_order`）**：
  严格实行 **Fail-Closed**：检查 `KILL_SWITCH`、美东常规交易时段（09:30–16:00）、同向未成交冲突、买卖盘报价有效性与鲜度（`max_quote_age_s`）、买卖点差（`max_spread_bps`）、`last` 与 `mid` 脏价冲突检查（仅限 `BUY`，**`SELL` 平仓永不被滞后成交价或 LLM 红灯阻拦**）、单日下单次数与单日亏损熔断、持仓数上限、LLM 风险灯（红灯禁买、黄灯减半）以及限价偏离度校验。
- **加密 U 本位永续合约 7 道硬风控锁（`quant_system/crypto_derivs/futures_risk_guard.py::FuturesRiskGuard`）**：
  1. **Lock 0 — 全局熔断与日内回撤锁**：`KILL_SWITCH` 激活、权益 `<= $5` 或当日回撤 `>= 5.0%` 立即拒单；
  2. **Lock 1 — 优先逐仓锁 (`ISOLATED`)**：默认要求逐仓模式（Bybit UTA 账户模式不支持逐仓切换时如实回报 `UTA_ACCOUNT_MARGIN` 并阻断未授权跨仓误报）；
  3. **Lock 2 — 分级杠杆天花板**：默认推荐 `3x`、沙盒默认上限 `10x`（美股盘外时段 `TRADFI_PERP_SYMBOLS` 锁定 `<= 3x`），仅在用户显式开启高倍沙盒开关后方允许遵守交易所 `1x–125x` 合规上限，且仍受 Lock 4 强平安全距强约束；
  4. **Lock 3 — 服务端硬止损锁 (`STOP_MARKET`)**：禁止任何无有效止损价或止损距 `< 0.35%` 的裸奔开仓；
  5. **Lock 4 — 强平安全距自动降杠杆 (`>= 2.2x`)**：精确计算含 `0.5%` 维持保证金率与单边手续费的逐仓强平价，若 `强平距 / 止损距 < 2.2`，自动逐级降低有效杠杆直至满足或拒单；
  6. **Lock 5 — 极端资金费率失血熔断**：非套保单边持仓在 `8h` 资金费率超过 `±0.15%`（约 164% APR）时禁止顺拥挤方向追单；
  7. **Lock 6 — 1/4 分数凯利与可用保证金定容**：按信号确信度缩放单笔风险预算（`0.25%–3.0%` 权益）并钳制可用保证金 `95%` 安全余量，低于交易所最小名义额 `$5` 则拒绝执行。

### 5.4 `KILL_SWITCH` 全局一键熔断（保留止损逃生通道）、CLI/Web 双端防绕过与非破坏性强锁

通过快捷脚本（`scripts/windows/emergency_kill.bat`）、CLI（`pquant kill` / `pquant vault --action seal`）或看板 HTTP（点击 `KILL` 触发二次确认弹窗 `openKillConfirmModal()` 后调用 `POST /api/kill`）写入 `.runtime/quant_system/KILL_SWITCH` 后：
- 所有证券、现货与衍生品网关立即阻断一切 `BUY` 开新仓与无仓裸卖空，**同时始终放行已有持仓的保护性 `SELL` / `reduceOnly` 平仓止损指令**，杜绝急停锁死导致持仓无法逃生；
- 看板 `/api/kill` 与 CLI `pquant vault --action seal` 通过 `update_runtime_config_atomic` 将 `execution_mode` 原子降级回 `"paper"` 且 `live_auto_trade_enabled = False`，而模拟盘守护进程物理硬锁 `allow_live_execution=False`；
- 若零信任安全金库已激活，急停同步调用 `SovereignVault.seal_and_zeroize(emergency=True)` 将内存 DEK 字节数组逐字节覆写清零、粉碎落盘会话票据并持久化 `emergency_locked = True`。解除急停恢复（`POST /api/resume`）必须同时通过 Authenticator 6 位动态码 + 三槽凭证之一强认证；
- **非破坏性防爆破硬锁定（`VAULT_BRUTE_FORCE_LOCKED`）**：连续认证失败达 $\ge 6$ 次时触发 `3600s` 长期强锁冷却并记录 `CRITICAL` 级审计事件，要求冷却后凭高熵 **160-bit** `.pqkey` 离线恢复密钥（32 字符无歧义 Base32）+ TOTP 解锁，而**绝不自动删除用户加密金库文件**（免疫本机恶意爆破删库 DoS）；Web 端 `/api/security/factory-wipe` 强制校验 `.pqkey` 恢复密钥所有权且绝不自动清除激活态 `KILL_SWITCH`。

---

## 6. Zero-Trust Live Security Vault, Offline MFA & Audit Chain（零信任实盘金库、离线 MFA 与防篡改审计链）

为抵御同机恶意脚本偷读配置、实盘 API Key 提币权限滥用与急停后未授权恢复，PrismQuant 在 `quant_system/security/` 构建了四层纵深安全架构，并打通 Web 看板与 `pquant vault` CLI 双端一致性约束：

1. **三槽 `AES-256-GCM` 密码学金库、灵活会话策略与内存清零（`sovereign_vault.py::SovereignVault`）**：
   - 采用双层标准加密包络（`PQV2`）：外层使用 Windows DPAPI `AQS1` 或 POSIX `PBKDF2-HMAC-SHA256`（`600,000` 次迭代，主密钥与密文目录物理分离于 `~/.config/prismquant/master.key`）+ NIST **`AES-256-GCM`** (`PQS2`)；内层使用 `scrypt(N=16384, r=8, p=1)` 与 **`AES-256-GCM`** 将 32 字节数据加密密钥（DEK）独立封装进 **主交易密码槽**、**NFKC 规范化安全问答槽** 与 **160-bit 离线恢复密钥槽（`PQSK-...`，32 字符无歧义 Base32，`.pqkey` 文件）**。
   - 用户自主决定是否启用金库；启用后所有 `LIVE_TRADING_SECRET_KEYS` 独占路由至金库。解封态 DEK 驻留于可变 `bytearray`，支持三档会话策略：**纯内存零落盘（`ttl <= 0`，抗同 OS 用户恶意脚本最高防线）**、限时硬件绑定会话（如 7d / 30d）与 **硬件绑定永久解封（`persist_permanent=True`，默认关闭，重启后保持解封直至手动封存或 `KILL`，在同 OS 用户权限下存在与便利性权衡的信任边界）**；封存或急停时原地逐字节清零。
   - 支持 CLI 运维命令：`pquant vault --action status|seal|wipe` 与 `pquant kill` / `pquant resume`。
2. **离线 RFC 6238 TOTP 与纯 Python ISO/IEC 18004 QR-SVG（`totp_qr.py`）**：
   - 零外部依赖实现 QR 码 Version 1-L ~ 6-L 字节模式编码（GF(256) Reed-Solomon 纠错 + 8 掩码惩罚评分）并直接输出本地内联 SVG，TOTP 密钥永不经由外网二维码服务；内置持久化 + 内存时间步重放缓存 `(step, code)` 阻断 30 秒同窗重放。
3. **API 提币权限红灯阻断与订单速率熔断（`api_scope_auditor.py`）**：
   - `POST /api/execution-mode` 开启实盘前强制调用 `audit_exchange_api_permissions()` 探测 Binance / Bybit / OKX 密钥权限（`scope_verifiable: true`），检测到任意提币（`enableWithdrawals` / `Wallet` / `withdraw`）或划转权限即以 `403 API_SCOPE_BLOCKED` 物理阻断（美股券商 OAuth 会话如实披露 `scope_verifiable: false`）；`OrderVelocityBreaker` 监控 60 秒下单频次（上限 `8` 笔）与限价偏离度（上限 `3.0%`）并自动拉闸 `KILL_SWITCH`。
4. **密钥化 `HMAC-SHA256` 审计黑匣子与宿主安全哨兵（`audit_chain.py`, `host_sentinel.py`）**：
   - `TamperEvidentAuditChain`（`schema_version: 2`）同时计算前后咬合的 `SHA-256` `entry_hash` 与主机密钥锚定的 **`HMAC-SHA256` (`entry_hmac`)**，彻底挫败全链哈希重算与剥离降级篡改；
   - `HostSecuritySentinel` 提供 `$0` 本机安全巡检（工作区明文泄露扫描、环境变量私钥暴露、`TLSv1.2+` 与 X.509 有效期基线、**TOFU 证书指纹钉扎 `tls_cert_pins.json`**、目录权限及可选时钟漂移）。

---

## 7. Clean Modular Engineering & Zero-Build Frontend Architecture（清洁分层与模块化工程架构）

为保障长周期开源协作的可维护性与无分层倒置（Zero Layer Inversion），核心服务、协议层与本地 Web 操作台采用严格的职责切分与 AST 架构测试守卫：

1. **统一加密交易所底层协议栈（`quant_system/venues/crypto_protocol.py`）**：
   - 将 Binance（Spot / USD-M Omni / Prediction）、Bybit V5（Spot / Linear）与 OKX V5（Spot / Swap）三大加密渠道的 **HMAC-SHA256 签名构造**、**进程级服务器时钟偏移缓存与漂移自动校准重试**，以及 **多域名热备轮转（幂等 `GET` 自动故障转移，`POST/DELETE` 写操作严禁跨节点盲目重放防双倍下单）** 统一收敛至单一协议原语模块。
2. **领域配置服务下沉与 CLI Mixin 解耦（`settings_service.py` + `cli_*.py`）**：
   - 领域层 `quant_system/settings_service.py` 独立承载配置快照构建、开发者参数覆写、双层 URL 安全校验与密钥脱敏持久化（零 CLI/Web UI 反向依赖，由 AST 架构测试硬性守卫）；
   - 交互式操作台按职责拆分为轻量主入口 `cli_console.py`、只读遥测与体检 Mixin `cli_telemetry_cmds.py`，以及配置/风控交互 Mixin `cli_config_cmds.py`。
3. **模块化 HTTP 路由与零构建外置前端（`quant_system/dashboard/`）**：
   - 后端服务拆分为精简网关 `server.py`、状态聚合器 `status_builder.py`、双内核评测器 `kernel_handlers.py` 以及三大业务路由模块（`routes_security.py`、`routes_trading_settings.py`、`routes_prediction_lab.py`）；
   - 前端坚持**零 npm 构建链、100% 离线可审计**原则，拆分为语义化骨架 `index.html`、双主题设计系统 `styles.css`、三语词典与本地化引擎 `i18n.js`、核心状态/安全金库运行时 `app_core.js` 及多域业务面板渲染器 `app_panels.js`，通过 `STATIC_ASSET_MAP` 严格白名单与 `Content-Security-Policy`（`connect-src 'self'` 加行情 WebSocket 白名单，如币安公开行情域）安全分发。
4. **研究审计公共面板加载器与交互式算子复现（`research/archive_audits/_etf_market_common.py`, `examples/`）**：
   - 统一封装带 `ensure_parquet_max <= 2024-12-31` 样本外防线的点时面板与月末调仓索引构建器；同时提供零密钥秒级验证脚本 `examples/quickstart_demo.py` 与预执行矢量图 Notebook `examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`。

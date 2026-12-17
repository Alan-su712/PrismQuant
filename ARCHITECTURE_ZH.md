# PrismQuant Architecture Whitepaper / 系统架构白皮书

> [English](ARCHITECTURE.md) · **简体中文**
>
> **PrismQuant v0.34.0 · Lumen OS 1.5 · Dual-Domain Physical Isolation · EDFS AppContainer/POSIX Air-Gap Sandbox · GP-2013 & Man AHL 2015 Kernels · Custom `.py` 6-Gate AST Plugins · 6-Layer Risk Command Center · Zero-Bypass 3D Prism Auth · 13-Client Local MCP**  
> **PrismQuant v0.34.0 · Lumen OS 1.5 · 双顶级域物理隔离 · EDFS AppContainer/POSIX 气隙沙箱 · GP-2013 与 Man AHL 2015 顶刊内核 · 自定义 `.py` 6 关 AST 插件 · 六层纵深风控中心 · 零绕过 3D 光学三棱镜认证 · 13 端本地 AI MCP**

---

## 1. Executive Overview（架构总览）

**PrismQuant（当前版本 `v0.34.0` · 搭载 Lumen OS 1.5 工作台）**采用**本地优先（Local-First）**与**双顶级域物理隔离（Dual-Domain Physical Isolation）**架构，将 **传统金融（TradFi：美股、ETF、OPRA 期权、SEC 另类数据）** 与 **加密货币（Crypto：现货、U 本位永续合约、7×24 全天候微结构执行）** 以及 **预测市场（Prediction：Polymarket）** 在数据路径、账本状态、自研内核与风控闸门层面彻底解耦。

在软件栈层面，**Lumen OS 1.5** 是 PrismQuant `v0.34.0` 的统一研究与控制操作面，涵盖全平台官方数据源优先（美股 4 大券商 Schwab / IBKR / Alpaca / Tradier 与加密主力所优先，Yahoo / `binance.vision` 仅作回退，Binance HTTP 451 自动安全降级 OKX）、6 步研究工作台（本地 DuckDB L2/L3 富微观数据仓、2×6 12-KPI 诊断条、Point-in-Time 防未来泄漏闸门、四维因果 AST 因子工坊、严格因果 4-State HMM、自定义日期两阶段极速回测 `Stage A vs Stage B` 及影跑实盘候选闭环）、**Gârleanu & Pedersen (2013) 精确闭式动态调仓 ($w_{\text{aim}} = 1/(1+\phi a)$) + Man AHL (2015) 钟形防过热内核**、**5 套主力策略 + 自定义 `.py` 6 关 AST 安全沙箱插件**（退役 `prismflow_ast_rmt`）、**EDFS 进程级气隙围栏（`permanent_ctx`）+ Windows AppContainer/Job Object 与 POSIX 隔离进程组零 `pickle` 沙箱**、全局硬杠杆红线 `<= 30x`、独立 **3×2 六层风控中心**、受本地管理员 `401` 认证保护的 `/evidence` 证伪账本、**Android 16 Material You + 经典双 UI 风格**、8 语种零刷新 Web（`1,124` 个 DOM i18n 键）/ 42 子命令 CLI 控制台、**零绕过本地管理员认证（防删文件篡改锁 + 60fps 3D 光学三棱镜门户 + 5 步新手引导）**、PrismVault 零信任密钥金库，以及对接 **13 大本地 AI 编程客户端** 的原生 STDIO MCP 接口。

---

## 2. Dual-Domain & Dual-Kernel Architecture（双顶级域物理隔离与双自研内核架构图）

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph UI["控制平面与零信任边界 (127.0.0.1:8770)"]
        direction LR
        CLI["pquant CLI (42 子命令)<br/>8 语种交互 REPL"]:::ctrl
        DASH["Lumen OS 1.5 Web 看板<br/>3x2 六层风控 · /evidence 401"]:::ctrl
        VAULT["PrismVault 密钥金库<br/>DPAPI · AES-256-GCM · TOTP"]:::guard
        MCP["原生 STDIO MCP Server<br/>13 端本地 AI · 零下单权"]:::ctrl
    end

    subgraph RESEARCH["Lumen OS 科研工作台与 EDFS 气隙沙箱 (quant_system/research_os/)"]
        direction LR
        RO_DATA["DuckDB 富数据仓<br/>pit_guard.py · corporate_actions"]:::data
        RO_KERN["顶刊数学与回测内核<br/>GP-2013 · Man AHL · 因果 HMM"]:::research
        RO_EDFS["EDFS 进程级气隙沙箱<br/>permanent_ctx · AppContainer/POSIX<br/>零 Pickle JSON · 跨频率 DSR/HAC"]:::guard
        RO_AI["只读 AI 调度与单调降级锁<br/>双循环科研 · 新闻三色门控"]:::research
    end

    subgraph DOMAINS["三域物理隔离与确定性执行内核"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (美股 / 期权)"]
            direction TB
            T_DATA["4 大美股券商优先 (Yahoo 兜底)<br/>backtest/ · options/ · altdata/"]:::data
            T_KERN["Pure-Math CTA × 5 主力策略<br/>自定义 .py 6 关 AST 沙箱"]:::exec
            T_RISK["risk/gate.py + LiveBroker WAL<br/>_mutation_seq · <=1s 独立急停"]:::guard
            T_VENUE["Schwab · IBKR · Alpaca · Tradier"]:::store
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 永续)"]
            direction TB
            C_CORE["主力所优先 (451->OKX)<br/>RFC 6455 TLS WS · 7 永续适配器"]:::data
            C_KERN["Alpha-X ConvexityExecutionFSM<br/>VPIN/Hawkes · QueueSimulator"]:::crypto
            C_RISK["FuturesRiskGuard (7 道硬锁)<br/>ISOLATED · <=30x · 确定性 CID"]:::guard
            C_VENUE["Binance · Bybit · OKX + 4 扩展所"]:::store
            C_CORE --> C_KERN --> C_RISK --> C_VENUE
        end

        subgraph PRED["Domain 3: Prediction (事件市场)"]
            direction TB
            P_DATA["Polymarket CLOB L2 盘口<br/>Deribit 期权隐含概率曲面"]:::data
            P_KERN["组合逻辑套利 · 概率对齐<br/>Route A 慢盘 LP 做市"]:::pred
            P_RISK["5 层 CLOB 实盘门禁<br/>配对 Brier 显著性检验"]:::guard
            P_VENUE["Polymarket CLOB (Route A)"]:::store
            P_DATA --> P_KERN --> P_RISK --> P_VENUE
        end
    end

    subgraph RUNTIME["物理账本分轨存储与全局熔断 (.runtime/quant_system/)"]
        direction LR
        RT_T[("tradfi/<venue>/")]:::store
        RT_C[("crypto/<venue>/")]:::store
        RT_P[("prediction/")]:::store
        KS{{"KILL_SWITCH<br/>撤开仓 · 严守 reduceOnly/SELL"}}:::guard
    end

    UI --> DOMAINS
    MCP -.->|"只读审稿 / 巡检 / 科研"| RESEARCH
    RO_DATA --> RO_KERN --> RO_EDFS
    RO_AI -.-> RO_EDFS
    RESEARCH -->|"80/20 审验通过配方"| T_KERN
    RESEARCH -->|"80/20 审验通过配方"| C_KERN
    TRADFI --> RT_T
    CRYPTO --> RT_C
    PRED --> RT_P
    KS -.->|"Fail-Closed <=1s"| T_RISK
    KS -.->|"Fail-Closed <=1s"| C_RISK
    KS -.->|"Fail-Closed"| P_RISK

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

### 2.2 ASCII Tri-Domain Isolation Blueprint

> 为避免浏览器等宽字体回退中文字体（宽度约 `1.65×` 非严格 `2×`）导致右边框错位，下方 ASCII 蓝图采用纯 ASCII 等宽字符以确保跨平台像素级对齐；完整中文拓扑见上方 §2.1 Mermaid 图。

```text
+-----------------------------------------------------------------------------------------------------------+
|                         PrismQuant / Lumen OS 1.5 Control Plane (127.0.0.1:8770)                          |
|     [42 CLI / REPL] <-> [Web | 6-Layer Risk | /evidence 401] <-> [PrismVault] <-> [13 Read-Only MCP]      |
+-----------------------------------------------------------------------------------------------------------+
                                                      |
                          +---------------------------+---------------------------+
                          |                                                       |
                          v                                                       v
+---------------------------------------------------+   +---------------------------------------------------+
|  DOMAIN A: TradFi (US Equities / Options / SEC)   |   |    DOMAIN B: Crypto (7x24 Spot / USD-M Perps)     |
|---------------------------------------------------|   |---------------------------------------------------|
| Engine: Pure-Math CTA & Research OS (research_os/)|   | Kernel: Alpha-X Core (prism_core/alpha_x/)        |
|  - 4 US Brokers Platform-First (Yahoo Fallback)   |   |  - Exchange-First Feed (Binance 451 -> OKX)       |
|  - Causal pit_guard + EDFS Process Air-Gap Sandbox|   |  - Local Pure-Math VPIN / Hawkes ReflexShield     |
|  - GP-2013 Closed-Form + Man AHL 2015 Bell Curve  |   |  - QueueAwarePerpSimulator (Queue-Position Fill)  |
|  - Causal HMM + MTM Drift Turnover + Solvency Halt|   |  - Deterministic client_order_id + Baseline Delta |
|  - 5 Core Strategies + Custom .py 6-Gate AST      |   |  - Zero-Dep RFC 6455 TLS WS + ConvexityFSM        |
|---------------------------------------------------|   |---------------------------------------------------|
| Risk Guard: risk/gate.py + LiveBroker fsync WAL   |   | Risk Guard: FuturesRiskGuard (7 Hard Locks)       |
| Live Gate : 90d/60td | <=$100 | <=1s Kill Monitor |   | Hard Cap  : ISOLATED | 3x Rec | Global Cap <=30x  |
| Venues    : Schwab | IBKR | Alpaca | Tradier      |   | Venues    : Binance | Bybit | OKX + 4 Alt Perps   |
| Storage   : .runtime/quant_system/tradfi/<venue>/ |   | Storage   : .runtime/quant_system/crypto/<venue>/ |
+---------------------------------------------------+   +---------------------------------------------------+
                          ^                                                       ^
                          +---------------------------+---------------------------+
                                                      |
+-----------------------------------------------------------------------------------------------------------+
|               DOMAIN C: Prediction (Polymarket Route A) + Lumen OS Research & EDFS Sandbox                |
|-----------------------------------------------------------------------------------------------------------|
| [Prediction ] Polymarket L2 + Deribit Surface | Comb Arb / Calib | 5-Gate -> .runtime/.../prediction/     |
| [Research OS] DuckDB Warehouse | GP-2013 & Man AHL 2015 | 4D Factor Lab | Stage A/B | Causal HMM          |
| [EDFS / Safe] permanent_ctx + AppContainer/POSIX Zero-Pickle Sandbox | DSR/HAC | RMT/GEX Overlays         |
+-----------------------------------------------------------------------------------------------------------+
```

---

## 3. 核心科研、微观执行与队列仿真支柱

### 3.1 顶刊数学内核、PIT 封口守卫与防过拟合统计（`quant_system/research_os/` & `data/pit_guard.py`）

1. **严格点时样本封口守卫与平台官方源优先（`quant_system/data/pit_guard.py`, `data_warehouse.py`）**：
   - 将历史 DuckDB/Parquet/CSV 加载物理锁定在 `<= 2024-12-31` 上限内（比较前先标准化 `datetime`/`pd.Timestamp` 并随文件/glob 变化自动失效缓存），严禁打开 `holdout/` 封存目录，越界直接 Fail-Closed 抛出 `OutOfRange`。
   - 研究数据同步全面遵循**平台官方源优先**：美股优先走当前活跃券商（**Schwab / IBKR / Alpaca / Tradier**），加密优先走活跃交易所（**Binance / Bybit / OKX**），Yahoo / `binance.vision` 仅作降级回退并自动净化旧混源行。
2. **Gârleanu & Pedersen (2013) 精确闭式动态调仓与 Man AHL (2015) 钟形防过热（`gp_rebalancer.py`, `cross_sectional.py`, `cta_engine.py`）**：
   - 落地严格 80% 样本内 AR(1) 衰减估计与精确 Eq.(22) 瞄准点折扣 $w_{\text{aim}} = 1/(1+\phi a)$，实现 $\kappa \in [0, 10^{308}]$ 全域稳定 Riccati 求解、同目标敞口 `gp_comparison` 基准对比，并将闭式 `step_gp_weights` 递推直接接入实盘 `latest_live_allocation`。
   - 配合非单调 **Man AHL (2015)** 钟形响应函数 $u(z) = z e^{-z^2/4}/0.89$（$|z|=\sqrt{2}$ 达峰、过热插针区主动减仓）与严格因果双重波动率归一化。
3. **严格因果 HMM 与 6 轮红队量化数学加固（`hmm_regime.py`, `overfit_metrics.py`, `two_stage_sim.py`）**：
   - 强制 80% 样本内训练、20% 样本外盲测，全序列体制标签严格采用前向滤波 $P(S_t \mid X_{1:t})$（anchor 仅按样本内 `[:oos_split]` 选择并校验来源指纹，彻底隔离后向平滑与 Viterbi 未来泄露）。
   - 经历 6 轮机构级量化红队加固：跨频率一致的缩水夏普比率 DSR（`sigma_sr_d = sr_std_ann / sqrt(eff_ppy)`）、Bartlett 核 **Newey-West HAC** 标准误（暴露 `is_t_valid`/`oos_t_valid`）、`[-20%, ..., +20%]` 邻域参数高原稳健度、逐期市值漂移权重换手与终期/强平费率核算，以及破产即停防线（杜绝 `1e-6` 净值地板杠杆爆炸）。

### 3.2 Alpha-X 微结构执行、队列仿真与 7 所实盘安全对等（`quant_system/prism_core/` & `venues/perps/`）

1. **队列排位感知撮合器 `QueueAwarePerpSimulator`（`alpha_x/queue_sim.py`）**：
   - 追踪每笔静息限价单（`RestingMakerOrder`）的 `queue_ahead_usd` 前排队列深度，仅当实际主动成交量穿过 `limit_price` 且消耗完前排队列后才按真实剩余流比例成交，并计入逆向选择滑点惩罚 `adverse_selection_bps`，内置分档维持保证金率阶梯 `get_tiered_mmr()` 逐仓强平价计算。*(诚实边界见 [`docs/EXECUTION_REALISM.md`](docs/EXECUTION_REALISM.md) 与 [`docs/CLAIMS.md`](docs/CLAIMS.md)。)*
2. **纯数学本地微结构护盾（`alpha_x/crypto_runner.py::_LocalPulseShield`）**：
   - 实时计算 VPIN 毒性桶失衡、Hawkes 脉冲强度与买卖点差扩展度，触发高毒流或宽点差时自动外扩 Maker 安全挂单偏移量。
3. **零依赖纯 Python RFC 6455 TLS WebSocket（`realtime/ws_stream.py`）与 7 家统一永续适配器（`venues/perps/`）**：
   - 纯标准库 `socket` + `ssl` + `struct` 实现 RFC 6455 帧加掩码/解析与时钟漂移校准，统一收敛 **Binance、Bybit V5、OKX V5、Bitget、GateIO、KuCoin、Hyperliquid** 7 家永续适配器；`omni_scanner.py` 支持 Binance HTTP 451 地域限流自动安全降级 OKX。
4. **实盘执行安全双边对等（`alpha_x/crypto_runner.py`, `execution_fsm.py`, `live_reconcile.py`）**：
   - 全 7 家永续适配器落实 `KILL_SWITCH` 真实开仓挂单撤消并严守 `reduceOnly` 保护止损单；全链路确定性 `client_order_id` 预写意图 + 超时查单对账（`NOT_FOUND` 永不视作终态证明）；Binance 止损失败回滚按开仓前持仓基线增量钳制；OKX 合约张数按 `ct_val` 换算标的币数；状态锁超时 Fail-Closed，降级周期绝不污染 `paper` 账本。

---

## 4. 只读风控叠加阀与杠杆爆仓审计

只读纯数学风控阀门（`quant_system/strategy/lab_risk_overlay.py`）作为保护性叠加层接入 Pure-Math CTA（包含 RMT 体制漂移检查、流形危机预警读取、本地 OPRA GEX / SEC 8-K 个股折减以及级联急跌反挡车拦截），配合蒙特卡洛高杠杆爆仓审计（`quant_system/crypto_derivs/futures_risk_guard.py::run_leverage_ruin_audit`）。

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

### 5.3 现货硬风控闸门、`LiveBroker` 安全防线与合约 7 道保命风控锁

- **现货/证券硬风控闸门与 `LiveBroker` 实盘加固（`quant_system/risk/gate.py`, `broker/live_broker.py`, `engine/runner.py`）**：
  - 严格实行 **Fail-Closed**：在最终提交层重读 `KILL_SWITCH`，检查美东常规交易时段（09:30–16:00）、同向未成交冲突、买卖盘报价有效性与鲜度（`max_quote_age_s`）、买卖点差（`max_spread_bps`）、`last` 与 `mid` 脏价冲突检查（仅限 `BUY`，**`SELL` 保护性平仓永不被滞后成交价、LLM 红灯或 `BUY` 引发的标的封禁阻拦**）、单日下单次数与单日亏损熔断、持仓数上限、LLM 风险灯（红灯禁买、黄灯减半）以及限价偏离度校验。
  - 下单前执行 `fsync` 预写订单意图（`PREPARED`/`SUBMITTING`/`UNKNOWN`）并向 Alpaca/IBKR/Tradier/Bitget/GateIO/KuCoin 透传原生 `client_order_id`（Schwab 采用本地预写 + 查单对账）；`LiveBroker.sync()` 配备单调 `_mutation_seq` 与 `_inflight_intent_ids` 并发世代保护，严格按确认成交量（`confirmed_filled`）结算；`TradingRunner` 运行独立 `<= 1s` 急停监控退避线程，在触发急停后立即撤消未成交开仓买单并防止 HTTP 429 轰炸。
- **加密 U 本位永续合约 7 道硬风控锁（`quant_system/crypto_derivs/futures_risk_guard.py::FuturesRiskGuard`）**：
  1. **Lock 0 — 全局熔断与日内回撤锁**：`KILL_SWITCH` 激活、权益 `<= $5` 或当日回撤 `>= 5.0%` 立即拒单；
  2. **Lock 1 — 优先逐仓锁 (`ISOLATED`)**：默认要求逐仓模式（Bybit UTA 账户模式不支持逐仓切换时如实回报 `UTA_ACCOUNT_MARGIN` 并阻断未授权跨仓误报）；
  3. **Lock 2 — 全局硬杠杆天花板（`<= 30x`）**：默认推荐 `3x`，TradFi 永续合约上限 `<= 10x`（美股盘外时段锁定 `<= 3x`）；**全系统全局硬杠杆红线严格封顶 `<= 30x`**（在 `evaluate_entry` 与 `CryptoLiveGate.check` 双重强制封死，任何 `> 30x` 极端杠杆即使在 `allow_high_leverage_sandbox=True` 下亦永久阻断），固定杠杆 `>= 5x` 强制触发 8 语种强平风险确认弹窗，且全程受 Lock 4 强平安全距自动降杠杆约束；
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

为保障长周期开源协作的可维护性与无分层倒置（Zero Layer Inversion），核心服务、协议层与本地 Web 操作台采用严格的职责切分，并由 AST 架构契约守卫（`scripts/check_module_contracts.py`：**220** 个受控模块、**25** 个子包 + **15** 个根模块、**743** 条模块级依赖边、**0** 违规）、只读前端审计（`scripts/frontend_audit.py`）与 **942** 项离线自动化回归测试（`142` 个测试文件，仓库全量 `371` 个 Python 文件 / `169,101` 行）共同护航：

1. **统一加密交易所底层协议栈（`quant_system/venues/crypto_protocol.py`）**：
   - 将 Binance（Spot / USD-M Omni / Prediction）、Bybit V5（Spot / Linear）与 OKX V5（Spot / Swap）三大加密渠道的 **HMAC-SHA256 签名构造**、**进程级服务器时钟偏移缓存与漂移自动校准重试**，以及 **多域名热备轮转（幂等 `GET` 自动故障转移，`POST/DELETE` 写操作严禁跨节点盲目重放防双倍下单）** 统一收敛至单一协议原语模块。
2. **领域配置服务下沉与 CLI 子包拆解（`settings_service.py` + `quant_system/cli/`）**：
   - 领域层 `quant_system/settings_service.py` 独立承载配置快照构建、开发者参数覆写、双层 URL 安全校验与密钥脱敏持久化（零 CLI/Web UI 反向依赖，由 AST 架构测试硬性守卫）；
   - 交互式操作台按职责拆分为轻量主入口 `cli/console.py`、只读遥测与体检 Mixin `cli/telemetry_cmds.py`、配置/风控交互 Mixin `cli/config_cmds.py` 与双语辅助 `cli/i18n.py`。
3. **模块化 HTTP 路由与零构建外置前端（`quant_system/dashboard/`）**：
   - 后端服务拆分为精简网关 `server.py`、本地零绕过认证 `auth.py`、状态聚合器 `status_builder.py`、风控中心 `risk_overview.py` 及业务路由模块（`routes_security.py`、`routes_trading_settings.py`、`routes_prediction_lab.py`、`routes_research_os.py`、`routes_agent_harness.py`、`routes_trading_terminal.py`），并搭载内存预压缩 `gzip` / `ETag` `304`、`?v=<hash>` 自动防缓存、受本地管理员 `401 ADMIN_AUTH_REQUIRED` 保护的 `/evidence` 证伪账本、统一 SSE 事件流（`/api/stream/events`）与 SQLite WAL 增量审计索引（`engine/event_index.py`）；
   - 前端坚持**零 npm 构建链、100% 离线可审计**原则，支持 **Android 16 Material You** 与 **经典流光玻璃** 双设计风格一键切换，拆分为语义化骨架 `index.html`（`376 KB` / `4,757` 行）、`styles.css`（`499 KB` / `20,677` 行）、8 语种词典 `i18n.js` + `locales/{de,es,fr,ja,ko}.json`（**1,124 个 DOM 键、0 未定义**）、`kline_chart.js`、`research_os.js`、`trading_terminal.js`、`risk_center.js`、`app_core.js`、`settings_extras.js`、`app_panels.js` 与 `onboarding.js`（**9 模块确定性静态管线，总计 `1,728,820 B` / `30,702` 行**）。
4. **研究审计公共档案与零密钥即跑示例（`docs/CLAIMS_ZH.md`, `examples/quickstart_demo.py`）**：
   - 提供带 `<= 2024-12-31`（`quant_system/data/pit_guard.py`）历史封口守卫的科学证伪台账与研究边界说明，并附零密钥快速演示 `examples/quickstart_demo.py`。

---

## 8. `v0.12.0` – `v0.34.0` 跨代际架构升级全景

1. **全仓契约治理、零绕过认证与测试基线（`v0.20.0 – v0.34.0`）**：
   - 通过 `scripts/check_module_contracts.py` 将全仓严格收敛至 **220 个受控 Python 模块**（**25** 个子包 + **15** 个根模块、**743** 条模块级依赖边、**0** 层级违规），配套 **942** 项离线自动化回归测试（`142` 个测试文件，`371` 个 Python 文件 / `169,101` 行）。
   - 落地可选本地管理员认证（`dashboard/auth.py`：`scrypt` 随机盐哈希 + `HttpOnly` Cookie + 5 次失败锁定 + `.pq_admin_seal.json` 防删文件篡改锁 `AUTH_TAMPER_LOCKED` + TOTP 在线重置 / `RESET-PRISMQUANT` 恢复出厂设置），配 60fps 纯 Canvas **3D 光学三棱镜门户**、5 步新手引导与内置《[新手量化知识科普手册](docs/QUANT_BEGINNER_GUIDE.md)》。
2. **`v0.30.0` — Lumen OS 1.5 (Razor)：EDFS 不规则调度、Alpha-X Phase 0–2、预测市场三支柱与 13 端 MCP**：
   - **EDFS（事件驱动证伪调度器）**（`quant_system/research_os/edfs/` + `configs/scheduler_policy.yaml`）：采用 `SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED` 四态机，硬锁禁止静态历史空转（`allow_idle_polling: false`）；四级反向算力倾斜漏斗（`L0`/`L1` 0 LLM Token 秒杀劣质假设，**85% 旗舰模型算力**聚焦 Top 5% 幸存者含退市 PIT 重算、`2×` 滑点冲击、跨市场盲测与全局 DSR 门禁）；Append-Only 无偏有效分母记账（`L0=0.0`、`L1+=1.0`、自适应变异 `1.5×` 惩罚）、四道硬熔断与 `2025+` 留出集气隙锁（`HoldoutAirGapError`）。
   - **Crypto Alpha-X Phase 0–2 与预测市场三支柱**：冻结 CTA 版本（`alpha_x_cta_v3_frozen_202612`）、逐币真实资金费率周期、模拟盘 vs 回测漂移审计（`paper_drift_audit.py`）、含退市合约 PIT 归档与拆合乘数（`crypto_pit_universe.py`）、零下单现期套息影子账本（`carry_shadow_ledger.py`）、永久封顶 `<= 30x` 全局硬杠杆与 `>= 5x` 8 语种强平风险弹窗、TradingView Lightweight Charts K 线引擎，以及预测市场三支柱（`combinatorial_arb.py`、`deribit_options_pricer.py`、`clob_live_executor.py`）。
   - **Project Razor 性能层、42 子命令 CLI 与 13 端 MCP Hub**：HTTP/1.1 Keep-Alive + 预压缩首页缓存（`1.70 ms` 热路径，**16.6× 提速**）、指纹资源 `immutable`、`/api/status` 跨秒 `304`、隐藏域 DOM 剪枝、衍生品池 0ms/10ms 秒切；顶层 `pquant` 扩容至 **42** 条子命令（新增 `perp`、`predict`、`scheduler`、`survival`），本地 MCP 一键配置扩容至 **13** 大本地 AI 客户端（`antigravity`、`claude-code`、`cursor`、`codex`、`opencode`、`openclaw`、`hermes`、`pi`、`deepseek-harness`、`zcode`、`workbuddy`、`qoder`、`kimi-code`）。
3. **`v0.30.1` — 全平台官方数据源优先与自定义 `.py` 6 关 AST 策略工作台**：
   - 美股 4 券商（Schwab / IBKR / Alpaca / Tradier）与加密主力交易所全面升级为官方数据源优先（Yahoo / `binance.vision` 仅作降级回退，自动清除 DuckDB 混源脏行）。
   - 策略目录清爽收敛为 **5 套主力策略 + 自定义 `.py` 插件**（退役历史空壳 `prismflow_ast_rmt` 并自动静默迁移至 `pure_math_cta`）；`quant_system/strategy/custom_loader.py` 升级为结构化 **6 关 AST 安全沙箱**（`size_syntax`、`import_whitelist`、`sandbox_escape`、`anti_lookahead`、`entry_contract`、`sandbox_load`），配毛玻璃进度判决弹窗与只读源码查看器（`GET /api/strategies/custom/source`）。
4. **`v0.30.2` — 机构级量化方法论与数据完整性加固**：
   - 横截面回测全面改为真实权重换手扣费（`Σ|w_t - w_{t-1}| × 单边费率`）与毛/净双口径输出；因子方向与 Stage 2 排序严格锁定 80% 样本内；美股年化对齐 `252 × 6.5h` 交易日历；上线 Bartlett 核 Newey-West HAC 标准误、统一 DSR 与同窗配对晋级、LLM 规则单调降级锁（`final_grade = min(rule_grade, llm_raw_grade)`）、`CRYPTO_BROAD_36_UNIVERSE`（`Core 12 → Unseen 24` 同域盲测）与 DuckDB `corporate_actions` 公司行为/混源净化。
5. **`v0.31.0` — 顶刊闭式数学内核与真·LLM 自主科研双闭环**：
   - 落地 **Gârleanu & Pedersen (2013)** 闭式动态最优调仓（`gp_rebalancer.py`，`rebalance_mode="gp_dynamic"`）与 **Man AHL (2015)** 钟形防过热响应函数（`trend_response_mode="man_ahl_bell"`）。
   - 打通双闭环自主科研：**闭环 ①** Stage 4 现场 LLM 生成 AST 候选因子并经 48-bar 沙箱探针校验（`propose_llm_factor_blueprints`），**闭环 ②** Stage 7 审稿实验单反哺下一轮 Stage 6 公平赛马与统一 DSR 计数（`sanitize_llm_experiment_directive`），配套影子盘反向 Alpha 衰减哨兵（`evaluate_live_alpha_decay`）与自研液态毛玻璃日期选择器。
6. **`v0.31.5` — 机构级红队实盘安全、跨平台 EDFS 气隙沙箱与 6 轮量化数学加固**：
   - **美股/加密双边实盘安全对等**：加密 7 家永续适配器落实 `KILL_SWITCH` 真实撤开仓单并严守 `reduceOnly` 保护单；确定性 `client_order_id` 预写意图 + 超时查单对账；Binance 开仓前持仓基线增量回滚；OKX `ct_val` 合约换算；全局绝对硬杠杆红线 `<= 30x`（即使 `sandbox=True` 亦不得突破）；Binance HTTP 451 自动降级 OKX；美股 `LiveBroker` `fsync` 预写意图、单调 `_mutation_seq` 并发保护、`confirmed_filled` 严格结算、保护性 `SELL` 豁免、独立 `<= 1s` 急停监控退避线程与交易终端 `LiveBroker` 账本统一。
   - **EDFS 进程级气隙与 OS 级隔离沙箱（`edfs/models.py`, `edfs/sandbox.py`）**：不可清除进程级 `permanent_ctx` 阻断子线程绕过；Windows **AppContainer + Job Object**（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`）与 POSIX **隔离进程组**（`start_new_session` / `os.killpg`）零 `pickle` 严格 JSON IPC 沙箱，通过 **69** 项 EDFS 专项测试。
   - **6 轮机构级量化数学重构与 Dashboard 鉴权**：精确 GP-2013 $w_{\text{aim}} = 1/(1+\phi a)$ 全域稳定 Riccati 求解与实盘 `latest_live_allocation` 同构递推；跨频率一致 DSR（`sqrt(eff_ppy)`）；无截断 Newey-West HAC；逐期市值漂移换手与破产即停防线；严格因果 HMM 与 PIT 标准化；`/evidence` 本地管理员 `401` 保护；美股真实 `4h` 重采样与 `30m` K 线支持。
7. **`v0.32.0` — 双层解耦盈利架构、嘉信 OPRA 期权链路、Research OS 修复与全仓 28 项红队加固**：
   - **双层解耦盈利架构与免费嘉信 OPRA 期权曲面**：`schwab_chain.py` 新增 `compute_chain_gex_and_tail()` 原子落盘 `summary.json` 并持久化至 DuckDB `options_surface_snapshots`；`tradfi_alt_factors.py` 与 `live_vol_signal.py` 消费 `skew_25d` / `term_ratio_30_90` / `put_call_oi_ratio`；L3 快微结构下沉至 `plan_cta_execution_slices()`（保护性止损永远零延迟直通）；横截面补齐慢变量正交因子 `funding_carry_slow`、`oi_price_divergence_slow` 与 Carry 机会评分/健康报告。
   - **Research OS 全链路 P0/P1 修复**：补齐平局中位秩、Newey-West HAC、调度器 `get_snapshot()` 与空转去重、移除 Double Z-score、接入方向敏感真实加密资金费率、修正 `$TNX` 10× 量纲与美股 `4h` 真实盘中聚合，并完成 `#rosCsSummaryCard` Material You 大圆角适配。
   - **全仓 14 项 P0 + 14 项 P1 红队清零**：封死 EDFS L3 伪造参数绕过 DSR 与 L0 AST 前视算子；锁死 80% IS 因果 HMM、纯 OOS DSR + 独立折边界重置 WF、真实穿损止损、盘中宏观前日收盘滞后与 SEC Form 4 `dollar_value` PIT；保留美股防御降杠并新增在池超配减仓解除 100% `SHY` 整月死锁；拆除加密反推 `0.0%` 自欺漂移审计并修复 `open_interest_usd` 量纲；彻底救活六层风控中心（`risk_overview.py`）、美股 K 线持仓/止损线与 Carry 真实 spot/perp 基差。
8. **`v0.34.0` — 六大私募多机构数学内核、共同重叠期正交母组合与全天候模拟盘同源实装**：
   - **多机构纯数学核（`research_os/institutional_math.py`）**：落地 Bailey-Borwein-López de Prado-Zhu (2017) **CSCV/PBO**（边界强制 `purge_bars + embargo_bars` + 平坦高原透明诊断）、López de Prado (2016) 零逆矩阵 **HRP 层次风险平价**、Two Sigma **逐期因果截面正交化** 与严格因果 **Meta-Labeling 元标签下注缩放**（`s <= t - horizon - embargo` 永不翻转一阶方向）。
   - **多机构组合引擎与共同重叠期正交母组合（`institutional_portfolio_engine.py`、`multi_pod_service.py`）**：内置 4 套低自由度（`<= 4`）机构预设（含 `bridgewater_antonacci_allweather` 负趋势自动泊入 `SHY/IEF/TLT/GLD` 避风港），支持 `"maker_mixed"` 混合摩擦 + 强制 `2.0×` 压测 + 80/20 + 纯 OOS DSR + 9 邻域 CSCV/PBO；修复正统 Choueifaty-Coignard 共同重叠期 `DR >= 1.0` 与独立 `overlap_only_audit`，新增 `select_orthogonal_pods()` 去共线精选及只读 `GET /api/research/multi-pod/blueprint`（`paper_only=True`）。
   - **10 大预注册假说、美股全天候模拟盘同源实装与运维守护修复**：扩容 `configs/hypothesis_registry.yaml` 至 10 条强 Schema 假说，诚实累加 `n_trials_audit`、打通 EDFS 试错记账与零信任服务端重算 `POST /api/research/hypotheses/promote`；美股模拟盘 `STRATEGY_REGISTRY` 同源注册 `allweather_hrp_dual_mom`；新增 `tradfi_opra_options_sync` 每日 OPRA 自动同步与历史回灌、美股 `tradfi_50 × 1d` / 加密 `crypto_broad × 1h` 域解耦与美股 0 佣金摩擦口径，并根治 `pquant up --all-markets` 抢锁互杀与 `probe_http()` 误报 `401` 故障。

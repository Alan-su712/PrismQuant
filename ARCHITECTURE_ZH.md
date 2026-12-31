# PrismQuant Architecture Whitepaper / 系统架构白皮书

## 三端怎样协作

桌面和网页均从研究台进入实验室。在操作台输入 `lab` 查看报告目录。输入 `lab us 1 1` 打开第一项对照。可把 `us` 换成 `crypto` 或 `prediction`。研究报告由本机单独提供。没有报告也可以查看公开证据和使用回测功能。

```mermaid
flowchart TB
  A["历史行情与公告"] --> B["Lumen OS 2.0 · 时点检查"]
  B --> C["因子研究与回测"]
  C --> D["独立模拟与成交复核"]
  E["美股 · 加密市场 · 预测市场"] --> F["本机脱敏报告"]
  F --> G["摘要与数值核验"]
  G --> H["桌面研究台"]
  G --> I["本机网页"]
  G --> J["命令行 lab"]
  K["人工授权与风控"] --> L["独立交易入口"]
```

下文保留早期组件设计，具体可用功能以本版更新日志为准。

## 1. Executive Overview（架构总览）

**PrismQuant（当前版本 `v0.41.0` · 升级至 Lumen OS 2.0）**采用**本地优先（Local-First）**与**双顶级域物理隔离（Dual-Domain Physical Isolation）**架构，将 **传统金融（TradFi：美股、ETF、OPRA 期权、SEC 另类数据）**、**加密货币（Crypto：现货、U 本位永续合约、7×24 全天候微结构执行）** 以及 **预测市场（Prediction：Polymarket Route A + 币安预测 SAPI）** 在数据路径、账本状态、自研内核与风控闸门层面彻底解耦。

在产品与交互层，**Lumen OS 2.0** 正式进入**「Windows 11 原生桌面端（公开预览版）+ 零构建 Web 看板 + 42 子命令 CLI」**多端协同架构：
- **Windows 11 原生桌面端（`v0.41.0 Preview`，`desktop-win/PrismQuantDesktop/`）**：基于 **.NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI** 全量原生构建（`95` 份源码 / `49,753` 行代码 / `17` 项内嵌官方资产，彻底零网页套壳）；支持 PerMonitorV2 4K 矢量渲染、深浅双色真·Win11 亚克力/云母毛玻璃动态基座、透明亚克力魔改版 TradingView Lightweight Charts v5、**Lumen OS 2.0 专属能力**（三市场共振作战墙、带盘面实时上下文的 AI 副驾驶抽屉、Spotlight 聚光灯闪电预览、纯内存 PCM 交易大厅声效雷达、蒙特卡洛经验块自助压力测试室）、17 分区按域增量提交（Scoped Patch）设置中心、**12 家券商与交易所官方原版高清 PNG Logo**、嘉信 7 天 OAuth2 令牌健康度倒计时、2026 旗舰 LLM 动态清单、本地 `.py` 策略文件选择器、开发者 69 项底层参数控台、持久化通知中心、5 步出厂引导向导，并提供 **Inno Setup 6 自包含免前置安装向导 `PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`**；
- **AlphaForge（CADS）科研内核、科研完整性审计与零信任 P0 大清零（`quant_system/research_os/`, `quant_system/prediction/`, `quant_system/broker/`, `quant_system/security/`）**：新增严格因果 2D 面板因子代数（`panel_alpha_algebra.py`）、因子法医尸检与确定性修复（`autopsy_synthesizer.py`）、Purged WF / CPCV PBO / DSR+HLZ 硬门禁（`purged_validation.py`）、逐折重训与训练尾段增量审核/负贡献淘汰（`nested_validation.py`），公开真实历史因子消融与跨代进化对照实验（`research/alpha_ablation_20261222.*`, `research/generation_value_20261222.*`）；完成 Deribit 障碍期权定价纠偏、40 项零信任 P0/P1 回归修复、Windows 内嵌 Python 3.12.8 一体机打包（`bundle_embedded_engine.ps1`）、Rust 伴生引擎（`rust/prismquant-engine/`）以及桌面端 8 语言实时翻译运行时重构（实时文本钩子 + 331 条补充译文）。
- **机构级桌面后端中台与影子盘人工审批（`routes_institutional.py`, `shadow_paper_bridge.py`, `trading_terminal/service.py`）**：新增 6 条机构级端点（跨市场真实账本敞口与盈亏拆解且严格禁用合成协方差先验、实盘/纸盘漂移对账、真实 OPRA 期权链 Greeks 与偏斜曲面、加密 Carry 雷达、实时上下文 AI 副驾驶），以及受 CSRF 保护的 `POST /api/research/shadow/decide-candidate` 影子盘实盘候选人工审批闭环；
- **预测市场 Phase 9 全栈机构级重构（`quant_system/prediction/`）**：覆盖 CLOB `$50` 实盘单笔硬封顶与 EIP-712 签名零信任防线、Deribit BGK 一触式期权曲面定价、Barrier L2 录盘、v2 真实扣费/Gas/早退滑点账本、跨币高 Beta 防连爆硬锁、组合套利锁利扣费核验与币安预测 WAL 防篡改保护；
- **全套科研内核、12 家交易渠道与执行层同源对齐**：美股 5 大券商（Schwab / IBKR / Alpaca / Tradier / Moomoo OpenD）+ 加密 7 大交易平台；DuckDB L2/L3 富数据仓、14 条预注册先验假说、CSCV/PBO、HRP、GP-2013 & Man AHL 2015、Route A/B（期现收租 / SEC Form 4 & 8-K / Almgren-Chriss × AS-OFI 执行实验室）与 EDFS 进程级 AppContainer/POSIX 零 `pickle` 沙箱；加密 `meta_carry_4h` 6 槽多空对齐（单边仍严守 3 槽 / 熔断 1 槽）+ 美股 `allweather_hrp_dual_mom` 原生 12 槽还原；全仓通过 **`234` 模块契约（0 违规）** 与 **`1,379` 项自动化离线测试**。

---

## 2. Dual-Domain & Dual-Kernel Architecture（双顶级域物理隔离与双自研内核架构图）

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph CLIENTS["终端交互层 — Lumen OS 2.0（纯本地回环通信）"]
        direction LR
        WIN["PrismQuant Windows 11 原生桌面端 (预览版)<br/>.NET 10 · Avalonia 11 · Skia 120fps 真亚克力<br/>共振作战墙 · 副驾驶 · 聚光灯 · 17 分区设置"]:::desktop
        DASH["Lumen OS 2.0 Web 看板<br/>9 模块纯 LF JS (1.50 MB) · 8 语种 · /evidence"]:::ctrl
        CLI["pquant CLI (42 子命令)<br/>8 语种交互 REPL"]:::ctrl
        MCP["原生 STDIO MCP Server<br/>13 端本地 AI · 零下单权"]:::ctrl
    end

    subgraph GATEWAY["本地 API 网关与零信任安全控制面 (127.0.0.1:8770)"]
        direction LR
        API["模块化 HTTP / SSE / WS 网关<br/>pre_auth_token · csrf_token · Scoped Patch"]:::ctrl
        INST["机构级桌面中台 (routes_institutional.py)<br/>真实敞口归因 · 漂移对账 · OPRA 期权链 · Carry · 副驾驶"]:::research
        VAULT["PrismVault 零信任金库<br/>DPAPI · scrypt · AES-256-GCM · TOTP · HMAC 审计链"]:::guard
    end

    subgraph RESEARCH["Lumen OS 科研工作台与 EDFS 气隙沙箱 (quant_system/research_os/)"]
        direction LR
        RO_DATA["DuckDB 富数据仓<br/>pit_guard · FRED/SEC/OPRA · 影子永续 L2"]:::data
        RO_KERN["六大私募数学内核<br/>CSCV/PBO · HRP · GP-2013 · Man AHL · 因果 HMM"]:::research
        RO_EDFS["EDFS 进程级气隙沙箱<br/>permanent_ctx · AppContainer/POSIX · 零 Pickle"]:::guard
        RO_SHAD["影子盘实盘候选人工审批桥<br/>decide_live_candidate · 留痕落盘 · 90 天冻结守卫"]:::guard
    end

    subgraph DOMAINS["三域物理隔离与确定性执行内核"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (美股 / 期权)"]
            direction TB
            T_DATA["5 大美股券商优先 (Yahoo 兜底)<br/>backtest/ · options/ · altdata/"]:::data
            T_KERN["全天候 HRP (原生 12 槽) × Pure-Math CTA<br/>5 主力策略 + 自定义 .py 6 关 AST 沙箱"]:::exec
            T_RISK["risk/gate.py + LiveBroker WAL<br/>_mutation_seq · <=1s 独立急停"]:::guard
            T_VENUE["Schwab · IBKR · Alpaca · Tradier · Moomoo"]:::store
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 永续)"]
            direction TB
            C_CORE["主力所优先 (451->OKX)<br/>RFC 6455 TLS WS · 7 永续适配器"]:::data
            C_KERN["Meta-Carry 4h (6 槽多空) × Alpha-X FSM<br/>AS-OFI / Almgren-Chriss · 队列回放实验室"]:::crypto
            C_RISK["FuturesRiskGuard (7 道硬锁)<br/>ISOLATED · <=30x · 确定性 CID"]:::guard
            C_VENUE["Binance · Bybit · OKX · Bitget · Gate · KuCoin · HL"]:::store
            C_CORE --> C_KERN --> C_RISK --> C_VENUE
        end

        subgraph PRED["Domain 3: Prediction (Phase 9 全栈)"]
            direction TB
            P_DATA["Polymarket CLOB L2 + Barrier L2 录盘<br/>Deribit BGK 一触式期权隐含曲面"]:::data
            P_KERN["v2 真实扣费/Gas 账本 · 组合锁利套利<br/>Route A 慢盘 LP · 因果校准引擎"]:::pred
            P_RISK["零信任 CLOB 门禁 ($50 硬顶 · EIP-712)<br/>跨币高 Beta 硬锁 · 币安 WAL 防篡改"]:::guard
            P_VENUE["Polymarket CLOB · Binance 预测 SAPI"]:::store
            P_DATA --> P_KERN --> P_RISK --> P_VENUE
        end
    end

    subgraph RUNTIME["物理账本分轨存储与全局熔断 (.runtime/quant_system/)"]
        direction LR
        RT_T[("tradfi/<venue>/")]:::store
        RT_C[("crypto/<venue>/")]:::store
        RT_P[("prediction/ (v2 + archives)")]:::store
        KS{{"KILL_SWITCH<br/>撤开仓 · 严守 reduceOnly/SELL"}}:::guard
    end

    CLIENTS --> GATEWAY
    GATEWAY --> DOMAINS
    GATEWAY --> RESEARCH
    MCP -.->|"只读审稿 / 巡检 / 科研"| RESEARCH
    RO_DATA --> RO_KERN --> RO_EDFS --> RO_SHAD
    RO_SHAD -->|"仅经人工审批通过配方"| T_KERN
    RO_SHAD -->|"仅经人工审批通过配方"| C_KERN
    TRADFI --> RT_T
    CRYPTO --> RT_C
    PRED --> RT_P
    KS -.->|"Fail-Closed <=1s"| T_RISK
    KS -.->|"Fail-Closed <=1s"| C_RISK
    KS -.->|"Fail-Closed"| P_RISK

    classDef desktop fill:#0f2942,stroke:#38bdf8,stroke-width:2px,color:#f8fafc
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
|                        PrismQuant / Lumen OS 2.0 Presentation & Control Plane                             |
| [Win11 Native Desktop Preview (.NET 10 + Avalonia + Skia 120fps)] <-> [Web 8-Lang] <-> [42 CLI] <-> [MCP] |
| [127.0.0.1:8770 Gateway | pre_auth/csrf | routes_institutional.py | Shadow Decide | PrismVault Zero-Trust]|
+-----------------------------------------------------------------------------------------------------------+
                                                      |
                          +---------------------------+---------------------------+
                          |                                                       |
                          v                                                       v
+---------------------------------------------------+   +---------------------------------------------------+
|  DOMAIN A: TradFi (US Equities / Options / SEC)   |   |    DOMAIN B: Crypto (7x24 Spot / USD-M Perps)     |
|---------------------------------------------------|   |---------------------------------------------------|
| Engine: All-Weather HRP (12-Slot) & Pure-Math CTA |   | Kernel: Meta-Carry 4h (6-Slot) & Alpha-X Core     |
|  - 5 US Brokers First (Yahoo Fallback) + OPRA GEX |   |  - Exchange-First Feed (Binance 451 -> OKX)       |
|  - PIT FRED/SEC Form 4 & 8-K + EDFS Air-Gap       |   |  - AS-OFI / Almgren-Chriss Execution Alpha Lab    |
|  - CSCV/PBO + HRP + GP-2013 + Man AHL 2015        |   |  - QueueAwarePerpSimulator (Single-Deduction Fill)|
|  - 5 Core Strategies + Custom .py 6-Gate AST      |   |  - Deterministic client_order_id + Baseline Delta |
|---------------------------------------------------|   |---------------------------------------------------|
| Risk Guard: risk/gate.py + LiveBroker fsync WAL   |   | Risk Guard: FuturesRiskGuard (7 Hard Locks)       |
| Live Gate : 90d Freeze | <=$100 | <=1s Kill Watch |   | Hard Cap  : ISOLATED | 3-Slot Dir / 6-Slot Hedge  |
| Venues    : Schwab | IBKR | Alpaca | Tradier | MM |   | Venues    : Binance | Bybit | OKX + 4 Alt Perps   |
| Storage   : .runtime/quant_system/tradfi/<venue>/ |   | Storage   : .runtime/quant_system/crypto/<venue>/ |
+---------------------------------------------------+   +---------------------------------------------------+
                          ^                                                       ^
                          +---------------------------+---------------------------+
                                                      |
+-----------------------------------------------------------------------------------------------------------+
|            DOMAIN C: Prediction (Phase 9 Full-Stack) + Lumen OS 2.0 Research OS & EDFS Sandbox            |
|-----------------------------------------------------------------------------------------------------------|
| [Prediction ] CLOB ($50 Cap / EIP-712) | Deribit BGK | Barrier L2 | v2 Real-Fee Ledger | High-Beta Lock   |
| [Research OS] DuckDB + 14 Hypotheses | Route A/B (Carry / SEC / IS Lab) | Shadow-to-Live Human Approval   |
| [EDFS / Safe] permanent_ctx + AppContainer/POSIX Zero-Pickle Sandbox | DSR/HAC | 1,379 Tests / 234 Mods   |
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

## 7. Clean Modular Engineering, Native Desktop Preview & Zero-Build Web Architecture（清洁分层、原生桌面端预览版与零构建 Web 架构）

为保障长周期开源协作的可维护性与无分层倒置（Zero Layer Inversion），核心服务、协议层、Windows 11 原生桌面端与本地 Web 操作台采用严格的职责切分，并由 AST 架构契约守卫（`scripts/check_module_contracts.py`：**234** 个受控模块、**793** 条模块级依赖边、**0** 违规）、只读前端审计（`scripts/frontend_audit.py`：**9 个纯 LF JS 模块总计 `1,510,146 B`**、**1,124** 个 DOM 键、**0 WARN / 0 FAIL**）与 **1,379** 项离线自动化回归测试（Windows/Linux × Python 3.11/3.12 全绿）共同护航：

1. **Windows 11 原生桌面端预览版（`desktop-win/PrismQuantDesktop/`，`v0.41.0 Preview`）**：
   - 基于 **.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI** 原生工程（`95` 源码文件 / `49,753` 行 / `14` 项内嵌资产（13 家官方券商 Logo）+ 7 份外置语言包，零网页套壳），清晰分层为 `Views/`（12 大视图含 `LumenMissionControlView`、`HomeView`、`MarketView`、`TradeView`、`CryptoView`、`ResearchView`、`PredictionView`、`RiskVaultView`、`JournalView`、`SettingsView`）、`Controls/`（19 个自研 Skia/UI 控件）、`Services/`（27 个核心服务含双级令牌 `PrismApiClient`、120fps `MotionEngine`、`DesktopCacheService`、`NotificationCenterService`、`VenueBrandLogos`、`AudioRadarService`、`BackendHostService`）与 `Dialogs/`（6 个原生毛玻璃弹窗）。
   - 配套 **Inno Setup 6 自包含免前置安装向导（`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`）** 与免安装便携包（`PrismQuant-Windows-x64-Preview.zip`），由 `release.yml` 自动构建并随 Release 同步上架。
2. **统一加密交易所底层协议栈（`quant_system/venues/crypto_protocol.py`）**：
   - 将 Binance（Spot / USD-M Omni / Prediction）、Bybit V5（Spot / Linear）与 OKX V5（Spot / Swap）的 **HMAC-SHA256 签名**、**`sha256_hex` 幂等键摘要**、**进程级时钟漂移校准**与**幂等 `GET` 热备轮转**收敛至单一协议原语模块。
3. **领域配置服务下沉与 CLI 子包拆解（`settings_service.py` + `quant_system/cli/`）**：
   - 领域层 `quant_system/settings_service.py` 独立承载配置快照、12 家渠道官方域名白名单（含 Moomoo OpenD）、开发者 69 项参数覆写与密钥脱敏持久化（零 UI 反向依赖）。
4. **模块化 HTTP 路由与零构建外置前端（`quant_system/dashboard/`）**：
   - 后端拆分为 `server.py`、`auth.py`、`status_builder.py`、`risk_overview.py`、`routes_institutional.py`、`routes_security.py`、`routes_trading_settings.py`、`routes_prediction_lab.py`、`routes_research_os.py`、`routes_agent_harness.py`、`routes_trading_terminal.py`，实行 `pre_auth_token`/`csrf_token` 双级隔离、预压缩 `gzip`/`ETag` `304`、统一 SSE（`/api/stream/events`）与 SQLite WAL 增量审计索引。
   - Web 前端坚持**零 npm 构建链、100% 离线可审计**，通过 `.gitattributes` 全平台锁定 LF 换行，9 个核心 JS 模块总量 **`1,510,146 B`** + 按需懒加载 `locales/en_backend_rules.json`（**1,124 个 DOM 键、0 未定义**）。

---
## 8. `v0.12.0` – `v0.41.0` 跨代际架构升级全景

1. **全仓契约治理、零绕过认证与测试基线（`v0.20.0 – v0.35.0`）**：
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
8. **`v0.35.0` — 六大私募多机构数学内核、共同重叠期正交母组合与全天候模拟盘同源实装**：
   - **多机构纯数学核（`research_os/institutional_math.py`）**：落地 Bailey-Borwein-López de Prado-Zhu (2017) **CSCV/PBO**（边界强制 `purge_bars + embargo_bars` + 平坦高原透明诊断）、López de Prado (2016) 零逆矩阵 **HRP 层次风险平价**、Two Sigma **逐期因果截面正交化** 与严格因果 **Meta-Labeling 元标签下注缩放**（`s <= t - horizon - embargo` 永不翻转一阶方向）。
   - **多机构组合引擎与共同重叠期正交母组合（`institutional_portfolio_engine.py`、`multi_pod_service.py`）**：内置 4 套低自由度（`<= 4`）机构预设（含 `bridgewater_antonacci_allweather` 负趋势自动泊入 `SHY/IEF/TLT/GLD` 避风港），支持 `"maker_mixed"` 混合摩擦 + 强制 `2.0×` 压测 + 80/20 + 纯 OOS DSR + 9 邻域 CSCV/PBO；修复正统 Choueifaty-Coignard 共同重叠期 `DR >= 1.0` 与独立 `overlap_only_audit`，新增 `select_orthogonal_pods()` 去共线精选及只读 `GET /api/research/multi-pod/blueprint`（`paper_only=True`）。
   - **10 大预注册假说、美股全天候模拟盘同源实装与运维守护修复**：扩容 `configs/hypothesis_registry.yaml` 至 10 条强 Schema 假说，诚实累加 `n_trials_audit`、打通 EDFS 试错记账与零信任服务端重算 `POST /api/research/hypotheses/promote`；美股模拟盘 `STRATEGY_REGISTRY` 同源注册 `allweather_hrp_dual_mom`；新增 `tradfi_opra_options_sync` 每日 OPRA 自动同步与历史回灌、美股 `tradfi_50 × 1d` / 加密 `crypto_broad × 1h` 域解耦与美股 0 佣金摩擦口径，并根治 `pquant up --all-markets` 抢锁互杀与 `probe_http()` 误报 `401` 故障。
9. **`v0.40.0` — Lumen OS 2.0：Windows 11 原生桌面端公开预览版、机构级后端中台、预测市场 Phase 9 与双域执行层同源对齐**：
   - **Windows 11 原生桌面端公开预览版（`desktop-win/PrismQuantDesktop/`，`71` 源码文件 / `31,991` 行）**：首发零网页套壳 `.NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI` 客户端，支持深浅色真·Win11 亚克力/云母毛玻璃、PerMonitorV2 4K 渲染、透明亚克力版 TradingView Lightweight Charts v5、**Lumen OS 2.0 专属能力**（三市场共振作战墙、AI 副驾驶抽屉、Spotlight 聚光灯闪电预览、纯 PCM 交易大厅声效雷达、蒙特卡洛经验块自助压力测试室）、12 家官方原版高清券商 PNG Logo、嘉信 7 天令牌健康度倒计时、2026 旗舰 LLM 动态清单、本地 `.py` 策略选择器、开发者 69 项底层参数控台、持久化通知中心、5 步出厂引导向导与 Inno Setup 6 一键安装向导 `PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`。
   - **机构级桌面后端中台、影子盘审批与第 12 家券商（`routes_institutional.py`, `shadow_paper_bridge.py`, `trading_terminal/service.py`, `venues/moomoo_client.py`）**：落地 6 条机构级端点（真实账本敞口与盈亏拆解禁用合成先验、实盘/纸盘对账、OPRA 真实期权链、加密 Carry 雷达、实时上下文 AI 副驾驶）、`ShadowPaperBridge.decide_live_candidate()` 人工审批门禁、下单终端 Fail-Closed 加固，以及 Moomoo / 富途 OpenD 券商接入（全仓 12 家交易渠道）。
   - **预测市场 Phase 9 全栈机构级重构与执行层槽位对齐（`quant_system/prediction/`, `execution_fsm.py`, `crypto_runner.py`, `runtime_config.py`）**：13 个预测引擎超 4,000 行重构加固（CLOB `$50` 硬顶、EIP-712 校验、Deribit BGK 一触式定价、Barrier L2 录盘、v2 真实扣费/Gas/早退滑点账本、跨币高 Beta 硬锁、币安 WAL 防篡改）；加密 `meta_carry_4h` 多空对冲开放 6 槽对齐（单边严守 3 槽 / 熔断 1 槽）并还原美股 `allweather_hrp_dual_mom` 原生 12 槽分散配置（`230` 模块契约 / `771` 边 / `1,282` 项全绿测试）。
10. **`v0.41.0` — AlphaForge（CADS）、Deribit 障碍定价加固、零信任 P0 清零、科研完整性验证与 Windows 内嵌引擎一体机**：
   - **Research OS 科研严谨性**：严格因果 2D 面板代数、因子法医尸检与 GP-2013 闭式 tau、Purged WF / CPCV PBO（M≥4 真实基准）/ DSR+HLZ / DM & Ledoit-Wolf HAC 门禁、逐折重训、训练尾段增量审核、负贡献因子自动淘汰退回纯基线，以及真实历史因子消融与跨代进化对照实验。
   - **预测市场、执行与安全**：Deribit 1m 障碍监控 / 偏度跳跃去偏 / 近端插针护栏；覆盖实盘、纸盘、预测账本、安全沙箱与桌面契约的 40 项零信任 P0/P1 回归修复。
   - **桌面端与打包**：Windows 内嵌 Python 3.12.8 一体机安装包、平铺工作区 / 引擎停靠抽屉 / AlphaForge 严谨性面板、7 份外置语言资源与实时文本翻译钩子。
   - 实测基线：**234** 个受控 Python 模块、**793** 条模块级依赖边、**1,379** 项自动化测试（**191** 个测试文件）、**95** 份桌面端 C#/AXAML 源文件 / **49,753** 行、**9** 个 Web JS 模块合计 **1,510,146 B**。

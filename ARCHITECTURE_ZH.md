# PrismQuant Architecture Whitepaper / 系统架构白皮书

> [English](ARCHITECTURE.md) · **简体中文**
>
> **PrismQuant v0.30.0 · Lumen OS 1.5 · Dual-Domain Physical Isolation · Custom `.py` Strategy Plugins (AST Sandbox) · 6-Layer Risk Command Center · Zero-Bypass 3D Prism Auth · 10-Client Local MCP**  
> **PrismQuant v0.30.0 · Lumen OS 1.5 · 双顶级域物理隔离 · 自定义 `.py` 策略插件（AST 安全沙箱） · 六层纵深风控中心 · 零绕过 3D 光学三棱镜认证 · 10 端本地 AI MCP**

---

## 1. Executive Overview（架构总览）

**PrismQuant（当前版本 `v0.30.0` · 搭载 Lumen OS 1.5 工作台）**采用**本地优先（Local-First）**与**双顶级域物理隔离（Dual-Domain Physical Isolation）**架构，将 **传统金融（TradFi：美股、ETF、OPRA 期权、SEC 另类数据）** 与 **加密货币（Crypto：现货、U 本位永续合约、7×24 全天候微结构执行）** 以及 **预测市场（Prediction：Polymarket）** 在数据路径、账本状态、自研内核与风控闸门层面彻底解耦。

在软件栈层面，**Lumen OS 1.5** 是 PrismQuant `v0.30.0` 的统一研究与控制操作面，涵盖 6 步研究工作台（本地 DuckDB L2/L3 富微观数据仓、2×6 12-KPI 诊断条、Point-in-Time 防未来泄漏闸门、四维因果 AST 因子工坊、严格因果 4-State HMM、自定义日期两阶段极速回测 `Stage A vs Stage B` 及影跑实盘候选闭环）、Pure-Math CTA × Alpha-X v3 主执行链 + **自定义 / 第三方 `.py` 策略插件体系**、独立 **3×2 六层风控中心**、**Android 16 Material You + 经典双 UI 风格**、8 语种零刷新 Web/CLI 控制台、**零绕过本地管理员认证（防删文件篡改锁 + 60fps 3D 光学三棱镜门户 + 5 步新手引导）**、PrismVault 零信任密钥金库，以及对接 **10 大本地 AI 编程客户端** 的原生 STDIO MCP 接口。

---

## 2. Dual-Domain & Dual-Kernel Architecture（双顶级域物理隔离与双自研内核架构图）

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph UI["Control Plane & Security Boundary (127.0.0.1:8770)"]
        CLI["pquant CLI & 8-Language REPL<br/>(quant_system/__main__.py, quant_system/cli/)"]
        DASH["Modular DashboardServer + Lumen OS Console<br/>Host/Origin/CSRF/CSP Guard<br/>(dashboard/server.py + status_builder + routes_*)"]
        VAULT["Cross-Platform Secret Vault & PrismVault<br/>Windows DPAPI (AQS1) · POSIX AES-256-GCM (PQS2 / PQV2)<br/>(secrets_store.py, security/sovereign_vault.py)"]
    end

    subgraph RESEARCH["Lumen OS 科研工作台与防过拟合底座 (quant_system/research_os/)"]
        RO_PIPE["DuckDB 富数据仓 · 33 维微结构特征<br/>四维因子实验室 · Stage A/B 快速回测 · 严格因果 HMM"]
        RO_STAT["防过拟合与科学证伪账本<br/>overfit_metrics.py (DSR & 高原评估)<br/>0/35 证伪台账 (evidence_ledger.py)"]
        RO_AI["只读 AI 风控网关 (quant_system/llm/)<br/>新闻红黄绿三色风险门控"]
    end

    subgraph DOMAINS["Dual-Domain Physical Isolation & Execution Engines（双顶级域物理隔离）"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (US Equities / Options / SEC)"]
            T_KERN["Pure-Math CTA × 美股策略引擎<br/>quant_system/research_os/cta_engine.py<br/>quant_system/strategy/ (intraday_pulse · registry · dynamic_universe)"]
            T_DATA["研究与点时守卫层：<br/>quant_system/data/pit_guard.py (<=2024-12-31)<br/>quant_system/backtest/ · options/ · altdata/"]
            T_RISK["TradFi Gate & Live Lock:<br/>quant_system/risk/gate.py (check_order)<br/>check_live_gate (90d/60td, <=$100, 1.0x)"]
            T_VENUE["Venues: Charles Schwab OAuth · IBKR Gateway · Alpaca · Tradier"]
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 Spot / USD-M Perps)"]
            C_KERN["Alpha-X 微结构与队列仿真引擎 (quant_system/prism_core/alpha_x/)<br/>crypto_runner.py (纯数学 VPIN/Hawkes 护盾) · regime_router.py<br/>queue_sim.py: QueueAwarePerpSimulator & 阶梯 MMR<br/>pure_math_cta_crypto.py · live_reconcile.py"]
            C_CORE["Realtime & 统一合约适配器 (prism_core/ & venues/perps/)<br/>RFC 6455 TLS WS (ws_stream.py) · OmniExchangeAdapter<br/>ConvexityExecutionFSM · FuturesPaperBroker"]
            C_RISK["7-Lock Perpetual Risk Guard:<br/>FuturesRiskGuard (futures_risk_guard.py)<br/>ISOLATED · 3x/10x Sandbox (Opt-in <=125x) · STOP_MARKET · 2.2x Liq Buffer"]
            C_VENUE["Venues: Binance · Bybit V5 · OKX V5 · Perp Registry"]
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
|             Lumen OS 科研工作台与防过拟合底座 (research_os/)                                       |
|  [Research OS] DuckDB 富数据仓 · 33 维微结构特征 · 四维因子诊断 · Stage A/B 快速回测                |
|                严格因果 HMM · Pure-Math CTA · 影跑直通实盘桥 · DSR/高原校验 (overfit_metrics)       |
|  [只读叠加层]   纯数学 RMT 漂移、本地 OPRA GEX / SEC 8-K 与反挡车阈值保护 (lab_risk_overlay.py)      |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. 核心科研、微观执行与队列仿真支柱

### 3.1 Pure-Math CTA、PIT 封口守卫与防过拟合统计（`quant_system/research_os/` & `data/pit_guard.py`）

1. **严格点时样本封口守卫（`quant_system/data/pit_guard.py`）**：
   - 将历史 DuckDB/Parquet/CSV 加载物理锁定在 `<= 2024-12-31` 上限内，并严禁打开 `holdout/` 封存目录，越界直接 Fail-Closed 抛出 `OutOfRange`。
2. **80% IS / 20% OOS 硬切分与严格因果 HMM（`research_os/hmm_regime.py`）**：
   - 强制 80% 样本内训练、20% 样本外盲测，全序列体制标签严格采用前向滤波 $P(S_t \mid X_{1:t})$，彻底隔离后向平滑与 Viterbi 未来泄露。
3. **缩水夏普比率 DSR 与参数高原稳健度（`research_os/overfit_metrics.py`）**：
   - 结合 Bailey & López de Prado 缩水夏普比率（`compute_deflated_sharpe_ratio`）与邻域参数高原评分（`score_parameter_plateau`）惩罚多重试错偏差。

### 3.2 Alpha-X 微结构执行与队列排位仿真（`quant_system/prism_core/`）

1. **队列排位感知撮合器 `QueueAwarePerpSimulator`（`alpha_x/queue_sim.py`）**：
   - 追踪每笔静息限价单（`RestingMakerOrder`）的 `queue_ahead_usd` 前排队列深度，仅当实际主动成交量穿过 `limit_price` 且消耗完前排队列后才按真实剩余流比例成交，并计入逆向选择滑点惩罚 `adverse_selection_bps`，彻底终结“触价即 100% 成交”的 OHLCV 假象；内置分档维持保证金率阶梯 `get_tiered_mmr()` 逐仓强平价计算。
2. **纯数学本地微结构护盾（`alpha_x/crypto_runner.py::_LocalPulseShield`）**：
   - 实时计算 VPIN 毒性桶失衡、Hawkes 脉冲强度与买卖点差扩展度，触发高毒流或宽点差时自动外扩 Maker 安全挂单偏移量。
3. **零依赖纯 Python RFC 6455 TLS WebSocket（`realtime/ws_stream.py`）与统一合约适配器（`venues/perps/`）**：
   - 纯标准库 `socket` + `ssl` + `struct` 实现 RFC 6455 帧加掩码/解析与时钟漂移校准，统一收敛 Binance / Bybit V5 / OKX V5 适配器。
4. **Alpha-X 四体制凸性执行与合约模拟账本（`prism_core/alpha_x/` & `crypto_derivs/`）**：
   - `route_regime_signal()` 划分 `SQUEEZE_BREAKOUT`、`LIQUIDATION_REVERSION`、`FUNDING_REVERSAL` 与 `CHOP_NO_TRADE`，联动 `ConvexityExecutionFSM` 与 `FuturesPaperBroker` 执行逐仓撮合。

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
2. **领域配置服务下沉与 CLI 子包拆解（`settings_service.py` + `quant_system/cli/`）**：
   - 领域层 `quant_system/settings_service.py` 独立承载配置快照构建、开发者参数覆写、双层 URL 安全校验与密钥脱敏持久化（零 CLI/Web UI 反向依赖，由 AST 架构测试硬性守卫）；
   - 交互式操作台按职责拆分为轻量主入口 `cli/console.py`、只读遥测与体检 Mixin `cli/telemetry_cmds.py`、配置/风控交互 Mixin `cli/config_cmds.py` 与双语辅助 `cli/i18n.py`。
3. **模块化 HTTP 路由与零构建外置前端（`quant_system/dashboard/`）**：
   - 后端服务拆分为精简网关 `server.py`、本地零绕过认证 `auth.py`、状态聚合器 `status_builder.py`、风控中心 `risk_overview.py` 及业务路由模块（`routes_security.py`、`routes_trading_settings.py`、`routes_prediction_lab.py`、`routes_research_os.py`、`routes_agent_harness.py`、`routes_trading_terminal.py`），并搭载内存预压缩 `gzip` / `ETag` `304`、`?v=<hash>` 自动防缓存、统一 SSE 事件流（`/api/stream/events`）与 SQLite WAL 增量审计索引（`engine/event_index.py`）；
   - 前端坚持**零 npm 构建链、100% 离线可审计**原则，支持 **Android 16 Material You** 与 **经典流光玻璃** 双设计风格一键切换，拆分为语义化骨架 `index.html`、`styles.css`、8 语种词典 `i18n.js` + `locales/{de,es,fr,ja,ko}.json`（**1,044 个 DOM 键、0 未定义**）、`kline_chart.js`、`research_os.js`、`trading_terminal.js`、`risk_center.js`、`app_core.js`、`settings_extras.js`、`app_panels.js` 与 `onboarding.js`（9 模块确定性静态管线）。
4. **研究审计公共档案与零密钥即跑示例（`docs/research/falsification_ledger.json`, `examples/quickstart_demo.py`）**：
   - 提供带 `ensure_parquet_max <= 2024-12-31`（`quant_system/data/pit_guard.py`）历史封口守卫的科学证伪台账，并附零密钥快速演示 `examples/quickstart_demo.py`。

---

## 8. `v0.12.0` – `v0.30.0` 跨代际架构升级全景

1. **18 万行代码 A+B+C 全量瘦身与模块契约治理**：系统性清理冗余胶水与过时路径，将受控架构收敛至 **198 个受控模块、649 条模块级依赖边、0 层级违规**（由 `scripts/check_module_contracts.py` 与 CI 强守卫）。
2. **自定义 / 第三方 `.py` 策略插件体系（`quant_system/strategy/custom_loader.py`）**：
   - 无需先接 AI Agent MCP，用户可直接通过 **设置 → 策略库与标的池**（上传 `.py` / 在线粘贴代码 / 扫描 `runtime/user_strategies/` 目录 / 下载标准模板 `custom_vol_momentum_demo.py`）或 CLI `strategy import <file.py>` 热加载自己的与第三方量化策略；
   - **强制 AST 双重安检（Fail-Closed）**：导入前静态拦截危险系统/网络/IO 模块及内置调用（`os`、`subprocess`、`socket`、`requests`、`eval`、`exec`、`open` 及 dunder 沙箱逃逸），并拦截 `.shift(-k)` / `.bfill()` 等未来函数（精确报错至行号）；权重输出自动清洗归一化至 `[0, 1]`，默认模拟盘准入且全程受六层硬风控兜底。
3. **零绕过本地管理员认证、3D 光学三棱镜门户与 5 步新手引导（`dashboard/auth.py`, `onboarding.js`）**：
   - 可选开启本地管理员锁屏（`scrypt` 随机盐哈希 + `HttpOnly` 会话 Cookie + 5 次失败锁定），并辅以 `.pq_admin_seal.json` **防删文件篡改锁（`AUTH_TAMPER_LOCKED`）**——手工删掉 `dashboard_auth.json` 也绝无法绕过密码白嫖已存券商密钥；
   - 忘记密码提供两条正规通道：① 绑定 **Authenticator 6 位动态码在线重置**（含二次密码确认）；② 不可逆 **恢复出厂设置**（输入 `RESET-PRISMQUANT` 触发 `KILL` 并彻底清零金库、密文密钥与配置）；
   - 配备零外部依赖 60fps 纯 Canvas **3D 光学三棱镜登录与 5 步引导舞台**及内置《[新手量化知识科普手册](docs/QUANT_BEGINNER_GUIDE.md)》。
4. **Lumen OS 1.5 核心王牌 · LLM大模型不规则动态不公平调度机制（EDFS）**：
   - 核心实现位于 `quant_system/research_os/edfs/` 与 `configs/scheduler_policy.yaml`，采用 `SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED` 事件驱动四态机，硬锁禁止静态历史空转（`allow_idle_polling: false`）；
   - 四级算力反向倾斜早停漏斗：`L0` 静态 AST/参数门禁与 `L1` `1.5×` 手续费粗筛 **0 LLM Token 秒杀 85–90% 劣质假设**，将 **85% 旗舰模型算力** 全部砸在 Top 5% 幸存者的含退市股 PIT 全量重算、`2×` 滑点冲击、跨市场盲测与全局 DSR 门禁上；
   - 配套 Append-Only 无偏有效分母记账（`L0=0.0`、`L1+=1.0`、自适应变异惩罚 `1.5×`）、四道硬熔断（日 L1+ 上限 `50`、变异深度 `max_mutation_depth=2`、日 Token 上限 `500 万`、连续 3 次报错熔断）与 **`2025+` 留出集物理气隙锁（`HoldoutAirGapError`）**。
5. **Crypto Alpha-X Phase 0–2、预测市场三支柱与 Project Razor 剃刀性能层**：
   - 加密 Alpha-X 补齐 CTA 冻结版本（`alpha_x_cta_v3_frozen_202612`）、逐币真实资金费率周期（1h/2h/4h/8h）、模拟盘 vs 回测漂移审计（`paper_drift_audit.py`，自动触发 EDFS P0）、含退市合约 PIT 归档与拆合乘数（`crypto_pit_universe.py`）、零下单现期套息影子账本（`carry_shadow_ledger.py`）、永久移除 `40×` 极端杠杆（全局封顶 `<=30×`，`>=5×` 强制 8 语种强平风险弹窗），并全面接入 TradingView Lightweight Charts 专业 K 线引擎；
   - 预测市场重构为三支柱数学架构：组合/逻辑约束套利（`combinatorial_arb.py`）、Deribit 期权隐含概率对齐与超级复制评估（`deribit_options_pricer.py`）、CLOB 5 重实盘安全门禁与配对 Brier 统计效力检验（`clob_live_executor.py`）；
   - **Project Razor（剃刀计划）** 全栈提速：HTTP/1.1 Keep-Alive + 预压缩首页缓存（`GET /` 热路径 **`28.3ms → 1.70ms`，16.6× 提速**）、指纹资源 `immutable` 强缓存、`/api/status` 跨秒 `304` 零重绘、`build_status_payload()` 提速 ~40%、后台标签零空转、隐藏域 DOM 剪枝与衍生品三大池 0ms/10ms 秒切 + 毛玻璃加载遮罩。
6. **Lumen OS 1.5 CLI 全面拉齐与 13 端本地 LLM大模型 Agent MCP Hub**：
   - 顶层 `pquant` 与交互台 `pquant console` 全面补齐 `perp [scan|alpha-x|drift|carry|pit|audit]`、`predict [scan|arb|deribit|gates|ledger]`、`scheduler [status|tick|reset]`、`survival [status|observe|clear]`、`risk`、`cta`、`strategy`、`agent`、`book`、`fast-backtest`、`auth`、`academy` 与 5 步 `wizard`；
   - 本地 MCP 一键配置扩容至 **13 大 LLM大模型客户端**（新增 **ZCode**、**Hermes**、**OpenClaw**）。

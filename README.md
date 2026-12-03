# PrismQuant

**简体中文** | [English](README_EN.md)

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Tests: 625+ Pytest Suite](https://img.shields.io/badge/Tests-625%2B%20Pytest%20Suite-0A9EDC.svg)](.github/workflows/ci.yml)
[![Local-First: Zero-Cloud](https://img.shields.io/badge/Local--First-Zero--Cloud-10B981.svg)](SECURITY.md)
[![Tri-Track: TradFi + Crypto + Prediction](https://img.shields.io/badge/Tri--Track-TradFi%20%2B%20Crypto%20%2B%20Prediction-8B5CF6.svg)](ARCHITECTURE.md)

> 📘 **核心操作文档**：[四层工业量化蓝图 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md) · [命令行与使用手册 (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md) · [实盘交易手册与风控铁律 (`docs/LIVE_TRADING_MANUAL.md`)](docs/LIVE_TRADING_MANUAL.md) · [架构白皮书 (`ARCHITECTURE.md`)](ARCHITECTURE.md) · [安全模型 (`SECURITY.md`)](SECURITY.md)

> **Point-in-Time Honest Research · Exact Geometric/Topological Operators · Multi-Venue Quant Terminal**  
> **零前视科学证伪纪律、精确几何/拓扑算子库与本地优先三市场量化终端**

PrismQuant 是一款面向专业量化开发者与自托管研究者的本地优先开源终端。全部行情解析、点时（PIT）回测、几何/谱算子推演、模拟/实盘独立账本与 NIST `AES-256-GCM` 凭据加密均运行于你的**本地主机**（Zero-Cloud Telemetry），通过物理隔离的 **TradFi（美股/期权/SEC）**、**Crypto（7×24 现货与 U 本位永续合约）** 与 **Prediction（Polymarket 预测市场）** 三大业务域，打通从学术假设预注册检验到风控执行的全链路。

| ☀️ 瑞士日间主题 (`Light`) | 🌙 机构暗夜主题 (`Dark`) |
| :---: | :---: |
| ![PrismQuant 日间主题总览](docs/assets/dashboard_zh_light.png) | ![PrismQuant 暗夜主题总览](docs/assets/dashboard_zh_dark.png) |

### ⚡ 5 秒零密钥体验（无需 API Key / 外部数据包）

克隆后可直接一键运行核心几何/拓扑数学算子与防前视守卫检验（或直接在 GitHub / Jupyter 打开预执行带内联矢量图的交互式 Notebook [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)）：

```bash
python examples/quickstart_demo.py
```

脚本将在 2 秒内现场演算并验证：
1. **精确 Vietoris-Rips $H_0/H_1$ 持续同调**（$\mathbb{Z}_2$ 边界矩阵列消元区分高斯噪声团与周期流形环）；
2. **三阶粗糙路径签名 Chen 恒等式**（机器精度 `< 1e-16`）与 **厄米特 Lévy 面积谱领滞识别**；
3. **对数域稳定化去偏 Sinkhorn 散度**（$S_\varepsilon(X, X) = 0$）与 **Entropic-WDRO 克隆拥挤惩罚定容**；
4. **`PrismFlow` 无前视因果算子集与 `PitGate(lag >= 1)` 显式滞后守卫** + **Bailey & López de Prado 多重检验缩水夏普（DSR）**；
5. **`PrismPulse` 限价单队列排位成交模型** vs. 传统 OHLCV 触价假成交幻觉对比。

> **模块成熟度与已知实盘限制诚实说明（`v0.10.0`）**：
> - **`Implemented`**：PIT 数据加载防越界、35 项预注册研究证伪档案与机读审计账本（[`docs/research/falsification_ledger.json`](docs/research/falsification_ledger.json)）、轻量 NumPy/SciPy 数学算子套件（含纯 NumPy 兜底）、本地 5 标签三语看板、全站 27 项纸面模拟调度与零密钥多源 AI 侦探 Agent；
> - **`Experimental`（已知实盘限制）**：实盘自动执行路径（TradFi Live / Crypto Alpha-X Live / Prediction CLOB Live）处于实验阶段且默认关闭。接入真实资金前请知悉当前 4 项已知限制：① 加密实盘引擎尚无后台周期性交易所仓位对账循环；② `POST_ONLY` 限价挂单暂未异步回查真实成交回执；③ Alpha-X 触发保本/吊灯追踪止损改价时暂未自动撤销重挂交易所服务端 `STOP_MARKET` 单；④ 安全金库的可选“永久解封”模式与 `switch_session_policy` 遵循“同 OS 用户信任边界”（默认关闭，若防范同机同用户恶意脚本请使用 `ttl <= 0` 纯内存模式）。**强烈建议先在纸面模拟盘前向运行至少 30 天，再评估实盘风险。**

### 为什么 PrismQuant 与众不同：拒绝晒过拟合假曲线（0/35 美股证伪 · 659 场预测实证 · 生存优先）

开源量化圈充斥着隐含未来函数、幸存者偏差与事后调参的“年化 200% 神话”。PrismQuant 把**防自欺（Anti-Overfitting Rigor）**与**生存优先（Room for Error）**刻在加载器、算子引擎、风控底座与看板最底层：
- **加载器硬锁死 `holdout/` 样本外禁区**：`research/data_layer/guard.py` 在 DuckDB 读取层强制截断 `<= 2024-12-31`，任何触碰 `2025+` `holdout/` 的代码直接抛 `OutOfRange` 异常终止。
- **`trials.csv` 7,974 行实验留痕与 H1–H35 全量公开证伪**：`docs/research/` 完整公开了 35 项预注册假设（动量、SEC PIT 基本面、9 轮严格 Purged 因果机器学习、176 万条 SEC Form 4 内部人交易、6 轮期权 VRP/LEAPS 凸性结构），每项假设各自执行 6 项严苛门槛与单假设 Bonferroni / DSR 校正（全局共留下 7,974 行实验记录）。最终 **0/35 通过全部 6 项门槛**，系统因此诚实地将线上美股默认基准维持为低摩擦 `SPY/QQQ` 等权持有（[`STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) · 机读 JSON 账本 [`falsification_ledger.json`](docs/research/falsification_ledger.json)）。
- **659 场真实 Polymarket CLOB L2 盘口证伪与战略换轨**：实录 24MB 真实盘口并直查官方 Gamma 结算后，诚实暴露了 5m/15m 加密快盘底层为 **Chainlink 60s TWAP**（用币安单点结算会产生 8.74% 错判，慢速 REST 5m Taker/Maker 在动态高费率与毫秒 HFT 逆向选择下期望值为负）。系统因此果断停用默认 5m 盲扫，升级至 **Route A 四支柱**（Deribit 期权曲面定价、慢速事件盘 0 费率官方 LP 做市、PrismMind 慢盘防幻觉执行、`/events/{id}` 全腿核验短期完备集套利）。
- **生存优先、杠铃隔离与反手痒纪律（`quant_system/survival_discipline.py`）**：把“波动是手续费而非罚款”、“绝不从短期小样本倒推能力”、“永远留足容错空间不被清出牌桌”落成看板顶部的跨三市场审计引擎——实时量化核心零杠杆复利层与实验沙盒层的杠铃比例、极端归零存活底线、累计摩擦税、相对“买完断网持有”基准超额及自愿 7/14 天前向静默观察期。
- **轻量科学计算栈精确数学算子（零重型外部求解器）**：基于 NumPy + SciPy 科学计算栈（核心算子内置纯 NumPy 兜底），不靠黑盒量化库堆砌名词——内置 $\mathbb{Z}_2$ 边界矩阵精确列消元 Vietoris-Rips $H_0/H_1$ 持续同调（`tda_homology.py`）、分段线性三阶截断路径签名与 Chen 恒等式/厄米特 Lévy 面积谱领滞（`rough_signature.py`）、对数域稳定化去偏 Sinkhorn 散度（`wasserstein_manifold.py`）与解析 Ledoit-Wolf + 有界单纯形 Bregman KL 镜面下降（`entropic_wdro.py`）。

---

## 核心技术突破与架构亮点

1. **双顶级域物理隔离与双自研内核（[`ARCHITECTURE.md`](ARCHITECTURE.md)）**
   - **传统金融自研内核 `PrismFlow-TradFi` & 秒级美股脉冲 `PrismPulse-US`（`quant_system/tradfi_kernel/`）**：零重依赖 `(T, N)` 张量 AST 表达式引擎（无前视因果算子集 + `PitGate(lag >= 1)` 显式滞后守卫 + 自动推导 `required_lookback` + `canonical_key` DAG 子表达式缓存）、RMT Marchenko-Pastur 谱去噪组合分配器（`SpectralManifoldAllocator`），并配备 **`intraday_pulse` 美股 1–2s 秒级短线微观动量引擎**（VWAP 锚定、订单流失衡、自动追踪止盈与换马执行），彻底摆脱 Microsoft Qlib 式私有 `.bin` 存储束缚。
   - **加密货币自研内核 `PrismPulse-Crypto`（`quant_system/prism_core/pulse_kernel/`）**：Cont-Kukanov-Stoikov OFI + `RollingVPINTracker` 毒性流 + `HawkesCascadeEstimator` 清算级联护盾 + 队列排位感知 `QueueAwarePerpSimulator` + Alpha-X / Funding Carry 全天候动态风险预算编排器（`PrismPulseOrchestrator`），配合零外部依赖纯 Python RFC 6455 TLS 亚秒级 WebSocket（`ws_stream.py`）与**热切代理毫秒直连自动恢复底座**，消除传统 OHLCV / QuantDinger 式限价触价假成交幻觉。
   - **预测市场多支柱全栈引擎（`quant_system/prediction/` · PrismPredict v4.0 Route A）**：
     - **支柱一 · Deribit 实时期权曲面定价（`deribit_options_pricer.py`）**：免密钥拉取 Deribit BTC/ETH 全链期权曲面，欧式门槛盘采用 **Breeden-Litzenberger 数字看涨价差法**（含波动率微笑斜率），美式单触及采用 **GBM 反射原理闭式公式**，叠加币安已闭合 1h K 线 `RV_7d / IV_ATM` 因果 VRP 校准，避免 Q 测度崩盘险溢价误导；
     - **支柱二 · 慢速事件盘官方 LP 双边做市（`slow_lp_maker.py`）**：严选高流动性低波动慢盘（剔除 5m/15m 快盘与体育滚球盘），按 Polymarket 官方二次方公式 $S=((v-s)/v)^2$ 挂 0% 费率 Post-Only 双边限价单，严格滞后 `lag>=1` 周期因果撮合并分项核算纯点差与官方 LP 奖励；
     - **支柱三 & 四 · `PrismMind` 慢盘防幻觉执行 + 全腿核验组合套利**：`PrismMind` 5-Agent 研投（0 幻觉 Evidence-ID 校验）直接接通慢速宏观盘 1/4 凯利建仓；[`combinatorial_arb.py`](quant_system/prediction/combinatorial_arb.py) 对多腿 NegRisk 事件并发拉取 `/events/{id}` 做 100% 全腿完备性核验并严控到期 $\le 14$ 天；
     - **官方 Gamma 真实结算与 5m 亚式 60s TWAP 观测**：所有到期持仓优先按 Polymarket 官方 Gamma 最终裁决结算（彻底告别币安单点假结算）；5m/15m 观测同步升级为零参数亚式 60s TWAP 定价，实盘通道受 EIP-712 五重门禁与 PrismVault 私钥托管保护。
   - **账本物理分轨**：所有运行态文件按 `.runtime/quant_system/tradfi/<venue>/`、`.runtime/quant_system/crypto/<venue>/` 与 `.runtime/quant_system/prediction/` 彻底隔离。

2. **V4.5 / V5 十维实验数学套件 & 三核自进化引擎（`quant_system/experimental/`）**
   - **Group A（几何路径与传染）**：粗糙路径三阶签名 & 厄米特 Lévy-Area 领滞网络（`rough_signature.py`）、Sliced-Wasserstein-2 测地流形（`wasserstein_manifold.py`）、3 核自激 Hawkes 传染临界度 $\eta(t)$（`hawkes_contagion.py`）、TDA Vietoris-Rips $H_0/H_1$ 持续同调（`tda_homology.py`）。
   - **Group B（谱动力学与分布鲁棒）**：SVD Koopman 谱分解（`koopman_dmd.py`）、4D Student-$t$ 鲁棒卡尔曼滤波（`kalman_state_space.py`）、Ledoit-Wolf Entropic-WDRO（`entropic_wdro.py`）、Marchenko-Pastur RMT + SPD Fisher-Rao（`rmt_fisher_rao.py`）。
   - **V5 Lab（期权曲面与对抗投委会）**：OPRA 做市商 GEX 磁吸墙 & Breeden-Litzenberger RND 左尾密度（`dealer_gex_rnd.py`）、Bull vs Bear vs CRO **红蓝对抗投委会**（对数几率 Bayesian 融合 + Shannon 熵定容，`adversarial_ic_debate.py`）、黑天鹅压力沙盒与抗过拟合审计。
   - **Group C（三核自进化）**：`SE-SymEvo` 符号基因与影子育苗隔离舱（样本外 $t \ge 1.6$ 方可晋升）、`FACI-AdaHedge` 保形在线博弈、`CSEvo` 反事实三宇宙平行影子账本赛马。

3. **5 大主流券商与交易所渠道 + Polymarket 预测市场**
   - **美股证券与期权**：**Charles Schwab（嘉信理财 OAuth）**、**Interactive Brokers（IBKR Client Portal Gateway）**。
   - **7×24 加密现货与衍生品**：**Binance**、**Bybit V5**、**OKX V5**（模拟盘支持 `$0` 免密钥公开实时行情直连；合约风控优先逐仓 `ISOLATED` [Bybit UTA 账户模式无法切换时如实回报 `UTA_ACCOUNT_MARGIN`]、默认推荐 `3x` / 沙盒默认 `10x` / 开启高倍沙盒后遵守交易所 `1x–125x` 合规上限并硬校验 `>= 2.2x` 强平缓冲；实盘路径标记为 `Experimental`）。
   - **预测市场专区**：`quant_system/prediction/` 支持 Polymarket Gamma 事件扫描、CLOB 盘口价差读取与凯利校准模拟账本。

4. **8 大 AI / LLM 模型网关（带原子预算锁 & 只过滤不下单）**
   - 内置 **DeepSeek 官方、OpenAI、OpenRouter、Google Gemini、阿里通义千问（百炼）、硅基流动（SiliconFlow）、Ollama 本地离线 `$0` 模型** 及 **自定义 OpenAI 兼容接口**。
   - LLM 仅负责新闻与 SEC 8-K 重大公告红/黄/绿风险灯过滤（红灯禁开新仓、黄灯减半、**永不拦截止损卖出**），并支持 `$0` 启发式自动降级。

5. **模块化本地安全看板与 PrismVault 实盘安全底座**
   - `http://127.0.0.1:8770/` 5 标签 Web 操作台与专业开发者 REPL（支持 `zh-CN` / `zh-TW` / `en` 三语实时切换）；
   - Windows DPAPI (`AQS1`) + POSIX `PBKDF2-HMAC-SHA256` (600,000 次迭代) + NIST **`AES-256-GCM`** (`PQS2` / `PQV2`) 双层加密存储，叠加 **PrismVault (`SovereignVault`)** 三槽密钥封装、离线 TOTP MFA、`OrderVelocityBreaker`、`TLSv1.2+` / TOFU 哨兵与密钥化 `HMAC-SHA256` 防篡改审计链，搭配严格 `Host`/`Origin`、会话 CSRF 与 `Content-Security-Policy` (`connect-src 'self'`) 防护。

---

## PrismVault 零信任实盘安全与宿主防护体系

为解决本地量化终端常见的“同机脚本窃取明文配置、高危提币权限 API 误接入、急停按钮锁死平仓或遭恶意爆破删库”等核心风险，PrismQuant 内置了 **PrismVault（`quant_system/security/`）** 纵深防御体系：

1. **用户自主可选开启的四要素零信任金库（`SovereignVault`）**：
   - 将是否开启安全金库与 TOTP MFA 的选择权交还给用户（未启用金库时，凭据仍受 Windows DPAPI / POSIX `AES-256-GCM` 基础加密保护，且急停恢复无需 MFA）；**一旦用户主动完成金库四要素初始化**，所有 `LIVE_TRADING_SECRET_KEYS` 立即独占路由至加密金库并开启实盘解封与急停 MFA 强认证：
     - **交易主密码**：$\ge 10$ 位且同时包含字母与数字；
     - **$\ge 2$ 道安全问题**：原生支持中文与英文问答，经过 NFKC Unicode 规范化与首尾空白/英文大小写归一；
     - **离线 `.pqkey` 160-bit 恢复密钥**：生成 `PQSK-XXXX-...` 格式高熵密钥（32 字符无歧义 Base32 字母表，去除 `I/O/0/1`），支持一键保存为 `prismquant-recovery.pqkey` 离线冷备；
     - **纯本地零外网 SVG 二维码 TOTP MFA**：内置纯 Python ISO/IEC 18004 Level-L 编码器与 GF(256) Reed-Solomon 纠错，直接本地渲染 `otpauth://totp/...` 内联 `<svg>` 二维码接入 **Google / Microsoft Authenticator**（RFC 6238，含持久化 30 秒同窗防重放缓存），密钥永不经过任何外部二维码服务。
2. **三槽 NIST `AES-256-GCM` 信封加密、主密钥物理分离与内存原地清零**：
   - **双层标准加密结构**：外层采用 Windows DPAPI (`AQS1`) 或 POSIX `PBKDF2-HMAC-SHA256` (600,000 次迭代，主密钥独立存放于 `~/.config/prismquant/master.key`，与 `.runtime/secrets` 密文目录物理隔离) + **`AES-256-GCM`** (`PQS2`)；内层使用 `scrypt (N=16384, r=8, p=1)` 与 **`AES-256-GCM`** (`PQV2`) 将 32-byte 随机 DEK 独立封装进**交易主密码槽**、**安全问答槽**与 **`.pqkey` 离线恢复密钥槽**落盘（`sovereign-vault.pqv`）。
   - **内存原地清零与有界会话租期（信任边界透明披露）**：解封态 DEK 驻留于可变 `bytearray`；**若需防范同 OS 用户恶意脚本窃取，请选择 `ttl <= 0` 纯内存模式（零磁盘 `.session` 票据落地）**。启用持久化会话票据（上限 `24h`，经本机硬件密钥 + `AES-256-GCM` 双重封装）旨在避免重启重复解封，手动封存、急停或到期立即粉碎票据并逐字节清零内存。
3. **`KILL` 保留平仓逃生通道、强认证恢复与非破坏性防爆破强锁**：
   - **急停不堵死止损逃生**：确认 `KILL` 后立即写入 `KILL_SWITCH`、原子降级 `execution_mode = "paper"` 并触发 `seal_and_zeroize(emergency=True)`；风控门严格拦截一切 `BUY` 开新仓与无仓裸卖空，**同时始终放行已有持仓的保护性 `SELL` / `reduceOnly` 平仓止损委托**。
   - **金库启用时的急停强认证恢复与防恶意删库 DoS**：当金库处于已启用状态时，`POST /api/resume` 强制校验 **Authenticator 6 位动态码 + 三槽凭证之一**（未通过返回 `403 MFA_RESUME_REQUIRED`）。连续输错触发阶梯冷却（3 次 `15s`、4 次 `60s`、5 次 `900s` + 急停锁）；达 **$\ge 6$ 次失败**时进入 **`3600s` 非破坏性硬锁定（`VAULT_BRUTE_FORCE_LOCKED`）**，冷却后须凭 `.pqkey` 离线 160-bit 恢复密钥 + TOTP 解锁；Web `/api/security/factory-wipe` 同样强制校验所有权且绝不自动清除激活态 `KILL_SWITCH`。
4. **提币权限红灯阻断、幂等单号对账、TLS/TOFU 哨兵与水线防截断 `HMAC-SHA256` 审计链**：
   - **交易所 API 提币权限红灯自动阻断（`audit_exchange_api_permissions`）**：切换实盘前自动探测 Binance / Bybit V5 / OKX 只读权限接口，检测到提币或内部划转权限立即以 `403 API_SCOPE_BLOCKED` 拒绝放行（美股券商 OAuth 会话如实披露 `scope_verifiable: false`）；
   - **实盘账实同步与断路器**：全渠道注入幂等 `clientOrderId`，模拟盘进程物理硬锁 `allow_live_execution=False`，实盘开仓接入 `FuturesRiskGuard` 校验与 `OrderVelocityBreaker`（60 秒最多 `8` 笔、限价偏离 `<= 3.0%`）；
   - **`TLSv1.2+` 与 TOFU 证书指纹哨兵（`HostSecuritySentinel`）**：通过 `POST /api/security/audit-verify` 执行本机安全体检（传入 `check_tls: true` 可实时对活跃外部交易端点执行 `TLSv1.2+`、X.509 有效期与 **TOFU 证书指纹钉扎 `tls_cert_pins.json`** 巡检）；
   - **密钥化 `HMAC-SHA256` + 防截断水线审计黑匣子（`TamperEvidentAuditChain`）**：全量安全事件脱敏后按前后哈希咬合叠加主机密钥 `HMAC-SHA256`（`entry_hmac`）写入 `security_audit_chain.jsonl`，并同步写入带 HMAC 签名的独立水线锚点，可检测删尾行、清空文件与 v1 降级伪造篡改。
5. **CLI 安全金库与急停命令**：
   - `pquant vault --action status`：查看金库状态、租期与审计哈希链校验结果；
   - `pquant vault --action seal`：立即封存金库、原地清零内存密钥并降级回 `paper` 模式；
   - `pquant vault --action wipe --confirm "WIPE VAULT"`：主动销毁金库并清除托管实盘 API 密钥（亦支持 `"销毁实盘金库并重置"`）；
   - `pquant kill` / `pquant resume`：命令行激活或解除 `KILL_SWITCH`（金库启用时，实盘恢复与密钥读写仍受金库封存/急停锁与 Web MFA 门禁严格约束）。

---

## 快速开始（4 种启动方式）

### 方式一：Windows 一键启动脚本（`scripts/windows/`）

仓库在 `scripts/windows/` 目录下预置了 4 个开箱即用的 `.bat` 批处理入口（需先在 `.venv` 中就绪依赖）：

| 脚本路径 | 核心用途 |
| --- | --- |
| `scripts/windows/start_dashboard.bat` | **推荐**：拉起 `127.0.0.1:8770` Web 监控看板与操作台 |
| `scripts/windows/start_crypto_paper.bat` | 启动 `Alpha-X` 7×24 加密合约模拟进化引擎（`$0` 公开行情即可运行） |
| `scripts/windows/health_check.bat` | 上线前 100% 只读体检（渠道连通性、AI 网关、新闻流、交易时段） |
| `scripts/windows/emergency_kill.bat` | 立即写入 `KILL_SWITCH`，全局熔断一切新开仓委托 |

### 方式二：Linux / macOS 一键脚本（`./scripts/prismquant.sh` & `make`）

POSIX 环境（Linux / macOS）可直接使用统一启动脚本与 `Makefile`（自动探测 `.venv/bin/python` 或系统 `python3`）：

```bash
chmod +x scripts/prismquant.sh

# Makefile 快捷目标
make setup          # 创建 .venv 并安装可编辑包与 pytest
make dashboard      # 启动本机监控看板 (127.0.0.1:8770)
make paper          # 启动模拟盘引擎
make crypto         # 启动 Alpha-X 7×24 加密合约模拟进化守护进程
make bench          # 运行 PrismFlow + PrismPulse 双自研内核基准评测
make health         # 执行上线前只读体检
make test           # 运行 pytest 测试套件
make docker-up      # 通过 Docker Compose 启动容器化看板

# 或直接调用 ./scripts/prismquant.sh（支持透传额外 CLI 参数）
./scripts/prismquant.sh dashboard --open
./scripts/prismquant.sh crypto-paper --venue binance --once
./scripts/prismquant.sh console --lang zh-CN
./scripts/prismquant.sh kill
```

### 方式三：跨平台 Python CLI (`pip install -e .` + `pquant`)

要求 **Python >= 3.11**（如需运行看板三语完整自动化门禁测试需同时具备 **Node.js >= 18**）：

```bash
# 克隆你的仓库副本后进入目录（版本号 v0.10.0）
cd PrismQuant

python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux / macOS: source .venv/bin/activate
pip install --upgrade pip
pip install -e .

# 常用命令速查（pquant / prismquant / python -m prismquant 均完全等价）
pquant --help
pquant console                             # 启动交互式 CLI 操作台（支持 --lang en|zh-CN|zh-TW）
pquant dashboard --open                    # 启动本机网页看板与设置抽屉 (127.0.0.1:8770)
pquant health                              # 上线前只读体检（0 下单、0 LLM Token 消耗）
pquant kernel-bench                       # 一键运行双自研内核毫秒级向量化编译与微结构护盾基准评测
pquant paper --venue binance --once        # 运行一轮加密/美股模拟盘演练
pquant crypto-paper --venue binance        # 启动 Alpha-X 7×24 加密合约独立模拟进化守护进程
pquant validate-paper                      # 检验 3 个月 (90 日历天 / 60 交易日) 模拟盘验收
pquant evolve-report                       # 生成模拟盘交易实测复盘与进化归因报告
pquant vault --action status               # 查看 PrismVault 零信任金库状态并核验 SHA-256 审计链
pquant vault --action seal                 # 立即封存金库、原地清零内存 DEK 并回退 paper 模式
pquant kill                                # 触发全局紧急停止开关 KILL_SWITCH
pquant resume                              # 解除命令行 KILL_SWITCH 旗标（实盘密钥仍受金库锁保护）
```

### 方式四：Docker Compose 容器化自托管

```bash
# 1. 启动本机监控看板与设置中心（仅绑定 127.0.0.1:8770，持久化挂载 ./.runtime）
docker compose up -d prismquant-dashboard

# 2. 可选：同时启动 7x24 加密模拟进化引擎守护进程
docker compose --profile paper up -d
```

> **容器凭据与路径提示**：容器内自动通过 `--host 0.0.0.0` 桥接宿主机回环映射 `127.0.0.1:8770:8770`（同时支持 `PRISMQUANT_DASHBOARD_TOKEN` 访问鉴权与 `PRISMQUANT_RUNTIME_DIR=/app/.runtime` 卷隔离）；`secrets_store.py` 采用跨平台 NIST `AES-256-GCM`（`PQS2`，600,000 次 PBKDF2，主密钥与密文目录物理分离），详见 `docker-compose.yml` 与 `SECURITY.md`。

---

## 3 个月模拟盘 → 验收 → 实盘硬门禁（Fail-Closed）

PrismQuant 默认从**虚拟资金 `$10,000` 模拟盘**起步，实盘通道采用多道硬性物理与逻辑锁保护：

1. **模拟盘长跑验收（`pquant validate-paper`）**：
   - 美股通道须连续通过 **90 个日历日 & 60 个交易日** 零崩溃运行，逐笔成交、手续费与模拟融资利息复算误差 `< $0.01`。
2. **CLI 实盘入口硬锁（`check_live_gate`）**：
   - 必须通过 `validate-paper`、非 `paper_only` 策略、**初始实盘试水资金上限 `<= $100.00`**、实盘永久锁死 `1.0x` 零融资整股，并在交互式终端亲手输入确认句 `我确认使用真实资金交易`。
3. **Web 看板双保险确认（`POST /api/execution-mode`）**：
   - 须满足 `KILL_SWITCH` 未激活、勾选风险确认声明、手动输入 `确认实盘` / `CONFIRM LIVE`、目标渠道真实 API 凭据就绪。
4. **合约 7 道保命风控锁（`FuturesRiskGuard`）**：
   - 日内 5% 回撤熔断、优先逐仓 `ISOLATED`（Bybit UTA 账户模式无法切换时如实回报 `UTA_ACCOUNT_MARGIN`）、分级杠杆天花板（`3x` 推荐 / `10x` 沙盒默认 / 显式高倍沙盒遵守交易所 `1x–125x`，美股盘外衍生品 `<= 3x`）、强制服务端 `STOP_MARKET`、强平距 `>= 2.2x` 止损距自动降杠杆、极端资金费率（`±0.15% / 8h`）熔断与 1/4 分数凯利定容。

---

## 研究纪律（H1–H35 预注册 & `holdout/` 封存保护）

- **H1–H35 历史实验档案**：`docs/research/`、`research/archive_audits/` 与 `research/pit_factors/` 完整归档了 H1 至 H35 预注册方案与只读审计脚本，坚持“先登记、冻结代码、单次运行、如实汇报原始 $p$ 与多重检验校正 $p_{\text{bonf}}$”。
- **严禁触碰 `holdout/`**：`holdout/` 存放 **2025 年及以后** 的样本外封存数据。任何策略研究、因子开发与回测脚本严禁读取或探测 `holdout/`，所有研究仅允许通过 `research/data_layer/` 访问截止至 `2024-12-31` 的清洗基线。

---

## 核心工程文档导航

- [系统架构白皮书 (`ARCHITECTURE.md`)](ARCHITECTURE.md) — 双顶级域隔离、双内核技术对比、十维数学流形与 7 道风控锁详述
- [安全策略 (`SECURITY.md`)](SECURITY.md) — 本机加密凭据、Dashboard CSRF/Host 防线、执行安全与漏洞披露指南
- [贡献指南 (`CONTRIBUTING.md`)](CONTRIBUTING.md) — 开发环境、三语零泄漏门禁、H1–H35 研究纪律与扩展接口
- [开源协议与免责声明 (`LICENSE`)](LICENSE) — Apache License 2.0 & 量化交易风险声明

---

## 风险提示与免责声明

本项目仅供**量化研究、点时历史回测与自主工程学习**使用，不构成任何投资建议、收益承诺或证券/衍生品买卖邀约。历史回测表现与模拟盘净值曲线不代表未来实盘收益；股票、期权、高波动加密资产、杠杆合约与预测合约均存在本金大幅亏损乃至归零风险。使用本软件进行任何实盘或 API 操作所产生的全部风险与法律合规责任均由使用者本人自行承担。详见 [`LICENSE`](LICENSE)。

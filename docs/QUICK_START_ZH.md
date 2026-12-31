# PrismQuant v0.41.0 — 快速开始指南

## 三端怎样协作

桌面和网页均从研究台进入实验室。在操作台输入 `lab` 查看报告目录。输入 `lab us 1 1` 打开第一项对照。可把 `us` 换成 `crypto` 或 `prediction`。研究报告由本机单独提供。没有报告也可以查看公开证据和使用回测功能。


> [<- 返回首页](../README_ZH_CN.md) | [English](QUICK_START.md) · **简体中文**  
> 关联文档：[资产与模块盘点](ASSET_INVENTORY_ZH.md) · [新手量化知识科普手册](QUANT_BEGINNER_GUIDE.md) · [AI Agent 与 MCP 接入指南](AGENT_INTEGRATION_ZH.md) · [数据说明与 PIT 边界](DATA_SPECIFICATION_ZH.md) · [实盘上线手册](GO_LIVE_RUNBOOK.md) · [声明与证据账本](CLAIMS_ZH.md)

本指南帮助你在 **5 分钟内、零交易所 API 密钥、零云端账号、零本地大模型依赖** 完成 **PrismQuant v0.41.0**（PyPI 包名 `prismquant-os`，Apache License 2.0）的安装、演示启动与完整研投闭环体验。

---

## 1. 环境准备与安装

- **Python 版本**：要求 `Python >= 3.11`（CI 已在 Ubuntu 与 Windows 的 Python 3.11 / 3.12 上验证）
- **网络要求**：安装完成后，零密钥演示闭环可完全离线运行

### 方式一：通过 PyPI 安装

```bash
pip install prismquant-os
```

### 方式二：源码可编辑安装（推荐开发者与研究用户）

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
pip install -e ".[dev]"
```

[`pyproject.toml`](../pyproject.toml) 定义的可选扩展依赖：

- `pip install -e ".[accel-cpu]"` — 启用可选 Numba CPU 加速（未安装时自动回退至纯 NumPy，结果一致）
- `pip install -e ".[polymarket]"` — 启用 Polymarket CLOB Route A 所需的 `eth-account`
- `pip install -e ".[accel-cuda]"` — 启用可选 CuPy CUDA 12 加速

验证命令行安装（`pquant` 与 `prismquant` 为等效入口）：

```bash
pquant --version
# 预期输出: pquant 0.35.0
```

---

## 2. 零密钥 5 分钟上手

### 第 1 步：一键初始化确定性演示数据仓

向本地 DuckDB 富数据仓（`.runtime/quant_system/research_os/market_warehouse.duckdb`）写入加密（12 个标的）与美股（12 个标的）的确定性 15m 演示 K 线：

```bash
pquant data init --demo --market all
pquant data status
```

> **合成数据隔离红线**：演示数据强制标注 `source = "offline_deterministic_benchmark"`。默认自动保护已有真实数据（未加 `--force` 绝不覆盖），且合成数据自动禁止晋升冠军配方或发起实盘提案。

### 第 2 步：启动本机 Web 终端与引擎

按需选择以下任一启动方式：

```bash
# 方式 A：仅启动本机网页监控看板（最轻量，适合研究台与回测体验）
pquant dashboard --port 8770 --open

# 方式 B：一键并行守护看板 + 美股模拟盘 + 7x24 加密模拟盘
pquant up --port 8770 --all-markets
```

使用 `pquant up` 后，可在任意新终端查看状态、日志或停止守护进程：

```bash
pquant service status
pquant service logs --name dashboard --tail 50
pquant service stop
```

### 第 3 步：打开本机主控台与 5 步交互式引导向导

- **主控制台**：`http://127.0.0.1:8770/`
  - **首次启动 5 步交互式引导向导**：全新工作区首次打开看板时自动唤起，按步骤完成初始化：
    1. **启动模式选择**：在 **0 API 极速体验模式（Zero-API Sandbox）**（零密钥、公开行情 + 本地 DuckDB 演示仓 + `$10,000` 模拟盘）与 **券商与实盘 API 接入模式（Broker & Live API）**（接入嘉信/IBKR/币安/Bybit/OKX，默认仍在模拟盘直到人工解封 PrismVault）之间自由选择；
    2. **可选本地管理员账户与登录锁**：本机 `localhost` 默认零摩擦免登录；也可一键设置管理员账号密码锁屏（加盐 `hashlib.scrypt` + `HttpOnly; SameSite=Strict` 会话 Cookie + 失败锁定 + 顶栏一键锁屏）；
    3. **券商与 AI 网关配置**：按需接入交易渠道与可选只读 LLM 网关；
    4. **创建首个 CTA 策略**：一键套用 **保守防御 / 均衡全天候 / 积极动量** CTA 预设（后续可在 **设置 → 策略库与标的池** 中通过可视化控件随时调节 `cta_profile`、`cta_lookback_days`、`cta_target_vol_pct`、`cta_rebalance_bars`、`cta_turnover_buffer`、`cta_corr_cluster_damping`）；
    5. **新手量化知识科普手册**：内置 [`docs/QUANT_BEGINNER_GUIDE.md`](QUANT_BEGINNER_GUIDE.md)（也可随时在 **设置 → 手册与指南 → 新手量化知识科普手册** 中查阅），用通俗语言系统讲解截面 vs 时序分析、盘口/Footprint/OFI、因子 `RankIC`/`ICIR`/`t` 值/半衰期、CTA 策略与六层风控。
  - **双 UI 设计风格零刷新切换**：在 **设置 → 常规与外观** 中可零刷新切换 **Android 16 Material You（M3 Expressive）**（默认）与 **Classic Aurora Glass（经典极光毛玻璃）**，通过 `localStorage` 跨标签页持久化；同时支持浅/深色主题与 8 语种（简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español）零刷新切换。
  - **多标签页渠道隔离与独立交易终端**：可同时打开 `http://127.0.0.1:8770/?venue=schwab`（美股，内置 **Schwab 23H 盘前/盘后/夜盘扩展时段实时报价合并**，确保夜盘 NBBO、时间戳与尾根 1m K 线实时刷新）与 `http://127.0.0.1:8770/?venue=binance`（加密），互不串态。实盘通道另提供会话级 **一键极速实盘下单（1-Click Fast Live Order）** 可选开关（行内确认开启，跳过重复二步弹窗，但 4 道后端硬风控与单笔上限恒定生效，审计日志标注 `fast_order: true`）。
- **交互式 0/35 证伪账本**：`http://127.0.0.1:8770/evidence`
  - 零外部 CDN 依赖，直观展示全部 35 项预登记学术假设（`0/35` 通过）、7,988 次历史试验与 Bailey–Lopez de Prado DSR 统计衰减曲线。当启用可选本地管理员登录锁时，`/evidence` 同样受管理员鉴权保护（未认证返回 HTTP `401`）。

---

## 3. 完整演示闭环：研究台 -> 模拟盘前向影跑 -> 待审实盘候选包

PrismQuant v0.41.0 将因子体检、高保真微结构仿真、模拟盘前向影跑与 SHA-256 指纹实盘候选打包打通为可审计的 5 步闭环：

```text
研究台（Research OS） -> 因子研究（4 维诊断矩阵） -> 快速回测（Stage A vs Stage B）
                    -> 一键部署模拟盘前向影跑 -> 导出带 SHA-256 指纹的待人工解锁实盘候选包
```

### 第 1 步：进入 Lumen OS 研究台

1. 在 `http://127.0.0.1:8770/` 顶部切换到 **研究台（Research OS）**。
2. 选择市场（`crypto` 或 `tradfi`）与焦点标的，确认当前数据仓富度评级（演示模式将明确显示合成标识）。
3. 如具备公网条件并希望切换为真实行情数据仓，可执行：

```bash
pquant data sync --market crypto --interval 15m --limit 3000
```

### 第 2 步：因子研究与 4 维深度诊断矩阵（Factor Lab）

进入 **因子研究（Factor Lab）** 步骤，选择经典预设或输入安全 AST 因子公式（如 `ts_zscore(ts_ema(orderflow_imbalance, 6), 20)`），发起因果体检（`POST /api/research/factor/evaluate`）。系统将输出 **0–100 综合体检罗盘** 以及 **2x2 四维诊断矩阵**：

| 诊断维度 | 核心评估指标与硬门槛 |
| --- | --- |
| **1. 推荐质量总评** | 0–100 综合推荐分、`S/A/B/C/D` 评级、DSR 置信度、早期->近端保持率、库内正交度及行动建议（推荐晋升 / 先正交去重 / 影子观察 / 作为噪声剔除） |
| **2. 因子生命周期追踪** | 阶段演进（孵化 -> 拥挤观察 -> 核心晋升 -> 衰减告警 -> 淘汰）、前半段 vs 近半段 `RankIC`、衰减保持比、信号半衰期（根数）与 4 项硬门槛（`\|RankIC\| >= 0.03`、`Neff t >= 1.6`、`保持率 >= 0.6`、`胜率单调 >= 0.6`） |
| **3. 因子风控层审计** | 估算单期换手率（`%`）、盈亏平衡摩擦（`bps`）、累计 IC 最大回撤、尾部分布超额峰度与最弱 HMM 市场体制诊断 |
| **4. 库内相关性与正交度** | 计算与库内已有预设因子的 Spearman 相关性；当 `\|r\| >= 0.70` 时自动触发高相关共线冗余警示 |

### 第 3 步：独立快速回测（Stage A vs Stage B）

切换到第 4 步 **快速回测（`#rosPane-simulation`，`POST /api/research/simulate`）**，查看顶部 **2×6 12-KPI 研究台遥测带**、按需选择 **自定义起止日期范围**，并在同一硬锁 80% 样本内 / 20% 样本外切分上并排对比加速后的两阶段仿真：

- **Stage A（Fast Backtest 向量化粗筛）**：理想成交、无队列延迟、低单边费率（`maker_fee_bps * 0.5`），用于快速初筛信号形态。
- **Stage B（High-Fidelity Simulation 高保真仿真）**：施加严格 **1-bar 决策到撮合延迟**（`i-2` 信号决定 `i-1` 挂单并于 `i` 成交）、队列排位成交概率、市场冲击滑点、资金费率/借券持有成本、目标波动率缩放、**严格因果 4-State HMM**（`high_vol` 强制降杠杆）与最大回撤熔断护栏。
- 界面直观给出双净值叠加曲线与 **Reality Gap 损耗阴影**、**5 分量摩擦瀑布拆解**、**多折 Walk-Forward OOS 表格** 及 **4 体制归因拆账表**。

### 第 4 步：一键部署模拟盘前向影跑（Shadow Paper Track）

在快速回测或 CTA 结果区点击 **部署至模拟盘前向影跑**（`POST /api/research/shadow/deploy-factor` 或 `/api/research/shadow/deploy`）：

- `ShadowPaperBridge` 将策略配方热挂载到独立隔离的影跑模拟账本（默认 `$10,000` 虚拟本金）；
- 通过前向推进（`POST /api/research/shadow/step`）按实时盘口点差与严格因果滚动 Z-Score 逐期撮合，持续记录真实滑点漂移与动态回撤。

### 第 5 步：导出带 SHA-256 指纹的待人工解锁实盘候选策略包

当前向影跑达标（`shadow_paper_bridge.py` 默认门禁：影跑步数 `>= 5`、最大回撤 `<= 8.0%`、滑点漂移 `<= 15.0 bps`；也支持显式预览导出）后，点击 **导出实盘候选包**（`POST /api/research/shadow/promote-candidate`）。

导出的候选记录（可通过 `GET /api/research/shadow/live-candidates` 查看）包含：

- `candidate_id`（`livecand-...`）与 `fingerprint_sha256`（策略配方规范化 JSON 的 SHA-256 参数指纹）
- `status: "pending_human_approval"` 与 `requires_human_unlock: true`
- 完整前向影跑实测指标（步数、前向收益、最大回撤、实际滑点与门禁状态）

> **人工二次确认原则**：导出实盘候选包**绝不会自动下发任何实盘订单**，也绝不可能绕过 `KILL_SWITCH`、PrismVault 双因子解封、`$100` 试水上限与 6 层硬风控。

---

## 4. 独立一级 6 层风控中心概览（3×2 全对称布局）

全市场（All Markets）、美股现货（US Equities）与加密合约（Crypto Perps）三大视图顶栏均永久置顶 **风控中心（Risk Center）**（`GET /api/risk/overview`），三域统一渲染完整的 **`3×2` 六层对称网格**（美股域含 **美股 23H 扩展时段守卫**，加密域含 **加密波动率、资金费率与体制守门**），并配备 0–100 生存安全分仪表盘、红线进度条与全宽无空白缝隙的持仓敞口矩阵及实时拦截审计流：

| 层级 | 防线名称 | 核心守护范围 |
| :---: | --- | --- |
| **L1** | **事前硬风控闸门** | Fail-Closed 发单前校验（`quant_system/risk/gate.py`）：盘中硬止损、单日停机熔断、最大买卖点差（`bps`）、报价新鲜度上限（`s`）、胖手指限价偏离、美股 5x23 扩展时段护栏，以及嘉信 Schwab 7 天 OAuth 令牌过期预警 |
| **L2** | **加密合约 7 道保命锁** | 动态/受控杠杆上限（全局杠杆硬天花板 `<= 30x`；固定杠杆 `>= 5x` 触发高风险二次确认弹窗）、强平/止损缓冲比（`>= 2.2x`）、极端 8h 资金费率锁、合约单日回撤锁与永续沙盒实时状态 |
| **L3** | **波动率与体制守门** | 监测 VIX 期限结构倒挂（Backwardation）并自动应用仓位缩放乘数（`size_multiplier`） |
| **L4** | **实盘雷达与生存纪律** | 只读实盘持仓集中度雷达、0–100 生存容错评分、有效分散度 `Effective N` 与融资借款监测（零下单写路径） |
| **L5** | **AI 新闻风险红绿灯** | 绿灯放行 / 黄灯减半 / 红灯禁买，并设 AI 预算上限。**硬原则：AI 红灯仅拦截新开仓，永不阻断保护性卖出止损。** |
| **L6** | **金库与不可变实盘红线** | PrismVault 封印态、TOTP 双因子状态、模拟盘验收进度与底层硬编码不可变红线（实盘试水 `<= $100`、`1.0x` 零融资），前端与 AI 均无法绕过 |

---

## 5. 常用命令行速查（共 `42` 个顶层 CLI 命令）

执行 `pquant --help` 可查看全部 **42** 个顶层 CLI 命令（`pquant` 与 `prismquant` 等效）。高频常用命令如下：

```bash
# 查看当前系统、模拟盘与金库状态摘要
pquant status
pquant vault status

# 启动开发者交互式定量终端（支持 8 语种与新手引导模式）
pquant console
pquant console --simple --lang zh-CN
pquant console -c "status"

# 紧急停机开关与鉴权恢复
pquant kill
pquant resume

# EDFS 事件驱动漏斗证伪调度器（status / tick / reset）
pquant scheduler status

# 加密永续 Alpha-X、预测市场与生存纪律工具
pquant perp scan
pquant predict scan
pquant survival status

# 纸交易浸泡证据与实盘上线门禁检查
pquant soak status
pquant go-live check

# 生成或导出 0/35 证伪账本（JSON / 独立 HTML / 矢量 SVG 卡片）
pquant evidence --json
pquant evidence --html evidence.html --svg evidence_card.svg

# 零密钥 30 秒验证核心数学算子、PitGate、DSR 衰减与队列撮合仿真
python examples/quickstart_demo.py

# 基于本地演示或真实数据仓运行纯数学 CTA 只读回测
pquant backtest --mode cta --market crypto --interval 15m --limit 1000 --fast

# 一键导出全部 13 大本地 AI Agent 客户端的 STDIO MCP 配置与通用 SKILL.md
# （antigravity / claude-code / cursor / codex / opencode / openclaw / hermes /
#  pi / deepseek-harness / zcode / workbuddy / qoder / kimi-code）
pquant agent init --client all

# 插件目录检查与逐域名直连/代理连通性自检
pquant plugin list
pquant channel-doctor
```

---

## 6. 常见问题排查

### 1. 端口 `8770` 被占用

先检查是否已有后台 `pquant up` 守护进程在运行，或指定其他端口启动：

```bash
pquant service status
pquant service stop
# 或换用其他本机端口：
pquant dashboard --port 8780
```

### 2. 代理配置、地域限制与 HTTP `451`

先运行内置自检命令，逐域名对比直连与代理可达性：

```bash
pquant channel-doctor
```

按域名配置直连/代理分流（例如嘉信直连、币安与 Yahoo 走代理），支持环境变量或 `.runtime/proxy_rules.json`：

```powershell
# Windows PowerShell 示例
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
```

```json
// .runtime/proxy_rules.json
{"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy", "*.yahoo.com=proxy"]}
```

### 3. 本地 Ollama 未启动（`127.0.0.1:11434` 连接被拒绝）

**这属于完全正常的纯规则回退模式，并非故障。** PrismQuant 核心策略（`pure_math_cta`）、研究台四维诊断及 L1–L6 硬风控均**零大模型硬依赖**：

- `status_builder.py` 会在约 60ms 内识别本机回环未启动（`llm_reachable = false`）；
- L5 AI 新闻红绿灯自动快失败并静默回退至确定性纯规则护航，不会阻塞主循环或重复刷屏告警；
- 无需安装或启动 Ollama 即可完整使用全部研究、回测、模拟盘与风控能力。

### 4. Windows 下 DuckDB 文件锁提示

`quant_system/research_os/data_warehouse.py` 已内置跨进程文件锁（`.duckdb.lock`）与指数退避重试。如果本机同时用外部 DuckDB CLI 或数据库客户端独占打开了 `market_warehouse.duckdb`，请先关闭外部工具后再执行 `pquant data sync`。

---

## 5 大核心策略 + 自定义 `.py` 6 门禁 AST 沙箱插件工作台（`v0.41.0`）

PrismQuant 当前内置 **5 大核心策略**（`pure_math_cta`、`broad_quant_50`、`intraday_pulse`、`core_index`、`alpha_stock_swing`），其余 9 项学术/未验证基线收纳于可折叠抽屉（`prismflow_ast_rmt` 已退役）；同时无需借助 AI Agent MCP，即可直接导入你自己的或第三方 `.py` 策略插件：

1. **Web 控制台**：打开 **设置 → 策略库与标的池 → 自定义 / 第三方策略接入 (`.py` 插件)**，可一键 **下载标准模板（`custom_vol_momentum_demo.py`）**、**上传 `.py` 文件**、**在线粘贴代码导入**、通过内置 **只读源码检查器** 审阅已导入代码，或直接把 `.py` 拖入本机 `runtime/user_strategies/` 目录后点「重新扫描目录」热加载。
2. **CLI 操作台**：
   ```bash
   pquant console --lang zh-CN
   # 操作台内执行：
   strategy template ./my_strategy.py
   strategy import ./my_strategy.py
   strategy list
   ```
3. **强制 6 门禁 AST 沙箱安检**：每个导入文件都会经过 6 道静态安全与因果校验（配备毛玻璃 `0% -> 100%` 实时进度审计弹窗），自动拦截危险系统/网络/文件 I/O 调用（`os`、`subprocess`、`socket`、`requests`、`eval`、`exec`、`open` 等）以及 `.shift(-k)` / `.bfill()` 等未来函数；通过后默认 `paper_only` 模拟盘准入，并全程受六层硬风控兜底。

<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>
</div>

# PrismQuant · Lumen OS 2.0

**在自己的电脑上验证量化策略。** 从一条交易假设出发，检查当时能看到哪些信息，再比较扣费后的回测与模拟成交。覆盖美股、加密市场和预测市场。

[English](README.md) · [Windows 安装包与源码](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.42.0) · [快速开始](docs/QUICK_START_ZH.md) · [更新日志](CHANGELOG.md)

**3 个市场 · 3 个操作入口 · 42 个命令行子命令 · 13 种智能体客户端 · 35 项公开证伪研究**

## 功能地图

| 维度 | PrismQuant 提供的工程底座 |
| :--- | :--- |
| **覆盖市场（12 家渠道）** | 平台优先美股现货与 ETF（5 大券商：**Schwab / IBKR / Alpaca / Tradier / Moomoo**，Yahoo 仅兜底）、7×24 加密永续合约（7 大交易所：**Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid**，Binance HTTP 451 自动降级 OKX）、链上预测市场（**Polymarket Route A Phase 9**） |
| **决策与执行双核** | **Pure-Math CTA × Alpha-X v3**（`1h/4h/1d` 柔和多周期合成 + 截面动量 + **Gârleanu & Pedersen (2013)** 精确闭式动态再平衡 + **Man AHL (2015)** 钟形响应 + Bybit/OKX 真实资金费率/OI + Ledoit-Wolf QP + 目标波动率杠杆）× **`ConvexityExecutionFSM`**（Maker 0.02% 降费 + ATR 硬止损 + 保本后 `+1.80R` 赢家加仓 + 移动止盈）+ **5 套核心策略** & 自定义 `.py` 6 关 AST 沙箱插件（9 个学术基线折叠） |
| **研究台与机构级中台** | **Lumen OS 2.0**：DuckDB L2/L3 本地富数据仓、**EDFS** + **双循环自主 LLM 研究** + 进程级气隙守卫、**6 条机构级中台 API（`routes_institutional.py`：组合 VaR/压力测试、多策略 TCA、蒙特卡洛块状 Bootstrap、逐帧复盘影院、期权 GEX/IV 曲面、AI 副驾诊断）**、**影子盘晋级人工审批闭环**、防前视 Point-in-Time 硬锁、AST 安全因子实验室、真实逐笔 Footprint、4-State 因果 HMM 与 80/20 硬锁盲测 |
| **原生桌面端 + 8 语种 Web & CLI** | **Windows 11 原生桌面端预览版（`desktop-win/`，.NET 10 + Avalonia 11 + Skia）**，内置 Win11 亚克力/云母毛玻璃、Lumen 作战墙星图、系统托盘常驻、12 家官方券商 Logo 卡片与标准 Inno Setup `.exe` 安装向导；同步提供 **零构建网页看板**、**8 语种实时切换**与 **42 个 CLI 子命令** |
| **安全与风控工程** | **PrismVault**（scrypt + AES-256-GCM + TOTP + HMAC 审计链）、可选本地管理员登录锁（启用时保护 `/evidence`）、M2 协作式审计钩子插件子进程沙箱（`plugin_sandbox.py`）与 **EDFS OS 级评估器沙箱（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX 隔离进程、零 `pickle`、严格 JSON IPC）**、全局 `KILL_SWITCH`（7 加密永续渠道撤销开仓挂单并保留 `reduceOnly` 止损）、硬性 `<= 30×` 全局杠杆封顶（`40×`/`125×` 沙盒亦永久封禁；TradFi `<= 10×`/盘外 `<= 3×`）、美股 `LiveBroker` fsync 预写意图与独立 `<= 1s` 急停监视器、M1 多服务监督器、M3 30 天浸泡与实盘上线门禁 |
| **AI 协作边界** | 原生 **STDIO MCP Server**（一键对接 **13 大本地 AI 客户端**：`antigravity` / `claude-code` / `cursor` / `codex` / `opencode` / `openclaw` / `hermes` / `pi` / `deepseek-harness` / `zcode` / `workbuddy` / `qoder` / `kimi-code`）+ EDFS 事件驱动 AI 调度研究台 + 2026 前沿模型库；**LLM 严禁接触实盘下单键** |

渠道数按 5 家美股券商和 7 家加密交易所统计。行情、模拟撮合和实盘权限分开计算。接通行情不代表可以下单。

## 第一次使用

在发布页下载以 `.exe` 结尾的 Windows x64 预览安装包。升级前退出程序并备份数据。也可在全新目录解压便携版。想看研究过程，可以先用下面的命令打开公开证伪账本。35 个原始假设中没有一个通过全部要求。这个结果仅限于那批检验。

从本版本源码目录运行以下命令。演示数据只用于验证流程。

```sh
python -m pip install -e .
pquant evidence --html evidence.html
pquant data init --demo --market all
pquant dashboard --port 8770
```

[127.0.0.1:8770](http://127.0.0.1:8770/) · [证伪账本 / Evidence](http://127.0.0.1:8770/evidence)

## 三端怎样协作

桌面和网页均从研究台进入实验室。在操作台输入 `lab` 查看报告目录。输入 `lab us 1 1` 打开第一项对照。可把 `us` 换成 `crypto` 或 `prediction`。研究报告由本机单独提供。没有报告也可以查看公开证据和使用回测功能。

![本地系统架构](docs/assets/v042/system-zh.svg)

[架构 / Architecture](ARCHITECTURE_ZH.md) · [研究边界 / Claims](docs/CLAIMS.md) · [安全 / Security](SECURITY.md)

报告只供查看，不会触发交易。模拟成交不能证明实盘收益。个人模型、策略指纹、训练记录与未公开实验不随版本分发。

## 桌面实拍 · v0.42.0 Preview

本机 Windows 桌面端行情窗口实拍。仅展示截取时的行情，价格可能延迟。点击图片可查看原图。

### 美股与期权 · 英伟达走势、期权链与分时成交

[![美股与期权 · 英伟达走势、期权链与分时成交](docs/assets/v042/options.png)](docs/assets/v042/options.png)

### 板块热力 · 行业涨跌、标普指数基金走势与报价

[![板块热力 · 行业涨跌、标普指数基金走势与报价](docs/assets/v042/equities.png)](docs/assets/v042/equities.png)

### 加密订单流 · 比特币盘口深度与逐笔成交

[![加密订单流 · 比特币盘口深度与逐笔成交](docs/assets/v042/orderflow.png)](docs/assets/v042/orderflow.png)

### 多周期联动 · 同一标的的日线、小时线与分钟线

[![多周期联动 · 同一标的的日线、小时线与分钟线](docs/assets/v042/timeframes.png)](docs/assets/v042/timeframes.png)

## 从想法到模拟成交

| 研究步骤 | 可以实际检查什么 |
|---|---|
| EDFS 事件调度 | 查看哪些事件触发了研究、哪些任务被推迟。动态分配计算时间，任务之间可以获得不同预算。 |
| Alpha Forge · CADS | 比较候选因子和上一代。保留被拒结果，检查换一段行情后优势是否消失。 |
| 因子实验室 | 解析公式，检查字段与时间窗口。把截面排名和单只股票的时间序列分开看。 |
| 市场状态 | 用四状态模型估计当前环境。检查训练和验证是否分开，避免用后来行情解释当时决策。 |
| 策略与影子模拟 | 对照回测信号、模拟委托与成交。逐项核对未成交、手续费和滑点。 |
| 三个实验室 | 美股、加密和预测市场报告分别读取。本机未提供报告时不生成示例收益。 |

## 造船指南：如何打造你的专属策略

PrismQuant 开源的是经得起实盘折腾的 **“造船厂”**，而不是挂在首页人人同质化收割的“万能参数”。无论你是想借力本地 AI 快速验证灵感，还是本身就是资深量化程序员，都可以沿着以下**双轨路径**把你自己的私有 Alpha 接入系统——**私有策略放进 `.prismquant/plugins/` 天然被 `.gitignore` 隔离，既能随主仓库平滑升级，又 100% 守住你的私有策略指纹**。

### 轨道 A · 独立交易者 & 快速原型（本地 AI Coding Agent 共驾 5 步闭环）

与其他“让 LLM 直接发买卖单”的伪 AI 量化项目截然相反，PrismQuant 的正确用法是：**让你的本地 AI Coding Agent 帮你写确定性纯数学插件，再用造船厂的防前视盲测、子进程沙箱与模拟浸泡门禁铁面无私地拷打验真。**

1. **一键接入你的本地 AI Agent（共驾就位）**：
   ```bash
   # 为全部 13 大本地 AI 客户端（Claude Code / Cursor / Codex / Antigravity / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / 阿里 Qoder / Kimi Code）生成原生 MCP 配置与 SKILL.md
   pquant agent init --client all
   ```
   接入后，你的 AI Agent 自动拥有只读查询数据仓、运行回测与体检的能力，且**架构上物理隔绝实盘下单键**。
2. **生成零侵入策略 / 风控插件脚手架**（无需修改内核源码）：
   ```bash
   # 公开分享放入 plugins/；绝密私有策略放入 .prismquant/plugins/（永不误传 Git）
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **直接粘贴给你的本地 AI Agent 开始共驾开发**（可直接复制使用的黄金 Prompt 模板）：
   > *“请阅读 `docs/PLUGIN_SDK.md`、`quant_system/research_os/cta_engine.py` 与示范插件 `plugins/example_volatility_guard/`。在 `.prismquant/plugins/my_cta_alpha/` 为我实现一个严格因果、零未来函数的多周期动量与资金费率 CTA 算子，补齐 pytest 单元测试，并用 `pquant backtest` 和 `pquant plugin sandbox` 跑完样本外验证，输出夏普、最大回撤、换手磨损与过拟合风险诊断。”*
   - 你也可以先在网页 **Lumen OS 2.0 → Factor Lab** 里用无 `eval` AST 公式 1 秒跑出 **0–100 因子体检罗盘** 与共线性去重矩阵，筛出有效因子后再交给 AI 封装成插件。
4. **过三道造船厂“硬质检台”**（把 99% 过拟合伪 Alpha 提前枪毙）：
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # 样本外硬锁 + 扣费滑点验算
   pquant plugin audit                                                    # 审计最小权限声明
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # 独立子进程沙箱验身
   ```
5. **影子影跑 → 30–90 天模拟浸泡 → 上线门禁**：
   在 Lumen OS Strategy 一键推入 **Forward Shadow Paper Track** 监测实盘滑点落差（Reality Gap），挂机浸泡 30–90 天后运行 `pquant soak status && pquant go-live check`，全部绿灯再谈小额实盘。

### 轨道 B · 专业量化研究员 & 系统工程师（代码级内核扩展路径）

面向习惯直接手写数学引擎、自定义微结构仿真与独立分发策略包的资深开发者（完整接口文档见 [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)）：

1. **实现 `PrismPlugin` 协议（6 大微内核扩展点，支持热插拔与 `pip` 独立分发）**
   - 六大 `PluginKind`：`strategy_operator`（自定义因子/权重引擎）、`risk_hook`（只允许单向收紧的风控阀，物理禁止放大风险或绕过 `KILL_SWITCH`）、`agent_channel`（动态注册新 MCP 工具）、`data_feed`（行情/另类数据源）、`venue_adapter`（新券商/交易所适配）、`compute_backend`（CPU/GPU 算力后端）。
   ```python
   # plugins/my_cta_alpha/plugin.py (或私有目录 .prismquant/plugins/my_cta_alpha/plugin.py)
   from quant_system.harness.protocols import (
       PluginKind, PluginManifest, PrismPlugin, RiskHookDecision,
   )

   class MyCtaOperator(PrismPlugin):
       manifest = PluginManifest(
           plugin_id="custom.strategy.my_cta_alpha",
           name="My Causal CTA Operator",
           version="0.1.0",
           kind=PluginKind.STRATEGY_OPERATOR,
       )

       def compute_signal(self, context: dict) -> dict:
           # 严格因果：仅使用 context 中当前已收盘历史序列，严禁偷看未来 bar
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK 强制 size_scale ∈ [0.0, 1.0]，只可收紧/拒单
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - 如需作为独立私有仓库分发，在自己包的 `pyproject.toml` 中声明 `[project.entry-points."prismquant.plugins"]`，`pip install` 后主内核自动挂载。
2. **直连核心策略注册表、风控叠加层与两阶段队列仿真**
   - **美股策略扩展**：在 [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) 按 `StrategySpec` 契约注册严格因果纯函数 `target_fn(bars, held) -> dict[str, float]`；或参照 [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py)（RMT Fisher-Rao / 十维流形 / OPRA GEX & SEC 8-K / Chronos 雪崩反挡车）接入只读风控阀门；
   - **加密微结构 & 中高频研究**：直接对接 [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py)，并用 [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py)（严格 Price-Time Priority 队列撮合）与 [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py) 做延迟注入与 Maker 排队成交仿真。
3. **强制工程与统计回归门禁（本地 & CI 一条龙）**
   ```bash
   python scripts/check_module_contracts.py                               # 234 个受控 Python 模块 AST 分层依赖（25 子包、793 依赖边、0 违规）
   ruff check --select F,E9 quant_system prismquant tests examples        # 零致命语法/未定义缺陷
   pytest -q -m "not slow" tests/quant_system/                            # 1,379 项自动化测试（191 个测试文件）全仓回归守护
   pquant plugin audit && pquant release-audit                            # 权限最小化 + 防私有数据外泄
   ```

---


## 文档索引

### 核心阅读文件（v0.42.0 · 中英双语）

| # | 文档主题 | 中文版 | English | 内容摘要 |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **资产盘点** | [`docs/ASSET_INVENTORY_ZH.md`](docs/ASSET_INVENTORY_ZH.md) | [`docs/ASSET_INVENTORY.md`](docs/ASSET_INVENTORY.md) | 25 子包 / 234 受控 Python 模块（793 边、0 违规）、9 零构建前端 JS（`1,510,146 B` LF）、`desktop-win/`（95 文件 / 49,753 行）、12 渠道、42 个 CLI 子命令与 1,379 项测试全景 |
| 2 | **Windows 11 桌面端预览版** | [`desktop-win/README.md`](desktop-win/README.md) | [`desktop-win/README.md`](desktop-win/README.md) | `.NET 10 + Avalonia 11 + Skia 120fps` 原生工作站、Inno Setup `.exe` 安装向导、Win11 亚克力/云母、作战墙星图与源码构建指南 |
| 3 | **快速开始** | [`docs/QUICK_START_ZH.md`](docs/QUICK_START_ZH.md) | [`docs/QUICK_START.md`](docs/QUICK_START.md) | 5 分钟零密钥启动、5 步新手引导、自定义 `.py` 策略导入、快速回测与 13 端 MCP 导出 |
| 3 | **数据说明** | [`docs/DATA_SPECIFICATION_ZH.md`](docs/DATA_SPECIFICATION_ZH.md) | [`docs/DATA_SPECIFICATION.md`](docs/DATA_SPECIFICATION.md) | DuckDB `rich_bars` 表结构、L0–L3 富度分级、PIT 防泄漏、合成数据红线与 SQLite WAL 索引 |
| 4 | **Agent 接入** | [`docs/AGENT_INTEGRATION_ZH.md`](docs/AGENT_INTEGRATION_ZH.md) | [`docs/AGENT_INTEGRATION.md`](docs/AGENT_INTEGRATION.md) | 原生 STDIO MCP Server (`pquant mcp`)、10 个工具权限、13 大 AI 客户端一键配置与审批队列 |
| 5 | **免责声明** | [`docs/DISCLAIMER_ZH.md`](docs/DISCLAIMER_ZH.md) | [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md) | Apache-2.0 免担保、非投资建议、各市场/杠杆/预言机风险与操作者合规边界 |
| 6 | **数据源接入** | [`docs/DATA_SOURCES_ZH.md`](docs/DATA_SOURCES_ZH.md) | [`docs/DATA_SOURCES.md`](docs/DATA_SOURCES.md) | Schwab OAuth2（7 天预警与 5×23）、Yahoo、IBKR、Binance/Bybit/OKX、Polymarket、Deribit 与 SEC 8-K |
| 7 | **量化新手科普手册** | [`docs/QUANT_BEGINNER_GUIDE.md`](docs/QUANT_BEGINNER_GUIDE.md) | [`docs/BEGINNER_TUTORIAL_EN.md`](docs/BEGINNER_TUTORIAL_EN.md) | 从零看懂截面/时序、盘口与订单流、因子 IC/ICIR、CTA 风控与自定义策略编写 |
| 8 | **H1–H35 全量策略源码归档** | [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) | [`examples/falsification_cases/`](examples/falsification_cases/README.md) | 全部 35 套脱敏策略审计源码、17 个 PIT 因子与 70 份报告独立归档仓（0 私有数据）+ 主仓 5 大死法 3 秒复现 |

### 架构、治理与操作手册

- [系统架构白皮书 (`ARCHITECTURE_ZH.md` · 中文)](ARCHITECTURE_ZH.md) · [Architecture Whitepaper (`ARCHITECTURE.md` · English)](ARCHITECTURE.md) · [工业级量化蓝图 (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [安全与 PrismVault (`SECURITY.md`)](SECURITY.md) · [插件开发手册 (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [插件沙箱 (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [插件权限模型 (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [模块契约 (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [声明与证据 (`docs/CLAIMS_ZH.md` · 中文)](docs/CLAIMS_ZH.md) · [Claims Ledger (`docs/CLAIMS.md` · English)](docs/CLAIMS.md) · [执行保真模型 (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [发布签名 (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [实盘上线手册 (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [新手从零教程 (`docs/BEGINNER_TUTORIAL.md`)](docs/BEGINNER_TUTORIAL.md) · [实盘交易手册 (`docs/LIVE_TRADING_MANUAL.md`)](docs/LIVE_TRADING_MANUAL.md) · [命令行速查集 (`docs/commands/COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [用户手册 (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35 全量脱敏策略源码归档仓 (`PrismQuant-H1-H35-Archive`)](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [5 大典型死法离线复现 (`examples/falsification_cases/`)](examples/falsification_cases/README.md) · [H1–H35 证伪总览 (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [机读账本 (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [参与贡献 (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 许可证 (`LICENSE`)](LICENSE)

---

> **免责声明**：本项目仅面向定量金融研究、系统工程教育与纸盘模拟测试，不构成任何投资建议或收益承诺。金融市场存在显著本金亏损风险，任何实盘部署均由使用者独立评估并自行承担全部责任。

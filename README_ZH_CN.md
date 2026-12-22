<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### 证据优先、本地优先的开源量化研究与交易操作系统

**一个敢在开源仓库公开自己 `0/35` 失败假设、`7,988` 条研究试验记录与 Ed25519 签名证伪证据的量化底座。**

A [PRISM Studio](https://github.com/prismquant-studio) project · 基于 **Lumen OS 2.0（`v0.41.0`）** · 零云托管 · 零 API 密钥 60 秒验证证据链

[English](README.md) · **简体中文** · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · [한국어](README_KO.md) · [Deutsch](README_DE.md) · [Français](README_FR.md) · [Español](README_ES.md)

> **v0.41.0 · Lumen OS 2.0（PyPI `prismquant-os`）重点更新**：AlphaForge（CADS）严格因果 2D 面板因子代数、因子法医尸检与确定性修复、Purged WF / CPCV PBO / DSR+HLZ 科研硬门禁、逐折重训与因子增量审核（负贡献自动剔除并退回纯基线），并公开真实历史因子消融与跨代进化对照实验；Deribit 障碍期权定价纠偏、40 项零信任 P0 回归修复、重构桌面端 8 语言实时翻译引擎（实时文本钩子 + 331 条补充译文）、Windows 内嵌 Python 3.12.8 一体机打包、Rust 伴生引擎，并将版本锚点统一同步至 v0.41.0（234 模块 / 793 依赖边，1,379 项测试 / 191 个测试文件）。

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 桌面端: v0.41.0 预览版](https://img.shields.io/badge/Windows%2011%20%E6%A1%8C%E9%9D%A2%E7%AB%AF-v0.41.0%20%E9%A2%84%E8%A7%88%E7%89%88%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.41.0)
[![Falsification Ledger: 0/35 Survived](https://img.shields.io/badge/证伪账本-0%2F35%20通过-E11D48.svg)](docs/CLAIMS_ZH.md)
[![Supply Chain: Ed25519 Signed](https://img.shields.io/badge/发布签名-Ed25519%20可验签-10B981.svg)](docs/RELEASE_SIGNING.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20语种%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](docs/AGENT_INTEGRATION_ZH.md)
[![H1-H35 源码归档: 35 套策略全公开](https://img.shields.io/badge/H1--H35%20%E6%BA%90%E7%A0%81%E5%BD%92%E6%A1%A3-35%20%E5%A5%97%E7%AD%96%E7%95%A5%E5%85%A8%E5%85%AC%E5%BC%80-F59E0B.svg)](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)

[Windows 桌面端预览版](#windows-11-原生桌面端公开预览版-v0400-preview) · [60 秒零密钥证据链](#60-秒零密钥证据链) · [H1–H35 全量源码归档](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [可复现性边界](#公开版与私有仓可复现性边界矩阵) · [系统架构](#系统架构) · [核心能力](#核心能力) · [快速开始](#快速开始) · [文档索引](#文档索引)

<p>
  <a href="docs/CLAIMS_ZH.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 证伪账本与证据总览" />
  </a>
</p>

</div>

> [!TIP]
> **想核查 `0/35` 证伪账本背后的全部 `H1`–`H35` 策略源码与配置？**  
> - **全量 35 套脱敏策略审计源码、17 个 PIT 因子实现、配置与 70 份预注册/证伪报告（0 私有数据）**：已完整发布在独立只读归档仓 👉 [**`Alan-su712/PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)  
> - **5 大典型量化死法 3 秒零数据离线复现**：直接运行 `python examples/falsification_cases/run_5_failure_modes.py`（详见 [`examples/falsification_cases/`](examples/falsification_cases/README.md)）

---

## 60 秒零密钥证据链

仅需 **Python 3.11+**，无需任何券商账号、API Key 或付费行情即可在 1 分钟内跑出完整证据链：

```bash
# 1. 从 PyPI 一行安装（或从源码安装：git clone https://github.com/Alan-su712/PrismQuant.git && pip install -e .）
pip install prismquant-os

# 2. 导出交互式 0/35 证伪账本 + 灌入本地确定性演示数据并启动 Lumen OS 2.0
pquant evidence --html evidence.html
pquant data init --demo --market all && pquant dashboard --port 8770

# 3. 可选（源码目录运行）：3 秒验证 PitGate、DSR 多重检验崩塌 (99.5%->10.5%) 与队列成交
python examples/quickstart_demo.py
```

### Windows 11 原生桌面端公开预览版（`v0.41.0 Preview`）

想要更极致的本地桌面体验（Win11 亚克力/云母毛玻璃、GPU 硬件加速 120fps Skia K 线与作战墙星图、系统托盘驻留守护与多屏独立窗）？直接前往 [**GitHub Releases (`v0.41.0`)**](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.41.0) 下载：

| 分发包类型 | 文件名 | 说明 |
| :--- | :--- | :--- |
| **标准 Windows 安装向导（推荐）** | [`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.41.0) | Inno Setup 6 标准安装程序（内置 `.NET 10` 自包含运行库，**免装运行时双击即装**，自动注册开始菜单/桌面快捷方式与卸载入口） |
| **绿色免安装便携包** | [`PrismQuant-Windows-x64-Preview.zip`](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.41.0) | 解压即用便携版（需本机已安装 [.NET 10 Desktop Runtime](https://dotnet.microsoft.com/en-us/download/dotnet/10.0)） |

> [!NOTE]
> Windows 11 原生桌面端（`desktop-win/`，基于 **.NET 10 + Avalonia 11 + Skia + FluentAvalonia 2**）当前以 **公开预览版（`v0.41.0 Preview`）** 发布，详细源码构建与快捷键指南见 [`desktop-win/README.md`](desktop-win/README.md)。

---

## 界面预览（Windows 11 原生桌面端 · Lumen OS 2.0 · v0.41.0 Preview）

**PrismQuant v0.41.0 Preview Windows 11 原生桌面端**实机 `2880×1800` 高清脱敏演示截图（模拟盘展示数据，**仅用于界面布局与交互预览，不代表任何实盘或回测收益**；真实策略检验结果见下方 `0/35` 证伪账本）：

| 首页总览 · 组合净值曲线、风控红线与美股 12 板块热力图 | 市场分析 · 全球核心指数、12 行业热力图、涨跌瀑布与 H19 20 强 |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.41.0 Preview Windows 11 原生桌面端首页总览与 12 板块热力图" width="100%" /> | <img src="docs/assets/preview_v040_desktop_market.png" alt="PrismQuant v0.41.0 Preview Windows 11 市场分析与 12 板块热力图" width="100%" /> |
| **Lumen 作战墙 · 120fps 三市场跨资产共振星图与实时异动流** | **交易终端 · Skia K 线 + MACD、L1 NBBO 盘口与极速下单** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.41.0 Preview Windows 11 Lumen 作战墙三市场共振星图" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.41.0 Preview Windows 11 交易终端 Skia K 线与 L1 盘口" width="100%" /> |
| **量化研究台 · DuckDB 64.8 万行截面、GP-2013 OOS 曲线与滚动 IC** | **系统设置 · 16 大配置分区、官方券商 Logo 卡片与 OAuth2 倒计时** |
| <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.41.0 Preview Windows 11 量化研究台 DuckDB 截面与滚动 IC" width="100%" /> | <img src="docs/assets/preview_v040_desktop_settings.png" alt="PrismQuant v0.41.0 Preview Windows 11 系统设置与官方券商卡片" width="100%" /> |

---

## 公开版与私有仓可复现性边界矩阵

完整对照见 [`docs/CLAIMS_ZH.md`](docs/CLAIMS_ZH.md)（英文主版 [`docs/CLAIMS.md`](docs/CLAIMS.md)）：

| 能力 / 结论 | 公开离线可复现？ | 复现命令 / 证据位置 | 诚实边界说明 |
| :--- | :---: | :--- | :--- |
| **核心数学算子、PitGate、DSR 衰减与队列撮合** | **是（3 秒）** | `python examples/quickstart_demo.py` | 确定性合成数据，零密钥零网络 |
| **0/35 证伪账本与 5 大典型死法复现** | **是（3–5 秒）** | `pquant evidence --json` / `python examples/falsification_cases/run_5_failure_modes.py` | 主仓内置 5 大典型死法离线复现（[`examples/falsification_cases/`](examples/falsification_cases/)）；全量 35 套脱敏策略源码与配置已独立归档于 [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) |
| **Lumen OS 演示仓与 CTA 回测** | **是（60 秒）** | `pquant data init --demo --market all && pquant backtest --mode cta` | 使用 `offline_deterministic_benchmark` 合成数据，严禁晋级实盘提案 |
| **1,379 项自动化测试（191 文件）、234 模块契约与发布脱敏审计** | **是（CI 全绿）** | `pytest tests -q && pquant release-audit --json` | Ubuntu/Windows × Python 3.11/3.12 离线可复现；25 子包、793 条依赖边、0 违规 |
| **H1–H35 历史全美股/期权策略源码与重跑（2010–2024）** | **源码全公开 / 原始数据私有** | [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) | 全部 35 套脱敏策略代码、PIT 因子与配置已公开于独立归档仓；原始 PIT 行情与 SEC/期权仓因版权与体积未随公开仓分发 |

---

## PrismQuant 是什么？

**PrismQuant** 是一套完全运行在你自己电脑上的 **开源、本地优先（Local-First）量化研究与执行操作系统**。

它将现代量化交易最核心的五个环节收拢进一套单机工程底座：**DuckDB L2/L3 富数据仓**、**Lumen OS 2.0 量化研究台与机构级中台**、**纯数学多资产 CTA × Alpha-X 凸性执行引擎**、**双形态交互终端（8 语种 Web 看板 + Windows 11 原生桌面端预览版）**，以及 **PrismVault 零信任本地金库 + 原生 MCP AI 协作接口**。数据、策略源码、券商密钥与执行状态全部留在本地，不托管密钥，不收订阅费，也没有“黑盒 AI 喊单”噱头。

| 维度 | PrismQuant 提供的工程底座 |
| :--- | :--- |
| **覆盖市场（12 家渠道）** | 平台优先美股现货与 ETF（5 大券商：**Schwab / IBKR / Alpaca / Tradier / Moomoo**，Yahoo 仅兜底）、7×24 加密永续合约（7 大交易所：**Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid**，Binance HTTP 451 自动降级 OKX）、链上预测市场（**Polymarket Route A Phase 9**） |
| **决策与执行双核** | **Pure-Math CTA × Alpha-X v3**（`1h/4h/1d` 柔和多周期合成 + 截面动量 + **Gârleanu & Pedersen (2013)** 精确闭式动态再平衡 + **Man AHL (2015)** 钟形响应 + Bybit/OKX 真实资金费率/OI + Ledoit-Wolf QP + 目标波动率杠杆）× **`ConvexityExecutionFSM`**（Maker 0.02% 降费 + ATR 硬止损 + 保本后 `+1.80R` 赢家加仓 + 移动止盈）+ **5 套核心策略** & 自定义 `.py` 6 关 AST 沙箱插件（9 个学术基线折叠） |
| **研究台与机构级中台** | **Lumen OS 2.0**：DuckDB L2/L3 本地富数据仓、**EDFS** + **双循环自主 LLM 研究** + 进程级气隙守卫、**6 条机构级中台 API（`routes_institutional.py`：组合 VaR/压力测试、多策略 TCA、蒙特卡洛块状 Bootstrap、逐帧复盘影院、期权 GEX/IV 曲面、AI 副驾诊断）**、**影子盘晋级人工审批闭环**、防前视 Point-in-Time 硬锁、AST 安全因子实验室、真实逐笔 Footprint、4-State 因果 HMM 与 80/20 硬锁盲测 |
| **原生桌面端 + 8 语种 Web & CLI** | **Windows 11 原生桌面端预览版（`desktop-win/`，.NET 10 + Avalonia 11 + Skia 120fps，95 文件 / 49,753 行 C#）**，内置 Win11 亚克力/云母毛玻璃、Lumen 作战墙星图、系统托盘常驻、12 家官方券商 Logo 卡片与标准 Inno Setup `.exe` 安装向导；同步提供 **9 个零构建 Web JS 模块（`1,510,146 B` LF）**、**8 语种实时切换**与 **42 个 CLI 子命令** |
| **安全与风控工程** | **PrismVault**（scrypt + AES-256-GCM + TOTP + HMAC 审计链）、可选本地管理员登录锁（启用时保护 `/evidence`）、M2 协作式审计钩子插件子进程沙箱（`plugin_sandbox.py`）与 **EDFS OS 级评估器沙箱（`edfs/sandbox.py`：Windows AppContainer/Job Object & POSIX 隔离进程、零 `pickle`、严格 JSON IPC）**、全局 `KILL_SWITCH`（7 加密永续渠道撤销开仓挂单并保留 `reduceOnly` 止损）、硬性 `<= 30×` 全局杠杆封顶（`40×`/`125×` 沙盒亦永久封禁；TradFi `<= 10×`/盘外 `<= 3×`）、美股 `LiveBroker` fsync 预写意图与独立 `<= 1s` 急停监视器、M1 多服务监督器、M3 30 天浸泡与实盘上线门禁 |
| **AI 协作边界** | 原生 **STDIO MCP Server**（一键对接 **13 大本地 AI 客户端**：`antigravity` / `claude-code` / `cursor` / `codex` / `opencode` / `openclaw` / `hermes` / `pi` / `deepseek-harness` / `zcode` / `workbuddy` / `qoder` / `kimi-code`）+ EDFS 事件驱动 AI 调度研究台 + 2026 前沿模型库；**LLM 严禁接触实盘下单键** |

---

## 系统架构

PrismQuant 采用严格分层的本地优先架构，每一层之间通过确定性契约与安全边界物理隔离（完整架构白皮书见 [`ARCHITECTURE_ZH.md`](ARCHITECTURE_ZH.md)）：

```mermaid
flowchart TB
    subgraph L1["1. 平台优先数据接入与 DuckDB 富数据仓（PIT 硬锁 · 12 家渠道）"]
        direction LR
        D1["美股行情（5 大券商 · 平台优先）<br/>Schwab · IBKR · Alpaca · Tradier · Moomoo<br/>Yahoo 仅作兜底回退"]:::data
        D2["加密现货与永续（7 大交易所）<br/>Binance · Bybit · OKX · Bitget · Gate · KuCoin · HL<br/>HTTP 451 -> OKX · Vision 兜底"]:::data
        D3["预测市场与波动率<br/>Polymarket L2 CLOB · Chainlink<br/>Deribit 期权曲面"]:::data
        W[("DuckDB L2/L3 本地富数据仓<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Lumen OS 2.0 研究台、机构级中台与 EDFS 气隙沙箱"]
        direction LR
        R1["截面、因子与因果 HMM<br/>6 因子赛马 · AST 沙箱 · 4-State 滤波"]:::research
        R2["顶刊数学与极速回测<br/>GP-2013 · Man AHL · Stage A/B"]:::research
        R3["机构级中台（6 条 API）<br/>VaR/压力 · TCA · 蒙特卡洛<br/>逐帧复盘 · 期权 GEX · AI 副驾"]:::research
        R4["EDFS OS 级评测器沙箱<br/>AppContainer/POSIX · 零 Pickle JSON<br/>影子盘晋级人工审批闭环"]:::guard
    end

    subgraph L3["3. 三域确定性决策与实盘执行内核"]
        direction LR
        CTA["美股 Pure-Math CTA<br/>5 主力策略 + 自定义 .py 6 关 AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["加密 Alpha-X FSM（7 家永续）<br/>VPIN/Hawkes · 确定性 CID<br/>ISOLATED · 全局硬顶 <=30x"]:::crypto
        PRED["预测市场 Route A（Phase 9）<br/>组合逻辑套利 · Deribit IV 曲面<br/>5 层 CLOB 实盘门禁 · Brier 检验"]:::pred
    end

    subgraph L4["4. 零信任安全、六层风控与运维监督层"]
        direction LR
        VAULT["PrismVault 与管理员锁<br/>DPAPI/AES-256-GCM · TOTP<br/>/evidence 401 鉴权保护"]:::guard
        SANDBOX["M2 插件沙箱与六层风控<br/>协作式审计钩子 + plugin.json<br/>独立 3x2 六层风控中心"]:::guard
        OPS["M1 守护进程 · M3 Soak/上线门禁<br/>全局 KILL_SWITCH (<=1s)<br/>撤开仓单 · 严守 reduceOnly/SELL"]:::guard
    end

    subgraph L5["5. 双形态交互工作站与只读 AI 协作界面"]
        direction LR
        WIN["Windows 11 原生桌面端（v0.41.0 Preview）<br/>.NET 10 · Avalonia 11 · Skia 120fps<br/>Win11 亚克力 · 作战墙星图 · Setup .exe"]:::ctrl
        WEB["Web 看板 :8770 与 42 条 CLI<br/>9 零构建 JS (1.50 MB) · 8 语种<br/>独立下单终端 · Schwab 23H"]:::ctrl
        MCP["原生 STDIO MCP + EDFS 调度台<br/>13 大本地 AI 客户端 · 2026 模型库<br/>严禁触碰实盘下单权限"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"80/20 审验 + 人工审批通过"| CTA
    R4 -->|"80/20 审验 + 人工审批通过"| FSM
    L4 -.->|"Fail-Closed 硬门禁守护"| L3
    WIN & WEB <--> L3
    WIN & WEB <--> R3
    MCP -.->|"只读审稿 / 巡检 / 科研"| L2

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**四条不可越界的职责分工：**
- **数学管方向与仓位**：`Pure-Math CTA` 用确定性协方差收缩与目标波动率模型求解暴露，零随机幻觉，随时可逐行复现。
- **状态机管止损与生死**：`ConvexityExecutionFSM` 毫秒级守护硬止损、强平安全距、保本锁利与赢家安全加仓，绝不把风控交给自然语言。
- **AI 管只读科研与运维**：LLM 与 MCP 客户端专职审阅样本外衰退、提炼公告与编写验证代码，**物理隔绝实盘下单权限**。
- **人握最终急停钥匙**：`PrismVault` + 全局 `KILL_SWITCH` + 四重实盘确认门禁，任何时刻一条命令即可封存密钥并全线熔断。

---

## 核心能力

### 1. Lumen OS 2.0：LLM 大模型不规则动态不公平调度（EDFS）、机构级中台与 Windows 11 原生桌面端预览版
- **核心王牌 · LLM大模型不规则动态不公平调度机制（EDFS：Event-Driven Falsification Scheduler）与双循环自主研究**：彻底摒弃 24 小时对着静态历史数据空转烧 Token 或“偏心调参赢家”的过拟合制造机，采用 **无新信息不唤醒**（`PAPER_DRIFT / DATA_INGESTED / REGIME_SHIFT / ALPHA_DECAY / MANUAL_HYPOTHESIS` 五类事件驱动状态机）+ **算力反向倾斜四级早停漏斗**（L0/L1 零 LLM Token 秒杀 85–90% 劣质假设，把 85% 旗舰模型算力全部砸在 Top 5% 幸存者的退市 PIT / `2×` 滑点 / 跨市场红队酷刑上）+ **Append-Only 无偏分母记账**（L0=0.0 / L1+=1.0 / 自适应变异惩罚 `1.5×`）+ **四道硬熔断与进程级 `2025+` 物理气隙守卫**（`pquant scheduler status / tick / reset`），并融入顶刊量化内核（**Gârleanu & Pedersen (2013)** 精确闭式动态再平衡 + **Man AHL (2015)** 钟形响应曲线）。
- **性能「剃刀计划（Project Razor）」**：首页 `GET /` 热路径 **`28.3ms → 1.70ms`（提速 16.6×）**、HTTP/1.1 `Keep-Alive`、指纹资产 `immutable` 一年强缓存、`/api/status` 跨秒 `304 Not Modified`（0 bytes）、后台标签零空转、隐藏域 DOM 剪枝，以及衍生品三大资产池 **0ms 内存 / ~10ms 读盘秒切 + 毛玻璃加载遮罩**。
- **Overview · 截面与动量赛马**：严格按 **80% 样本内 / 20% 硬锁样本外（OOS）** 切分，对 6 大核心因子（`CSMOM`、`TSMOM`、`OFI-Mom`、`OI-FR`、`Resid-Mom`、`Micro-Pulse`）同屏输出 5 档分组净值与滚动 RankIC。
- **Features · 真实逐笔 Footprint & 防泄漏筛选**：聚合真实主动买卖额与价格停留时长，量化前半/后半 `VAL / POC / VAH` 价值区偏移与扫单吸收区；强制 `TimeSeriesSplit + Embargo + 折内标准化` 计算样本外置换重要度与 PDP。
- **Factor Lab · AST 安全公式实验室**：无 `eval` 风险的 AST 沙盒公式求值，一键产出 **0–100 综合罗盘**、8 项核心统计指标（含自相关修正 `Neff t-stat`）、多因子共线性去重矩阵（标出 `|r| ≥ 0.70` 冗余对）与持久化 `Saved Runs`。
- **Regime · 4-State 严格因果 HMM**：只在样本内拟合参数、全段执行纯前向滤波 $P(S_t \mid X_{1:t})$，输出上升 / 下跌 / 震荡 / 高波四态色带、马尔可夫转移矩阵与分体制盈亏拆账。
- **Strategy · 三级风控桥、动态不公平因子进化 2.0 与模拟盘影跑**：逐层拆解「Tier 1 裸信号 → Tier 2 Ledoit-Wolf + QP + HMM 风险桥 → Tier 3 扣完真实手续费/滑点/方向性资金费率」，支持多折 Walk-Forward、自定义日期两阶段快测与一键推入独立 **模拟盘前向影跑（Shadow Paper Track）** 监测实盘落差。

### 2. 多市场双核引擎与独立下单终端
- **Web 多标签页渠道隔离（`http://127.0.0.1:8770/`）**：Web 看板与 CLI 原生支持 **8 语种实时切换**（简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español）；内置清透珠光白 & 深邃极光双主题与双层动态流光背景、真毛玻璃通知中心、光学旗舰「关于系统」面板；可同时打开 `?venue=schwab` 盯美股与 `?venue=binance` 跑加密，状态彻底隔离。
- **美股传统金融（TradFi · 平台优先与 LiveBroker 安全加固）**：平台优先接入 4 大美股券商官方数据（Schwab / IBKR / Alpaca / Tradier，Yahoo 仅兜底），支持 **5×23 全时段交易与微结构风控护栏**（盘前/常规/盘后/夜盘、20:00–21:00 ET 清算窗硬阻断、非 RTH 强制限价、开收盘竞价缓冲、独立点差熔断与 `0.75×/0.50×` 薄流动性仓位折减，保护性止损平仓不打折）；v0.41.0 加固美股 **`LiveBroker`**（fsync 预写意图日志、并发代次保护、确认成交结算、保护性 `SELL` 豁免、独立 `<= 1s` 急停监视器，TradFi 杠杆 `<= 10×`/盘外 `<= 3×`）；内置 **5 套核心策略**（`pure_math_cta`、`broad_quant_50`、`intraday_pulse`、`alpha_stock_swing` 等）+ 自定义 `.py` 6 关 AST 沙箱插件（9 个学术基线折叠）。
- **7×24 加密衍生品（Crypto Omni · Alpha-X Phase 0–2 与实盘安全加固）**：平台优先接入主流交易所官方行情与资金费率/OI（Binance / Bybit V5 / OKX V5，**Binance HTTP 451 自动降级 OKX**，`binance.vision` 镜像仅兜底）；内置 **TradingView Lightweight Charts 专业 K 线引擎**、CTA 冻结版本（`alpha_x_cta_v3_frozen_202612` · 硬顶 `<= 3×`）、逐币真实资金费率周期（1h/2h/4h/8h）、**模拟盘 vs 回测漂移审计（`pquant perp drift`，超阈值自动触发 EDFS P0）**、**含退市合约 PIT 归档与乘数校正（`pquant perp pit`）**、**零下单现期套息影子账本（`pquant perp carry`）**；v0.41.0 实盘执行全面加固（7 大加密永续渠道真实 `KILL_SWITCH` 撤销开仓挂单并保留 `reduceOnly` 止损、确定性 `client_order_id` 预写与超时对账、硬性 `<= 30×` 全局杠杆封顶且 `40×`/`125×` 即使在沙盒也永久封禁、`>= 5×` 强制 8 语种风险弹窗）；同步配齐加密复盘与日志及 `PrismChronos` 64B 定长 HLC WAL 内核。
- **独立下单终端（Trading Terminal）**：TradingView 风格交互式多周期 K 线（SMA/EMA/BOLL/VWAP/MACD/RSI）、全市场即时搜索、加密直连公开 WS 盘口（L2 depth10 + aggTrade）、美股明示 `feed_source` 的 L1 代理报价；实盘下单由 `KILL_SWITCH` + `PrismVault` + 单笔限额 + 手输标的二次确认四重门禁把守。
- **预测市场三支柱（Prediction Markets）**：剥离盲目赌方向，聚焦 **支柱 1 组合/逻辑约束套利（`pquant predict arb`）**、**支柱 2 Deribit 期权曲面隐含概率对齐与超级复制评估（`pquant predict deribit`）**、**支柱 3 CLOB 实盘 5 重门禁与配对 Brier 统计效力检验（`pquant predict gates`）**，按 Material You 分区重构界面。

### 3. 零信任安全、子进程插件沙箱与 13 端 LLM大模型 Agent 共驾
- **PrismVault 零信任本地金库与可选本地管理员登录锁**：scrypt + AES-256-GCM 加密凭据、TOTP 双因素与防篡改 HMAC 审计链，支持定时自动封存或本机永久解封，一条命令清零内存密钥；启用本地管理员登录锁时 `/evidence` 同步受认证保护。
- **独立子进程插件沙箱（M2 · `plugin_sandbox.py`）**：子进程隔离 + 协作式 CPython `sys.addaudithook` 能力门禁拦截越权文件/网络/子进程调用（含 `os.open` 写位与符号链接防护），受 `plugin.json` 最小声明清单约束（明确非 OS 级沙箱，详见 [`docs/SANDBOX.md`](docs/SANDBOX.md)）。
- **EDFS OS 级评估器沙箱（`quant_system/research_os/edfs/sandbox.py`）**：Windows AppContainer / Job Object 与跨平台 POSIX 隔离进程组执行（零 `pickle`、严格 JSON IPC），用于物理隔离 EDFS 自主研究评估器。
- **原生 MCP Server + 13 大 LLM大模型 Agent 客户端**：运行 `pquant agent init --client all` 一键导出 **Claude Code / Cursor / Codex / Antigravity / OpenCode / OpenClaw / Hermes / Pi / DeepSeek Harness / ZCode / WorkBuddy / 阿里 Qoder / Kimi Code** 配置与技能包（默认 Tier-0 只读）。

---

## 快速开始

> 📋 **三语纯文本命令行速查手册（直接打开复制即用）**：  
> [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt) · [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt)

### ⚡ 5 秒零密钥体验

无需券商账号或 API Key，克隆后 2 秒直接验证数学算子、防前视守卫与队列撮合内核（也可直接打开交互式 Notebook [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)）：

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 5 分钟本地完整启动（Python ≥ 3.11）

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install --upgrade pip && pip install -e .
# 可选：CPU 加速包（Numba HMM 内核；3k 根回测 9.7s → 1.6s）
# pip install -e ".[accel-cpu]"

# 1. 初始化本地 DuckDB 富数据仓（零网络演示数据 或 在线同步真实 1h 行情 + Funding/OI）
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. 一键拉起 Web 看板 (8770) + 美股/加密双市场模拟盘（M1 多服务监督器托管）
pquant up --all-markets --port 8770

# 3. 浏览器多标签页独立访问
#    美股工作区：http://127.0.0.1:8770/?venue=schwab
#    币安工作区：http://127.0.0.1:8770/?venue=binance
```

### 常用运维、回测与门禁命令

```bash
pquant service status                          # 查看看板与双市场模拟盘运行状态
pquant service logs --name dashboard --tail 80 # 查看实时日志
pquant service stop                            # 优雅停止全部托管服务
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # CLI 快速 CTA 回测
pquant reset-paper                             # 归档旧账本，以 $10,000 干净重置模拟盘
pquant console --lang zh-CN                    # 8 语种交互式开发者操作台 (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 查看 30 天浸泡证据与实盘上线门禁
pquant mcp                                     # 启动原生 STDIO MCP Server
pquant health                                  # 100% 只读全系统体检
```

<details>
<summary><strong>⚡ 展开查看：Windows 开机自启 · 批处理 · Makefile · Docker · 金库/沙箱/分域名代理</strong></summary>

#### Windows 开机自启（PowerShell 模板）
```powershell
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$PWD\scripts\autostart_up.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $action -Trigger $trigger -Description "PrismQuant dashboard + dual-market paper engines"
Start-ScheduledTask -TaskName "PrismQuant-AutoStart"
```

#### Linux / macOS (`Makefile`) & Docker Compose
```bash
make setup && make dashboard    # 安装环境并启动 127.0.0.1:8770
make paper && make crypto       # 分别启动美股与 7×24 加密模拟盘
make bench && make test         # 运行自研内核基准与完整 Pytest 回归

docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### 安全金库、AI Agent、插件沙箱与连通性诊断
```bash
pquant vault --action status         # 查看 PrismVault 封存状态与 HMAC 审计链
pquant vault --action seal           # 立即封存金库、清零内存密钥并降级模拟盘
pquant kill && pquant resume         # 激活 / 解除全局 KILL_SWITCH
pquant agent init --client all       # 一键导出 13 大 AI Agent 客户端 MCP 配置与 SKILL.md
pquant plugin audit                  # 审计插件权限声明
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # 逐渠道直连/代理连通性自检（支持 --json）
pquant release-audit                 # 发布前敏感数据/权重/密钥扫描
```

#### 分域名代理路由（当直连与代理需要分流时）
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# 或写入 .runtime/proxy_rules.json: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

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

## 设计哲学与开源红线

### 1. 为什么个人量化只适合「纯数学 CTA + 只读 LLM」，而不是伪 AI 喊单？

GitHub 上充斥着大量给大模型套一层华丽前端、捏出几个“分析师 Agent”互相写小作文投票 `BUY/SELL` 的量化项目。只要拿真金白银跑过实盘就会明白，这类方案在工程和统计上根本站不住脚：

- **LLM 是文本条件概率模型，不是金融时序定价器**：换个随机种子或改两句 Prompt，同一段行情上午喊满仓做多、下午就能劝你反手做空，连可复现回测都做不到。
- **多 Agent 辩论只是把相关性 `0.95` 的同源噪音放大四倍**：烧掉高额 Token 与十几秒延迟，不会凭空变出样本外 Alpha。
- **自然语言扛不住插针风控**：15 秒暴跌 8% 时，确定性状态机和服务端硬止损必须在毫秒级砍仓，等不到“AI 风控官”流式输出完风险提示。
- **忽略微结构与交易成本**：大多数玩具脚本用免费日线裸 K 算零滑点瞬时成交，掩盖了点差、滑点冲击与资金费率的致命磨损。

对独立交易者而言，拼不过高频机构的微秒 FPGA，也买不起百万美元级另类数据，唯一经得起时间检验的路径就是：**确定性纯数学 CTA 做配置 + 凸性微结构状态机管执行 + 只读 LLM 提效科研与运维**。

### 2. 公开留存的“证伪墓碑”：当众枪毙 35 个策略

绝大多数开源量化仓库只挑一条好看的 45 度曲线贴在首页。PrismQuant 把失败档案原封不动公开在仓库里：

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) 在 DuckDB 读取层物理锁死样本外红线（`<= 2024-12-31`），任何试图偷看 `2025+` 封存数据的脚本都会直接报错熔断。
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) 与机读账本 [`falsification_ledger.json`](docs/research/falsification_ledger.json) 留存了 7,974 行预注册实验（覆盖动量、SEC PIT 基本面、9 轮严格 Purged ML、176 万条 Form 4 内部人交易与 6 轮期权策略）；经过 6 道统计门槛与缩水夏普（DSR）惩罚后，**35 个假设全部证伪（0/35 通过）**。
- 在 Polymarket 上实录 24 MB 真实 L2 盘口并逐笔核对 659 场快盘结算后，我们证伪了网传的“币安现货套利 5 分钟预测盘”——底层按 Chainlink 60s TWAP 结算（单点误判率 `8.74%`，算上动态费率与逆向选择为负期望），随即将代码彻底重构为慢盘做市与期权曲面定价。

### 3. 开源边界：只开源造船厂（骨架），绝不公开私有指纹

个人量化是一场按年计算的马拉松。PrismQuant 划定一条永不动摇的红线：

- **我们开源的**：完整的本地优先系统架构、Lumen OS 研究台、DuckDB 富数据仓框架、纯数学 CTA × Alpha-X 通用数学骨架、独立下单终端、PrismVault、子进程沙箱、MCP Server 与防前视验证工程。
- **我们绝不公开的**：**私人实盘的模型指纹（Model Fingerprints）、历史训练记录与权重检查点（Training Records & Checkpoints），以及线上实盘策略参数指纹（Live Strategy Fingerprints）。**

挂在公开仓库里人人可直接印钞的“万能参数”在金融博弈中不可能存在——一旦公开，拥挤交易与对手盘逆向收割会在几天内将其打回负期望。我们开源的是经得起实战折腾的造船厂，属于你自己的 Alpha 必须在严谨的研究与长期前向验证中打磨出来。

**个人量化是一条漫长且孤独的道路，从来没有“部署当晚自动印钞”的捷径。** 纯数学 CTA 的真正“训练”，绝不是把数据丢进 GPU 跑 3 小时看 `loss` 下降就大功告成——一套能穿越牛熊的个人 CTA 策略，通常需要 **6–18 个月（甚至 1–2 年以上）** 的跨市场体制打磨与前向验证：

| 阶段 | 真实耗时 | 为什么急不得（核心修炼内容） |
| :--- | :--- | :--- |
| **Phase 1 · 工程底座与防前视数据仓** | **2–4 周** *（PrismQuant 已帮你压缩至 1 天）* | 搭通无未来函数 PIT 数据层、真实手续费/滑点/资金费率账本、金库与熔断机制 |
| **Phase 2 · 因子证伪与样本外盲测** | **1–3 个月** | 在硬锁 80/20 与多折 Walk-Forward 下反复证伪——90% 以上漂亮的回测曲线都会在这一关被枪毙 |
| **Phase 3 · 模拟盘前向浸泡（Paper Soak）** | **3–6 个月** | 7×24 挂机穿越趋势、锯齿横盘与极端暴跌等多种体制，核验实盘滑点落差（Reality Gap）与真实最大回撤 |
| **Phase 4 · 极小资金实盘后训练与跨周期校准** | **6–12 个月+** | 用极小真实资金（如 `$100–$1,000`）经受真实成交排队、资金费率漂移与情绪考验，克制迭代直到穿越完整市场周期后再逐步放大 |

PrismQuant 能帮你省掉数月重复造轮子与踩工程深坑的弯路，但**验证样本外真 Alpha 所需的时间沉淀与风控纪律，没有任何代码能替你跳过**。

### 4. 为什么不支持中国 A 股与港股？

**PrismQuant 不支持 A 股，不支持港股，没有适配计划，也明确不建议用户自行接入 A 股交易渠道。** 这不是偏好问题，而是个人量化会正面撞上的七堵制度与微结构硬墙：

| 硬墙 | 对个人量化的实质破坏 |
| :--- | :--- |
| **`T+1` 锁死止损权** | 买入后逻辑崩坏在物理上无法当日平仓，只能硬吃隔夜跳空，风险模型形同虚设 |
| **涨跌停板流动性黑洞** | 连续一字跌停时止损单成交概率为 `0%`，所有基于连续价格假设的 VaR 与回撤控制瞬间失效 |
| **缺乏对称做空机制** | 个人难以获取稳定低成本融券，且做空机制易受窗口政策暂停，市场中性策略退化为纯多头赌大盘 |
| **动量因子极难采集且时效性极低** | A 股受游资打板、政策突发与剧烈板块轮动主导，纯净趋势动量信号极难采集提纯，且因子半衰期极短、极易反手反转失效 |
| **非大资金（< 200 万人民币）纯属送钱** | 在缺乏 200 万人民币以上大资金规模、低成本分散与对冲工具的前提下，叠加高门槛封闭柜台与头部量化私募机房收割，个人中小资金去 A 股玩量化在期望上几乎等同于直接送钱 |
| **封闭柜台与托管机房落差** | 依赖高门槛 Windows 封闭终端（QMT/Ptrade）与严苛撤单限制，家用 PC 难以与交易所托管 FPGA 逐笔队列抗衡 |
| **港股刚性税费与流动性断层** | 双边印花税与整手门槛叠加中小盘流动性荒漠，扣费后绝大多数波段与中高频策略期望直接转负 |

因此 PrismQuant 将全部工程资源投入对个人开发者开放标准 API、支持 `T+0` 双向自由止损的全球市场：**美股、7×24 加密衍生品，以及链上预测市场**。

---

## 诚实成熟度披露

- **可用于研究与模拟盘（`v0.41.0 · Lumen OS 2.0`）**：PIT 防前视加载器与进程级气隙守卫、H1–H35 证伪账本、**Lumen OS 2.0** 量化研究台与机构级中台（`routes_institutional.py` 6 条机构分析 API + 影子盘晋级人工 `approve`/`reject` 审批闭环 + **EDFS** + 双循环自主 LLM 研究 + Gârleanu & Pedersen 2013 + Man AHL 2015 顶刊量化内核 + Stage A/B 快速回测）+ DuckDB L2/L3 富数据仓（平台优先接入美股 5 大券商含 Moomoo 与加密 7 大渠道，Binance HTTP 451 自动降级 OKX）、美股/加密双市场 **Pure-Math CTA × Alpha-X v3** 模拟盘 + **5 套核心策略** + 自定义 `.py` 6 关 AST 沙箱插件、**Windows 11 原生桌面端（`v0.41.0` 公开预览版，.NET 10 + Avalonia 11 + Skia 120fps，Inno Setup `.exe` 安装向导 + 便携 `.zip`）**、**9 个零构建 Web JS 模块（`1,510,146 B` LF）**、**8 语种** Web 与 **42 个 CLI 子命令**、**3×2 全对称 6 层风控中心**、独立下单终端（美股 23H 夜盘实时合并 + 实盘 1 键快速下单）、预测市场 Phase 9（5 层 CLOB 实盘门禁 + Deribit 期权曲面 + 配对 Brier 检验）、PrismVault 零信任金库、M2 子进程插件沙箱（`plugin_sandbox.py`）与 EDFS OS 级评估器沙箱（`edfs/sandbox.py`）、原生 MCP Server + **13 端本地 AI 客户端**、SQLite WAL 审计事件索引、**234 个受控 Python 模块（25 子包、793 条模块级边、0 违规）** 与 **1,379 项自动化测试（191 个测试文件）**。
- **实盘路由（实验阶段，默认关闭）**：所有实盘委托路径默认锁定为模拟盘，背后由多层实盘安全加固兜底（7 大加密永续渠道真实 `KILL_SWITCH` 撤销开仓挂单并保留 `reduceOnly` 止损、确定性 `client_order_id` 预写与超时对账、全局 `<= 30×` 硬杠杆封顶且 `40×`/`125×` 沙盒亦永久封禁、TradFi `<= 10×`/盘外 `<= 3×`、美股 `LiveBroker` fsync 预写意图、并发代次保护、确认成交结算、保护性 `SELL` 豁免及独立 `<= 1s` 急停监视器）。投入真金白银前请至少连续运行 **30–90 天**模拟盘前向浸泡（`pquant soak status`），核验真实滑点与回撤，并通过 `pquant go-live check` 全项门禁。
- **v0.41.0 已知边界与渠道实盘验证分级（诚实披露）**：(1) **Tier 1（作者真账号实测验证）**：**Charles Schwab（嘉信理财）**、**Binance（币安）**、**Bybit** 已由作者真实账号实机跑通验证；**Tier 2（实验级 · 仅过模拟盘与 Mock 对抗单测）**：**OKX**、**IBKR（盈透）**、**Moomoo（富途牛牛）** 与 **Polymarket CLOB 实盘** 已按官方协议实现并过单测，但**尚未经作者真人实盘资金验货**，请务必先在模拟盘或极小额自测并欢迎提交实盘反馈；**Tier 3（代码默认硬锁模拟/只读）**：Bitget 因不支持远端校验提现权限默认硬禁实盘解锁；Gate.io / KuCoin 未实现交易所端止损默认禁实盘新开仓；Hyperliquid 为纯只读；Alpaca / Tradier 默认指向 Paper/Sandbox 客户端级接入。(2) **Windows 桌面端公开预览版**：`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe` 为开源未购商业代码签名的公开预览安装包（Windows SmartScreen 首次运行可能弹出未知发布者提示，可核对 Release 哈希与 GitHub Actions 构建溯源）。(3) `deploy/cloud-executor/` 仅提供部署脚手架与签名控制面模板，未随包发布云端执行守护进程。(4) 无本地 DuckDB 真实数据时 Lumen OS 降级为合成演示数据，该模式下严禁晋级冠军配方或发出实盘提案。(5) 工作区 `.prismquant/plugins/` 下用户插件默认不自动执行，需显式设置 `PRISMQUANT_TRUST_USER_PLUGINS=1`；`runtime/user_strategies/` 下自定义 `.py` 策略须通过 6 关 AST 安全与防未来函数安检且默认 `paper_only`。

---

## 文档索引

### 核心阅读文件（v0.41.0 · 中英双语）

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

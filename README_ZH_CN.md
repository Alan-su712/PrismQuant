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

[架构 / Architecture](ARCHITECTURE_ZH.md) · [研究边界 / Claims](docs/CLAIMS.md) · [安全 / Security](SECURITY.md)

报告只供查看，不会触发交易。模拟成交不能证明实盘收益。个人模型、策略指纹、训练记录与未公开实验不随版本分发。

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

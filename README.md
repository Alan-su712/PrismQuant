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

**A local workspace for testing trading ideas against what was knowable at the time.** Compare backtests with simulated fills, inspect fees and review failed hypotheses across US equities, crypto and prediction markets.

**本地优先的量化研究与模拟交易系统，覆盖美股、加密市场和预测市场。** [简体中文](README_ZH_CN.md)

[Windows x64 installer and source](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.42.0) · [Quick start](docs/QUICK_START.md) · [Changelog](CHANGELOG.md)

## Start with the evidence

Download the Windows preview installer ending in `.exe` or unpack the portable ZIP into a new directory. Back up local data and exit the app before upgrading.

The public ledger records 35 original hypotheses. None passed the full set of tests. Inspect the evidence yourself from this release’s source directory with Python 3.11 or 3.12. Demo data exercises the workflow only.

```sh
python -m pip install -e .
pquant evidence --html evidence.html
pquant data init --demo --market all
pquant dashboard --port 8770
```

[127.0.0.1:8770](http://127.0.0.1:8770/) · [证伪账本 / Evidence](http://127.0.0.1:8770/evidence)

## One research report, three views

Open the lab in the desktop or web research workspace. In the console, run `lab` to list available reports or `lab us 1 1` for the first comparison. Replace `us` with `crypto` or `prediction` to switch markets. Local reports are optional. The public ledger and backtesting tools work without them.

```mermaid
flowchart TB
  A["Historical prices and filings"] --> B["Lumen OS 2.0 · Point-in-time checks"]
  B --> C["Factor research and backtests"]
  C --> D["Paper trading and fill review"]
  E["US equities · Crypto · Prediction markets"] --> F["Local research reports"]
  F --> G["Digest and arithmetic checks"]
  G --> H["Desktop"]
  G --> I["Local web dashboard"]
  G --> J["CLI lab"]
  K["User authorization and risk checks"] --> L["Trading gateway"]
```

[架构 / Architecture](ARCHITECTURE.md) · [研究边界 / Claims](docs/CLAIMS.md) · [安全 / Security](SECURITY.md)

Reports are read-only. Simulated fills do not establish live profitability. Private models, fingerprints, training records and unpublished experiments stay outside release packages.

## Interface Preview (Windows 11 Native Desktop · Lumen OS 2.0 · v0.41.0 Preview)

Sanitized real-device `2880×1800` captures of the **PrismQuant v0.41.0 Preview Windows 11 Native Workstation** (paper-mode demonstration fixtures for visual layout preview only — **not live trading returns**; see the `0/35` falsification ledger below):

| Overview · Portfolio Equity, Risk Redlines & US 12-Sector Heatmap | Market Analytics · Indices, 12-Sector Heatmap, Waterfall & H19 Top-20 |
| :---: | :---: |
| <img src="docs/assets/preview_v040_desktop_overview.png" alt="PrismQuant v0.41.0 Preview Windows 11 Desktop Overview with Portfolio Equity and 12-Sector Heatmap" width="100%" /> | <img src="docs/assets/preview_v040_desktop_market.png" alt="PrismQuant v0.41.0 Preview Windows 11 Market Analytics with 12-Sector Heatmap and H19 Ranking" width="100%" /> |
| **Lumen Mission Wall · 120fps Tri-Market Resonance Star Map & Live Tape** | **Trading Terminal · GPU Skia K-Line, MACD, L1 NBBO & Fast Order Ticket** |
| <img src="docs/assets/preview_v040_desktop_mission.png" alt="PrismQuant v0.41.0 Preview Windows 11 Lumen Mission Wall Tri-Market Resonance Star Map" width="100%" /> | <img src="docs/assets/preview_v040_desktop_trade.png" alt="PrismQuant v0.41.0 Preview Windows 11 Trading Terminal with Skia K-Line and L1 NBBO" width="100%" /> |
| **Research OS · DuckDB 648K-Row Cross-Section, GP-2013 OOS & Rolling IC** | **Settings Studio · 16 Sections, Official Broker Logos & Schwab 7-Day OAuth** |
| <img src="docs/assets/preview_v040_desktop_research.png" alt="PrismQuant v0.41.0 Preview Windows 11 Research OS with DuckDB Cross-Section and Rolling IC" width="100%" /> | <img src="docs/assets/preview_v040_desktop_settings.png" alt="PrismQuant v0.41.0 Preview Windows 11 Settings Studio with Official Broker Cards" width="100%" /> |

---

## Documentation

### Core Reading Guides (v0.42.0 · Bilingual EN / ZH-CN)

| # | Guide | English | 中文版 | Summary |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **Asset Inventory** | [`docs/ASSET_INVENTORY.md`](docs/ASSET_INVENTORY.md) | [`docs/ASSET_INVENTORY_ZH.md`](docs/ASSET_INVENTORY_ZH.md) | 25 subpackages, 234 governed Python modules (793 edges, 0 violations), 9 zero-build JS modules (`1,510,146 B` LF), `desktop-win/` (95 files / 49,753 LOC), 12 venues, 42 CLI subcommands & 1,379 tests |
| 2 | **Windows 11 Desktop Preview** | [`desktop-win/README.md`](desktop-win/README.md) | [`desktop-win/README.md`](desktop-win/README.md) | Native `.NET 10 + Avalonia 11 + Skia 120fps` workstation, Inno Setup `.exe` installer, Win11 Acrylic/Mica, Mission Wall & source build guide |
| 3 | **Quick Start** | [`docs/QUICK_START.md`](docs/QUICK_START.md) | [`docs/QUICK_START_ZH.md`](docs/QUICK_START_ZH.md) | 5-minute zero-key setup, 5-step onboarding wizard, Fast Backtest, Shadow deploy & 13-client MCP export |
| 3 | **Data Specification** | [`docs/DATA_SPECIFICATION.md`](docs/DATA_SPECIFICATION.md) | [`docs/DATA_SPECIFICATION_ZH.md`](docs/DATA_SPECIFICATION_ZH.md) | DuckDB `rich_bars` schema, L0–L3 richness tiers, PIT embargo, synthetic isolation & SQLite WAL index |
| 4 | **Agent Integration** | [`docs/AGENT_INTEGRATION.md`](docs/AGENT_INTEGRATION.md) | [`docs/AGENT_INTEGRATION_ZH.md`](docs/AGENT_INTEGRATION_ZH.md) | Native STDIO MCP server (`pquant mcp`), 10 tools, 13 local AI clients (`pquant agent init`) & Proposal Queue |
| 5 | **Disclaimer** | [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md) | [`docs/DISCLAIMER_ZH.md`](docs/DISCLAIMER_ZH.md) | Apache-2.0 AS-IS notice, non-advice policy, multi-market/oracle/leverage risks & compliance boundaries |
| 6 | **Data Sources** | [`docs/DATA_SOURCES.md`](docs/DATA_SOURCES.md) | [`docs/DATA_SOURCES_ZH.md`](docs/DATA_SOURCES_ZH.md) | Schwab OAuth2 (7-day token alerts & 5x23), Yahoo, IBKR, Binance/Bybit/OKX, Polymarket, Deribit & SEC 8-K |
| 7 | **Quant Beginner Handbook** | [`docs/BEGINNER_TUTORIAL_EN.md`](docs/BEGINNER_TUTORIAL_EN.md) | [`docs/QUANT_BEGINNER_GUIDE.md`](docs/QUANT_BEGINNER_GUIDE.md) | Beginner-friendly guide to CS vs TS analysis, orderbook/Footprint/OFI, factor IC/ICIR, CTA & 6-layer risk (embedded in Settings → Manuals) |
| 8 | **H1–H35 Source Code Archive** | [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) | [`examples/falsification_cases/`](examples/falsification_cases/README.md) | All 35 sanitized H1–H35 strategy/audit scripts, 17 PIT factors & 70 reports in dedicated archive repo (zero private data) + 5 local 3s demos |

### Architecture, Governance & Manuals

- [Architecture Whitepaper (`ARCHITECTURE.md` · English)](ARCHITECTURE.md) · [系统架构白皮书 (`ARCHITECTURE_ZH.md`)](ARCHITECTURE_ZH.md) · [Industrial Quant Blueprint (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [Claims & Evidence Ledger (`docs/CLAIMS.md` · English)](docs/CLAIMS.md) · [宣称与证据对照表 (`docs/CLAIMS_ZH.md`)](docs/CLAIMS_ZH.md) · [Execution Realism (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md) · [Release Signing (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [Go-Live Runbook (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [Security & PrismVault (`SECURITY.md`)](SECURITY.md) · [Plugin SDK (`docs/PLUGIN_SDK.md`)](docs/PLUGIN_SDK.md) · [Plugin Sandbox (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [Plugin Permissions (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [Module Layer Contracts (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md)
- [Beginner's Guide (`docs/BEGINNER_TUTORIAL_EN.md`)](docs/BEGINNER_TUTORIAL_EN.md) · [Quant Beginner Handbook (`docs/QUANT_BEGINNER_GUIDE.md`)](docs/QUANT_BEGINNER_GUIDE.md) · [Live Trading Manual (`docs/LIVE_TRADING_MANUAL_EN.md`)](docs/LIVE_TRADING_MANUAL_EN.md) · [CLI Cheatsheets (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [User Manual (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)
- [H1–H35 Full Source Code Archive (`PrismQuant-H1-H35-Archive`)](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [5 Typical Failure Modes Demo (`examples/falsification_cases/`)](examples/falsification_cases/README.md) · [H1–H35 Falsification Summary (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [Machine Ledger (`falsification_ledger.json`)](docs/research/falsification_ledger.json) · [Trial Log (`research/trials.csv`)](research/trials.csv)
- [Contributing (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 License (`LICENSE`)](LICENSE)

---

> **Disclaimer**: PrismQuant is built solely for quantitative finance research, software engineering education, and paper simulation. Nothing in this repository constitutes investment advice or a guarantee of profit. Financial markets carry substantial risk of capital loss; any live deployment is entirely the operator's own responsibility.

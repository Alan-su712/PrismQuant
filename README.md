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

**3 markets · 3 interfaces · 42 CLI subcommands · 13 agent clients · 35 public falsification studies**

## Capability map

| Pillar | What PrismQuant Ships |
| :--- | :--- |
| **Markets (12 Venues)** | Platform-first US Equities & ETFs (5 brokers: **Schwab / IBKR / Alpaca / Tradier / Moomoo**; Yahoo fallback only), 24/7 Crypto Perpetuals (7 exchanges: **Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid**; Binance HTTP 451 auto-fallback to OKX), On-Chain Prediction Markets (**Polymarket Route A Phase 9**) |
| **Decision × Execution** | **Pure-Math CTA × Alpha-X v3** (`1h/4h/1d` soft multi-horizon trend + cross-sectional momentum + **Gârleanu & Pedersen (2013)** exact closed-form dynamic rebalancing + **Man AHL (2015)** bell-curve response + Bybit/OKX real Funding/OI + Ledoit-Wolf QP + Volatility Targeting) × **`ConvexityExecutionFSM`** (Maker 0.02% entry + server ATR stops + post-breakeven `+1.80R` winner pyramiding + trailing profit lock) + **5 Core Strategies** & Custom `.py` 6-gate AST sandbox plugins (9 academic baselines collapsed) |
| **Research OS & Mid-Office** | **Lumen OS 2.0**: local DuckDB L2/L3 warehouse, **EDFS** + **Dual-Loop autonomous LLM research** + process-wide air-gap guard, **6 Institutional Mid-Office APIs (`routes_institutional.py`)** (Portfolio Risk/VaR/Stress, Multi-Strategy TCA, Monte Carlo Block Bootstrap, Bar-by-Bar Replay, Options GEX/IV Surface, AI Copilot Diagnostics), **Shadow-to-Live human approval workflow** (`approve` / `reject`), Point-in-Time anti-lookahead guard, safe AST factor lab, tick Footprint, strictly causal 4-State HMM, hard-locked 80/20 OOS & Stage A/B Fast Backtest |
| **Native Desktop + 8-Lang Web & CLI** | **Windows 11 Native Desktop Preview (`desktop-win/`, .NET 10 + Avalonia 11 + Skia)** with Win11 Acrylic/Mica glass, Lumen Mission Wall star map, system tray daemon, 12 official broker logo cards & standard Inno Setup `.exe` installer; paired with **a zero-build dashboard** across **8 languages** & **42 CLI subcommands** |
| **Security & Ops** | **PrismVault** (scrypt + AES-256-GCM + TOTP + HMAC audit chain), **Optional Local Admin Account & Login Lock** (protects `/evidence` when enabled), **3×2 Full-Symmetry 6-Layer Risk Command Center**, cooperative-hook subprocess plugin sandbox (`plugin_sandbox.py`), **EDFS OS-level evaluator sandbox (`edfs/sandbox.py`: Windows AppContainer/Job Object & POSIX, zero `pickle`, strict JSON IPC)**, global `KILL_SWITCH` (7 crypto perp venues cancel open entries while preserving `reduceOnly` stops), hard `<= 30x` global leverage cap (`40x`/`125x` permanently blocked; TradFi `<= 10x`/off-hours `<= 3x`), US `LiveBroker` fsync WAL & `<= 1s` kill monitor, M1 supervisor, M3 30-day soak & go-live gate |
| **AI Co-Piloting** | Native **STDIO MCP Server** (one-click setup for **13 local AI clients**: `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) + EDFS event-driven AI research dispatcher + 2026 frontier LLM catalog; **LLMs have zero access to live order routing** |

The 12 connections count five equity brokers and seven crypto venues. Quote access, simulated fills and live permissions differ by venue.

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

![Local architecture](docs/assets/v042/system-en.svg)

[架构 / Architecture](ARCHITECTURE.md) · [研究边界 / Claims](docs/CLAIMS.md) · [安全 / Security](SECURITY.md)

Reports are read-only. Simulated fills do not establish live profitability. Private models, fingerprints, training records and unpublished experiments stay outside release packages.

## Desktop gallery · v0.42.0 Preview

Captured from the running Windows app. Quotes are snapshots and may be delayed. Click an image for full resolution.

### NVDA · Candles, options chain and time and sales

[![NVDA · Candles, options chain and time and sales](docs/assets/v042/options.png)](docs/assets/v042/options.png)

### Sector heatmap · Industry moves and SPY quotes

[![Sector heatmap · Industry moves and SPY quotes](docs/assets/v042/equities.png)](docs/assets/v042/equities.png)

### BTC/USDT · Market depth and recent trades

[![BTC/USDT · Market depth and recent trades](docs/assets/v042/orderflow.png)](docs/assets/v042/orderflow.png)

### Linked charts · Daily, hourly and intraday views

[![Linked charts · Daily, hourly and intraday views](docs/assets/v042/timeframes.png)](docs/assets/v042/timeframes.png)

## From a hypothesis to a simulated fill

| Stage | What to inspect |
|---|---|
| EDFS scheduler | Triggering events, deferred jobs and how the scheduler divides compute time across tasks. |
| Alpha Forge · CADS | Compare candidates with the previous generation and check whether gains persist in a different period. |
| Factor lab | Inspect formula inputs and time windows. Distinguish cross-sectional ranks from a single asset’s history. |
| Market regimes | Check the four-state model’s training window before interpreting a historical decision. |
| Shadow simulation | Reconcile signals against simulated orders, missed fills, fees and slippage. |
| Three labs | Review local reports for equities, crypto and prediction markets. Missing reports never imply zero returns. |

## Build Your Own Alpha: Two Tracks Inside the Shipyard

PrismQuant open-sources the **shipyard**, not a magic parameter file that gets crowded out in a week. Whether you want to iterate rapidly with your local AI coding agent or engineer custom deterministic engines from first principles, follow either track below—**private plugins placed under `.prismquant/plugins/` are git-ignored by default, so you upgrade seamlessly with upstream while keeping 100% of your proprietary strategy fingerprints private.**

### Track A · Independent Traders & Rapid Prototyping (5-Step Local AI Agent Co-Piloting)

Instead of letting an LLM hallucinate live `BUY/SELL` orders, PrismQuant flips the workflow: **your local AI coding agent writes deterministic math plugins, while PrismQuant's PIT locks, subprocess sandbox, and paper soak gates ruthlessly stress-test and reject overfit ideas.**

1. **Wire Your Local AI Coding Agent (Zero Live Order Privilege)**:
   ```bash
   # Export native STDIO MCP config + SKILL.md for all 13 local AI clients (Claude Code, Cursor, OpenCode, Antigravity, Codex, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder & Kimi Code)
   pquant agent init --client all
   ```
2. **Scaffold a Zero-Invasion Strategy or Risk Plugin** (never fork or hack core engine files):
   ```bash
   # Share publicly under plugins/ or keep private under .prismquant/plugins/ (git-ignored)
   pquant plugin scaffold my_cta_alpha --kind strategy_operator
   ```
3. **Copy-Paste This Co-Piloting Prompt to Your Local AI Agent**:
   > *"Read `docs/PLUGIN_SDK.md`, `quant_system/research_os/cta_engine.py`, and `plugins/example_volatility_guard/`. Under `.prismquant/plugins/my_cta_alpha/`, implement a strictly causal, zero-lookahead multi-horizon momentum + funding-rate CTA operator, add pytest unit tests, run `pquant backtest` and `pquant plugin sandbox`, and report out-of-sample Sharpe, max drawdown, turnover drag, and overfitting diagnostics."*
   - Tip: You can also screen raw ideas in seconds inside **Lumen OS 2.0 → Factor Lab** using zero-`eval` AST formulas (0–100 compass + collinearity matrix) before wrapping winners into a plugin.
4. **Run the Three Shipyard Quality Gates**:
   ```bash
   pquant backtest --mode cta --market crypto --interval 1h --limit 2000   # Blind 80/20 OOS + realistic friction
   pquant plugin audit                                                    # Least-privilege manifest check
   pquant plugin sandbox --path plugins/my_cta_alpha --method health      # Subprocess isolation check
   ```
5. **Shadow Paper Track → 30–90 Day Paper Soak → Go-Live Gate**:
   Promote winning recipes to **Forward Shadow Paper Track** in Lumen OS to measure live slippage vs. backtest (Reality Gap), soak for 30–90 days, and pass `pquant soak status && pquant go-live check` before risking real capital.

### Track B · Quantitative Researchers & Systems Engineers (Code-Level Kernel Extension)

Built for engineers who write deterministic alpha engines, custom risk overlays, microstructure simulators, and standalone plugin packages (full protocol spec in [`docs/PLUGIN_SDK.md`](docs/PLUGIN_SDK.md)):

1. **Implement `PrismPlugin` Across 6 Microkernel Extension Points (Hot-Reload & `pip` Entry-Points)**
   - Six `PluginKind` protocols: `strategy_operator` (alpha/weighting), `risk_hook` (monotonic tightening only—`size_scale ∈ [0.0, 1.0]`, physically unable to bypass `KILL_SWITCH`), `agent_channel` (custom read-only MCP tools), `data_feed`, `venue_adapter`, and `compute_backend`.
   ```python
   # plugins/my_cta_alpha/plugin.py (or private .prismquant/plugins/my_cta_alpha/plugin.py)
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
           # Strictly causal: operate only on closed historical bars in `context`
           return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {...}}

       def evaluate_risk(self, intent: dict) -> RiskHookDecision:
           # RISK_HOOK enforces size_scale in [0.0, 1.0] (tighten or reject only)
           return RiskHookDecision(action="TIGHTEN", reason="VOL_SPIKE", size_scale=0.6)

   def register_plugins(registry) -> None:
       registry.register(MyCtaOperator())
   ```
   - Distribute proprietary or community extensions as independent Python packages via `[project.entry-points."prismquant.plugins"]` in your own `pyproject.toml`.
2. **Extend Core Registries, Read-Only Risk Overlays & Queue Microstructure Simulation**
   - **US Equities**: Register pure causal `target_fn(bars, held) -> dict[str, float]` strategies inside [`quant_system/strategy/registry.py`](quant_system/strategy/registry.py) (`StrategySpec`), or compose read-only mathematical risk valves following [`quant_system/strategy/lab_risk_overlay.py`](quant_system/strategy/lab_risk_overlay.py) (RMT Fisher-Rao / 10D Manifold / OPRA GEX & SEC 8-K / Chronos Cascade Guard);
   - **Crypto & MFT Research**: Wire directly into [`cta_engine.py`](quant_system/research_os/cta_engine.py) × [`ConvexityExecutionFSM`](quant_system/prism_core/alpha_x/execution_fsm.py), and stress-test latency sensitivity and Maker queue fills via [`queue_sim.py`](quant_system/prism_core/alpha_x/queue_sim.py) (strict Price-Time Priority) + [`two_stage_sim.py`](quant_system/research_os/two_stage_sim.py).
3. **Mandatory Engineering & Statistical CI Pipeline**
   ```bash
   python scripts/check_module_contracts.py                               # 234-module AST layer contract (25 subpackages, 793 edges, 0 violations)
   ruff check --select F,E9 quant_system prismquant tests examples        # Zero fatal static defects
   pytest -q -m "not slow" tests/quant_system/                            # 1,379 automated tests across 191 test files
   pquant plugin audit && pquant release-audit                            # Least-privilege + anti-leak check
   ```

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

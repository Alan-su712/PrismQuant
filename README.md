<div align="center">

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner_dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner_light.svg" />
    <img src="docs/assets/banner_light.svg" width="100%" alt="PrismQuant · Lumen OS 2.0" />
  </picture>
</p>

# PrismQuant · Lumen OS 2.0

### Evidence-First, Local-First Quantitative Research & Execution OS

[本地优先的开源量化研究与交易系统 · 简体中文](README_ZH_CN.md)

**35 pre-registered hypotheses. 7,988 logged trials. None passed all six gates.** Inspect the strategies, the rejection evidence and the public falsification ledger.

A [PRISM Studio](https://github.com/prismquant-studio) project · Powered by **Lumen OS 2.0 (`v0.42.0`)** · Zero cloud custody · Zero API keys required to verify

**English** · [简体中文](README_ZH_CN.md) · [繁體中文](README_ZH_TW.md) · [日本語](README_JA.md) · [한국어](README_KO.md) · [Deutsch](README_DE.md) · [Français](README_FR.md) · [Español](README_ES.md)

**3 markets · 12 brokers and exchanges · 42 CLI subcommands · 13 agent clients · 8 interface languages**

**[What changed in v0.42.0](CHANGELOG.md)** · Compare lab reports across three clients, check Schwab option-chain completeness, and review paper stops, Alpha-X mark prices, leverage and prediction market fills.

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Windows 11 Desktop: v0.42.0 Preview](https://img.shields.io/badge/Windows%2011%20Desktop-v0.42.0%20Preview%20(.exe)-0078D4.svg?logo=windows11&logoColor=white)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.42.0)
[![Falsification Ledger: 0/35 Passed](https://img.shields.io/badge/Falsification%20Ledger-0%2F35%20Survived-E11D48.svg)](docs/CLAIMS.md)
[![Supply Chain: Ed25519 Signed](https://img.shields.io/badge/Releases-Ed25519%20Signed-10B981.svg)](docs/RELEASE_SIGNING.md)
[![i18n: 8 Languages Web & CLI](https://img.shields.io/badge/i18n-8%20Languages%20(Web%20%26%20CLI)-6366F1.svg)](docs/BEGINNER_TUTORIAL_EN.md)
[![LLM Agents: MCP + 13 Clients](https://img.shields.io/badge/LLM%20Agents-MCP%20%C2%B7%2013%20Clients-7C3AED.svg)](docs/AGENT_INTEGRATION.md)
[![H1-H35 Archive: 35 Sanitized Strategies](https://img.shields.io/badge/H1--H35%20Archive-35%20Strategies%20Open-F59E0B.svg)](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)

[Windows Desktop Preview](#desktop) · [Screenshots](#screens) · [Research labs](#labs) · [60s Zero-Key Evidence](#60-second-zero-key-evidence-chain) · [H1–H35 Source Archive](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [Reproducibility Matrix](#public-vs-private-reproducibility-matrix) · [Architecture](#system-architecture) · [Core Capabilities](#core-capabilities) · [Quick Start](#quick-start) · [Documentation](#documentation)

<p>
  <a href="docs/CLAIMS.md">
    <img src="docs/assets/evidence_falsification_card.svg" width="100%" alt="PrismQuant 0/35 Evidence and Falsification Ledger Overview" />
  </a>
</p>

</div>

> [!TIP]
> **Looking for the full `H1`–`H35` strategy source code behind our `0/35` Falsification Ledger?**
> - **All 35 Sanitized Strategy & Audit Scripts, 17 PIT Factors, Configs & 70 Reports (Zero Private Data)**: published in our dedicated read-only archive repo 👉 [**`Alan-su712/PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive)
> - **5 Typical Failure Modes (3-Second Zero-Data Local Demo)**: run `python examples/falsification_cases/run_5_failure_modes.py` (see [`examples/falsification_cases/`](examples/falsification_cases/README.md))

---

## Why PrismQuant?

Start with the results that failed. PrismQuant keeps the code, trial history and reasons for rejection together so you can test a different explanation against the same evidence.

1. **Public Falsification Ledger (`0/35` Survived)**: Across 35 pre-registered hypotheses and `7,988` logged trials (`2010–2024`, `5 bps/side`, `t+1 close`, `2025+` holdout sealed), **0 out of 35 cleared all 6 statistical and multiple-testing gates**. Inspect every rejection in [`docs/research/falsification_ledger.json`](docs/research/falsification_ledger.json), [`research/trials.csv`](research/trials.csv), or interactively via `pquant evidence` and `http://127.0.0.1:8770/evidence` (protected by local admin auth when enabled).
2. **Claims Ledger With Explicit Boundaries**: Every performance, correctness, and security claim in [`docs/CLAIMS.md`](docs/CLAIMS.md) links directly to the code, command, test, and boundary where it stops applying.
3. **Verifiable Supply Chain & Zero-Trust Local Security**: Releases use pure-Python RFC 8032 **Ed25519** manifests with pinned public keys (`pquant verify-release`), pre-publish redaction audits (`pquant release-audit`), a scrypt + AES-256-GCM + TOTP vault (**PrismVault**), a cooperative-hook subprocess plugin sandbox (M2), and an OS-level EDFS evaluator sandbox (`edfs/sandbox.py`: Windows AppContainer/Job Object & POSIX isolated subprocess, zero `pickle`, strict JSON IPC).

---

## 60-Second Zero-Key Evidence Chain

Use Python 3.11 or 3.12 in a fresh virtual environment. These commands install the v0.42.0 wheel from GitHub. You can verify the public ledger without a brokerage account or market data keys.

```bash
# 1. Install the release. For an editable checkout, see Quick Start.
python -m pip install https://github.com/Alan-su712/PrismQuant/releases/download/v0.42.0/prismquant_os-0.42.0-py3-none-any.whl

# 2. Export the interactive 0/35 Evidence & Falsification Ledger + seed local offline demo warehouse
pquant evidence --html evidence.html
pquant data init --demo --market all
pquant dashboard --port 8770
# Open http://127.0.0.1:8770/ (Lumen OS 2.0) and http://127.0.0.1:8770/evidence (0/35 Ledger)

# 3. Optional. In another terminal, run the timing, multiple-testing and fill demo from a source checkout.
python examples/quickstart_demo.py
```

<a id="desktop"></a>

### Windows 11 Native Desktop App (`v0.42.0` Public Preview)

The Windows 11 client includes Acrylic and Mica themes, Skia charts, system tray controls and multi-window workspaces. Both downloads include the runtime. Exit the old app and back up local settings and paper ledgers before upgrading.

| Package | File Name | Description |
| :--- | :--- | :--- |
| **Windows Setup Installer (Recommended)** | [`PrismQuant-Setup-v0.42.0-Preview-win-x64.exe`](https://github.com/Alan-su712/PrismQuant/releases/download/v0.42.0/PrismQuant-Setup-v0.42.0-Preview-win-x64.exe) | Standard Inno Setup wizard (`.NET 10` self-contained — zero runtime prerequisite, Start Menu / Desktop shortcuts & clean uninstall) |
| **Portable archive** | [`PrismQuant-Windows-x64-Preview.zip`](https://github.com/Alan-su712/PrismQuant/releases/download/v0.42.0/PrismQuant-Windows-x64-Preview.zip) | Extract to a new directory and start `PrismQuant.exe`. Keep the bundled `engine` directory beside the executable. |

> [!NOTE]
> The Windows 11 Native Desktop Workstation (`desktop-win/`, built with **.NET 10 + Avalonia 11 + Skia + FluentAvalonia 2**) is currently released as a **Public Preview (`v0.42.0 Preview`)**. See [`desktop-win/README.md`](desktop-win/README.md) for source builds, keyboard shortcuts, and preview boundaries.
> The desktop archives were built locally. Check the [release page](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.42.0) for digests and known issues. Later fixes on the default branch are not included.

---

<a id="screens"></a>

## Interface Preview (Windows 11 Native Desktop · Lumen OS 2.0 · v0.42.0 Preview)

Captured from the running Windows app. Quotes are snapshots and may be delayed. Click an image for full resolution.

### NVDA · Candles, options chain and time and sales

[![NVDA · Candles, options chain and time and sales](docs/assets/v042/options.png)](docs/assets/v042/options.png)

### Sector heatmap · Industry moves and SPY quotes

[![Sector heatmap · Industry moves and SPY quotes](docs/assets/v042/equities.png)](docs/assets/v042/equities.png)

### BTC/USDT · Market depth and recent trades

[![BTC/USDT · Market depth and recent trades](docs/assets/v042/orderflow.png)](docs/assets/v042/orderflow.png)

### Linked charts · Daily, hourly and intraday views

[![Linked charts · Daily, hourly and intraday views](docs/assets/v042/timeframes.png)](docs/assets/v042/timeframes.png)
---

## Public vs. Private Reproducibility Matrix

We explicitly separate what any reader can reproduce offline right now from historical studies produced on our private institutional warehouse (see full breakdown in [`docs/CLAIMS.md`](docs/CLAIMS.md)):

| Claim / Artifact | Public Offline? | Command / Evidence | Disclosure Boundary |
| :--- | :---: | :--- | :--- |
| **Math Operators, PitGate AST, DSR Collapse & Queue Simulator** | **YES (3s)** | `python examples/quickstart_demo.py` | Deterministic synthetic series; zero network or API keys |
| **0/35 Falsification Ledger & 7,988 Trial Audit** | **YES (5s)** | `pquant evidence --json` / `python examples/falsification_cases/run_5_failure_modes.py` | 5 offline failure-mode demos live in [`examples/falsification_cases/`](examples/falsification_cases/); all 35 sanitized strategy audit scripts & configs are publicly archived at [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) |
| **Lumen OS Demo Warehouse & CTA Backtest** | **YES (60s)** | `pquant data init --demo --market all && pquant backtest --mode cta` | Uses `offline_deterministic_benchmark` synthetic bars (never promoted live) |
| **Module contracts, regression tests and release audit** | **YES** | `python scripts/check_module_contracts.py` · `pytest tests -q` · `pquant release-audit --json` | 246 governed modules, 870 module-level dependencies, 0 violations. [Four CI jobs](https://github.com/Alan-su712/PrismQuant/actions/runs/53085316245) |
| **H1–H35 Historical US Equity & Options Re-Runs (2010–2024)** | **Code: Public / Raw Data: Private** | [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) | All 35 strategy/audit scripts & configs are open in the dedicated archive repo; raw PIT price/SEC/options datasets are excluded due to license & size |

> **Scope**　Demo data is synthetic. Backtests and simulated fills cannot establish live returns. Live trading is disabled by default and requires separate authorization and risk checks.

---

## What Is PrismQuant?

**PrismQuant** is a self-hosted, **local-first open-source quantitative research and execution operating system** that runs entirely on your own machine.

It unifies the five pillars of systematic trading inside one cohesive local engineering stack: a **DuckDB L2/L3 rich data warehouse**, the **Lumen OS 2.0 research workbench & institutional mid-office**, a **Pure-Math Multi-Asset CTA × Alpha-X convexity execution engine**, **dual interactive terminals (8-language Web Console + Windows 11 Native Desktop Preview)**, and a **PrismVault zero-trust credential vault + native MCP interface for AI coding agents**. Your data, strategy code, API keys, and execution state never leave your machine—no cloud custody, no VIP paywalls, and no black-box "AI trading bot" theater.

| Pillar | What PrismQuant Ships |
| :--- | :--- |
| **Markets (12 Venues)** | Platform-first US Equities & ETFs (5 brokers: **Schwab / IBKR / Alpaca / Tradier / Moomoo**; Yahoo fallback only), 24/7 Crypto Perpetuals (7 exchanges: **Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid**; Binance HTTP 451 auto-fallback to OKX), On-Chain Prediction Markets (**Polymarket Route A Phase 9**) |
| **Decision × Execution** | **Pure-Math CTA × Alpha-X v3** (`1h/4h/1d` soft multi-horizon trend + cross-sectional momentum + **Gârleanu & Pedersen (2013)** exact closed-form dynamic rebalancing + **Man AHL (2015)** bell-curve response + Bybit/OKX real Funding/OI + Ledoit-Wolf QP + Volatility Targeting) × **`ConvexityExecutionFSM`** (Maker 0.02% entry + server ATR stops + post-breakeven `+1.80R` winner pyramiding + trailing profit lock) + **5 Core Strategies** & Custom `.py` 6-gate AST sandbox plugins (9 academic baselines collapsed) |
| **Research OS & Mid-Office** | **Lumen OS 2.0**: local DuckDB L2/L3 warehouse, **EDFS** + **Dual-Loop autonomous LLM research** + process-wide air-gap guard, **6 Institutional Mid-Office APIs (`routes_institutional.py`)** (Portfolio Risk/VaR/Stress, Multi-Strategy TCA, Monte Carlo Block Bootstrap, Bar-by-Bar Replay, Options GEX/IV Surface, AI Copilot Diagnostics), **Shadow-to-Live human approval workflow** (`approve` / `reject`), Point-in-Time anti-lookahead guard, safe AST factor lab, tick Footprint, strictly causal 4-State HMM, hard-locked 80/20 OOS & Stage A/B Fast Backtest |
| **Desktop, dashboard and CLI** | Native Windows client built with .NET 10, Avalonia 11 and Skia (150 C# files, 59,493 lines). **9 zero-build dashboard scripts**, **42 CLI subcommands** and **8 interface languages**. All three clients can inspect the same local lab reports. |
| **Security & Ops** | **PrismVault** (scrypt + AES-256-GCM + TOTP + HMAC audit chain), **Optional Local Admin Account & Login Lock** (protects `/evidence` when enabled), **3×2 Full-Symmetry 6-Layer Risk Command Center**, cooperative-hook subprocess plugin sandbox (`plugin_sandbox.py`), **EDFS OS-level evaluator sandbox (`edfs/sandbox.py`: Windows AppContainer/Job Object & POSIX, zero `pickle`, strict JSON IPC)**, global `KILL_SWITCH` (7 crypto perp venues cancel open entries while preserving `reduceOnly` stops), hard `<= 30x` global leverage cap (`40x`/`125x` permanently blocked; TradFi `<= 10x`/off-hours `<= 3x`), US `LiveBroker` fsync WAL & `<= 1s` kill monitor, M1 supervisor, M3 30-day soak & go-live gate |
| **AI Co-Piloting** | Native **STDIO MCP Server** (one-click setup for **13 local AI clients**: `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) + EDFS event-driven AI research dispatcher + model catalog; **LLMs have zero access to live order routing** |

---

<a id="labs"></a>

## Compare research across three clients

Open **Research → Labs** on the desktop or dashboard. Select a market, a study and two scenarios. Compare the difference in returns with fees and drawdowns. A missing value on either side leaves the difference blank.

| Lab | What to check |
|---|---|
| US equities | Were the filings, daily bars and option chains available when the signal formed? |
| Crypto | What remains after fees, funding and slippage? |
| Prediction markets | Which steps have evidence, from the first quote through recheck, paper fill and settlement? |

The console reads the same reports. List local reports, then inspect the first scenario in the first US study. Replace `us` with `crypto` or `prediction` to switch markets.

```sh
pquant console -c "lab"
pquant console -c "lab us 1 1"
```

> **First run**　Private reports are excluded. On a fresh installation, `lab` reports missing or unverified data. The ledger and offline examples still work. On Windows, the default report and manifest directory is `%LOCALAPPDATA%\PrismQuant\research-lab`.

---

## System Architecture

The diagram shows five layers. Solid lines trace data and controls. Dashed lines show oversight and read-only access. See the [architecture guide](ARCHITECTURE.md).

```mermaid
flowchart TB
    subgraph L1["1. Platform-First Data Ingestion & DuckDB Rich Warehouse (PIT-Locked · 12 Venues)"]
        direction LR
        D1["US Equities (5 Brokers · Platform-First)<br/>Schwab · IBKR · Alpaca · Tradier · Moomoo<br/>Yahoo Fallback Only"]:::data
        D2["Crypto Spot & Perps (7 Venues)<br/>Binance · Bybit · OKX · Bitget · Gate · KuCoin · HL<br/>HTTP 451 -> OKX · Vision Fallback"]:::data
        D3["Prediction & Volatility<br/>Polymarket L2 CLOB · Chainlink<br/>Deribit Options Surface"]:::data
        W[("DuckDB L2/L3 Local Warehouse<br/>pit_guard.py · corporate_actions")]:::store
        D1 --> W
        D2 --> W
        D3 --> W
    end

    subgraph L2["2. Lumen OS 2.0 Research Workbench, Institutional Mid-Office & EDFS Sandbox"]
        direction LR
        R1["Cross-Section, Factor Lab & HMM<br/>6-Factor Race · AST Sandbox · 4-State Filter"]:::research
        R2["Top-Journal Math & Fast Backtest<br/>GP-2013 · Man AHL 2015 · Stage A/B"]:::research
        R3["Institutional Mid-Office (6 APIs)<br/>VaR/Stress · TCA · Monte Carlo<br/>Replay · Options GEX · AI Copilot"]:::research
        R4["EDFS OS-Level Evaluator Sandbox<br/>AppContainer/POSIX · Zero-Pickle JSON<br/>Shadow-to-Live Human Approval"]:::guard
    end

    subgraph L3["3. Tri-Domain Deterministic Decision & Live Execution Core"]
        direction LR
        CTA["TradFi Pure-Math CTA<br/>5 Core + Custom .py 6-Gate AST<br/>LiveBroker fsync WAL · _mutation_seq"]:::exec
        FSM["Crypto Alpha-X FSM (7 Perp Venues)<br/>VPIN/Hawkes · Deterministic CID<br/>ISOLATED · Global Hard Cap <=30x"]:::crypto
        PRED["Prediction Market Route A (Phase 9)<br/>Combinatorial Arb · Deribit IV Surface<br/>5-Layer CLOB Live Gate · Brier Score"]:::pred
    end

    subgraph L4["4. Zero-Trust Security, 6-Layer Risk Center & Operations"]
        direction LR
        VAULT["PrismVault & Local Admin Auth<br/>DPAPI/AES-256-GCM · TOTP<br/>/evidence 401 Protection"]:::guard
        SANDBOX["M2 Plugin Sandbox & Risk Center<br/>Cooperative Audit Hooks + plugin.json<br/>Standalone 3x2 6-Layer Risk Center"]:::guard
        OPS["M1 supervision · M3 readiness<br/>Kill switch · Grant checks · Reconciliation"]:::guard
    end

    subgraph L5["5. Desktop, dashboard, CLI and read-only AI tools"]
        direction LR
        WIN["Windows 11 Native Desktop (v0.42.0 Preview)<br/>.NET 10 · Avalonia 11 · Skia<br/>Win11 Acrylic · Mission Wall · Setup .exe"]:::ctrl
        WEB["Dashboard · Port 8770<br/>9 zero-build scripts · 8 languages"]:::ctrl
        CLI["CLI · 42 subcommands<br/>Interactive console · lab"]:::ctrl
        MCP["Native STDIO MCP · EDFS<br/>13 local AI clients · Read-only research"]:::ctrl
    end

    W --> R1
    W --> R2
    W --> R3
    R1 & R2 & R3 --> R4
    R4 -->|"80/20 Audited + Human-Approved"| CTA
    R4 -->|"80/20 Audited + Human-Approved"| FSM
    L4 -.->|"Fail-Closed Hard Gates"| L3
    WIN & WEB <--> L3
    WIN & WEB <--> R3
    MCP -.->|"Read-Only Audit / Research / Ops"| L2
    LAB["Research labs · Local report checks"]:::store
    LAB -.-> WIN & WEB & CLI

    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

**Four responsibilities**
- **Math decides exposure**: `Pure-Math CTA` solves cross-asset weights via Ledoit-Wolf covariance shrinkage and volatility targeting—deterministic, zero hallucination, 100% reproducible.
- **State machines guard survival**: `ConvexityExecutionFSM` enforces hard stops, liquidation distance margins, breakeven locks, and risk-free winner pyramiding in milliseconds—never via LLM prose.
- **AI accelerates read-only research**: LLMs and MCP clients audit OOS decay, parse filings, and run diagnostics—physically walled off from live order execution.
- **Authorization and emergency stops**　PrismVault manages credentials. After a stop request, check the execution state and reconcile outstanding orders before treating them as cancelled.

---

## Core Capabilities

### 1. Lumen OS 2.0: Irregular Dynamic Unfair LLM Scheduling (`EDFS`), Institutional Mid-Office & Windows 11 Native Desktop Preview
- **AlphaForge (CADS) and generation checks**　Refit each fold and compare held-out results with and without a candidate factor. Count completed trials only. Identical parent and child ranks do not trigger a capital shift.
- **Flagship Innovation — Irregular Dynamic Unfair LLM Scheduling (`EDFS: Event-Driven Falsification Scheduler`) & Dual-Loop Autonomous Research**: Eliminates wasteful 24/7 polling on static history and adaptive-tuning overfitting via **Zero Idle Polling** (`PAPER_DRIFT / DATA_INGESTED / REGIME_SHIFT / ALPHA_DECAY / MANUAL_HYPOTHESIS` event state machine) + **Reverse-Biased 4-Stage Unfair Funnel** (L0/L1 kill 85–90% of weak ideas at **0 LLM tokens**, directing **85% of frontier LLM compute** strictly toward delisted-inclusive PIT / `2×` slippage / cross-market red-team torture on the Top 5% survivors) + **Append-Only Unbiased Denominator Ledger** (`L0=0.0`, `L1+=1.0`, adaptive mutation `1.5×` penalty) + **4 Hard Circuit Breakers & Process-Wide `2025+` Holdout Air-Gap Guard** (`pquant scheduler status|tick|reset`), backed by top-journal quant kernels (**Gârleanu & Pedersen (2013)** exact closed-form dynamic rebalancing + **Man AHL (2015)** bell-curve response).
- **Project Razor (`剃刀计划`) Performance Architecture**: Warm `GET /` latency cut **16.6× (`28.3ms → 1.70ms`)**, HTTP/1.1 `Keep-Alive`, 1-year `immutable` caching on fingerprinted static assets, cross-second `304 Not Modified` (0 bytes) on `/api/status`, `document.hidden` tab throttling, hidden-domain DOM pruning, and **0ms memory / ~10ms disk-snapshot** crypto pool switching with frosted-glass loading veils.
- **Overview — Cross-Sectional & Momentum Race**: Evaluates 6 core factors (`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`) across a hard-locked **80% In-Sample / 20% Out-of-Sample** split with 5-quintile equity curves and rolling RankIC.
- **Features — Live Tick Footprint & Leak-Free Screening**: Aggregates real taker flow and price duration to measure `VAL / POC / VAH` value-area migration and stop-sweep absorption; enforces `TimeSeriesSplit + Embargo + Fold-Only Standardization` for OOS permutation importance and PDPs.
- **Factor Lab — Safe AST Formula Sandbox**: Zero-`eval` AST evaluator producing a **0–100 Result Compass**, 8 core metrics (including autocorrelation-adjusted `Neff t-stat`), a multi-factor collinearity matrix (`|r| ≥ 0.70`), and persistent `Saved Runs`.
- **Regime — Strictly Causal 4-State HMM**: Fits parameters inside the training window only and runs pure forward filtering $P(S_t \mid X_{1:t})$ across **Trend Up / Trend Down / Range / High Vol** with transition matrices and regime-conditional PnL attribution.
- **Strategy — 3-Tier Risk Bridge, Accelerated Fast Backtest & CTA Strategy Guide**: Decomposes returns across `Tier 1 Raw Signal → Tier 2 Ledoit-Wolf + QP + HMM Risk Bridge → Tier 3 Net PnL after fees, impact slippage, and directional funding carry` with a **2×6 12-KPI Research OS telemetry strip**, **custom date range** & accelerated two-stage Fast Backtest (`Stage A vs Stage B`), multi-fold Walk-Forward, one-click promotion to an isolated **Forward Shadow Paper Track**, and built-in **Settings → Strategy Library CTA Strategy Guide**.

### 2. Multi-Market Engines, Risk Command Center & Independent Trading Terminal
- **Isolated Multi-Tab Web Terminal (`http://127.0.0.1:8770/`)**: Zero-reload **8-language switching** across both Web UI and CLI (简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español), **Dual UI Design Style Switcher** in `Settings → General & Appearance` (**Android 16 Material You · M3 Expressive** default ↔ **Classic Aurora Glass**, persisted in `localStorage` across tabs), light/dark themes, first-run **5-Step Interactive Onboarding Wizard** (Launch Mode: **Zero-API Sandbox** vs. **Broker & Live API** → Optional Admin Account → Broker/AI Gateway → First CTA Strategy → Quant Beginner Handbook), embedded [`docs/QUANT_BEGINNER_GUIDE.md`](docs/QUANT_BEGINNER_GUIDE.md) in `Settings → Manuals`, and strict per-tab venue isolation (`?venue=schwab` side-by-side with `?venue=binance`).
- **6-Layer Risk Command Center (`3×2` Full Symmetry)**: All 3 scopes (**All Markets**, **US Equities**, **Crypto Perps**) render a complete `3×2` 6-layer grid—including the **US 23H Extended-Hours Guard** in TradFi scope and **Crypto Vol, Carry & Regime Gate** in Crypto scope—paired with a full-width, zero-gap Exposure Matrix and live Interception Audit Stream.
- **US Equities (TradFi · Platform-First & LiveBroker Hardening)**: Platform-first official data across 4 US brokers (Schwab / IBKR / Alpaca / Tradier; Yahoo fallback only) with **5×23 extended-hours session guardrails** (`pre_market` / `regular` / `after_hours` / `overnight`, hard-blocked `20:00–21:00 ET` maintenance window, limit-only enforcement, auction-buffer pause, independent spread caps, and `0.75×/0.50×` thin-liquidity entry scaling with unscaled protective exits), **`LiveBroker` safety hardening** (fsync write-ahead intents, concurrency generation protection, confirmed-fill settlement, protective `SELL` exemption, independent `<= 1s` kill monitor, TradFi `<= 10×`/off-hours `<= 3×` leverage cap), and **5 Core Strategies** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `alpha_stock_swing`, etc.) plus Custom `.py` 6-gate AST sandbox plugins (9 academic baselines collapsed).
- **24/7 Crypto Derivatives (Crypto Omni · Alpha-X Phase 0–2 & Live Hardening)**: Platform-first official exchange data (Binance / Bybit V5 / OKX V5 primary feeds with **Binance HTTP 451 auto-fallback to OKX**, `binance.vision` mirror fallback only); upgraded **TradingView Lightweight Charts** K-line engine; frozen paper CTA (`alpha_x_cta_v3_frozen_202612`, hard `<=3×` CTA cap), real per-symbol funding intervals (`1h/2h/4h/8h`), **Paper-vs-Backtest Drift Audit (`pquant perp drift`, auto-firing EDFS P0)**, **delisted-inclusive PIT archive & split multipliers (`pquant perp pit`)**, **zero-order Spot-Perp Carry shadow ledger (`pquant perp carry`)**, **live safety hardening** across 7 crypto perp venues (real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` stops, deterministic `client_order_id` write-ahead + timeout reconcile, hard `<= 30×` global leverage cap with `40×`/`125×` permanently blocked even in sandbox, mandatory 8-language risk modal for fixed `>= 5×`), and full Crypto Review & Logs parity with US Equities.
- **Independent trading terminal**　Multi-timeframe charts support SMA, EMA, BOLL, VWAP, MACD and RSI. Inspect equity options, crypto order flow and sector heatmaps. Manual live orders on the desktop require individual confirmation. Changing the instrument, side or amount invalidates the previous confirmation.
- **Prediction Markets (3-Pillar Mathematical Overhaul)**: Built around **Pillar 1 Combinatorial & Logical Constraint Arbitrage (`pquant predict arb`)**, **Pillar 2 Deribit Options Surface Implied Probability Alignment (`pquant predict deribit`)**, and **Pillar 3 CLOB 5-Layer Live Gate + Paired Brier Statistical Significance (`pquant predict gates`)**, with a Material You partitioned UI.

### 3. Zero-Trust Security, Subprocess Sandbox & 13-Client LLM Agent Co-Piloting
- **PrismVault**: Local scrypt + AES-256-GCM encrypted secrets, TOTP 2FA, tamper-evident HMAC audit chain, timed auto-seal or permanent local unseal, and instant RAM key zeroization.
- **Optional Local Admin Account & Login Lock**: Zero-friction no-login default on `localhost`, or one-click optional admin username/password lock screen (`quant_system/dashboard/auth.py`, `/api/auth/{status,setup,login,logout}`) using salted `hashlib.scrypt`, `HttpOnly; SameSite=Strict` session cookies, brute-force lockout, `/evidence` route protection when enabled, and a topbar quick lock button.
- **Isolated Subprocess Plugin Sandbox (M2 · `plugin_sandbox.py`)**: Subprocess isolation + cooperative CPython `sys.addaudithook` capability gates blocking undeclared filesystem/network/subprocess access (including `os.open` write flags and symlink escapes) under least-privilege `plugin.json` manifests (explicitly not an OS-level sandbox; see [`docs/SANDBOX.md`](docs/SANDBOX.md)).
- **EDFS OS-Level Evaluator Sandbox (`quant_system/research_os/edfs/sandbox.py`)**: Windows AppContainer / Job Object & cross-platform POSIX isolated process-group execution (zero `pickle`, strict 4-byte length-prefixed JSON IPC) isolating untrusted EDFS research evaluators from the host process.
- **Native STDIO MCP Server + 13 Local LLM Clients**: `pquant agent init --client all` configures **Claude Code, Cursor, OpenCode, Antigravity, OpenAI Codex, OpenClaw, Hermes, Pi Agent, DeepSeek Harness, ZCode, WorkBuddy, Alibaba Qoder, and Kimi Code** in one command (Tier-0 read-only by default).

---

## Quick Start

> 📋 **Copy-Paste Trilingual Plain-Text CLI Cheatsheets**:
> [English (`COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### ⚡ 5-Second Zero-Key Demo

No broker account or API keys required. Verify the math operators, PIT anti-lookahead guard, and queue simulator in 2 seconds (or open [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)):

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

### 🚀 5-Minute Local Setup (Python ≥ 3.11)

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install --upgrade pip && pip install -e .
# Optional CPU acceleration (Numba HMM kernels; 3k-bar backtest 9.7s -> 1.6s)
# pip install -e ".[accel-cpu]"

# 1. Seed local DuckDB warehouse (offline demo or real 1h bars + Bybit/OKX Funding & OI)
pquant data init --demo --market all
# pquant data sync --market crypto --interval 1h --limit 2000
pquant data status

# 2. Launch Web Dashboard (8770) + Dual-Market Paper Engines under M1 supervision
pquant up --all-markets --port 8770

# 3. Open isolated multi-tab workspaces side by side
#    US Equities: http://127.0.0.1:8770/?venue=schwab
#    Binance:     http://127.0.0.1:8770/?venue=binance
```

### Everyday Ops, Backtest & Gate Commands

```bash
pquant service status                          # Inspect dashboard + dual-market paper daemons
pquant service logs --name dashboard --tail 80 # Tail service logs
pquant service stop                            # Gracefully stop supervised stack
pquant backtest --mode cta --market crypto --interval 1h --limit 2000  # Fast CLI CTA backtest
# pquant reset-paper   Run separately after a backup. Archives and resets the paper ledger.
pquant console --lang en                       # 8-language interactive Developer CLI (zh-CN/zh-TW/en/ja/ko/de/fr/es)
pquant soak status && pquant go-live check     # 30-day soak evidence & live readiness gate
pquant mcp                                     # Start native STDIO MCP Server
pquant health                                  # 100% read-only system health check
```

<details>
<summary><strong>⚡ Expand: Windows Auto-Start · Makefile · Docker · Vault / Sandbox / Per-Domain Proxy</strong></summary>

#### Windows Auto-Start (PowerShell Template)
```powershell
$action  = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -File `"$PWD\scripts\autostart_up.ps1`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $action -Trigger $trigger -Description "PrismQuant dashboard + dual-market paper engines"
Start-ScheduledTask -TaskName "PrismQuant-AutoStart"
```

#### Linux / macOS (`Makefile`) & Docker Compose
```bash
make setup && make dashboard
make paper && make crypto
make bench && make test

docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### Vault, Agents, Plugin Sandbox & Channel Diagnostics
```bash
pquant vault --action status         # Inspect PrismVault seal status & HMAC audit chain
pquant vault --action seal           # Seal vault, zero RAM keys & force paper mode
# pquant kill      Engage the global stop. Check running services first.
# pquant resume    Release the stop separately after investigating.
pquant agent init --client all       # Export MCP configs & SKILL.md for all 13 local AI clients
pquant plugin audit                  # Audit plugin permission manifests
pquant plugin sandbox --path plugins/example_volatility_guard --method health
pquant channel-doctor                # Per-channel direct/proxy connectivity probe (--json)
pquant release-audit                 # Pre-release check for private data, weights & keys
```

#### Per-Domain Proxy Routing (Optional)

These rules apply to services using per-domain routing. Desktop market data checks its separately confirmed local connection.
```powershell
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
# Or write .runtime/proxy_rules.json: {"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}
```

</details>

---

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
   python scripts/check_module_contracts.py                               # Check module boundaries and import direction
   ruff check --select F,E9 quant_system prismquant tests examples        # Zero fatal static defects
   pytest -q -m "not slow" tests/quant_system/                            # Fast regression subset. Run pytest tests -q for the full suite.
   pquant plugin audit && pquant release-audit                            # Least-privilege + anti-leak check
   ```

---

## Engineering Philosophy & Open-Source Red Lines

### 1. Why Independent Quants Belong on Pure-Math CTA + Read-Only LLM (Not "AI Trading Bots")

GitHub is crowded with "Autonomous AI Quant" dashboards that feed free daily candles to an LLM, invent four roleplaying "Analyst Agents" to debate in prose, and vote `BUY` or `SELL`. Anyone who has traded real slippage knows why these are toys:

- **LLMs predict tokens, not non-stationary return distributions**: tweak a seed or two prompt lines and the same candles flip from long to short—impossible to backtest honestly.
- **Multi-agent debate amplifies `r ≈ 0.95` correlated noise**: burning API tokens and 15 seconds of latency does not create independent statistical edge.
- **Prose risk control dies in flash crashes**: when a market drops 8% in 15 seconds, deterministic state machines and server stops must execute in milliseconds—not wait for a streaming paragraph.
- **Zero-friction backtests hide reality**: ignoring spreads, queue priority, market impact, and funding carry turns losing ideas into deceptive 45-degree equity curves.

Individuals cannot out-spend HFT firms on co-located FPGAs or million-dollar satellite feeds. The sustainable architecture for independent quants is **Pure-Math Multi-Asset CTA for exposure, deterministic state machines for survival, and read-only LLMs for research leverage**.

### 2. Our Public Graveyard: Killing 35 Strategies in Daylight

Most quant repos delete failed experiments and cherry-pick one curve for stars. We publish our falsification archive openly:

- [`quant_system/data/pit_guard.py`](quant_system/data/pit_guard.py) physically locks the DuckDB loader at `<= 2024-12-31`; any attempt to touch `2025+` sealed holdout data immediately raises an error.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) and [`falsification_ledger.json`](docs/research/falsification_ledger.json) preserve 7,974 lines of pre-registered experiments across momentum, SEC PIT fundamentals, 9 rounds of strictly purged causal ML, 1.76M Form 4 filings, and 6 options strategies. After 6 statistical gates and Deflated Sharpe Ratio (DSR) penalties, **0 out of 35 survived**.
- Across 24 MB of recorded Polymarket L2 orderbooks and 659 live settlements, we proved the viral "Binance spot vs. 5-minute prediction market arbitrage" has negative expectancy (Chainlink 60s TWAP settlement produces an `8.74%` single-point mispricing rate before dynamic fees and adverse selection), and rebuilt around slow-event market making and options surface pricing.

### 3. Open-Source Red Line: We Open-Source the Shipyard, Never the Fingerprints

Independent systematic trading is a multi-year craft. PrismQuant draws a permanent boundary:

- **Open-Source**: The full local-first engineering stack, Lumen OS research workbench, DuckDB warehouse framework, the generic mathematical skeleton of Pure-Math CTA × Alpha-X, Independent Trading Terminal, PrismVault, Plugin Sandbox, MCP Server, and anti-lookahead guards.
- **Permanently Private (Never Published)**: **Private Model Fingerprints, personal training records and weight checkpoints, and live production strategy / parameter fingerprints.**

A public GitHub repo containing ready-to-profit live parameter fingerprints cannot survive—crowding and adverse selection would destroy its edge within days. We open-source the shipyard so you can build, falsify, and evolve your own private Alpha.

**Independent quant is a multi-year marathon, not a weekend sprint.** "Training" a real personal Pure-Math CTA strategy is never about fitting weights on a GPU for three hours and turning on live money the same night—a battle-tested personal CTA typically takes **6–18 months (often 1–2 years)** of disciplined out-of-sample iteration across real market regimes:

| Stage | Realistic Horizon | What Actually Happens (Why It Cannot Be Rushed) |
| :--- | :--- | :--- |
| **Phase 1 · Engineering & Clean PIT Data** | **2–4 weeks** *(compressed to ~1 day by PrismQuant)* | Standing up leak-free data warehouses, realistic fee/slippage/funding accounting, vaults, and kill switches |
| **Phase 2 · Hypothesis Falsification & Blind OOS** | **1–3 months** | Stress-testing signals across locked 80/20 splits and Walk-Forward folds—expect 90%+ of pretty backtests to fail here |
| **Phase 3 · Forward Paper Soak & Reality Gap** | **3–6 months** | Running 24/7 paper + shadow tracks across trending, choppy whipsaw, and crash regimes to audit live slippage vs. simulation |
| **Phase 4 · Micro-Capital Live Post-Training** | **6–12+ months** | Trading minimal real capital (`$100–$1,000`) through real queue fills, funding shifts, and regime transitions—iterating conservatively before scaling |

PrismQuant eliminates months of infrastructure boilerplate and hidden execution bugs, but **no codebase can skip the real-time patience required to prove genuine out-of-sample Alpha**.

### 4. Why We Never Support Chinese A-Shares or Hong Kong Equities

**PrismQuant does not support China A-Shares or Hong Kong stocks, has no plans to adapt them, and strongly advises users NOT to wire A-Share broker adapters on their own.** Seven structural barriers make desktop retail quant systematically disadvantaged there:

| Structural Barrier | Impact on Independent Systematic Trading |
| :--- | :--- |
| **`T+1` Settlement Lock** | You cannot cut a broken intraday entry until the next session, forcing blind overnight gap risk |
| **Daily Price-Limit Black Holes** | Limit-down queues collapse stop-loss fill probability to `0%`, invalidating continuous-price VaR and drawdown models |
| **Asymmetric Shorting** | Retail short inventory is scarce, costly, and subject to abrupt policy freezes, breaking market-neutral long-short designs |
| **Extremely Noisy & Ultra-Short-Lived Momentum** | A-Share momentum factors are notoriously hard to harvest cleanly and suffer ultra-short half-lives—dominated by speculative limit-up chasing, abrupt policy headlines, and violent mean-reverting sector whipsaws |
| **Small-Capital Money Trap (< ¥2M RMB / ~$280K)** | Without institutional-scale capital (≥ ¥2,000,000 RMB), proprietary desk fees, stamp duty, inability to hedge/diversify cleanly, and co-located private-fund predation turn retail quant in A-Shares into donating money to counterparties |
| **Closed Terminals & Co-Located Arms Race** | High-minimum proprietary Windows terminals (QMT/Ptrade) with cancel throttles vs. exchange co-located institutional FPGA queues |
| **Hong Kong Stamp Duty & Thin Mid-Caps** | Bilateral stamp duty, levies, and board lots push most mid/high-frequency retail expectancy negative before slippage |

PrismQuant focuses 100% of its engineering effort on open-API, `T+0`, two-sided global markets where independent engineers get a fair arena: **US Equities, 24/7 Crypto Derivatives, and On-Chain Prediction Markets**.

---

## Honest Maturity Disclosure

- **Ready for Research & Paper Trading (`v0.42.0 · Lumen OS 2.0`)**: PIT anti-lookahead loader + process-wide air-gap guard, H1–H35 falsification ledger, **Lumen OS 2.0** research workbench & institutional mid-office (`routes_institutional.py`: 6 institutional analytics APIs + Shadow-to-Live human `approve`/`reject` workflow + **EDFS** + Dual-Loop autonomous LLM research + Gârleanu & Pedersen 2013 + Man AHL 2015 quant kernels + Stage A/B Fast Backtest) + DuckDB L2/L3 warehouse (platform-first 5 US brokers including Moomoo & 7 Crypto venues; Binance HTTP 451 auto-fallback to OKX), dual-market **Pure-Math CTA × Alpha-X v3** paper engines + **5 Core Strategies** + Custom `.py` 6-gate AST sandbox plugins, **Windows 11 Native Desktop Workstation (`v0.42.0 Public Preview`, .NET 10 + Avalonia 11 + Skia, Inno Setup `.exe` installer + portable `.zip`)**, **9 zero-build Web JS modules (`1,518,683 B` LF)** with **8-language** Web & **42 CLI subcommands**, **3×2 full-symmetry 6-Layer Risk Command Center**, Independent Trading Terminal (Schwab 23H live quotes & per-order confirmation for manual live orders on desktop), Prediction Markets Phase 9 (CLOB 5-Layer Live Gate + Deribit IV Surface + Paired Brier), PrismVault zero-trust vault, M2 subprocess plugin sandbox (`plugin_sandbox.py`) + EDFS OS-level evaluator sandbox (`edfs/sandbox.py`), native MCP Server + **13-client** skill packs, SQLite WAL audit indexing, **246 governed Python modules (25 subpackages, 870 edges, 0 violations)**, and **313 Python test files**.
- **Live Execution Paths (Experimental, Off by Default)**: All live order routing stays disabled by default behind multi-layer safety hardening (7 crypto perp venues real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` stops, deterministic `client_order_id` write-ahead + timeout reconcile, hard `<= 30x` global leverage cap blocking `40x`/`125x` even in sandbox, TradFi `<= 10x`/off-hours `<= 3x`, US `LiveBroker` fsync write-ahead intents, concurrency generation protection, confirmed-fill settlement, protective `SELL` exemption, and independent `<= 1s` kill monitor). Run paper forward-testing continuously for **30–90 days** (`pquant soak status`), inspect realized slippage and drawdowns, and pass `pquant go-live check` before risking real capital.
- **Known Boundaries & Honest Venue Verification Tiers (`v0.42.0`)**: (1) **Tier 1 (Maintainer Live-Verified)**: **Charles Schwab**, **Binance**, and **Bybit** have been directly verified by the maintainer on real accounts. **Tier 2 (Experimental · Mock/Paper Tested Only)**: **OKX**, **IBKR**, **Moomoo**, and **Polymarket CLOB live routing** implement the official protocols and pass adversarial unit tests, but have **not yet been verified by the maintainer with real live funds** — please validate in paper/tiny size first and report any field/precision differences via GitHub Issues. **Tier 3 (Code-Locked Paper/Read-Only)**: Bitget live unlock stays blocked because withdrawal permissions cannot be verified remotely; Gate.io / KuCoin live entries stay disabled without exchange-side stops; Hyperliquid is read-only; Alpaca / Tradier default to Paper/Sandbox client-level only. (2) **Windows Desktop Public Preview**: `PrismQuant-Setup-v0.42.0-Preview-win-x64.exe` is an unsigned open-source Preview build (Windows SmartScreen may display an unknown-publisher warning; verify via the SHA-256 digest and release notes). (3) `deploy/cloud-executor/` ships deployment templates and signed control-plane scaffolding only; no cloud daemon is shipped. (4) Without real DuckDB warehouse data, Lumen OS falls back to synthetic demo data where champion promotion and live proposals are disabled. (5) Workspace plugins under `.prismquant/plugins/` never auto-execute unless `PRISMQUANT_TRUST_USER_PLUGINS=1` is explicitly set; custom `.py` strategies in `runtime/user_strategies/` must pass mandatory 6-gate AST security & anti-lookahead checks and default to `paper_only`.

---

## Documentation

### Core Reading Guides (v0.42.0 · Bilingual EN / ZH-CN)

| # | Guide | English | 中文版 | Summary |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **Asset Inventory** | [`docs/ASSET_INVENTORY.md`](docs/ASSET_INVENTORY.md) | [`docs/ASSET_INVENTORY_ZH.md`](docs/ASSET_INVENTORY_ZH.md) | Repository map and component responsibilities. See the capability table and automated checks for current counts. |
| 2 | **Windows 11 Desktop Preview** | [`desktop-win/README.md`](desktop-win/README.md) | [`desktop-win/README.md`](desktop-win/README.md) | Native `.NET 10 + Avalonia 11 + Skia` workstation, Inno Setup `.exe` installer, Win11 Acrylic/Mica, Mission Wall & source build guide |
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

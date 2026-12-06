<div align="center">

<img src="docs/assets/logo_github.svg" width="92" height="92" alt="PrismQuant Logo" />

# PrismQuant · Lumen OS

### A Local-First Quantitative Research & Execution System Built for Independent Traders

**A [PRISM Studio](https://github.com/prismquant-studio) project · evidence-first quant research workbench**

[简体中文](README.md) · **English**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-2563EB.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Lumen OS: Pure-Math CTA × Alpha-X](https://img.shields.io/badge/Lumen%20OS-Pure--Math%20CTA%20%C3%97%20Alpha--X-0A9EDC.svg)](ARCHITECTURE.md)
[![AI Agents: MCP + 7 Clients](https://img.shields.io/badge/AI%20Agents-MCP%20%C2%B7%207%20Clients-7C3AED.svg)](ARCHITECTURE.md)
[![Local-First: PrismVault](https://img.shields.io/badge/Local--First-PrismVault-10B981.svg)](SECURITY.md)
[![Markets: US Equities · Crypto · Prediction](https://img.shields.io/badge/Markets-US%20Equities%20%C2%B7%20Crypto%20%C2%B7%20Prediction-F59E0B.svg)](ARCHITECTURE.md)

[Why We Built This](#why-we-built-prismquant) · [Why 99% of "AI Quant" Repos Are Toys](#why-99-of-github-ai-quant-repos-are-toys--and-why-individuals-belong-on-pure-math-cta--read-only-llm) · [Lumen OS](#lumen-os-leaving-naked-ohlcv-behind) · [System Tour](#system-tour-from-research-to-execution) · [Open Skeleton vs. Private Fingerprints](#the-most-important-thing-independent-quant-is-a-long-road--we-open-source-the-skeleton-never-the-fingerprints) · [Why No Chinese Equities](#one-last-thing-why-we-never-touch-chinese-equities) · [Quick Start](#quick-start--cli-cheatsheets)

</div>

---

## Why We Built PrismQuant

Financial markets remain the most asymmetric arena of compute and information in modern tech.

For decades, systematic trading infrastructure belonged almost exclusively to a handful of hedge funds—Point-in-Time (PIT) databases, tick-level orderflow reconstruction, covariance shrinkage, co-located low-latency gateways, and hard risk engineering. Outside those walls, open-source retail quant has mostly oscillated between two dead ends: free daily-bar toy scripts riddled with look-ahead bias, and the recent wave of LLM wrapper dashboards masquerading as autonomous Wall Street funds.

Open source leveled the playing field in operating systems, databases, and cloud tooling. Independent quant traders still deserve the same grade of local-first machinery.

**PrismQuant has a blunt, stubborn goal:** put institutional research discipline, pure-math CTA portfolio scaffolding, microstructure execution state machines, a zero-trust local credential vault, and native AI Agent MCP tooling directly onto your own machine. No hosted key custody, no paid "Pro VIP" subscriptions, and no fairy-tale equity curves.

### An Unfashionable Record We Keep Public: Killing 35 Strategies in Daylight

Most quant repos delete everything that fails and cherry-pick one straight 45-degree curve for the README. We keep the graveyard open:

- `research/data_layer/guard.py` hard-locks the DuckDB data loader at `<= 2024-12-31`. Any research script trying to peek at sealed `2025+` holdout data throws an immediate `OutOfRange` error.
- [`docs/research/STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) and [`falsification_ledger.json`](docs/research/falsification_ledger.json) publish 7,974 lines of pre-registered experiments across momentum, SEC PIT fundamentals, 9 rounds of strictly purged causal ML, 1.76M SEC Form 4 filings, and 6 options strategies. After 6 statistical gates and Deflated Sharpe Ratio (DSR) penalties, **0 out of 35 survived**.
- On Polymarket, we recorded 24 MB of real L2 orderbooks across 659 live markets and proved that the viral "Binance spot vs. 5-minute prediction market arbitrage" narrative is mathematically broken—settlement runs on Chainlink 60s TWAP (`8.74%` single-point mispricing rate vs. Binance spot, negative expectancy under dynamic fees and HFT adverse selection). We killed the 5m sweep immediately and rebuilt around slow-event market making and options surface pricing.

Surviving in live markets starts with refusing to lie to yourself.

---

## Why 99% of GitHub "AI Quant" Repos Are Toys — and Why Individuals Belong on Pure-Math CTA + Read-Only LLM

Spend ten minutes browsing trending "AI trading" repos on GitHub and you will recognize the exact same template repeated dozens of times:

Wrap a glossy UI around an LLM API, feed it a few free candles, invent four or five fictional personas—"Technical Analyst Agent", "Value Investor Agent", "Sentiment Agent", "Risk Manager Agent"—let them argue in prose for three rounds, and vote `BUY` or `SELL`. The demo looks slick; scroll down and the real business model usually appears right on cue: Pro memberships, VIP Discord tiers, exchange referral links, or another shovel-selling funnel.

Anyone who has actually bled through real slippage and correlated drawdowns only needs ten minutes inside the source code to see the punchline. **99% of self-proclaimed "Autonomous AI Quant" repos on GitHub are toys—and expensive traps for real money.**

The reasons are painfully straightforward:

1. **LLMs predict tokens, not non-stationary return distributions**  
   Financial time series have brutal signal-to-noise ratios, fat tails, and sudden regime shifts. LLMs are great at summarizing filings and news; they are uncalibrated at forecasting 4-hour price paths or inverting covariance matrices. Change a random seed or tweak two lines in the system prompt and the same candle slice flips from "High-Conviction Long" to "Flatten Immediately." If a strategy cannot be deterministically reproduced, you cannot even backtest it honestly.
2. **Multi-agent debate burns tokens to amplify the same noise**  
   Asking four instances of the same foundation model to roleplay an investment committee does not create four independent statistical signals. It amplifies `r ≈ 0.95` correlated noise while stacking seconds of API latency.
3. **Prompt-based risk control gets run over in flash crashes**  
   When crypto wicks down 8% in 15 seconds at 3:00 AM, a deterministic state machine and server-side hard stop should already have exited the position in milliseconds—long before an "AI Risk Officer" finishes streaming its second paragraph.
4. **Real market friction is completely missing**  
   Almost all viral AI-trading toys run zero-slippage instant-fill backtests on free daily OHLCV bars, ignoring queue priority, spreads, market impact, funding carry, and crash-time cross-asset correlation.

### What Actually Works for an Independent Quant?

Individuals cannot out-spend HFT firms on co-located FPGAs or million-dollar satellite feeds. Given real capital, fee, and latency constraints, the only coherent long-term architecture for independent traders is **Pure-Math Multi-Asset CTA + a Microstructure Execution State Machine, with LLMs strictly confined to read-only research and ops assistance.**

PrismQuant enforces hard walls between all three layers:

- **Pure-Math CTA Makes Exposure Decisions (`pure_math_cta`)**  
  Blends cross-sectional momentum (CSMOM), multi-horizon time-series momentum (TSMOM), real orderflow imbalance (OFI), and OI/funding signals. Uses **Ledoit-Wolf covariance shrinkage + Quadratic Programming (QP)** to compute optimal relative weights $w_i^*$, then scales portfolio gross leverage via **Volatility Targeting** ($\sigma_p = \sqrt{w^{*T}\Sigma_{\text{ann}} w^*}$), **HMM 4-State High-Vol De-Risking**, and smooth drawdown throttling. Deterministic math (identical data and parameters produce identical results), zero hallucination, fully reproducible.
- **Alpha-X v2 Handles Tactical Execution (`ConvexityExecutionFSM`)**  
  Instead of fighting CTA direction, Alpha-X v2 inspects 15m Kaufman Efficiency Ratio (KER), Bollinger squeeze alignment, and volume impulse on CTA selections—adding modest convexity on aligned squeezes, cooling overextended entries with deep Maker limit orders, and enforcing server-side ATR hard stops, `1.65R` auto-breakeven, partial profit locks, and trailing stops while keeping liquidation prices far outside normal risk bounds.
- **LLMs Stay Read-Only (Zero Access to the Order Button)**  
  LLMs do what they are genuinely good at: auditing 80/20 OOS decay and turnover bottlenecks inside **Lumen OS**, parsing SEC 8-K filings and macro catalysts, and co-piloting code, stress tests, and health checks through our native **STDIO MCP Server**. They never touch live order routing.

Math decides size and direction, state machines guard survival, AI speeds up research, and the human holds the kill switch.

---

## Lumen OS: Leaving "Naked OHLCV" Behind

**Lumen OS** is PrismQuant's built-in quantitative research operating system—named after the *lumen* of pure measurable signal left after a *prism* disperses raw market noise.

Rather than forcing you to mine factors on bare OHLCV candles, Lumen OS runs on a local **DuckDB L2/L3 Rich Data Warehouse** (US Equities 12-leader / 50-stock pools with intraday sub-bar BVC, `^VIX`, Treasury yields, and OPRA GEX; Crypto 12-coin pools with real taker buy/sell flow and raw `aggTrades` ticks) across five integrated modules:

1. **Overview — Cross-Sectional & Momentum Race**  
   Tests 6 core factors (`CSMOM`, `TSMOM`, `OFI-Mom`, `OI-FR`, `Resid-Mom`, `Micro-Pulse`) across a strict **80% In-Sample / 20% Hard-Locked OOS** split, rendering Q5/Q1/Long-Short/CTA equity curves, rolling Cross-Sectional RankIC, and live universe rankings.
2. **Features — Volume Profile, Tick Footprint & Leak-Free Tree Screening**  
   - **Live Tick Footprint & Value Area Migration**: Aggregates real trades to measure Early vs. Late `VAL / POC / VAH` drift (bps), overlap %, and extreme one-sided **Stop-Sweep / Liquidity Absorption** spikes;
   - **Multi-Channel Volume Profile**: Toggle Buy/Sell Notional, Trade Count, and Duration channels with automatic round-number liquidity cluster detection;
   - **Method Contract + Tree Screening**: Enforces `TimeSeriesSplit + Embargo + No Shuffle + Fold-Only Standardization`, outputting OOS permutation importance and Partial Dependence Plots (PDP).
3. **Factor Lab — Safe AST Formula Evaluator**  
   Write custom mathematical formulas in a safe AST sandbox (no `eval`) for an instant **0–100 Result Compass** and 8 core stats (`Pearson IC`, `RankIC`, `RankICIR`, autocorrelation-adjusted `Neff t-stat`, `Lag-1 AutoCorr`, `Hit-Rate Monotonicity`, and `Q5-Q1` spreads). Includes rolling IC, 5-quantile monotonicity charts, 3-panel diagnostics, a **Multi-Factor Collinearity Matrix** (flagging `|r| ≥ 0.70` redundancies), a **Factor-Library Nonlinear Tree Evaluator**, and persistent `Saved Runs`.
4. **Regime — 4-State HMM Market Regimes**  
   Clusters history into **Trend Up / Trend Down / Range / High Vol**, shades candlesticks by regime, and displays the **Markov Transition Matrix** alongside regime-conditional PnL splits.
5. **Strategy — Pure-Math CTA, 3-Tier Risk Bridge & 24/7 Autonomous Dispatcher**  
   - **80/20 Blind OOS Audit Cards** with DSR probability, Sharpe retention, and drawdown halts;
   - **Tier 1 → Tier 2 → Tier 3 Attribution**: Separates raw signal return, drawdown/turnover savings from the **Ledoit-Wolf + QP + HMM Risk Bridge**, and net PnL after tiered fees, slippage impact, and funding carry—plus single-asset benchmark vs. multi-asset cohorts and cost waterfalls;
   - **Read-Only AI Research Reviewer & 24/7 Dispatcher**: Chains all 7 research stages on demand or on a schedule, and deploys winning recipes with one click into an isolated **Forward Shadow Paper Track** to track live slippage vs. simulation (**Reality Gap**).

---

## System Tour: From Research to Execution

The local Web Terminal (`http://127.0.0.1:8770/`) supports instant **English / 简体中文 / 繁體中文** switching, Light and Dark aurora-glass themes, and **isolated multi-tab workspaces**—open `?venue=schwab` for US equities in one tab and `?venue=binance` for crypto in another without state collisions.

- **US Equities Workspace (TradFi)**: Schwab / IBKR / Alpaca / Tradier connectivity, interactive candlesticks, Signal Radar, `pure_math_cta`, `broad_quant_50`, `intraday_pulse`, and **Frontier Lab 1.0** (10D math manifold, `SE-SymEvo`, `CSEvo`, and 2008 Lehman stress sandbox).
- **24/7 Crypto Derivatives Workspace (Crypto Omni)**: Unified execution across Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid, powered by **Pure-Math CTA × Alpha-X v2** and the **`PrismChronos` 64B fixed-record HLC WAL deterministic kernel (measured on our dev box: ~3.8M write eps / ~12.7M verify eps; hardware- and load-dependent, reproducible via `pquant chronos-bench`)**.
- **Independent Trading Terminal**: Interactive multi-timeframe charts (pan/zoom, dual-axis crosshair pills, bar countdown, SMA/EMA/BOLL/VWAP/MACD/RSI), full-market symbol search with strict venue isolation, direct Binance public WebSocket L2/ticks, US-equity L1 proxy quotes (Yahoo/broker) with explicit `feed_source` and market-closed badge (never presented as exchange-tape NBBO), and a 4-layer live safety gate (`KILL_SWITCH` + `PrismVault` + single-order cap + exact-ticker confirmation modal). Offline/fallback quote sources are rejected for live orders.
- **Prediction Markets (Route A)**: Deribit options surface pricing, zero-fee slow-event LP market making, `PrismMind` 5-Agent anti-hallucination reasoning, and verified multi-leg arbitrage.
- **Security, Agent Co-Piloting & Microkernel**: **PrismVault** (Argon2id + AES-256-GCM + TOTP + HMAC audit chain, supporting timed auto-seal or permanent local unseal), native **STDIO MCP Server** with one-click setup for 7 AI coding clients (`pquant agent init --client all`), hot-pluggable **Microkernel Plugin Harness**, local CPU/GPU memory governor (preserving Ollama VRAM), and a co-located cloud-executor **deployment template** (`deploy/cloud-executor/`; daemon not shipped, `<5ms` is the co-location siting goal).

---

## The Most Important Thing: Independent Quant Is a Long Road — We Open-Source the Skeleton, Never the Fingerprints

Before cloning this repository, get clear on one reality:

**Independent quantitative trading is not a weekend script that prints money while you sleep. It is a multi-year craft.**

You will spend months cleaning data, watching hypotheses you loved die out-of-sample, running paper engines through dull sideways chop to verify real slippage, and testing your own nerve with small live size across full market cycles. There are no shortcuts.

Because of that, PrismQuant draws a permanent, non-negotiable line between what is open and what stays private:

- **Open-Source (excluding the private assets below)**: The complete local-first engineering stack, Lumen OS research operating system, DuckDB rich warehouse framework, the generic mathematical skeleton of Pure-Math CTA × Alpha-X v2, Independent Trading Terminal, PrismVault, MCP Server, Plugin Harness, and anti-lookahead guards.
- **Permanently Private (Never Published, Never Committed)**: **Private Model Fingerprints, personal training records and weight checkpoints, and live production strategy / parameter fingerprints.**

This isn't gatekeeping—it is basic market physics. **A public GitHub repo containing ready-to-profit live parameter fingerprints is a contradiction in terms.** Even if a set of parameters worked yesterday, crowding and adverse selection would kill its edge within days of going public.

We are not handing out magic config files that expire tomorrow. We are open-sourcing the shipyard so you can build, falsify, and evolve your own private Alpha over the long haul.

---

## One Last Thing: Why We Never Touch Chinese Equities

Up front: **PrismQuant does not support China A-Shares or Hong Kong stocks, and never will.**

Bluntly put, running local desktop "AI quant" on China A-Shares is structurally broken from day one. Nearly every open-source retail A-Share AI quant project selling big dreams on GitHub is either hiding look-ahead bias in backtests or pretending away institutional barriers that crush home setups in live trading.

Five hard walls explain why:

1. **`T+1` physically locks your stop-loss exit**  
   Systematic risk management depends on one unconditional right: cutting a broken trade within 1 second. US equities and crypto derivatives are `T+0` two-sided markets. Under A-Share `T+1`, if you buy at 10:00 AM and the thesis implodes at 10:10 AM, you are legally unable to sell until tomorrow, forced to eat overnight gap risk blind.
2. **Daily price limits create artificial liquidity black holes**  
   When bad news hits and a stock locks limit-down behind hundreds of thousands of queued sell lots, your stop order has a `0%` fill probability. Taking three consecutive limit-down gaps destroys every continuous-price VaR and drawdown model ever written.
3. **Asymmetric shorting kills market-neutral strategies**  
   Pure-Math CTA and cross-sectional systems earn steady returns by pairing top-ranked longs against bottom-ranked shorts. Retail short inventory in A-Shares is scarce, expensive, and routinely frozen by abrupt policy windows—forcing individuals into unhedged long-only beta bets.
4. **Closed broker terminals, sudden window guidance, and co-located private funds**  
   Retail automation is walled inside high-minimum, Windows-only proprietary broker terminals (QMT/Ptrade) with strict cancel-rate throttles and unpredictable rule shifts. Meanwhile, short-term A-Share flow is dominated by rumor-driven momentum, insider dilution overhangs, and multi-billion-RMB quant funds running exchange co-located FPGAs on L2 order queues. Charging into that arena from a home PC with `T+1` handcuffs is bringing a wooden stick to an armored division.
5. **Hong Kong stamp duty and liquidity deserts**  
   Bilateral stamp duty, levies, board lots, and wide spreads outside a few dozen mega-caps turn the expectancy of most mid/high-frequency retail strategies negative before you even start.

So PrismQuant puts every line of code and every watt of local compute into open-API, `T+0`, two-sided global markets where independent engineers actually get a fair fight: **US Equities, 24/7 Crypto Derivatives, and On-Chain Prediction Markets.**

---

## ⚡ 5-Second Zero-Key Demo

No broker account or API keys needed. Clone and run one command to inspect the mathematical operators, anti-lookahead guard, and queue simulator in 2 seconds (or open [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb)):

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
python examples/quickstart_demo.py
```

---

## Quick Start & CLI Cheatsheets

> 📋 **Copy-Paste Trilingual Plain-Text CLI Cheatsheets**:  
> [English (`docs/commands/COMMANDS_EN.txt`)](docs/commands/COMMANDS_EN.txt) · [简体中文 (`docs/commands/COMMANDS_ZH_CN.txt`)](docs/commands/COMMANDS_ZH_CN.txt) · [繁體中文 (`docs/commands/COMMANDS_ZH_TW.txt`)](docs/commands/COMMANDS_ZH_TW.txt)

### Local Setup (Python ≥ 3.11)

```bash
git clone https://github.com/your-org/PrismQuant.git
cd PrismQuant

python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install --upgrade pip && pip install -e .
# Optional: CPU acceleration (numba HMM kernels; 3k-bar backtest 9.7s -> 1.6s, zero API cost)
# pip install -e ".[accel-cpu]"

# 1. Start Web Dashboard (8770) + Paper Engine together
pquant up --port 8770

# 1b. Inspect / stop the services started by `pquant up`
#     (state and logs live under .runtime/quant_system/)
pquant service status
pquant service logs --name dashboard --tail 80
pquant service stop

# 1c. Go-live gate (paper by default; requires 30 days of soak + keys/risk/reconciliation/kill-switch drill)
pquant soak status
pquant go-live check

# 2. Isolated Multi-Tab Workspaces (run side-by-side)
#    US Equities: http://127.0.0.1:8770/?venue=schwab
#    Binance:     http://127.0.0.1:8770/?venue=binance

# 3. Run Pure-Math CTA US Paper / 24/7 Crypto CTA × Alpha-X v2 Paper ($0 zero-key)
pquant paper --strategy pure_math_cta
pquant crypto-paper

# 4. Archive old ledgers and reset paper cleanly to $10,000
pquant reset-paper

# 5. Start Native MCP Server / Interactive REPL / Health Check
pquant mcp
pquant console --lang en
pquant health
```

<details>
<summary><strong>⚡ Expand: Windows Auto-Start · Scripts · Makefile · Docker · Vault & Ops Commands</strong></summary>

#### Windows Background Auto-Start (PowerShell template)
The repo ships `scripts/autostart_up.ps1` / `scripts/autostart_down.ps1` as **templates**. Register the scheduled task yourself (admin PowerShell, paths resolve from the script location):

```powershell
$Root = (Resolve-Path .).Path
$Action = New-ScheduledTaskAction -Execute "$Root\.venv\Scripts\python.exe" -Argument "-m quant_system.dashboard --port 8888" -WorkingDirectory $Root
Register-ScheduledTask -TaskName "PrismQuant-AutoStart" -Action $Action -Trigger (New-ScheduledTaskTrigger -AtLogOn) -RunLevel Highest
```

`Get-ScheduledTask` / `Start-ScheduledTask` / `Stop-ScheduledTask` then apply to the task you just registered.

#### Linux / macOS (`Makefile`)
```bash
chmod +x scripts/prismquant.sh
make setup && make dashboard
make paper && make crypto
make bench && make test
```

#### Docker Compose
```bash
docker compose up -d prismquant-dashboard
docker compose --profile paper up -d
```

#### Vault, Agents, Plugins & Diagnostics
```bash
pquant vault --action status         # Check PrismVault seal state & HMAC audit chain
pquant vault --action seal           # Seal immediately, zero RAM keys & force paper
pquant kill && pquant resume         # Engage / release global KILL_SWITCH
pquant agent init --client all       # Export MCP configs & SKILL.md for 7 AI clients
pquant plugin list                   # List Microkernel Harness plugins
pquant plugin audit                  # Plugin permission audit (trust tier / declared / undeclared)
pquant plugin sandbox --path plugins/example_volatility_guard --method health  # Load a plugin in an isolated subprocess sandbox
pquant compute status                # Inspect CPU/GPU quotas & Ollama VRAM guard
pquant net bench --venue all         # Benchmark exchange RTT & co-location options
pquant channel-doctor                # Per-channel direct/proxy connectivity probe with verdicts (--json)
pquant release-audit                 # Pre-release data audit: proprietary data / model weights / keys
pquant validate-paper                # Check 90-day / 60-trading-day paper gate
```

#### Channel Doctor & Per-Domain Proxy Routing (optional)

```bash
pquant channel-doctor                           # Probe Schwab / Binance / Yahoo / Bybit / OKX
pquant channel-doctor --host api.binance.com:443 --json
```

When full direct egress is impossible (e.g. Schwab direct OK, Binance blocked, Yahoo direct 403), route per domain with rules in either form:

- Env var: `$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"`
- Rules file `.runtime/proxy_rules.json`: `{"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy"]}`

`direct` forces a direct connection; `proxy` uses the current system/configured proxy. With no rules the behavior is identical to before (system proxy auto-detection only).

</details>

---

## Honest Maturity Disclosure

- **Ready for Research & Paper Trading**: PIT anti-lookahead loader, H1–H35 falsification ledger, **Lumen OS** 5-module workbench + DuckDB L2/L3 warehouse, **Pure-Math CTA × Alpha-X v2** dual-market paper engines with volatility targeting, trilingual Web terminal, multi-tab Independent Trading Terminal, PrismVault zero-trust vault, native MCP Server + 7-client skill packs, Plugin Harness, full Pytest regression suite, pre-release data audit (`pquant release-audit`), and channel connectivity doctor (`pquant channel-doctor`).
- **Live Execution Paths (Experimental)**: All live order routes are disabled by default. Before risking real money, run paper forward-testing continuously for **30–90 days** and inspect realized slippage and drawdowns. Hard single-order caps, exact-ticker 2-step confirmation modals, liquidation-distance locks, and withdrawal-permission API blocks stay enforced.
- **Known Gaps (v0.11.0, disclosed honestly)**: (1) Among newly added crypto venues, only Binance/Bybit/OKX have fought live adversaries; Bitget order routing is close to usable but live unlock is blocked by default because withdrawal permissions cannot be verified remotely (paper/read-only for now); Gate.io/KuCoin live entries are intentionally disabled (no exchange-side stop implemented yet), Hyperliquid is read-only and Alpaca/Tradier are client-level only. (2) Binance private user-data streams (listenKey/userDataStream) are **implemented as a read-only transport but off by default** (enable with `crypto_private_ws_enabled: true`; stale snapshots fall back to REST; never places orders), while private WS for other venues is not wired yet; **periodic exchange-vs-local position reconciliation is implemented** (off by default; enable with `crypto_reconcile_enabled: true`, defaults to every 30s, critical drift trips KILL_SWITCH, alerts only — never places orders). Private WS execution pushes remain planned for a later release. (3) `deploy/cloud-executor/` is a deployment template — the cloud daemon is not shipped, and the feature is off by default. (4) Research OS falls back to **synthetic demo data** when no real DuckDB warehouse is present; in that mode champions are never promoted and no live proposals are emitted. PrismChronos "out-of-sample ablation" is a **fixed-seed synthetic-market stress test**, not real historical OOS. (5) User plugins under the working-directory `.prismquant/plugins/` are not executed automatically; set `PRISMQUANT_TRUST_USER_PLUGINS=1` to opt in.

---

## Documentation

- [Architecture Whitepaper (`ARCHITECTURE.md`)](ARCHITECTURE.md)
- [Industrial Quant Blueprint (`docs/INDUSTRIAL_QUANT_BLUEPRINT.md`)](docs/INDUSTRIAL_QUANT_BLUEPRINT.md)
- [Security & PrismVault (`SECURITY.md`)](SECURITY.md) · [Release Signing & Verification (`docs/RELEASE_SIGNING.md`)](docs/RELEASE_SIGNING.md) · [Claims & Evidence (`docs/CLAIMS.md`)](docs/CLAIMS.md) · [Execution Realism (`docs/EXECUTION_REALISM.md`)](docs/EXECUTION_REALISM.md)
- [Plugin Sandbox & Permissions (`docs/SANDBOX.md`)](docs/SANDBOX.md) · [Plugin Permission Model (`docs/PLUGIN_SECURITY.md`)](docs/PLUGIN_SECURITY.md) · [Module Layer Contracts (`docs/MODULE_CONTRACTS.md`)](docs/MODULE_CONTRACTS.md) · [Go-live runbook (`docs/GO_LIVE_RUNBOOK.md`)](docs/GO_LIVE_RUNBOOK.md)
- [User Manual (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md) · [Live Risk Manual (`docs/LIVE_TRADING_MANUAL.md`)](docs/LIVE_TRADING_MANUAL.md) · [CLI Cheatsheets (`docs/commands/`)](docs/commands/COMMANDS_EN.txt)
- [H1–H35 Falsification Archive (`docs/research/STRATEGY_LIBRARY.md`)](docs/research/STRATEGY_LIBRARY.md) · [Machine Ledger (`falsification_ledger.json`)](docs/research/falsification_ledger.json)
- [Contributing (`CONTRIBUTING.md`)](CONTRIBUTING.md) · [Apache-2.0 License (`LICENSE`)](LICENSE)

---

## Disclaimer

This project is strictly for **quantitative research, point-in-time backtesting, and independent engineering study**. Nothing here is financial advice, a return promise, or an offer to trade any security, derivative, or digital asset. Past backtests, stress simulations, and paper results do not predict future live performance. Equities, options, leveraged crypto perpetuals, and prediction markets carry risk of substantial or total capital loss. PrismQuant open-sources only system architecture and mathematical scaffolding—never private live parameter signatures. All live trading, API usage, and regulatory compliance remain solely the user's responsibility. See [`LICENSE`](LICENSE).

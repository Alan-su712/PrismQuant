# PrismQuant v0.41.0 — Quick Start Guide

## One research report, three views

Open the lab in the desktop or web research workspace. In the console, run `lab` to list available reports or `lab us 1 1` for the first comparison. Replace `us` with `crypto` or `prediction` to switch markets. Local reports are optional. The public ledger and backtesting tools work without them.


> [<- Back to README](../README.md) | **English** · [简体中文](QUICK_START_ZH.md)  
> Related Docs: [Asset & Module Inventory](ASSET_INVENTORY.md) · [Quant Beginner Handbook](QUANT_BEGINNER_GUIDE.md) · [Agent & MCP Integration](AGENT_INTEGRATION.md) · [Data Specification & PIT Boundaries](DATA_SPECIFICATION.md) · [Go-Live Runbook](GO_LIVE_RUNBOOK.md) · [Claims & Evidence Ledger](CLAIMS.md)

Get **PrismQuant v0.41.0** (`prismquant-os`, Apache License 2.0) running locally in under 5 minutes with **zero exchange API keys, zero cloud accounts, and zero local LLM dependencies**.

---

## 1. Prerequisites & Installation

- **Python**: `3.11+` (tested on Python 3.11 & 3.12 across Windows, macOS, and Linux)
- **Network**: Optional for the zero-key demo walkthrough (all demo workflows run offline once installed)

### Option A: Install from PyPI

```bash
pip install prismquant-os
```

### Option B: Install from Source (Recommended for Developers & Research)

```bash
git clone https://github.com/Alan-su712/PrismQuant.git
cd PrismQuant
pip install -e ".[dev]"
```

Optional extras defined in [`pyproject.toml`](../pyproject.toml):

- `pip install -e ".[accel-cpu]"` — Enable optional Numba acceleration for HMM & kernels (pure NumPy fallback is automatic)
- `pip install -e ".[polymarket]"` — Enable `eth-account` signing for Polymarket CLOB Route A
- `pip install -e ".[accel-cuda]"` — Enable optional CuPy CUDA 12 acceleration

Verify the CLI installation (`pquant` and `prismquant` are aliases):

```bash
pquant --version
# Expected: pquant 0.35.0
```

---

## 2. Zero-Key 5-Minute Walkthrough

### Step 1: Initialize the Deterministic Demo Warehouse

Seed the local DuckDB warehouse (`.runtime/quant_system/research_os/market_warehouse.duckdb`) with deterministic synthetic 15m bars for both Crypto (12 symbols) and US Equities (12 symbols):

```bash
pquant data init --demo --market all
pquant data status
```

> **Safety Red Line**: Synthetic bars are tagged `source = "offline_deterministic_benchmark"`. Existing real bars are protected by default (never overwritten unless `--force` is passed), and synthetic runs are permanently barred from champion promotion or live proposals.

### Step 2: Launch the Local Terminal

Choose one of two startup modes:

```bash
# Mode 1: Standalone Web Dashboard only (lightest for exploration & Research OS)
pquant dashboard --port 8770 --open

# Mode 2: Supervised full stack (Dashboard + US Equities Paper + 7x24 Crypto Paper)
pquant up --port 8770 --all-markets
```

When using `pquant up`, inspect or stop managed processes from any terminal:

```bash
pquant service status
pquant service logs --name dashboard --tail 50
pquant service stop
```

### Step 3: Open the Local Web Views & 5-Step Onboarding Wizard

- **Main Terminal**: `http://127.0.0.1:8770/`
  - **First-Run 5-Step Interactive Onboarding Wizard**: On fresh installs, PrismQuant auto-launches a guided setup wizard covering:
    1. **Launch Mode**: Choose **Zero-API Sandbox** (zero keys, public feeds + local DuckDB demo warehouse + `$10,000` paper account) or **Broker & Live API** (connect Schwab / IBKR / Binance / Bybit / OKX while staying safely in paper mode until PrismVault is manually unlocked).
    2. **Optional Local Admin Account & Login Lock**: Localhost stays zero-login by default; optionally enable a local username/password lock screen (`hashlib.scrypt` + `HttpOnly; SameSite=Strict` session cookies + brute-force lockout + topbar quick lock button).
    3. **Broker & AI Gateway Setup**: Configure optional brokerage credentials or read-only LLM gateways.
    4. **First CTA Strategy Creation**: Pick a built-in **Conservative / Balanced / Aggressive** CTA starter preset (also editable anytime in **Settings → Strategy Library** with `cta_profile`, `cta_lookback_days`, `cta_target_vol_pct`, `cta_rebalance_bars`, `cta_turnover_buffer`, and `cta_corr_cluster_damping`).
    5. **Quant Beginner Handbook**: Opens the embedded [`docs/QUANT_BEGINNER_GUIDE.md`](QUANT_BEGINNER_GUIDE.md) (also available anytime under **Settings → Manuals → Quant Knowledge Handbook**) explaining cross-sectional vs. time-series analysis, orderbook/Footprint/OFI data, factor metrics (`RankIC`/`ICIR`/`t-stat`/half-life), CTA strategies, and 6-layer risk control.
  - **Dual UI Design Style Switcher**: Open **Settings → General & Appearance** to switch zero-reload between **Android 16 Material You (M3 Expressive)** (default) and **Classic Aurora Glass**, persisted in `localStorage` across tabs alongside light/dark themes and 8 UI languages (`EN`, `ZH-CN`, `ZH-TW`, `JA`, `KO`, `DE`, `FR`, `ES`).
  - **Per-Tab Venue Isolation**: Open `http://127.0.0.1:8770/?venue=schwab` (US Equities, with **Schwab 23H extended-hours live quote merging** across pre-market/after-hours/overnight) side-by-side with `http://127.0.0.1:8770/?venue=binance` (Crypto). In the **Independent Trading Terminal**, live channels also offer an opt-in session-scoped **1-Click Fast Live Order** switch (inline confirmation to enable; skips repeated 2-step modals while keeping all 4 backend hard safety gates & single-order caps enforced, audited with `fast_order: true`).
- **Interactive 0/35 Evidence & Falsification Ledger**: `http://127.0.0.1:8770/evidence`
  - Zero external CDN dependencies; inspects all 35 pre-registered hypotheses (`0/35` survived), 7,988 logged trials, and Bailey–Lopez de Prado DSR decay. When optional local admin login lock is enabled, `/evidence` is protected by local admin authentication (returns HTTP `401` when unauthenticated).

---

## 3. End-to-End Demo Loop: Research -> Shadow Paper -> Live Candidate

PrismQuant v0.41.0 connects factor research, high-fidelity friction simulation, forward shadow paper tracking, and SHA-256 fingerprinted live-candidate staging into one auditable loop:

```text
Research OS -> Factor Lab (4D Matrix) -> Fast Backtest (Stage A vs B)
            -> Shadow Paper Track -> SHA-256 Live Candidate (Pending Human Unlock)
```

### Step 1: Enter Lumen OS Research Workbench (`Research OS`)

1. Open the **Research OS** tab in `http://127.0.0.1:8770/`.
2. Select a market (`crypto` or `tradfi`) and focus symbol from the unified selector.
3. Verify warehouse status & richness grade (`L3` / `L2` / `L1`, or synthetic demo indicator). To replace demo bars with real public market data when online, run:

```bash
pquant data sync --market crypto --interval 15m --limit 3000
```

### Step 2: Factor Lab & 4-Dimensional Diagnostic Matrix

Navigate to the **Factor Lab** step, pick a preset or enter a safe AST factor expression (for example: `ts_zscore(ts_ema(orderflow_imbalance, 6), 20)`), and run evaluation (`POST /api/research/factor/evaluate`). Review the **0–100 Result Compass** and the **2x2 4-Dimensional Diagnostic Matrix**:

| Diagnostic Card | Key Metrics & Guardrails |
| --- | --- |
| **1. Recommendation Quality** | Composite `Quality Score` (0–100), tier grade (`S` / `A` / `B` / `C` / `D`), `DSR Confidence`, `IS -> OOS Retention`, `Orthogonality`, and action verdict (`Deploy Candidate` / `Orthogonalize First` / `Shadow Watch` / `Reject as Noise`) |
| **2. Factor Lifecycle** | Stage tracker (`Incubating` -> `Crowded` -> `Promoted` -> `Decaying` -> `Retired`), Early vs. Recent `RankIC`, `Decay Retention` ratio, `Signal Half-Life` (bars), and 4 hard gates (`\|RankIC\| >= 0.03`, `Neff t >= 1.6`, `Retention >= 0.6`, `Hit Mono >= 0.6`) |
| **3. Factor Risk Layer** | Estimated single-period turnover (`%`), breakeven friction (`bps`), max cumulative IC drawdown, tail excess kurtosis, and weakest HMM market regime |
| **4. Library Correlation & Orthogonality** | Spearman correlation against preset library peers; flags collinear redundancy automatically when `\|r\| >= 0.70` |

### Step 3: Standalone Fast Backtest (`Stage A vs Stage B`)

Switch to Step 4 (**Fast Backtest**, `#rosPane-simulation`, `POST /api/research/simulate`) to monitor the **2×6 12-KPI Research OS telemetry strip**, pick a **custom date range**, and contrast accelerated naive vectorized screening against high-fidelity execution realism on the same 80%/20% split:

- **Stage A — Fast Backtest**: Sparse event-driven vectorized screen assuming ideal fills, zero queue delay, and optimistic maker-side friction (`maker_fee_bps * 0.5`).
- **Stage B — High-Fidelity Simulation**: Enforces a strict **1-bar decision-to-execution delay** (signal at `i-2` -> order at `i-1` -> fill at `i`), queue fill probability, market impact slippage, funding/borrow carry cost, target volatility scaling, **strictly causal 4-state HMM** (`high_vol` deleveraging), and max-drawdown circuit halt.
- Inspect the overlaid dual equity curve with **Reality Gap** shading, the **5-component friction waterfall**, the **Walk-Forward OOS table**, and the **4-state HMM regime attribution table**.

### Step 4: One-Click Deploy to Shadow Paper Track

From the backtest or CTA panel, click **Deploy to Shadow Paper** (`POST /api/research/shadow/deploy-factor` or `/api/research/shadow/deploy`).

- `ShadowPaperBridge` mounts the recipe onto an isolated paper ledger (default `$10,000` virtual capital).
- Advance forward paper steps (`POST /api/research/shadow/step`) using live quote spreads (or warehouse fallback) and strictly causal rolling Z-score signals, while continuously tracking equity drawdown and realized-vs-expected slippage drift.

### Step 5: Export SHA-256 Fingerprinted Live Candidate Package

Once forward shadow readiness gates pass (default thresholds in `shadow_paper_bridge.py`: `step_count >= 5`, `max_drawdown <= 8.0%`, `slippage_drift <= 15.0 bps`; preview export is also supported with explicit flags), click **Export Live Candidate** (`POST /api/research/shadow/promote-candidate`).

The exported artifact (inspectable via `GET /api/research/shadow/live-candidates`) includes:

- `candidate_id` (`livecand-...`) and `fingerprint_sha256` (canonical JSON SHA-256 digest of the strategy recipe)
- `status: "pending_human_approval"` and `requires_human_unlock: true`
- Forward shadow metrics (`step_count`, `forward_return_pct`, `max_drawdown_pct`, `realized_slippage_bps`, `gate_passed`)

> **Human-in-the-Loop Guarantee**: Exporting a live candidate package **never places live orders** and **never bypasses** `KILL_SWITCH`, PrismVault 2FA, the `$100` pilot cap, or the 6-Layer Risk Center.

---

## 4. Standalone 6-Layer Risk Command Center (`3×2` Full Symmetry)

Pinned permanently in the top navigation bar across **All Markets**, **US Equities**, and **Crypto Perps** scopes, **Risk Center** (`GET /api/risk/overview`) renders a complete **`3×2` 6-layer grid** in every scope (including the dedicated **US 23H Extended-Hours Guard** in TradFi scope and **Crypto Vol, Carry & Regime Gate** in Crypto scope) plus a 0–100 Survival Health gauge, red-line progress bars, and full-width zero-gap Exposure Matrix & live Interception Audit Stream:

| Layer | Name | Core Protection Scope |
| :---: | --- | --- |
| **L1** | **Pre-Trade Hard Risk Gate** | Fail-closed order check (`quant_system/risk/gate.py`): intraday hard stop-loss, daily loss circuit breaker, max spread (`bps`), quote staleness cap (`s`), fat-finger limit deviation cap, US 5x23 session guardrails, and Schwab 7-day OAuth token renewal alerts |
| **L2** | **Crypto Perps 7-Lock Guard** | Dynamic/capped leverage (global hard ceiling `<= 30x`; fixed leverage `>= 5x` requires explicit high-risk confirmation modal), liquidation-to-stop buffer (`>= 2.2x`), extreme 8h funding rate cap, perpetual daily drawdown lock, and active futures sandbox telemetry |
| **L3** | **Vol Term & Regime Gate** | VIX term structure backwardation detection and automatic position size multiplier scaling (`size_multiplier`) |
| **L4** | **Live Radar & Survival Discipline** | Read-only live portfolio concentration radar, 0–100 survival score, `Effective N` diversification metric, and margin debt tracking (zero order writes) |
| **L5** | **AI News Risk Traffic-Light** | Green (allow) / Yellow (halve size) / Red (block new entries) news gate with configurable USD budget cap. **Hard invariant: Red lights only block new entries and never block protective stop-loss exits.** |
| **L6** | **Vault & Immutable Live Locks** | PrismVault seal state, TOTP 2FA status, paper soak progress, and hard-coded invariants (`<= $100` live pilot cap, `1.0x` zero margin) that neither the UI nor AI agents can bypass |

---

## 5. Essential CLI Cheat Sheet (`42` Top-Level Commands)

Run `pquant --help` to inspect all **42** top-level CLI commands (`pquant` and `prismquant` are equivalent aliases). Core everyday commands:

```bash
# Inspect concise system health & paper/vault summary
pquant status
pquant vault status

# Launch interactive Developer Quant CLI (supports 8 languages & beginner mode)
pquant console
pquant console --simple --lang en
pquant console -c "status"

# Emergency stop & authenticated resume
pquant kill
pquant resume

# EDFS Event-Driven Falsification Scheduler (status / tick / reset)
pquant scheduler status

# Crypto Perps Alpha-X, Prediction Markets & Survival Discipline
pquant perp scan
pquant predict scan
pquant survival status

# Paper soak evidence & Go-Live readiness gate
pquant soak status
pquant go-live check

# Generate / export the 0/35 Evidence & Falsification Ledger
pquant evidence --json
pquant evidence --html evidence.html --svg evidence_card.svg

# Run the zero-key 30-second mathematical & queue-simulator demo
python examples/quickstart_demo.py

# Run pure-math CTA backtest against the initialized demo or synced warehouse
pquant backtest --mode cta --market crypto --interval 15m --limit 1000 --fast

# Export STDIO MCP configs & universal SKILL.md for all 13 local AI clients
# (antigravity, claude-code, cursor, codex, opencode, openclaw, hermes,
#  pi, deepseek-harness, zcode, workbuddy, qoder, kimi-code)
pquant agent init --client all

# Inspect Microkernel Harness plugins & diagnose per-domain connectivity
pquant plugin list
pquant channel-doctor
```

---

## 6. Troubleshooting

### 1. Port `8770` Already in Use

Check whether an existing `pquant up` supervisor is running, or launch on an alternate port:

```bash
pquant service status
pquant service stop
# Or bind to another port:
pquant dashboard --port 8780
```

### 2. Proxy Configuration, Geo-Restrictions, or HTTP `451`

Run the built-in connectivity diagnostic to compare direct vs. proxy reachability per domain:

```bash
pquant channel-doctor
```

Configure domain-level split routing (e.g., direct to Schwab, proxy to Binance/Yahoo) via environment variable or `.runtime/proxy_rules.json`:

```powershell
# PowerShell example
$env:PRISMQUANT_PROXY_RULES = "api.schwabapi.com=direct;*.binance.com=proxy;*.yahoo.com=proxy"
```

```json
// .runtime/proxy_rules.json
{"rules": ["api.schwabapi.com=direct", "*.binance.com=proxy", "*.yahoo.com=proxy"]}
```

### 3. Local Ollama Not Running (`127.0.0.1:11434` Connection Refused)

**This is completely normal and expected.** PrismQuant's core trading strategies (`pure_math_cta`), Research OS diagnostics, and L1–L6 hard risk gates have **zero hard LLM dependency**. When Ollama is offline or disabled:

- `status_builder.py` detects loopback refusal within ~60ms (`llm_reachable = false`);
- L5 AI News Traffic-Light fails fast without hanging and degrades cleanly to pure deterministic rule mode;
- No local LLM installation is required to run research, backtesting, paper trading, or risk monitoring.

### 4. Windows DuckDB File Lock Notice

`quant_system/research_os/data_warehouse.py` coordinates concurrent reads/writes using a cross-process file lock (`.duckdb.lock`) and retry backoff. If an external DuckDB CLI or BI tool holds an exclusive handle on `market_warehouse.duckdb`, close that external tool before running `pquant data sync`.

---

## 5 Core Strategies + Custom `.py` 6-Gate AST Sandbox Plugins (`v0.41.0`)

PrismQuant ships **5 Core Built-in Strategies** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `core_index`, `alpha_stock_swing`), keeps 9 academic/unvalidated baselines tucked inside a collapsible drawer (`prismflow_ast_rmt` is retired), and lets you import your own or third-party `.py` strategies directly—no AI Agent/MCP required:

1. **Web Dashboard**: Open **Settings → Strategies & Universe → Custom / Third-Party Strategy Plugins (`.py`)** to download the starter template (`custom_vol_momentum_demo.py`), upload a `.py` file, paste code online, inspect approved source via the built-in **read-only source inspector**, or drop files into `runtime/user_strategies/` and click **Rescan Folder**.
2. **CLI Console**:
   ```bash
   pquant console
   # Inside console:
   strategy template ./my_strategy.py
   strategy import ./my_strategy.py
   strategy list
   ```
3. **Mandatory 6-Gate AST Sandbox Audit**: Every imported `.py` plugin runs through a 6-gate static & sandbox check with a frosted-glass `0% -> 100%` real-time audit modal blocking unsafe system/network/IO calls (`os`, `subprocess`, `socket`, `requests`, `eval`, `exec`, `open`) and lookahead bias (`.shift(-k)`, `.bfill()`). Approved plugins start `paper_only` and remain guarded by all 6 hard risk layers.

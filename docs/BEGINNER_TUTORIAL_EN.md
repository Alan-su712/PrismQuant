# PrismQuant `v0.41.0` · Lumen OS 2.0 Beginner's Guide

> **Welcome to PrismQuant `v0.41.0` (PyPI `prismquant-os`, powered by Lumen OS 2.0)**: A local-first, open-source quantitative research and trading operating system running entirely on your own machine—supporting **US Equities (Charles Schwab / IBKR)**, **24/7 Crypto Perpetual Futures (Binance / Bybit / OKX)**, and **Polymarket Prediction Markets**.  
> Every venue starts safely locked in **Paper Mode** (zero real funds touched). Both the Web Dashboard (default Android 16 Material You M3 Expressive, switchable zero-reload to Classic Aurora Glass) and CLI support **instant 8-language switching** (ZH-CN, ZH-TW, EN, JA, KO, DE, FR, ES) and run 100% locally with `$0` LLM API cost required.

---

## Step 1: Environment Setup & Global `pquant` Command

### 1. Prerequisites
- **Python 3.11 or 3.12** (check `Add python.exe to PATH` on Windows)
- **Git** (optional, for cloning/updating source)

### 2. Install via PyPI or Editable Source Environment

Option A (PyPI quick install):
```powershell
pip install prismquant-os
pquant --version   # Expected: pquant 0.41.0
```

Option B (editable source install):
```powershell
cd <path-to-PrismQuant>
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
python -m pip install --upgrade pip
pip install -e .
# Optional CPU acceleration (Numba HMM / CTA kernels):
# pip install -e ".[accel-cpu]"
```

> Once installed, use the concise **`pquant`** CLI (alias of `prismquant`) from any terminal. If a new Windows shell cannot find `pquant`, add `<path-to-PrismQuant>\.venv\Scripts` to your user `Path` and reopen PowerShell, or copy absolute-path commands from **Settings → CLI & Live Manual**.

---

## Step 2: Launch Dual-Market Engines in 30 Seconds

### 1. One-Command Launch (Dashboard + Dual-Market Paper Stack)
```powershell
pquant up --all-markets --port 8770
```
Under the M1 process supervisor, this starts and monitors:
1. Local Web Dashboard at `http://127.0.0.1:8770/` (loopback-only—never exposed to the public internet);
2. US Equities Paper Engine (`pure_math_cta`) + 24/7 Crypto Perps Paper Engine (**Pure-Math CTA × Alpha-X v3**) + Prediction Market monitor.

> Helpful variants: `pquant up --crypto` (crypto paper + dashboard only), `pquant dashboard --open` (dashboard only), `pquant service status` (inspect running services), `pquant service stop` (graceful shutdown).

### 2. Multi-Tab Venue Isolation
Open isolated workspaces side by side in separate browser tabs without cross-talk:
- **US Equities**: `http://127.0.0.1:8770/?venue=schwab`
- **Binance Crypto**: `http://127.0.0.1:8770/?venue=binance`

### 3. Tour of the Floating Top Bar (Lumen OS 2.0)
- **Left Brand & Heartbeat**: `PrismQuant · Lumen OS` live sync indicator and clock.
- **Center Workspaces & Standalone Risk Command Center**:
  1. **Markets & Trade**: Equity telemetry, TradingView Lightweight Charts liquid-glass K-line stage, positions/fills, and engine controls;
  2. **Risk Center (`3×2` 6-Layer Defense)**: Full-symmetry L1–L6 Risk Command Center across All Markets / US Equities / Crypto Perps (with global perpetual leverage hard ceiling `<= 30x` and mandatory risk modal at `>= 5x`), Exposure Matrix, and live Interception Audit Stream;
  3. **Research OS (Lumen OS 2.0)**: 6-step quantitative research workbench (Overview / Features / Factor Lab / Fast Backtest / Regime HMM / CTA), custom 22px liquid-glass date picker, and damped-spring LLM Dispatcher drawer;
  4. **Trading Terminal**: Standalone 3-column manual terminal (K-line `GET /api/terminal/klines` + Order Ticket + L2/L1 Order Book & Trades, with opt-in session-scoped 1-Click Fast Live Order);
  5. **Prediction**: Polymarket live markets, Net Edge calibration, and Brier Score ledger.
- **Right Utility Cluster**:
  - **Vault Pill**: Shows `PrismVault` state (Uninitialized / Sealed / Unsealed);
  - **Theme Toggle & Optional Local Admin Lock**: Pearl-white ↔ Deep-aurora dark theme; when optional local admin auth is enabled, `/evidence` is also protected (returns HTTP `401` when unauthenticated);
  - **KILL / Resume**: Red `KILL` triggers millisecond emergency freeze & paper fallback;
  - **Settings (Gear Icon)**: Manage 8-language UI, M3 Expressive / Aurora Glass style switch, 5 Core Strategies + Custom `.py` 6-gate AST sandbox plugins (9 academic/unvalidated baselines in collapsible drawer; `prismflow_ast_rmt` retired), venues, AI gateways, risk gates, PrismVault, manuals, and the flagship **About System** pane;
  - **Notification Bell**: True frosted-glass Notification Center with category filters (`All / Trade / Risk / System`) and Do-Not-Disturb toggle.

---

## Step 3: Using Each Market, Trading Terminal & Lumen OS 2.0

### A. US Equities (Charles Schwab / IBKR)
1. **Select Venue**: Open **Settings → Venues & Guides** and select **Charles Schwab** or **IBKR**;
2. **Schwab 7-Day OAuth**: Enter App Key / Secret → open login URL → paste back the redirected `https://127.0.0.1/?code=...` URL (or run `pquant connect` and verify via `pquant smoke`);
3. **Default Pure-Math CTA & 5 Core Strategies**: Runs `pure_math_cta` out of the box (Ledoit-Wolf + QP + Volatility Targeting, zero hard local-LLM dependency; defensive `SHY` leg exempt from single-stock 2% cap). Switch among the **5 Core Built-in Strategies** (`pure_math_cta`, `broad_quant_50`, `intraday_pulse`, `core_index`, `alpha_stock_swing`) anytime in **Settings → Strategies & Universe**, or import custom `.py` plugins through the **6-Gate AST Sandbox Studio** (frosted-glass `0% -> 100%` audit modal + read-only source inspector).

### B. 24/7 Crypto Perpetuals (Binance / Bybit / OKX)
1. **Zero-Key Paper Trading**: Runs 24/7 without API keys using geo-resilient `binance.vision` K-lines + Bybit V5 / OKX V5 real Funding Rate & Open Interest failover;
2. **Pure-Math CTA × Alpha-X v3**: Defaults to `low_friction_mtf_1h_v3_derivs` (`1h/4h/1d` soft multi-horizon synthesis, 12h low-friction rebalance throttling, `Maker 0.02%` entry preference, `ISOLATED` margin, and post-breakeven `+1.80R` winner pyramiding);
3. **Hardened Interactive K-Line**: Cross-symbol live-tick guard + locked non-wrapping toolbar with EMA/BOLL/VWAP, HMM regime ribbons, and stop/liquidation lines.

### C. Independent Trading Terminal
- Click **Trading Terminal** in the top bar for instant full-market symbol search (scoped automatically to your active venue), interactive charts, L2 depth10 / L1 quotes, and simulated or live order tickets;
- Locked to **Paper Mode** by default; switching to **Live** requires passing the 4-layer safety gate (`KILL_SWITCH` + `PrismVault` + single-order cap + manual ticker confirmation).

### D. Lumen OS 2.0 Research Workbench
- Seed data via `pquant data init --demo --market all` (offline demo) or `pquant data sync --market crypto --interval 1h --limit 2000` (real 1h bars + Bybit/OKX Funding & OI);
- Walk through all 5 labs: 6-factor race (`Overview`) → real tick Footprint & leak-free feature screening (`Features`) → safe AST formula sandbox (`Factor Lab`) → strictly causal 4-State HMM (`Regime`) → hard-locked 80/20 OOS & Walk-Forward (`Strategy`).

### E. Polymarket Prediction Markets
- Comes with virtual paper capital to explore probability edges, Net Edge after spread/depth slippage, Brier Score calibration, and autonomous logs without touching real USDC.

---

## Step 4: 8-Language Switching & Optional AI Gateways

1. **Zero-Reload 8-Language Support**:
   - **Web UI**: **Settings → General → Interface Language** (`简体中文 / 繁體中文 / English / 日本語 / 한국어 / Deutsch / Français / Español`);
   - **CLI Console**: Run `pquant console --lang en` (supports `zh-CN/zh-TW/en/ja/ko/de/fr/es`), or type `lang ja` / `lang de` live inside the REPL.
2. **Optional Read-Only AI Co-Pilot (`$0` Ready)**:
   - Core CTA & execution are 100% local math—no AI key is needed to trade or backtest;
   - Optionally connect local **Ollama ($0)** or **DeepSeek / OpenAI / Gemini / OpenRouter** under **Settings → AI Models**, or run `pquant agent init --client all` to wire all **13 local AI clients** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`) via native STDIO MCP.

---

## Step 5: PrismVault & Paper-to-Live Checklist

Skip Vault setup while exploring Paper Mode. Before moving to live capital:
1. **Initialize PrismVault**: Configure master password, scan TOTP QR code, and back up `.pqkey` offline under **Settings → Security Vault & MFA**;
2. **Pass Soak & Go-Live Gates**: Verify `pquant soak status` and `pquant go-live check` report no blockers;
3. **Least-Privilege API & Manual Ack**: Restrict exchange API keys to **Read + Trade ONLY** (no withdrawals) with IP whitelist, then read and acknowledge the **Live Trading Manual** inside the unlock modal;
4. **Master the Emergency Halt**: Click red **`KILL`** or run `pquant kill` anytime to freeze entries in milliseconds and drop safely back to Paper Mode.

---

## Step 6: Frequently Asked Questions (FAQ)

- **Q1: `pquant up` is not recognized in PowerShell?**  
  Run `.\.venv\Scripts\python.exe -m pip install --no-deps -e .`, add `.venv\Scripts` to your user `Path`, and reopen PowerShell—or call `.\.venv\Scripts\python.exe -m prismquant up --all-markets` directly.
- **Q2: How do I auto-start the dashboard & dual-market engines on Windows login?**  
  Register the `PrismQuant-AutoStart` scheduled task pointing to `scripts\autostart_up.ps1` (copy-paste template in `docs/commands/COMMANDS_EN.txt`, Section 1.3).
- **Q3: Why does the engine stay flat instead of trading every few minutes?**  
  Pure-Math CTA v3 enforces 12-hour rebalance throttling, choppy-market entry filters, funding crowding guards, and opening stabilization windows to avoid fee drag and low-edge whipsaws.
- **Q4: Schwab quotes stopped working after a week?**  
  Schwab OAuth refresh tokens expire every 7 days. Re-authorize under **Settings → Venues & Guides** or run `pquant connect`.
- **Q5: How do I cleanly reset paper capital back to `$10,000`?**  
  Run `pquant reset-paper` (archives old ledgers automatically). Prediction Market paper balance resets via its top-right **Reset** button.
- **Q6: Where do I find system version, repository URL, and legal notices?**  
  Open **Settings → About System** at the bottom of the settings sidebar for PrismQuant × Lumen OS 2.0 details, GitHub links, copyright, and risk disclosures.

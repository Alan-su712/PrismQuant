# PrismQuant Beginner's Guide

> **Welcome to PrismQuant**: An open-source, 100% local multi-market quantitative trading and monitoring terminal natively supporting **US Equities (Charles Schwab / IBKR)**, **Crypto Perpetuals & Spot (Binance / Bybit / OKX)**, and **Polymarket Prediction Markets**.  
> Every venue starts in **Paper Mode** by default with zero real funds at risk. All core quant engines, risk gates, and the web dashboard run at **$0 API cost** without requiring paid LLM keys.

---

## Step 1: Install Environment & Register Global CLI (First-Time Setup)

### 1. Prerequisites
- **Python 3.11 or 3.12** (on Windows, check `Add python.exe to PATH` during installation)
- **Git** (optional, for pulling updates)

### 2. Create Virtual Environment & Install Dependencies (Windows PowerShell)
Open PowerShell and navigate to your project folder (for example, `F:\PrismQuant`):

```powershell
cd F:\PrismQuant
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Register the Global `prismquant` Command
Run the editable install below so you can invoke `prismquant` from any PowerShell window and directory:

```powershell
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
```

- If a newly opened PowerShell window still cannot find `prismquant`, add `<project>\.venv\Scripts` (e.g., `F:\PrismQuant\.venv\Scripts`) to your Windows User `Path`, then **open a fresh PowerShell window**.
- You can also click **"Win .venv"** next to any command under **Settings -> CLI & Live Manual -> CLI Launch & Ops Manual** to copy a self-contained absolute-path command that runs immediately without PATH setup.

---

## Step 2: Launch in 30 Seconds & Tour the Topbar

### 1. One-Command Launch (Dashboard + Paper Engine)
Run in your terminal:

```powershell
prismquant up
```

This automatically:
1. Launches the local web dashboard at `http://127.0.0.1:8770/` and opens your browser (loopback-only, never exposed to the public internet);
2. Starts the background paper engine (along with 7x24 1-second Polymarket Prediction Market autopilot).

> To launch directly into 7x24 Crypto Perpetuals paper trading, run `prismquant up --crypto`. To open the dashboard only, run `prismquant dashboard --open`.

### 2. Topbar Controls (Left to Right)
- **Live Sync Indicator**: Green dot confirms active real-time sync in your selected display timezone.
- **Market Partition Switcher** (shown on crypto venues): One-click toggle between **Derivatives & Spot** and **Prediction Markets**.
- **Sun / Moon Toggle**: Switch between Swiss-white Light Mode and pure-carbon Dark Mode.
- **Autopilot Center**: Opens the domain-isolated **Mission Control** orchestration dashboard (US Equities / Crypto Perps / Prediction Markets).
- **Security Vault Badge**: Shows live status of your local zero-trust encrypted vault (`PrismVault`: Unset / Sealed / Active).
- **Resume / KILL**: Red `KILL` is the global emergency stop—freezes all auto-entries in milliseconds, reverts to Paper Mode, and wipes decrypted keys from RAM; `Resume` unlocks after MFA verification.
- **Settings Gear**: Configure broker/exchange venues, AI gateways, strategy parameters, risk limits, webhooks, manuals, and Security Vault.
- **Notification Bell**: Site-wide real-time event center with filter tabs (All / Trade / Risk / System) and Do-Not-Disturb toggle.

---

## Step 3: Mastering the Three Trading Domains

### A. US Equities (Charles Schwab / IBKR)
1. **Select Venue**: Open **Settings -> Venues & Guides**, select **Charles Schwab** or **IBKR**, and save.
2. **Schwab OAuth2 Authorization (renews every 7 days)**:
   - Enter your Schwab App Key and App Secret;
   - Click **Generate & Open Schwab Login** to authorize in your browser;
   - Copy the full redirected callback URL (`https://127.0.0.1/?code=...`), paste it back into the dashboard, and submit.
   - Equivalent CLI commands: `prismquant connect` or `schwab auth` inside `prismquant console`.
3. **Run US Paper Strategies & V5 Frontier Lab**:
   - Choose **PrismPulse-US (1s Micro-Momentum)** or **V4.5 High-Beta 20-Stock Swing** under **Strategies & Universe**;
   - Open the **TradFi Autopilot Center** to view and orchestrate all 10 automated US engines (3 Core + 7 V5 Frontier Lab modules: Black-Swan Sandbox, Options GEX, Red/Blue IC Debate, RMT Fisher-Rao, Anti-Overfit Audit, PrismFlow Evolution, and US Hypothesis Evolution).

### B. Crypto Perpetuals & TradFi Mapping (Binance / Bybit / OKX)
1. **Zero-Key Paper Trading**: Select **Binance**, **Bybit**, or **OKX** under **Venues & Guides**—no API keys are required to run 7x24 paper trading on live public orderbooks and funding feeds.
2. **Launch Alpha-X Perps Engine**: Run `prismquant up --crypto` or `prismquant crypto-paper --interval 30`.
3. **Isolated Margin & Leverage Control**:
   - Switch between **Adaptive Leverage** and fixed tiers directly in the dashboard; all positions enforce **ISOLATED** margin with server-side stop protection;
   - Customize leverage bounds, per-trade risk %, and live margin caps anytime under **Settings -> Perps Risk & Alpha-X**.

### C. Polymarket Prediction Markets (5m / 15m Crypto Up/Down)
1. **Access**: From any crypto venue, click **Prediction Markets** in the topbar (starts with `$1,000` virtual paper bankroll, zero real USDC spent).
2. **Reading 5m / 15m Arena Cards**:
   - **Market vs AI Forecast**: Progress bar compares live Polymarket CLOB pricing against the local quantitative model (Garman-Klass volatility + Student-t fat-tail pricing + Bayesian calibration);
   - **Net Edge**: Expected edge after real CLOB spread and L2 depth slippage; auto-entries trigger only when Net Edge clears your threshold inside the safe odds corridor;
   - **Manual Test & Optimal Bet**: Click **Optimal Bet** to pick the top positive-edge opportunity, or click **Buy UP** / **Buy DOWN** on any card to test paper execution.
3. **7x24 Autopilot & Risk Controls**:
   - Toggle the top **7x24 Auto-Pilot** pill anytime;
   - Protected by real CLOB L2 depth checks, multi-tier anti-blowup stop-loss (`AUTO_HARD_TAIL_SL`, `AUTO_MID_EV_CUT`, `AUTO_LATE_REVERSAL_GUARD`, `AUTO_PROFIT_PROTECT`), odds-parity sizing, and Hawkes streak cooldown.

---

## Step 4: Configure AI Model Gateway (Optional)

All core pricing, multi-factor signals, and risk gates run locally at `$0` cost. To enable AI risk lights or LLM-assisted debate:
1. Open **Settings -> AI Models**;
2. Choose either:
   - **100% Free Local**: Select **Ollama Local ($0)**;
   - **Cloud Providers**: Select **DeepSeek**, **OpenAI**, **Gemini**, **Qwen**, or **OpenRouter**, enter your API key, and click **Test Connection**.
3. API keys are encrypted locally via OS key protection (Windows DPAPI / PrismVault) and never echoed in plaintext.

---

## Step 5: Customize Capital & Risk Limits

PrismQuant follows open-source user sovereignty: conservative defaults are provided as starting points, and **all capital, leverage, and order limits are fully under your control**:
- **US / Crypto Live Capital Cap**: Defaults to `$100`; adjust freely under **Settings -> Execution & Risk** or **Perps Risk & Alpha-X**.
- **US Daily Max Orders**: Defaults to `0` (**Unlimited**); enter any positive integer only if you want a custom daily cap.
- **Prediction Max Stake per Bet**: Defaults to `$50` (with automatic odds-parity scaling on high-priced contracts); adjustable in Settings or the Live Arm modal.
- **Kelly Fraction**: Defaults to `0.25x` (Quarter-Kelly), customizable from `0.01x` to `1.00x`.

---

## Step 6: Initialize Security Vault (PrismVault) & 2FA (Before Live Trading)

Paper trading requires no Vault setup. Before storing live trading API keys or private keys:
1. Open **Settings -> Security Vault & MFA**;
2. Set your **Master Password (>=10 alphanumeric chars)**, **2 Security Questions**, scan the **offline Authenticator QR code**, and save your **`.pqkey`** recovery file offline;
3. Never upload `.pqkey` to cloud drives or public repos. When sealed or when `KILL` is pressed, decrypted keys are immediately zeroed in RAM.

---

## Step 7: Moving Safely from Paper to Live (4-Step Checklist)

1. **Least-Privilege API Keys**: Enable **Read + Trade only**, disable **Withdrawals & Transfers**, and bind your local IP whitelist.
2. **Read the Live Trading Manual**: Scroll through the mandatory **Live Trading Manual** inside the Arm Live modal and confirm.
3. **Verify Caps & 2FA**: Double-check your capital/stake limits, enter your 6-digit Authenticator code, and type the confirmation phrase.
4. **Keep `KILL` Within Reach**: Click red `KILL` (or run `prismquant kill`) anytime to halt all live execution instantly.

---

## Step 8: Frequently Asked Questions (FAQ)

- **Q1: PowerShell says `prismquant` is not recognized.**  
  Run `.\.venv\Scripts\python.exe -m pip install --no-deps -e .`, add `.venv\Scripts` to your User `Path`, and open a **new** PowerShell window—or click **"Win .venv"** in **CLI & Live Manual** to copy an absolute-path command.
- **Q2: Why is the engine flat / standing by?**  
  Risk gates protect your capital whenever Net Edge is below threshold, during the 5-minute US open warmup window, or during a Hawkes loss-streak cooldown. Check the topbar status or notification bell for the exact reason.
- **Q3: Schwab quotes or orders stopped working after 7 days.**  
  Schwab refresh tokens expire every 7 days. Re-authorize in 30 seconds via **Settings -> Venues & Guides -> Charles Schwab** or `prismquant connect`.
- **Q4: How do I reset paper trading balances?**  
  Stop the paper engine and run `prismquant reset-paper` for US Equities (auto-archives your old ledger first), or click **Reset** in the Prediction Markets bar.
- **Q5: How do I mute floating toast popups?**  
  Click the top-right notification bell and toggle **Popups On** to **Muted** (events are still recorded quietly in the bell history).

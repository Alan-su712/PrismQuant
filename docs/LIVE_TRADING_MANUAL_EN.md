# PrismQuant · Lumen OS 1.5 Live Trading Manual & Risk Disclosure

> **Open-Source Disclaimer & Risk Notice**: PrismQuant (powered by **Lumen OS 1.5**) is a local-first, self-hosted open-source quantitative research and trading operating system. All capital caps, leverage ceilings, and position sizing parameters are configured and owned solely by the operator. The engine strictly executes deterministic mathematical models (Pure-Math CTA × Alpha-X FSM) according to your settings and **cannot eliminate the risk of capital loss caused by price gaps, flash wicks, liquidity vacuums, exchange outages, API throttling, or out-of-sample model decay**. Only risk capital you can afford to lose, and always progress from sustained paper soaking to small live pilots.

---

## 1. Core Pre-Live Principles & Hard Safety Gates (v0.35.0)

1. **Soak First, Pass Gates, Then Scale Gradually (M3 Go-Live Gate)**:
   - Every venue and strategy defaults to **Paper Mode**—the system never silently routes live orders.
   - Before deploying real capital, run continuous forward paper testing for **30–90 days** and run the CLI readiness gates:
     - `pquant soak status` — Inspect paper soak duration, peak-to-trough drawdown, fill logs, and drift checks;
     - `pquant go-live check` — Verify Crypto venue (Binance / Bybit / OKX) API permissions, risk caps, reconciliation health, kill-switch drills, and soak evidence (see [`GO_LIVE_RUNBOOK.md`](GO_LIVE_RUNBOOK.md) for the step-by-step M3 runbook);
     - `pquant validate-paper` — Check the 90-calendar-day / 60-trading-day US equities paper validation gate.
   - Conservative factory defaults (`$100` cap for US/Crypto, `$50` per-order cap for Prediction Markets) can be freely adjusted in Settings or the Live Unlock modal; always verify real fills, fees, and ledger reconciliation with small size first.
2. **Least-Privilege API Keys (Disable Withdrawals)**:
   - When creating Binance / Bybit / OKX API keys, enable **Read + Spot/Futures Trading ONLY**. **Never enable Withdrawals or Universal Transfers**, and bind your local outbound IP whitelist. PrismQuant checks key permissions before unlock and blocks high-risk credentials (venues where withdrawal permissions cannot be verified remotely stay locked out of live mode).
3. **PrismVault Zero-Trust Encryption & 2FA**:
   - All live API keys and private keys are encrypted locally via `PrismVault` (inner `scrypt(N=16384, r=8, p=1)` + `AES-256-GCM`, outer Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256` + `AES-256-GCM`), guarded by TOTP 2FA and a tamper-evident HMAC audit chain.
   - Choose timed auto-seal or local permanent unseal under **Settings → Security Vault & MFA**. Back up your `.pqkey` recovery file offline—never commit it to git or upload it to cloud drives.
4. **Physical LLM Isolation & Millisecond `KILL` Switch**:
   - LLMs (Ollama / DeepSeek / OpenAI / Gemini) and MCP AI clients are **physically walled off from live order execution** and serve strictly as read-only research reviewers.
   - Clicking the top-bar red **`KILL`** button (or running `pquant kill`) freezes all new entries in milliseconds, reverts to Paper Mode, and zeroizes decrypted in-memory keys (while preserving emergency exit/stop paths). `TradingRunner` performs a final-layer pre-dispatch `KILL_SWITCH` re-check backed by an independent `<= 1s` kill monitor (with post-clean backoff), while crypto perp venues retry cancelling resting open-entry orders until terminal while **strictly preserving `reduceOnly` protective stops**.
5. **Global Hard Leverage Ceiling (v0.35.0)**:
   - Crypto perpetuals enforce a hard global ceiling of **`<= 30x`** (default standard cap `20x`; permanently capped at `30x` even when `allow_high_leverage_sandbox=True`, with legacy higher tiers permanently blocked);
   - TradFi US equities are capped at **`<= 10x`** during regular sessions and **`<= 3x`** during off-hours;
   - Any fixed-leverage configuration **`>= 5x`** triggers a mandatory high-leverage risk confirmation modal.

---

## 2. Market-Specific Live Guidelines

### 1. US Equities (Charles Schwab / IBKR / Alpaca / Tradier)
- **Default Core Strategy (`pure_math_cta`)**: Deterministic multi-asset CTA (Ledoit-Wolf covariance shrinkage + QP allocation + volatility targeting) with **zero hard local-LLM dependency**; defensive Treasury legs (such as `SHY`) are exempt from single-stock 2% caps during risk-off rotation.
- **Schwab 7-Day OAuth Renewal**: Charles Schwab refresh tokens expire every 7 days. Renew via **Settings → Venues & Guides → Re-authorize Schwab** or `pquant connect`, then verify read-only quotes with `pquant smoke`.
- **Opening Stabilization, Leverage Caps & Settlement**: Intraday strategies enforce a `09:30–09:35 ET` opening stabilization window and post-stop cooldown; TradFi leverage is hard-capped at `<= 10x` (`<= 3x` off-hours); configure capital caps in line with your margin/cash buying power and T+1 settlement rules.
- **v0.35.0 US Equities Ledger & Intent Hardening (`LiveBroker` / `TradingRunner` / `TradingTerminalService`)**:
  - `fsync` write-ahead order intents (`PREPARED` / `SUBMITTING` / `UNKNOWN`) with native `client_order_id` propagation across Alpaca / IBKR / Tradier (and local write-ahead + reconciliation for Schwab);
  - Immediate in-memory + on-disk lock on ledger `_save()` `OSError` to prevent unrecorded duplicate dispatches;
  - `sync()` never upgrades `WORKING`/unknown orders to terminal after 15s, enforces monotonic `_mutation_seq` + `_inflight_intent_ids` concurrency guards, settles strictly on confirmed `filled` quantities (blocking `CANCELED, filled=0` ghost washouts), preserves a 30s grace window from `fill_detected_at`, and **exempts protective `SELL` exits from `BUY`-induced symbol blocks**.

### 2. Crypto Perpetual Futures (Binance / Bybit / OKX Live-Hardened; 7-Venue Safety Protocol)
- **Core Engine (Pure-Math CTA × Alpha-X v3)**: Runs `low_friction_mtf_1h_v3_derivs` by default (`1h/4h/1d` soft multi-horizon synthesis + 12h rebalance throttling + geo-resilient Bybit V5 / OKX V5 real Funding Rate & Open Interest failover + choppy-market entry gate).
- **Isolated Margin, Hard Leverage Cap & Winner Pyramiding**:
  - Enforces **`ISOLATED` margin** per position with a hard **`<= 30x`** global leverage ceiling (`<= 20x` standard default; `>= 5x` fixed-leverage risk modal), liquidation-distance checks, equity-risk-based sizing, and server-side ATR hard stops;
  - Risk-free winner pyramiding activates only after breakeven lock inside the `[+1.80R, partial_tp)` corridor and dynamically recalculates the combined liquidation price and stop. High leverage still carries extreme wick and slippage liquidation risk.
- **Fee & Funding Discipline**: Prefers `Maker Post-Only (0.02%)` execution to reduce round-trip drag while accounting for 8-hour directional funding carry and crowding guards.
- **v0.35.0 7-Venue Perp Hardening (Binance / Bybit / OKX / Bitget / GateIO / KuCoin / Hyperliquid)**:
  - Real open-order listing (including paginated Bybit queries) and retry-until-terminal `KILL_SWITCH` open-entry cancellation **strictly preserving `reduceOnly` protective stops**;
  - Deterministic `client_order_id` write-ahead + timeout reconciliation (including native `client_order_id` propagation for Bitget / GateIO / KuCoin, `-5022` `_R1` suffix tracking, and **never treating `NOT_FOUND` as terminal non-fill proof**); Binance baseline-delta capped rollback;
  - `live_reconcile` unhealthy-status safe degradation, OKX `ct_val` base-coin conversion, `alt_perps` `"quantity"` field parity, Bitget `reduce_position()` + isolated margin, `pending_reconcile` placeholder isolation, and `alpha_x_state_lock` fail-closed timeout.
  - **Private User-Stream & REST Reconciliation Boundary**: Optional read-only Binance private WS streams and periodic REST position reconciliation match positions strictly by `(symbol, positionSide)` to detect drift—they **never place silent catch-up orders** (only Binance / Bybit / OKX are Tier-A live-unlocked; see [`DATA_SOURCES.md`](DATA_SOURCES.md)).

### 3. Polymarket Prediction Markets (Route A · CLOB L2 + EIP-712)
- **Falsification-Driven Slow-Market Focus**: Avoids negative-expectancy 5-minute spot-vs-Polymarket arbitrage in favor of Deribit options surface pricing, zero-fee slow-event LP market making, and depth-verified multi-leg arbitrage.
- **Intraday Risk Controls**: Enforces real CLOB ask-depth checks, mid-market EV stop-outs (`AUTO_MID_EV_CUT`), and losing-streak cooldowns. Requires manual acknowledgment, Vault/2FA unlock, and explicit per-order caps before live routing.

---

## 3. Independent Trading Terminal — 4-Layer Live Safety Gate

Manual trading inside **Trading Terminal** starts locked in **Paper Mode**. Starting in v0.35.0, manual US equity live orders are routed through the shared `LiveBroker` write-ahead ledger so automated and manual state never diverge. Submitting any **Live** order requires passing all four gates:
1. **Kill-Switch Check**: Global `KILL_SWITCH` must be clear;
2. **PrismVault Check**: Vault must be initialized and currently unsealed;
3. **Single-Order Notional Cap**: Order value must stay within your configured live single-order limit;
4. **Exact-Ticker Confirmation**: Operator must manually type the exact symbol (e.g., `BTCUSDT` / `NVDA`) in the confirmation modal before dispatch.

---

## 4. Pre-Live Launch Checklist

- [ ] **Host & Network Stability**: OS sleep disabled, outbound/per-domain proxy latency stable, `pquant health` green.
- [ ] **Paper Soak & Gates Passed**: Continuous paper forward run completed with `pquant soak status` and `pquant go-live check` clean.
- [ ] **Vault & Offline Backup Ready**: `PrismVault` initialized, TOTP verified, `.pqkey` stored offline, HMAC audit chain intact.
- [ ] **API Permissions & OAuth Verified**: Crypto APIs restricted to Trade-only with IP whitelist; Schwab OAuth valid and `pquant smoke` passing.
- [ ] **Risk Caps Reviewed**: Verified per-venue capital ceilings, max leverage, per-trade risk %, and daily drawdown circuit breakers.
- [ ] **Emergency Drill Ready**: Familiar with top-bar `KILL`, `pquant kill`, and manual flattening inside native broker/exchange apps.

---

## 5. Incident Response Procedure (SOP)

1. **Immediate Halt**: Click red **`KILL`** in the top bar or run `pquant kill` (and `pquant service stop` if needed) to freeze all automated entries and zeroize in-memory keys.
2. **Native Venue Reconciliation**: Log directly into the official Schwab / IBKR / Binance / Bybit / OKX client to inspect live positions, conditional stops, and open orders; flatten manually if warranted.
3. **Root-Cause Forensics**: Inspect `.runtime/quant_system/logs/`, `pquant service logs`, and `pquant vault --action status` to diagnose network drops, API limits, expired OAuth tokens, or position drift.
4. **2FA Recovery**: Once resolved, clear the halt via the UI **Resume** modal or `pquant resume --totp <6-digit-code>`. **The system always resumes into safe Paper Mode** until you explicitly re-arm live trading.

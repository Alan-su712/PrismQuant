# PrismQuant Live Trading Manual & Risk Disclosure

> **Open-Source Disclaimer & Risk Notice**: PrismQuant is a self-hosted, local open-source quantitative terminal. Capital allocation, leverage, and position sizing are determined solely by you. The engine strictly executes mathematical models under your configured parameters and cannot eliminate losses caused by market gaps, liquidity droughts, exchange outages, API rate limits, or model decay. Only trade capital you can afford to risk, and start small when onboarding any new venue or strategy.

---

## 1. Core Pre-Live Principles

1. **User-Controlled Caps & Gradual Ramp-Up**:
   - Conservative reference defaults are provided (`$100` for US/Crypto, `$50` per bet for Prediction Markets) and can be customized anytime in Settings or the Arm Live modal.
   - Start with small test sizing on any new venue or strategy to verify real fills, slippage, fees, and ledger reconciliation before scaling up.
2. **Least-Privilege API Keys (Disable Withdrawals)**:
   - When binding Binance, Bybit, or OKX keys, grant **Read + Trade only**, disable **Withdrawals / Internal Transfers**, and restrict to your IP whitelist. The terminal automatically checks and flags withdrawal permissions.
3. **PrismVault Local Encryption & 2FA**:
   - All live API secrets and private keys are encrypted locally via `PrismVault` (AES-256-GCM / Windows DPAPI) with Authenticator MFA protection. Back up `.pqkey` offline and never commit or upload it to cloud storage.
4. **Instant `KILL` Emergency Stop**:
   - Clicking topbar `KILL` (or running `prismquant kill`) immediately halts all new auto-entries, reverts to Paper Mode, and wipes decrypted keys from RAM.

---

## 2. Market-Specific Operational Notes

### 1. US Equities (Charles Schwab / IBKR)
- **7-Day Schwab OAuth Renewal**: Schwab refresh tokens expire every 7 days. Renew via **Settings -> Venues & Guides -> Re-Authorize Schwab** or CLI `prismquant connect` / `schwab auth`, then verify with `prismquant smoke`.
- **Intraday Pulse Guardrails**: `intraday_pulse` includes a `09:30–09:35 ET` opening observation window and a 15-minute post-stop cooldown. Daily max orders default to **Unlimited (`max_orders_per_day = 0`)**; set a positive integer in Settings only if you want a custom cap.
- **Account Margin & Settlement Rules**: Size positions according to your own margin/cash buying power and T+1 settlement rules. PrismQuant no longer imposes the obsolete `$25,000` PDT restriction.

### 2. Crypto Perpetuals (Binance / Bybit / OKX)
- **Isolated Margin & Liquidation Buffer**: Enforces `ISOLATED` margin by default with liquidation-distance checks, equity-risk position sizing, and tight stop corridors at higher leverage. Leverage is customizable within exchange limits—always account for wick slippage and liquidation risk at high leverage.
- **Fees & Funding Rates**: Prioritizes `Maker Post-Only (0.02%)` to reduce round-trip drag; monitor 8-hour perpetual funding rates on held positions.

### 3. Polymarket Prediction Markets (CLOB L2 + EIP-712)
- **Readiness Telemetry & User Autonomy**: Displays live out-of-sample expiry settlements, Model vs Market Brier Score, and CLOB L2 depth for your evaluation. Once you acknowledge this manual and complete Vault/2FA + key setup, you may arm live execution with your chosen per-bet stake cap.
- **Intraday Risk Guardrails**: Enforces CLOB L2 depth verification, multi-tier anti-blowup stop-loss (`AUTO_HARD_TAIL_SL`, `AUTO_MID_EV_CUT`, `AUTO_LATE_REVERSAL_GUARD`, `AUTO_PROFIT_PROTECT`), odds-parity sizing, 4-Judge breadth filtering, and Hawkes loss-streak cooldown.

---

## 3. Pre-Launch Checklist

- **Stable Host Environment**: Local machine stays awake with stable network/proxy latency and `prismquant health` passing.
- **Vault & Recovery Backup**: `PrismVault` initialized, Authenticator working, and `.pqkey` safely stored offline.
- **Valid Credentials & Scopes**: Crypto API scopes audited (no withdrawal rights); Schwab OAuth valid and `prismquant smoke` passing.
- **Capital & Risk Caps Verified**: Per-venue capital caps, leverage, and stop parameters match your personal risk tolerance.
- **Emergency Drill**: You know how to trigger `KILL` and how to manually flatten positions inside the native broker/exchange app.

---

## 4. Incident Response SOP

1. Click topbar `KILL` or run `prismquant kill` to freeze auto-entries and seal in-memory keys.
2. Log in to your official broker or exchange client to inspect live positions/open orders and close manually if needed.
3. Inspect `.runtime/quant_system/logs/` and the tamper-evident security audit chain to identify the root cause.
4. Once resolved, unlock via the **Resume** modal or `prismquant resume` with MFA (system resumes safely in Paper Mode by default).

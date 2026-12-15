# Market Data Sources & Venue Feeds Guide

> **English** | [简体中文](DATA_SOURCES_ZH.md) | [Back to README](../README.md)
>
> **Applies to**: PrismQuant `v0.31.5` (`runtime_config.py`, `dashboard/kline_service.py`, `prism_core/realtime/mtm_service.py`, `broker/schwab_oauth.py`, `research_os/data_warehouse.py`, `venues/factory.py`)

---

## 1. Architecture Overview: Multi-Market, Zero-Key-First, Geo-Resilient Data Layer

PrismQuant is engineered so that researchers can run Lumen OS, multi-timeframe charting, and paper engines immediately with **zero paid data subscriptions or API keys**, then progressively upgrade to broker OAuth2 feeds, direct exchange WebSockets, or commercial K-line APIs without rewriting strategy code.

Three core engineering invariants govern every data feed:

1. **Platform-First Official Provenance & Mixed-Source Purging**: When official broker or primary exchange credentials/endpoints are available, PrismQuant strictly prioritizes native official feeds—US 4 brokers (`Schwab` / `IBKR` / `Alpaca` / `Tradier`) first for both intraday and daily bars (Yahoo Finance strictly as fallback, automatically purging stale `yahoo_*` rows), and primary Crypto exchanges (`Binance fapi` / `Bybit V5` / `OKX V5`) first (automatically purging stale `binance_vision_rich` rows) to prevent mixed-source drift.
2. **Strict Causal Alignment (Zero Look-Ahead)**: Historical derivatives fields (Funding Rate, Open Interest), macro indicators (`^VIX`, `^TNX`), and SEC filings are strictly forward-filled from timestamps `<= bar_t`. Future timestamps never overwrite past bars.
3. **Read-Only MTM Isolation & Geo-Resilient Fallback**: Real-time 1-second mark-to-market feeds (`CryptoRealtimeFeed` and `TradFiRealtimeFeed`) compute valuation snapshots strictly in read-only memory and never contend for trading engine ledger locks. When regional HTTP `451` blocks or missing broker keys occur, charting, `omni_scanner` (automatic TLS-hardened failover from Binance HTTP `451` to OKX), and warehouse sync automatically fail over along verified read-only fallback chains (`kline_fallback_enabled = True`).

---

## 2. US Equities, Options & Macro Feeds (TradFi)

### 2.1 Charles Schwab (Primary US Equity & Options Venue)

- **Official OAuth2 Callback**: `https://127.0.0.1` (`CALLBACK_URL` in `quant_system/broker/schwab_oauth.py`).
- **One-Click Authorization**:
  - **CLI**: Run `pquant connect` to launch browser OAuth2 authorization, or `pquant smoke` to run a read-only `SPY` quote verification.
  - **Web Dashboard**: Open **Settings -> Broker / Schwab OAuth**, enter App Key (`SCHWAB_CLIENT_ID`) & App Secret (`SCHWAB_CLIENT_SECRET`), start a 10-minute in-memory OAuth session (`begin_web_oauth_session`), paste the redirected `https://127.0.0.1/?code=...` URL (`complete_web_oauth_session`), and automatically verify connectivity against Schwab's `SPY` daily price history endpoint.
  - Credentials and tokens are encrypted at rest on the local host (`schwab-oauth.dpapi` on Windows / `SovereignVault` when enrolled).
- **7-Day Refresh Token Health Monitoring**:
  - `get_token_health()` computes the remaining lifetime of Schwab's 7-day OAuth2 Refresh Token purely locally (zero outbound requests).
  - When remaining lifetime drops to **`< 24 hours`** (`status = "expiring_soon"`, `needs_reauth = true`) or expires (`status = "expired"`), PrismQuant automatically surfaces a re-authorization banner in the Web Dashboard header and elevates the **Risk Center L1 Gate** to warning status.
- **L1 NBBO ~1s Mark-to-Market (`TradFiRealtimeFeed`)**:
  - Polls active holdings and the core watch pool (default `poll_interval_sec = 1.5s`) via Schwab's single-call batch `quotes()` endpoint, capturing `last`, `bid`, `ask`, `prev_close`, `net_change`, and `change_pct`.
- **5x23 Extended-Hours Support**:
  - Controlled via `runtime_config.us_session_mode`: `"23h"` (default — pre-market, regular, after-hours, and overnight sessions), `"extended"`, or `"regular"`.
- **Built-In US Core Indices & 12 Sector ETF Heatmap (`mtm_service.py`)**:
  - **3 Major Indices**:
    - NASDAQ Composite: `$COMPX` (Yahoo alias `^IXIC`, ETF proxy `QQQ`)
    - S&P 500 Index: `$SPX` (Yahoo alias `^GSPC`, ETF proxy `SPY`)
    - Dow Jones Industrial: `$DJI` (Yahoo alias `^DJI`, ETF proxy `DIA`)
  - **12 Sector ETFs**: `XLK` (Technology), `SMH` (Semiconductors), `XLF` (Financials), `XLV` (Health Care), `XLY` (Cons. Discret.), `XLC` (Comm. Services), `XLI` (Industrials), `XLE` (Energy), `XLP` (Cons. Staples), `XLU` (Utilities), `XLB` (Materials), `XLRE` (Real Estate).
- **OPRA / Schwab Options Chain, IV & Local GEX Cache**:
  - Read-only real-time option chain collection via `pquant collect-options --symbols SPY QQQ NVDA --strikes 24` and deep-ITM LEAPS scanning via `pquant scan-leaps`.
  - `quant_system/options/pricing.py` and `quant_system/research_os/tradfi_alt_factors.py` expose Black-Scholes IV, probability-cone metrics, and local OPRA GEX / SEC cache overlays without heavy external dependencies.

### 2.2 IBKR, Alpaca & Tradier Positioning and Limits

| Venue ID | Default Endpoint | Auth / Env Vars | Role & Current Scope |
| :--- | :--- | :--- | :--- |
| `ibkr` | `https://127.0.0.1:5000/v1/api` | Local Client Portal Gateway + optional `IBKR_ACCOUNT_ID` (`ibkr_verify_ssl=False` default for local self-signed cert) | Institutional-grade US equity/options routing via local IBKR Gateway. Requires active local Gateway session; no keyless public quotes. |
| `alpaca` | `https://paper-api.alpaca.markets` | `ALPACA_API_KEY`, `ALPACA_API_SECRET` | Zero-commission REST US equity broker connector. **Client-level integration only** in v0.31.5 (paper/quotes/adapter ready; not yet hardened for unattended live production). |
| `tradier` | `https://sandbox.tradier.com` | `TRADIER_ACCESS_TOKEN`, optional `TRADIER_ACCOUNT_ID` | Native REST US equity & options broker connector. **Client-level integration only** in v0.31.5. |

### 2.3 Zero-Key Fallback: Yahoo Finance + BVC Microstructure Approximation

When no TradFi broker key is configured (or when `tradfi_kline_source = "yahoo"` / fallback triggers—while any configured `Schwab` / `IBKR` / `Alpaca` / `Tradier` official intraday & daily feed takes priority and auto-purges stale `yahoo_*` slices):

- **Dual-Host Fault Tolerance**: Rotates across `query1.finance.yahoo.com` and `query2.finance.yahoo.com` (`/v8/finance/chart/{symbol}`).
- **Extended-Hours Coverage & `30m`/`4h` Support**: Automatically passes `includePrePost=true` for intraday bars (`1m`, `5m`, `15m`, `30m`, `1h`) whenever `us_session_mode != "regular"`, and deterministically resamples Yahoo `60m` bars into **`4h`** TradFi candles. `TradFiRealtimeFeed` polls symbols in rolling batches of 16 (`public_us_live`) so large watchlists (48–200 symbols) never starve.
- **Lumen OS BVC / CLV Order-Flow Enrichment (`data_warehouse.py`)**: Because free equity OHLCV feeds omit raw trade aggressor flags, PrismQuant's warehouse applies causal **Lopez de Prado Bulk Volume Classification (BVC)** over high-frequency sub-bars (rolling 20-bar causal volatility scale, Normal CDF buy-probability split clamped to `[0.06, 0.94]`, plus CLV fallback where needed) to populate `tbv`, `tbqv`, and `taker_ls_ratio`, while causally aligning `^VIX` and `^TNX` macro series.

### 2.4 Commercial & Custom TradFi K-Line Sources (`tradfi_kline_source`)

`UserRuntimeConfig.tradfi_kline_source` supports:

`auto` | `schwab` | `ibkr` | `alpaca` | `tradier` | `yahoo` | `twelvedata` | `polygon` | `custom`

- Supported TradFi intervals: `1m`, `5m`, `15m`, **`30m`**, `1h`, **`4h`** (including Yahoo `60m -> 4h` resampling), `1d`, `1w`, `1mo`.
- For `twelvedata`, `polygon`, or authenticated `custom` endpoints, store your API key in the encrypted secret store under `kline_tradfi_api_key` or export `PRISMQUANT_TRADFI_KLINE_KEY`.

### 2.5 Alternative Public Data: SEC EDGAR (Zero-Key, Fair Access Compliant)

- `quant_system/altdata/sec_8k_reader.py` fetches official SEC Form 8-K filings directly from `www.sec.gov` and `data.sec.gov`, filtering for material items (`2.02` Results of Operations, `7.01` Reg FD, `8.01` Other Events, `1.01` Material Agreements, `5.02` Officer/Director Changes, `2.06` Impairments, `4.02` Non-Reliance on Financial Statements).
- CLI entry points: `pquant scan-8k --symbols SPY NVDA GOOGL` (optional `--deepseek` for structured risk-light extraction) and `pquant h19-watchlist --source live` (PIT SEC fundamentals).
- **Mandatory SEC Fair Access Policy Compliance**:
  - Set `SEC_USER_AGENT="YourName your.email@domain.com"` in your environment or place the string in `.sec-user-agent` at the repository root.
  - Built-in process-wide rate limiter (`throttle_sec_request()`) enforces `>= 120 ms` between requests (`<= 8.3 req/s`), staying strictly below SEC's `10 req/s` ceiling.

---

## 3. Cryptocurrency Spot & Perpetual Feeds (24/7)

### 3.1 Primary Exchanges First & Geo-Resilient Mirrors (`Binance fapi` / `Bybit V5` / `OKX V5` / `data-api.binance.vision`)

- **Primary Exchanges First (v0.31.5)**: Warehouse sync prioritizes primary perpetual exchanges (`Binance fapi`, `Bybit V5`, `OKX V5`) whenever reachable and automatically purges legacy `binance_vision_rich` mixed-source rows upon switching back to primary official feeds.
- **Geo-Resilient Failover**: When regional HTTP `451` restrictions block `fapi.binance.com` / `api.binance.com`, `omni_scanner` automatically fails over to **OKX** over a TLS-hardened path, while public charting and read-only fallback can leverage Binance's global mirror (`https://data-api.binance.vision/api/v3/klines` and `/api/v3/aggTrades`).
- Returns full **12-field rich order-flow candles** (`t`, `o`, `h`, `l`, `c`, `v`, quote volume `qv`, trade count `n`, taker buy base volume `tbv`, taker buy quote volume `tbqv`) and tick-level `aggTrades` (with true `is_buyer_maker` aggressor flags for Lumen OS Footprint & Value Area Migration).
- **Boundary**: `data-api.binance.vision` is **strictly read-only public market data**; it never handles order execution or private account streams.

### 3.2 Real-Time WebSocket Feeds (`ws_stream.py` & `dual_ws_feed.py`)

PrismQuant ships a zero-dependency TLS WebSocket client with full-jitter exponential backoff (`compute_reconnect_backoff`) and clock-skew-calibrated latency tracking:

| Module | Venue / Endpoint | Native Streams Subscribed | Purpose |
| :--- | :--- | :--- | :--- |
| `prism_core/realtime/ws_stream.py` | **Binance Futures** (`wss://fstream.binance.com/stream`) | `@markPrice@1s`, `@depth5@500ms`, `@miniTicker` | 1-second mark-to-market valuation, live top-5 depth spread, and real-time candle merge |
| `prism_core/realtime/ws_stream.py` | **Bybit Linear** (`wss://stream.bybit.com/v5/public/linear`, fallback `stream.bytick.com`) | `tickers.{SYM}`, `publicTrade.{SYM}` | 24/7 linear perpetual ticks and real-time trade flow |
| `prism_core/realtime/ws_stream.py` | **OKX Swap** (`wss://ws.okx.com:8443/ws/v5/public`, fallback `wsmy.okx.com`) | `mark-price`, `tickers`, `trades` | 24/7 USDT-SWAP mark price and trade stream |
| `prediction/dual_ws_feed.py` | **Binance Combined Stream** | `@bookTicker`, `@aggTrade` | 250ms impulse price & Order Flow Imbalance (OFI) paired with Polymarket CLOB WS |
| `prism_core/realtime/binance_user_stream.py` | **Binance Private User Stream** | ListenKey account/order updates (opt-in, off by default) | **Read-only** exchange-vs-local position reconciliation; never places orders |

### 3.3 Bybit V5 & OKX V5 Geo-Resilient Funding Rate & Open Interest Backfill

In `quant_system/research_os/data_warehouse.py` (`_enrich_crypto_derivatives_fields()`), historical 8-hour **Funding Rate** and periodic **Open Interest (OI)** are enriched via a strict 3-tier causal fallback chain:

`Binance fapi` (when reachable) `->` `Bybit V5 public linear` `->` `OKX V5 public swap`

Every point is strictly causally forward-filled (`funding_ts <= bar_t`, `oi_ts <= bar_t`), guaranteeing complete derivatives coverage even from jurisdictions where `fapi.binance.com` returns HTTP `451`.

### 3.4 Crypto K-Line Source Routing (`crypto_kline_source`)

`UserRuntimeConfig.crypto_kline_source` supports:

`auto` | `binance_futures` | `binance_vision` | `bybit` | `okx` | `bitget` | `gateio` | `kucoin` | `hyperliquid` | `custom`

- Supported crypto intervals: `1m`, `5m`, `15m`, **`30m`**, `1h`, `4h`, `1d`, `1w`, `1mo`.
- In `auto` mode, if the primary venue futures adapter fails (e.g., HTTP `451`), `kline_service.py` automatically falls back to `data-api.binance.vision` (and `omni_scanner` fails over to OKX via TLS-hardened fallback); for TradFi-mapped crypto perpetual symbols (such as `XAUUSDT` -> `GC=F`, `XAGUSDT` -> `SI=F`, or tokenized stock tickers), it further falls back to Yahoo Finance (`tradfi_perp_mirror`).
- Custom crypto K-line API keys use secret key `kline_crypto_api_key` or environment variable `PRISMQUANT_CRYPTO_KLINE_KEY`.

---

## 4. Complete 11-Venue Summary & Live Readiness Matrix

All 11 configured venues in `VENUE_PRESETS` (`quant_system/runtime_config.py` and `quant_system/venues/factory.py`) and their honest production readiness as of `v0.31.5`:

| # | Venue ID | Market Track | Default Base URL | Keyless Public Quotes | Required Credentials / Env Vars | Live Readiness Level (`v0.31.5`) |
| :---: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | `schwab` | US Equity & Options | *(OAuth2 `api.schwabapi.com`)* | No (falls back to Yahoo) | `SCHWAB_CLIENT_ID`, `SCHWAB_CLIENT_SECRET` + OAuth2 | **Tier A — Primary TradFi Live-Capable** (OAuth2 + 7d health watch + live gate) |
| 2 | `ibkr` | US Equity | `https://127.0.0.1:5000/v1/api` | No (falls back to Yahoo) | Local Client Portal Gateway + optional `IBKR_ACCOUNT_ID` | **Tier B — Local Gateway Integration** (requires active IBKR Gateway) |
| 3 | `alpaca` | US Equity | `https://paper-api.alpaca.markets` | No | `ALPACA_API_KEY`, `ALPACA_API_SECRET` | **Tier C — Client-Level Only** (paper/REST adapter; not live-hardened) |
| 4 | `tradier` | US Equity & Options | `https://sandbox.tradier.com` | No | `TRADIER_ACCESS_TOKEN`, optional `TRADIER_ACCOUNT_ID` | **Tier C — Client-Level Only** (sandbox/REST adapter; not live-hardened) |
| 5 | `binance` | Crypto Spot & USDT-M Perp | `https://api.binance.com` (`fapi` / `data-api.binance.vision`) | Yes | `BINANCE_API_KEY`, `BINANCE_API_SECRET` | **Tier A — Live-Hardened** (adversarially tested + remote API withdrawal-scope audit + server-side stops) |
| 6 | `bybit` | Crypto Spot & Linear Perp | `https://api.bybit.com` | Yes | `BYBIT_API_KEY`, `BYBIT_API_SECRET` (or OAuth) | **Tier A — Live-Hardened** (adversarially tested + remote API withdrawal-scope audit + server-side stops) |
| 7 | `okx` | Crypto Spot & USDT-SWAP | `https://www.okx.com` | Yes | `OKX_API_KEY`, `OKX_API_SECRET`, `OKX_API_PASSPHRASE` | **Tier A — Live-Hardened** (adversarially tested + remote API withdrawal-scope audit + server-side stops) |
| 8 | `bitget` | Crypto Spot & USDT-M Perp | `https://api.bitget.com` | Yes | `BITGET_API_KEY`, `BITGET_API_SECRET`, `BITGET_API_PASSPHRASE` | **Tier C — Paper / Quotes Only (Live Blocked)** (v0.31.5 adds native `client_order_id`, `reduce_position()` & isolated margin, but remote withdrawal-scope audit is unavailable so live unlock stays locked by default) |
| 9 | `gateio` | Crypto Spot & USDT Perp | `https://api.gateio.ws` | Yes | `GATEIO_API_KEY`, `GATEIO_API_SECRET` (v4) | **Tier C — Paper / Quotes Only (Live Disabled)** (v0.31.5 adds native `client_order_id` & open-order/kill cancel parity; exchange-side stop orders not yet wired) |
| 10 | `kucoin` | Crypto Spot & Futures | `https://api.kucoin.com` | Yes | `KUCOIN_API_KEY`, `KUCOIN_API_SECRET`, `KUCOIN_API_PASSPHRASE` | **Tier C — Paper / Quotes Only (Live Disabled)** (v0.31.5 adds native `client_order_id` & open-order/kill cancel parity; exchange-side stop orders not yet wired) |
| 11 | `hyperliquid` | On-Chain Perp DEX | `https://api.hyperliquid.xyz` | Yes | Optional `HYPERLIQUID_WALLET_ADDRESS`, `HYPERLIQUID_PRIVATE_KEY` | **Tier D — Read-Only & Paper** (geo-block-free DEX quotes/account inspection; live execution not armed) |

> **Remember**: All live order execution across every venue is **disabled by default** (`execution_mode = "paper"`). Test any venue with `$0` zero-order read-only probing via `pquant health` or **Settings -> Test Connection**.

---

## 5. Prediction Markets & Options Implied Probability Feeds

### 5.1 Polymarket Gamma + CLOB L2 Real-Time Order Book

Implemented in `quant_system/prediction/polymarket_client.py`:

- **Gamma API (`https://gamma-api.polymarket.com`)**: Keyless scanning of active prediction events (`fetch_active_markets`, `fetch_crypto_updown_markets`) filtered by minimum liquidity (`$2,000`), volume (`$5,000`), and expiry window, with process-level caching for 5m/15m market metadata to prevent rate limiting.
- **CLOB API (`https://clob.polymarket.com`)**: Live L2 depth snapshots (`fetch_clob_book`, concurrent `fetch_clob_books_batch`), midpoint queries, dynamic taker fee inspection (`fetch_clob_fee_rate_bps`), and realistic depth-walking execution simulation (`simulate_clob_fill`).
- **Capital Guardrail**: Live CLOB limit orders enforce a hard single-order ceiling of **`$50.00`** (`PREDICTION_LIVE_SINGLE_ORDER_CAP_USD = 50.0`) and require the optional signing extra (`pip install -e ".[polymarket]"` for `eth-account`).

### 5.2 Deribit Real-Time Options Volatility Surface (Breeden-Litzenberger Calibration)

Implemented in `quant_system/prediction/deribit_options_pricer.py`:

- **Keyless Public Feed**: Connects directly to `https://www.deribit.com/api/v2/public/get_book_summary_by_currency` for `BTC` and `ETH` option chains (60-second in-memory surface cache) to build a no-arbitrage total variance surface $\sigma^2(K, T) \cdot T$.
- **Payoff-Specific Probability Pricing**:
  - **European Digital Threshold Markets** (`above / below $K on date`): Applies the **Breeden-Litzenberger digital call spread** $-\frac{C(K + dK) - C(K - dK)}{2\,dK}$ directly over the interpolated smile, capturing volatility skew $d\sigma/dK \cdot \text{Vega}$ automatically.
  - **American One-Touch Barrier Markets** (`reach / hit / dip to $K by date`): Applies the closed-form GBM reflection principle formula.
- **Causal Q-to-P VRP Calibration**: Computes strictly causal 7-day annualized realized volatility ($RV_{7d}$) from closed Binance 1h bars prior to decision time and scales implied volatility by `vrp_ratio = clamp(RV_7d / IV_ATM, 0.78, 1.02)` to remove institutional crash-put risk-neutral inflation before computing net post-fee edge and quarter-Kelly sizing against live Polymarket CLOB depth.

---

## 6. Network Proxies, Custom K-Line Feeds, Latency Benchmarking & DuckDB Sync

### 6.1 Proxy Resolution & Automatic Loopback Bypass

`quant_system/venues/base.py` (`_resolve_live_proxies`) and `quant_system/broker/schwab_oauth.py` (`_sync_proxy_env_for_httpx`) manage outbound proxy routing cleanly:

1. **Resolution Priority**: `runtime_config.http_proxy_url` > live Windows system proxy registry (reflects proxy toggles immediately without restarting Python) > `HTTP_PROXY` / `HTTPS_PROXY` environment variables.
2. **Automatic Localhost Bypass**: Requests targeting loopback hosts (`127.0.0.1`, `localhost`, `::1`) always bypass proxies (`_is_local_host()` returns direct), and `NO_PROXY` is automatically populated with `localhost,127.0.0.1,::1` so the local Web Dashboard (`127.0.0.1:8770`), IBKR Client Portal Gateway (`127.0.0.1:5000`), and Schwab OAuth callback (`https://127.0.0.1`) never break behind a proxy.
3. **Dead-Proxy Self-Healing**: Local proxy ports that fail an 80 ms TCP liveness check are automatically dropped, and whenever proxy topology changes, existing Keep-Alive HTTP pools are flushed to prevent hung half-open sockets.

### 6.2 Custom HTTP JSON K-Line Endpoints

Set `tradfi_kline_source = "custom"` or `crypto_kline_source = "custom"` along with a URL template (protected by SSRF validation in `validate_custom_kline_url`):

- **Placeholders**: `{symbol}`, `{interval}`, `{limit}` (case-insensitive; if omitted, query parameters `?symbol=...&interval=...&limit=...` are appended automatically).
- **Auto-Detected Payload Formats** (`*_kline_custom_format`): `auto` | `ohlcv_json` (list of dicts) | `binance_array` (OHLCV arrays) | `tv_udf` (TradingView UDF parallel arrays `{t, o, h, l, c, v}`).
- **Authentication Header** (`*_kline_custom_auth_header`): Defaults to `Authorization` (automatically prepends `Bearer ` unless `Bearer `/`Basic `/`Apikey ` is already present), supports any custom HTTP header (e.g. `X-API-Key`), or query-parameter injection via `query:apikey`.

### 6.3 Connectivity Diagnostics & Global 5-Market Latency Benchmark

- **Channel Connectivity Doctor** (compares direct vs. proxy reachability across Binance, Schwab, Yahoo, Bybit, and OKX to diagnose firewalls, HTTP `451`, and stale proxies):
  ```bash
  pquant channel-doctor
  pquant channel-doctor --no-proxy --json
  pquant channel-doctor --proxy http://127.0.0.1:7890 --timeout 3.0
  ```
- **CLI Exchange WS Latency Benchmark (`pquant net bench`)**:
  ```bash
  pquant net bench --venue all --samples 3
  pquant net bench --venue binance --samples 5 --json
  ```
- **Global 5-Market Latency Benchmark (Web Dashboard: `Settings -> Low-Latency & Cloud`, `POST /api/cloud/net-bench`)**:
  Measures TCP P50 RTT and TLS handshake latency across all 5 `ALL_BENCH_VENUES` targets (`quant_system/cloud/net_bench.py`) and outputs co-region AWS deployment guidance:

  | Market Target | Endpoint | Co-Region Deployment Hint |
  | :--- | :--- | :--- |
  | `binance` | `fstream.binance.com:443` | AWS Tokyo (`ap-northeast-1`) — typical 1–4 ms RTT |
  | `bybit` | `stream.bybit.com:443` | AWS Singapore (`ap-southeast-1`) / Tokyo — typical 2–6 ms RTT |
  | `okx` | `ws.okx.com:8443` | AWS Hong Kong / Tokyo — typical 2–6 ms RTT |
  | `schwab` | `api.schwabapi.com:443` | AWS US-East Virginia (`us-east-1`) / NY — typical 3–12 ms RTT |
  | `polymarket` | `clob.polymarket.com:443` | AWS US-East (`us-east-1`) / EU-West — typical 3–10 ms RTT |

### 6.4 One-Click DuckDB Rich Data Warehouse Sync (`pquant data`)

Lumen OS and Pure-Math CTA backtests read from a local **DuckDB rich data warehouse** (`quant_system/research_os/data_warehouse.py`), which in `v0.31.5` maintains `rich_bars`, `warehouse_sync_log`, and **`corporate_actions`** tables alongside an automatic **mixed-source purger** (purging stale `yahoo_*` rows on official broker sync and stale `binance_vision_rich` rows on primary exchange sync; see [`DATA_SPECIFICATION.md`](DATA_SPECIFICATION.md)):

```bash
# Sync real public market bars (Crypto: primary Binance fapi / Bybit V5 / OKX V5 + Funding & OI; TradFi: official broker first, Yahoo fallback + BVC + VIX/TNX)
pquant data sync --market crypto --interval 15m --limit 1000
pquant data sync --market tradfi --interval 15m --limit 1000
pquant data sync --market all --interval 15m --limit 1500

# Sync specific symbols or specify a venue override
pquant data sync --market crypto --symbols BTCUSDT,ETHUSDT,SOLUSDT --interval 1h --limit 2000 --venue bybit

# Zero-key offline demo initialization (writes synthetic offline_deterministic_benchmark; never overwrites real data unless --force)
pquant data init --demo --market all --interval 15m --bars 1200

# Inspect local warehouse coverage & richness
pquant data status --market all
```

In the Web Dashboard, open **Lumen OS Research Workbench** and click **Sync Rich Warehouse** to trigger the same DuckDB synchronization interactively.

---

## Related Documentation

- [Architecture Whitepaper (`ARCHITECTURE.md`)](../ARCHITECTURE.md)
- [AI Agent & MCP Integration (`docs/AGENT_INTEGRATION.md`)](AGENT_INTEGRATION.md)
- [Security & PrismVault (`SECURITY.md`)](../SECURITY.md)
- [Execution Realism (`docs/EXECUTION_REALISM.md`)](EXECUTION_REALISM.md)
- [Disclaimer & Legal Risk Disclosure (`docs/DISCLAIMER.md`)](DISCLAIMER.md)

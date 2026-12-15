# PrismQuant v0.31.5 — Data Specification & PIT Boundaries

> [<- Back to README](../README.md) | **English** · [简体中文](DATA_SPECIFICATION_ZH.md)  
> Related Docs: [Asset & Module Inventory](ASSET_INVENTORY.md) · [Quick Start Guide](QUICK_START.md) · [Historical Data-Layer Acceptance](research/DATA_LAYER_ACCEPTANCE.md) · [Execution Realism](EXECUTION_REALISM.md) · [Claims & Evidence Ledger](CLAIMS.md)

This document specifies the local storage schemas, microstructure richness tiers, Point-in-Time (PIT) anti-lookahead guards, synthetic-data isolation red lines, WAL event indexing, and local-first privacy boundaries enforced in **PrismQuant v0.31.5**.

---

## 1. Local Data Domains Overview

PrismQuant maintains three cleanly separated local data domains—none of which upload user data to any external telemetry service:

| Domain | Default Local Path | Storage Engine | Purpose |
| --- | --- | --- | --- |
| **Research OS Rich Warehouse** | `.runtime/quant_system/research_os/market_warehouse.duckdb` | DuckDB (protected by cross-process `.duckdb.lock` + `RLock`) | Multi-market OHLCV + orderflow + derivatives/macro microstructure bars for Research OS, Factor Lab, HMM & CTA |
| **Historical PIT Research Layer** | `data_clean/pre2025/` (private local) + `holdout/` (sealed) | Parquet + CSV + SEC `companyfacts` guarded by `research/data_layer/guard.py` | Pre-registered H1–H35 institutional audit dataset sealed at `<= 2024-12-31` |
| **Runtime Logs & Event Index** | `.runtime/quant_system/logs/` (`YYYY-MM-DD.jsonl`, `.event_index.sqlite`, `archive/*.jsonl.gz`) | Append-only JSONL + SQLite WAL | Auditable execution/risk event logs, millisecond incremental queries, safe historical compression |

---

## 2. DuckDB Rich Microstructure Warehouse Schema

Defined in `quant_system/research_os/data_warehouse.py` (`DEFAULT_WAREHOUSE_PATH = RUNTIME / "research_os" / "market_warehouse.duckdb"`).

Default built-in universes:

- **Crypto (`CRYPTO_RICH_UNIVERSE`, 12 symbols)**: `BTCUSDT`, `ETHUSDT`, `SOLUSDT`, `BNBUSDT`, `XRPUSDT`, `DOGEUSDT`, `ADAUSDT`, `AVAXUSDT`, `LINKUSDT`, `SUIUSDT`, `LTCUSDT`, `ARBUSDT`
- **TradFi Core (`TRADFI_RICH_UNIVERSE`, 12 symbols)**: `SPY`, `QQQ`, `NVDA`, `AAPL`, `MSFT`, `AMZN`, `META`, `TSLA`, `AMD`, `AVGO`, `GLD`, `TLT` (extendable to `TRADFI_BROAD_50_UNIVERSE`)

### Table 1: `rich_bars`

Primary key: `PRIMARY KEY (market, symbol, interval, ts)`

| Column | DuckDB Type | Default | Semantics (Crypto vs. US Equities) |
| --- | --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | — | Market namespace (`crypto`, `tradfi`) |
| `symbol` | `VARCHAR NOT NULL` | — | Uppercase instrument symbol (`BTCUSDT`, `SPY`, etc.) |
| `interval` | `VARCHAR NOT NULL` | — | Bar timeframe (`1m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d`; TradFi `4h` supports Yahoo `60m` resampling) |
| `ts` | `BIGINT NOT NULL` | — | Bar start Unix epoch timestamp in seconds (UTC) |
| `o` | `DOUBLE NOT NULL` | — | Open price |
| `h` | `DOUBLE NOT NULL` | — | High price |
| `l` | `DOUBLE NOT NULL` | — | Low price |
| `c` | `DOUBLE NOT NULL` | — | Close price |
| `v` | `DOUBLE NOT NULL` | — | Base volume |
| `qv` | `DOUBLE` | `0.0` | Quote / dollar volume (`v * c` for TradFi) |
| `trades` | `BIGINT` | `0` | Exchange trade count (Crypto native) or sub-bar pulse proxy (TradFi BVC) |
| `tbv` | `DOUBLE` | `0.0` | Taker buy base volume (Crypto native exchange field; TradFi BVC mathematical estimate) |
| `tbqv` | `DOUBLE` | `0.0` | Taker buy quote volume (Crypto native exchange field; TradFi `tbv * c` estimate) |
| `oi` | `DOUBLE` | `0.0` | Crypto: Open Interest contracts; TradFi: strictly causal forward-aligned `^VIX` implied volatility |
| `oi_usd` | `DOUBLE` | `0.0` | Crypto: Open Interest in USD; TradFi: `^VIX * qv / 100.0` volatility-weighted turnover proxy |
| `funding_rate` | `DOUBLE` | `0.0` | Crypto: perpetual funding rate; TradFi: strictly causal daily-scaled 10Y Treasury rate `(^TNX / 100) / 252` |
| `taker_ls_ratio` | `DOUBLE` | `1.0` | Active buy/sell volume ratio (`tbv / max(sell_v, eps)`) |
| `source` | `VARCHAR` | `''` | Provenance label (e.g., exchange feed id, BVC source, or `offline_deterministic_benchmark`) |

### Table 2: `warehouse_sync_log`

Primary key: `PRIMARY KEY (market, symbol, interval)`

| Column | DuckDB Type | Description |
| --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | Market namespace (`crypto`, `tradfi`) |
| `symbol` | `VARCHAR NOT NULL` | Instrument symbol |
| `interval` | `VARCHAR NOT NULL` | Bar timeframe |
| `bar_count` | `BIGINT NOT NULL` | Total stored bars for this `(market, symbol, interval)` slice |
| `min_ts` | `BIGINT NOT NULL` | Earliest stored bar Unix timestamp (UTC seconds) |
| `max_ts` | `BIGINT NOT NULL` | Latest stored bar Unix timestamp (UTC seconds) |
| `richness_level` | `VARCHAR NOT NULL` | Computed richness tier (`L0_EMPTY`, `L1_NAKED_OHLCV`, `L2_REAL_ORDERFLOW`, `L3_FULL_MICROSTRUCTURE`) |
| `source` | `VARCHAR NOT NULL` | Data provenance tag recorded at sync time |
| `synced_utc` | `VARCHAR NOT NULL` | ISO-8601 UTC timestamp of last upsert |

### Table 3: `corporate_actions` (v0.31.5)

Primary key: `PRIMARY KEY (market, symbol, effective_ts)`

| Column | DuckDB Type | Default | Description |
| --- | --- | --- | --- |
| `market` | `VARCHAR NOT NULL` | — | Market namespace (`tradfi`, `crypto`) |
| `symbol` | `VARCHAR NOT NULL` | — | Uppercase instrument symbol |
| `effective_ts` | `BIGINT NOT NULL` | — | Effective Unix epoch timestamp in seconds (UTC) |
| `action_type` | `VARCHAR NOT NULL` | — | Corporate action type (e.g., split / reverse-split) |
| `split_ratio` | `DOUBLE` | `1.0` | Detected or recorded split ratio |
| `prev_close` | `DOUBLE` | `0.0` | Prior bar close before effective timestamp |
| `open_price` | `DOUBLE` | `0.0` | Opening price at effective timestamp |
| `volume_ratio` | `DOUBLE` | `1.0` | Observed volume ratio across boundary |
| `auto_detected` | `BOOLEAN` | `TRUE` | Whether flagged automatically during ingestion |
| `note` | `VARCHAR` | `''` | Audit note |
| `detected_utc` | `VARCHAR` | `''` | ISO-8601 UTC detection timestamp |

### Platform-First Official Provenance & Mixed-Source Purger (v0.31.5)

- **US Equities**: Official broker feeds (`Schwab` / `IBKR` / `Alpaca` / `Tradier`) are prioritized for both intraday and daily bars, with Yahoo Finance strictly as fallback. When official broker bars are written for a `(market, symbol, interval)` slice, the mixed-source purger automatically removes stale `yahoo_*` rows so adjusted/unadjusted feeds never mix.
- **Crypto**: Primary exchange feeds (`Binance fapi` / `Bybit V5` / `OKX V5`) take priority over public mirrors; switching to official primary feeds automatically purges stale `binance_vision_rich` rows. `omni_scanner` automatically fails over from Binance HTTP `451` to OKX over a TLS-hardened path.

---

## 3. Data Richness Tiers (L0–L3) & Market Approximation Disclosure

`assess_data_richness()` (`quant_system/research_os/data_warehouse.py`) grades every loaded series before factor evaluation, HMM fitting, or backtesting:

| Richness Tier | Quantitative Coverage Gate | Recommended Min Depth | Enforcement / Warning |
| --- | --- | --- | --- |
| **`L0_EMPTY`** | `n == 0` | — | Blocks analysis; prompts warehouse sync or demo init |
| **`L1_NAKED_OHLCV`** | `tbv` coverage `< 70%` or `trades` coverage `< 70%` | `1,200` (`tradfi 15m`) / `1,500` (`5m/15m/1h`) / `500` (other) | Flags `is_naked_k = true`; warns against running microstructure orderflow strategies on naked OHLCV |
| **`L2_REAL_ORDERFLOW`** | `tbv` coverage `>= 70%` AND `trades` coverage `>= 70%` (without `oi` / `funding_rate`) | Same as above | Eligible for orderflow features; lacks derivatives/macro context |
| **`L3_FULL_MICROSTRUCTURE`** | Meets `L2` AND (`oi` coverage `>= 10%` OR `funding_rate` coverage `>= 10%`) | Same as above | Full microstructure + derivatives/macro feature suite unlocked |

### Transparent Market-by-Market Data Provenance

1. **Crypto Markets (True Native L3 Orderflow + Derivatives)**:
   - Paginated historical ingestion directly preserves native exchange 12-field klines: exact trade-aggregated quote volume (`qv`), exact trade count (`trades`), exact taker buy base volume (`tbv`), and exact taker buy quote volume (`tbqv`).
   - Enriched via strictly causal alignment (`ts_deriv <= ts_bar`) with historical Open Interest (`oi`, `oi_usd`), perpetual funding rates (`funding_rate`), and taker long/short ratios (`taker_ls_ratio`), including geo-resilient failover across Binance, Bybit, and OKX.

2. **US Equities (`5m` / `15m` — Transparent BVC / CLV Mathematical Approximation)**:
   - Public retail US equity kline feeds do not provide exchange-tagged trade-by-trade aggressor flags. PrismQuant **never mislabels approximated US equity orderflow as tick-level exchange fills** and explicitly discloses the mathematical proxy in code (`orderflow_features.py`) and UI:
   - **Warehouse Sub-Bar BVC (`_bvc_classify_subbars`)**: High-frequency sub-bars (Schwab `1m` or Yahoo `5m`) are split using strictly causal Lopez de Prado **Bulk Volume Classification (BVC)** with a trailing 20-sub-bar volatility scale and normal CDF (`buy_prob` clamped to `[0.06, 0.94]`), aggregated into target bars, and causally enriched with `^VIX` and `^TNX`.
   - **Feature-Level CLV Fallback (`orderflow_features.py`)**: When input bars lack `tbv`, active buy ratio falls back to `0.6 * CLV + 0.4 * body_direction` where `CLV = clip((c - l) / (h - l), 0.05, 0.95)`, explicitly tagged `mode = "bvc_ohlcv"` (*statistical OHLCV structure approximation, not real tick-by-tick trades*).

---

## 4. Point-in-Time (PIT) Guards, Historical Cutoff & Anti-Lookahead Boundaries

### 4.1 Dynamic Universe PIT Retention, Overfitting Metrics & Portfolio Math (v0.31.5)

In `quant_system/strategy/dynamic_universe.py`, `quant_system/research_os/overfit_metrics.py`, and `quant_system/research_os/cta_engine.py`:

- Candidate selection and lookback ranking operate strictly on prefix-closed windows up to `t` with explicit held-position retention rules (`resolve_active_dynamic_universe`), preventing survivorship leakage.
- Bailey & Lopez de Prado Deflated Sharpe Ratio (`compute_deflated_sharpe_ratio`) normalizes both observed Sharpe and trial dispersion strictly by `sqrt(eff_ppy)` for consistent frequency scaling, paired with **Newey-West HAC** autocorrelation-robust standard errors and neighborhood stability (`score_parameter_plateau`) across all backtests and Research OS runs.
- `cta_engine.py` implements **GP-2013 exact closed-form dynamic rebalancing** (`w_aim = 1 / (1 + phi * a)`), **Man AHL (2015)** bell-curve trend response, **mark-to-market drift turnover** accounting, and **bankruptcy halt** protection.

### 4.2 Historical Sample Ceiling Guard (`<= 2024-12-31`) & Sealed `holdout/`

In `quant_system/data/pit_guard.py`:

- Hard ceiling constant: `SAMPLE_END = date(2024, 12, 31)`.
- **Uniform Date Normalization & Anti-Tamper Cache Invalidation (v0.31.5)**: `_normalize_date()` normalizes `datetime`, `pd.Timestamp`, `date`, and `.date()`-bearing objects uniformly before ceiling comparisons; `_file_identity()` keys the validation cache on `(mtime_ns, size, ino, streaming SHA-256)` for both single files and recursive globs so mid-run overwrites or forged mtimes immediately invalidate cached approvals.
- **Fail-Closed Exception (`OutOfRange`)**: If any Parquet file (`ensure_parquet_max`, `ensure_glob_max`), CSV event table (`ensure_csv_dates`), price bundle (`ensure_price_dataset`), or SEC `companyfacts` JSON (`assert_payload_dates` checking both `end` and `filed`) contains a date strictly greater than `2024-12-31`, loaders **raise `OutOfRange` immediately**—they never silently drop post-ceiling rows and continue.
- **Sealed Holdout Isolation**: `reject_holdout(path)` refuses any path inside `holdout/` by default so out-of-sample 2025+ data cannot be touched inadvertently during research iteration.
- **Public vs. Private Historical Boundary**: Raw historical PIT US equities/options archives (`data_clean/pre2025/`) are excluded from the public repository due to third-party redistribution licenses; all 35 pre-registered hypotheses (`0/35` survived), 7,977 trial logs (`research/trials.csv`), and full field-level coverage audits ([`docs/research/DATA_LAYER_ACCEPTANCE.md`](research/DATA_LAYER_ACCEPTANCE.md)) are published openly.

### 4.3 Hard-Locked 80% IS / 20% OOS Split & Strictly Causal HMM

- **80% / 20% Temporal Split**: `split_in_out_sample(bars, oos_ratio=0.20)` (`data_warehouse.py`), `run_two_stage_simulation()` (`two_stage_sim.py`), and `cta_engine.py` hard-lock the leading 80% of bars for in-sample fitting and reserve the trailing 20% strictly for blind out-of-sample (OOS) evaluation.
- **Strictly Causal 4-State HMM**: `fit_hmm_regimes(..., train_end=oos_split, causal_only=True)` (`hmm_regime.py`) enforces **market-calendar alignment** and **in-sample-only (IS-only) regime anchor selection**, fits Baum-Welch parameters exclusively on observations `<= train_end`, then infers state posteriors across the series using forward-only filtering `_forward_filter_causal`, computing $P(S_t \mid X_{1:t})$ without backward smoothing or full-sequence Viterbi decoding. Future-perturbation invariance is regression-tested in `tests/quant_system/test_cta_backtest_hardening.py`.

---

## 5. Synthetic Demo Data Isolation Red Line

When running `pquant data init --demo` (`quant_system/research_os/onboarding.py`) or offline benchmark fallbacks (`generate_correlated_universe_benchmark`):

1. **Mandatory Provenance Tag**: Every generated bar is explicitly stamped `source = "offline_deterministic_benchmark"`.
2. **Real-Data Protection**: `init_demo_warehouse()` inspects existing sources per `(market, symbol, interval)` and **skips any slice that already holds real market data** unless `--force` is explicitly provided. Prior demo rows for the same slice are purged before reseeding so demo runs remain deterministic.
3. **Hard Promotion & Live-Routing Block**:
   - `research_os/service.py` surfaces `is_synthetic_fallback: true` to all API/UI consumers;
   - `quant_system/backtest/runner.py`, `quant_system/research_os/ai_central_dispatcher.py`, and `evidence_ledger.py` automatically block synthetic datasets from champion promotion or live strategy proposals;
   - Live brokers independently verify real-feed provenance and reject offline, fallback, or synthetic quotes.

---

## 6. Local Event Logs, SQLite WAL Index & Safe Log Archival

Defined in `quant_system/engine/event_index.py` (100% Python standard library, zero external database daemon):

- **Immutable Daily JSONL Compatibility**: Execution, risk gate, and audit events continue appending to `.runtime/quant_system/logs/YYYY-MM-DD.jsonl` with 100% backward compatibility with the tamper-evident hash chain.
- **SQLite WAL Incremental Offset Index (`.event_index.sqlite`)**:
  - Opens with `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA temp_store=MEMORY;`.
  - Tracks per-file read watermarks in `sync_state(file_name, byte_offset, mtime_ns)` and indexes parsed rows into `events(id, file_name, line_offset, ts, event_type, symbol, message, raw_json)` with `UNIQUE(file_name, line_offset)` and descending indexes `idx_events_ts` and `idx_events_type_ts`.
  - `sync_incremental(max_files=14)` parses only newly appended bytes across the most recent 14 daily log files, enabling millisecond Risk Center queries even with tens of thousands of historical lines.
- **Oversized Historical Log Rotation (`rotate_oversized_jsonl`)**:
  - Compresses historical `YYYY-MM-DD.jsonl` files exceeding `20 MiB` (`20 * 1024 * 1024` bytes) to `.runtime/quant_system/logs/archive/<YYYY-MM-DD>.jsonl.gz` (gzip level 6) and unlinks the uncompressed source only after compression succeeds.
  - **Active-Day Protection Invariant**: Computes today's filename in US Eastern Time (`ET`) and **strictly skips today's active JSONL file** regardless of size.

---

## 7. Local-First Privacy & Zero-Telemetry Boundary

- **100% Local Storage**: All DuckDB warehouses, paper/live ledgers, PrismVault encrypted containers, HMAC audit chains, event indexes, and runtime configs stay strictly on local disk under `.runtime/` and user-local config directories.
- **Zero Telemetry & Zero Cloud Upload**: PrismQuant includes no analytics beacons, crash-reporting uploaders, or background cloud sync. Outbound network connections occur exclusively when explicitly triggered by the user for market data sync, broker/exchange APIs, SEC/news fetches, optional user-configured LLM endpoints, or manual release/update checks.
- **Pre-Release Sanitization Gate**: `.runtime/`, `data_clean/`, and `holdout/` are excluded from git; `pquant release-audit --json` scans both repository trees and built `.whl` distributions to verify that no proprietary data, secrets, or runtime artifacts leak into published packages.

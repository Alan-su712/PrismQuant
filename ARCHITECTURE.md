# PrismQuant Architecture Whitepaper

> **English** · [简体中文](ARCHITECTURE_ZH.md)
>
> **PrismQuant v0.30.1 · Lumen OS 1.5 · Dual-Domain Physical Isolation · Custom `.py` Strategy Plugins (AST Sandbox) · 6-Layer Risk Command Center · Zero-Bypass 3D Prism Auth · 10-Client Local MCP**

---

## 1. Executive Overview

**PrismQuant (`v0.30.1`, powered by Lumen OS 1.5)** is a **local-first**, **evidence-first** quantitative research and execution operating system built around **Dual-Domain Physical Isolation**. It strictly decouples **Traditional Finance (TradFi: US equities, ETFs, OPRA options, SEC alternative data)**, **Cryptocurrency Derivatives (Crypto: 24/7 spot & USD-M perpetuals)**, and **Prediction Markets (Polymarket Route A)** across data ingestion, ledger state, math kernels, and fail-closed risk gates.

At the product layer, **Lumen OS 1.5** provides the unified research and control plane:
- **Six-step Research Workbench** backed by a local DuckDB L2/L3 rich data warehouse, Point-in-Time (PIT) anti-lookahead guards, a 2×6 12-KPI hero diagnostic matrix, a 4-dimensional causal AST factor lab, a strictly causal 4-state HMM filter, a custom-date accelerated two-stage Fast Backtest (`Stage A vs Stage B` with Reality Gap friction waterfall), and a Shadow-Paper-to-Live Candidate queue;
- **Pure-Math CTA × Alpha-X v3 & Open Custom `.py` Strategy Plugins**: Deterministic portfolio construction (Volatility Targeting, cross-asset correlation cluster damping, turnover buffer) plus native support for user/third-party `.py` strategy plugins (`quant_system/strategy/custom_loader.py`) guarded by mandatory AST security & anti-lookahead audits;
- **Standalone 3×2 6-Layer Risk Command Center** (`risk_overview.py`, `risk_center.js`) and **Independent Multi-Venue Trading Terminal** (Schwab 23H extended-hours quote merging + session-scoped 1-click fast live order behind 4 hard backend gates);
- **Evidence & Falsification Ledger** (`/evidence` & `pquant evidence`), exposing all 35 pre-registered hypotheses (`0/35` survived), 7,977 logged research trials, Deflated Sharpe Ratio (DSR) decay, and pinned Ed25519 signing keys;
- **Android 16 Material You + Classic Dual UI Styles**, **8-language zero-reload Web UI & Lumen OS CLI**, **zero-bypass local admin auth (`scrypt` + anti-tamper seal `AUTH_TAMPER_LOCKED` + 60fps 3D optical prism portal + 5-step onboarding)**, **PrismVault** zero-trust local credential vault, isolated subprocess plugin sandbox (M2), and a native STDIO **MCP Server** supporting **10 local AI coding clients** (strictly read-only by default; LLMs never touch live order routing).

---

## 2. Dual-Domain & Dual-Kernel Architecture

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph UI["Control Plane & Security Boundary (127.0.0.1:8770)"]
        CLI["pquant CLI & 8-Language REPL<br/>(quant_system/__main__.py, quant_system/cli/)"]
        DASH["Modular DashboardServer + Lumen OS Web Console + /evidence<br/>Host/Origin/CSRF/CSP Guard<br/>(dashboard/server.py + status_builder + routes_*)"]
        VAULT["Cross-Platform Secret Vault & PrismVault<br/>Windows DPAPI (AQS1) · POSIX AES-256-GCM (PQS2 / PQV2)<br/>(secrets_store.py, security/sovereign_vault.py)"]
    end

    subgraph RESEARCH["Lumen OS Quantitative Research & Gate Core (quant_system/research_os/)"]
        RO_PIPE["DuckDB Warehouse · 33 Microstructure Features<br/>4D Factor Lab · Stage A/B Sim · Causal 4-State HMM"]
        RO_STAT["Anti-Overfitting & Ledger<br/>overfit_metrics.py (DSR & Plateau)<br/>0/35 Evidence Ledger (evidence_ledger.py)"]
        RO_AI["Read-Only AI Gateway (quant_system/llm/)<br/>News Risk Traffic-Light (Green/Yellow/Red)"]
    end

    subgraph DOMAINS["Dual-Domain Physical Isolation & Execution Engines"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (US Equities / Options / SEC)"]
            T_KERN["Pure-Math CTA × TradFi Strategy Engine<br/>quant_system/research_os/cta_engine.py<br/>quant_system/strategy/ (intraday_pulse · registry · dynamic_universe)"]
            T_DATA["Research & PIT Layer:<br/>quant_system/data/pit_guard.py (<=2024-12-31)<br/>quant_system/backtest/ · options/ · altdata/"]
            T_RISK["TradFi Gate & Live Lock:<br/>quant_system/risk/gate.py (check_order)<br/>check_live_gate (90d/60td, <=$100, 1.0x)"]
            T_VENUE["Venues: Charles Schwab OAuth · IBKR · Alpaca · Tradier"]
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 Spot / USD-M Perps)"]
            C_KERN["Alpha-X Microstructure & Queue Core (quant_system/prism_core/alpha_x/)<br/>crypto_runner.py (Local VPIN/Hawkes Shield) · regime_router.py<br/>queue_sim.py: QueueAwarePerpSimulator & Tiered MMR<br/>pure_math_cta_crypto.py · live_reconcile.py"]
            C_CORE["Realtime & Unified Perps (quant_system/prism_core/ & venues/perps/)<br/>RFC 6455 TLS WS (ws_stream.py) · OmniExchangeAdapter<br/>ConvexityExecutionFSM · FuturesPaperBroker"]
            C_RISK["7-Lock Perpetual Risk Guard:<br/>FuturesRiskGuard (futures_risk_guard.py)<br/>ISOLATED · 3x/10x Sandbox (Opt-in <=125x) · STOP_MARKET · 2.2x Liq Buffer"]
            C_VENUE["Venues: Binance · Bybit V5 · OKX V5 · Perp Registry"]
            C_CORE --> C_KERN --> C_RISK --> C_VENUE
        end
    end

    subgraph RUNTIME["Physical Runtime Ledger Isolation (.runtime/quant_system/)"]
        RT_T[".runtime/quant_system/tradfi/<venue>/"]
        RT_C[".runtime/quant_system/crypto/<venue>/"]
        RT_P[".runtime/quant_system/prediction/ (Polymarket)"]
        KS[".runtime/quant_system/KILL_SWITCH"]
    end

    CLI --> DOMAINS
    DASH --> DOMAINS
    VAULT --> DOMAINS
    MATH --> T_KERN
    MATH --> C_CORE
    TRADFI --> RT_T
    CRYPTO --> RT_C
    KS -.->|"Fail-Closed Circuit Breaker"| T_RISK
    KS -.->|"Fail-Closed Circuit Breaker"| C_RISK
```

### 2.2 ASCII Dual-Track Isolation Blueprint

```text
+---------------------------------------------------------------------------------------------------+
|                     PrismQuant · Lumen OS Control Plane (Loopback 127.0.0.1:8770)                 |
| [pquant CLI / REPL] <-> [DashboardServer: Host/Origin/CSRF/CSP] <-> [PrismVault: AQS1 / PQS2/PQV2]|
+-------------------------------------------------+-------------------------------------------------+
                                                  |
          +---------------------------------------+---------------------------------------+
          |                                                                               |
          v                                                                               v
+---------------------------------------------------+   +---------------------------------------------------+
|          DOMAIN A: TradFi (US Equities/Opt)       |   |          DOMAIN B: Crypto (7x24 Spot/Perps)       |
|---------------------------------------------------|   |---------------------------------------------------|
| Engine: Pure-Math CTA & Research OS (research_os/)  |   | Kernel: PrismPulse-Crypto (prism_core/pulse_kernel|
|  - DuckDB Rich Microstructure & Broker-First Feed   |   |  - ContKukanovStoikovOFI + RollingVPINTracker     |
|  - Causal PitGate(lag>=1) & EDFS Funnel Scheduler   |   |  - HawkesCascadeEstimator + ReflexShield          |
|  - Cross-Sectional + Time-Series CTA + Shrunk QP    |   |  - QueueAwarePerpSimulator (Queue Position Fill)  |
|  - HMM Regime Guard + Hard Stop & Vol-Target Cap    |   |  - PrismPulseOrchestrator (Alpha-X / Carry Budget)|
|  - Custom .py AST Sandbox Plugins (6-Gate Audit)    |   |  - Zero-Dep Pure-Python RFC 6455 TLS 1s WebSocket |
|  - Backed by research/pit_factors/ & options/       |   |  - ConvexityExecutionFSM + FuturesPaperBroker     |
|---------------------------------------------------|   |---------------------------------------------------|
| Risk Guard: quant_system/risk/gate.py             |   | Risk Guard: FuturesRiskGuard (7 Hard Locks)       |
| Live Gate : 90d/60td + <=$100 + Interactive Phrase|   |  ISOLATED | 3x/10x-125x | STOP_MARKET | 2.2x Liq  |
| Venues    : Schwab | IBKR | Alpaca | Tradier      |   | Venues    : Binance | Bybit V5 | OKX V5           |
| Storage   : .runtime/quant_system/tradfi/<venue>/ |   | Storage   : .runtime/quant_system/crypto/<venue>/ |
+---------------------------------------------------+   +---------------------------------------------------+
          ^                                                                               ^
          +---------------------------------------+---------------------------------------+
                                                  |
+---------------------------------------------------------------------------------------------------+
|                      Lumen OS Research Workbench & Overfit Metrics (research_os/)                              |
|  [Research OS] DuckDB Rich Warehouse · 33 Microstructure Features · 4D Factor Lab · Two-Stage Sim    |
|                Causal 4-State HMM · Pure-Math CTA · Shadow Bridge · DSR & Plateau (overfit_metrics) |
|  [Overlays]    Pure-Math RMT Drift, Local OPRA GEX & SEC 8-K, Cascade Guard (lab_risk_overlay.py)    |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. Deep-Dive: Core Research, Execution & Queue Simulation Pillars

### 3.1 Pure-Math CTA, PIT Guards & Overfit Metrics (`quant_system/research_os/` & `data/pit_guard.py`)

1. **Strictly Causal Point-in-Time Guardrails (`quant_system/data/pit_guard.py`)**:
   - Physically locks historical DuckDB/Parquet/CSV loaders at `<= 2024-12-31` and blocks any access under sealed `holdout/`, throwing `OutOfRange` fail-closed.
2. **80% IS / 20% OOS Split & Causal 4-State HMM (`research_os/hmm_regime.py`)**:
   - Hard-splits 80% in-sample / 20% out-of-sample data with forward-only causal HMM filtering $P(S_t \mid X_{1:t})$ (zero Viterbi backward leakage).
3. **Deflated Sharpe Ratio & Parameter Plateau (`research_os/overfit_metrics.py`)**:
   - Penalizes multi-trial testing bias (`compute_deflated_sharpe_ratio`) and measures neighborhood robustness across `[-20%, ..., +20%]` parameter slices (`score_parameter_plateau`).

### 3.2 Alpha-X Microstructure & Queue-Aware Execution (`quant_system/prism_core/`)

1. **Queue-Position-Aware Simulator (`alpha_x/queue_sim.py`)**:
   - Tracks `queue_ahead_usd` per `RestingMakerOrder`; passive fills only occur after aggressive volume crosses `limit_price` and drains queue ahead, applying explicit `adverse_selection_bps` penalties alongside tiered isolated liquidation pricing (`compute_tiered_isolated_liq_price`). *(Honest boundary: documented in [`docs/EXECUTION_REALISM.md`](docs/EXECUTION_REALISM.md) and [`docs/CLAIMS.md`](docs/CLAIMS.md); CTA backtests are not yet wired to tick-level queue fills.)*
2. **Pure-Math Microstructure Reflex Shield (`alpha_x/crypto_runner.py`)**:
   - Computes rolling VPIN toxicity bucket imbalance, Hawkes cascade intensity, and spread widening safety offsets in-process (`_LocalPulseShield`), automatically widening Maker limit offsets during toxic flow or wide spreads.
3. **Zero-Dependency RFC 6455 TLS WebSocket (`realtime/ws_stream.py`) & Unified Perps (`venues/perps/`)**:
   - Pure Python stdlib (`socket` + `ssl` + `struct`) framing, Ping/Pong keepalive, and server clock calibration across Binance / Bybit V5 / OKX V5 adapters unified under `quant_system/venues/perps/`.
4. **Alpha-X v3 Multi-Horizon Convexity Execution (`prism_core/alpha_x/`)**:
   - Default `low_friction_mtf_1h_v3_derivs` (`1h/4h/1d` soft multi-horizon synthesis, geo-resilient `binance.vision` + Bybit/OKX real Funding & OI failover, 12h rebalance throttling, Maker `0.02%` entry pricing, server ATR hard stops, and `+1.80R` post-breakeven winner pyramiding).

---

## 4. Strategy Risk Overlays & Ruin Audits

Read-only mathematical risk valves (`quant_system/strategy/lab_risk_overlay.py`) feed into Pure-Math CTA as fail-safe overlays (pure-math RMT regime drift, genome crisis valve, local OPRA GEX / SEC 8-K discount, and volatility cascade anti-knife check), paired with Monte Carlo leverage ruin auditing (`quant_system/crypto_derivs/futures_risk_guard.py::run_leverage_ruin_audit`).

---

## 5. Physical Runtime Isolation, Dual-Confirmation & 7-Lock Risk Guardrails

### 5.1 Physical Storage Layout (`quant_system/paths.py`)

All runtime state is isolated under `.runtime/quant_system/` (excluded by `.gitignore` and `.dockerignore`) and physically partitioned by market domain and venue:

```text
.runtime/quant_system/
├── KILL_SWITCH                      # Global fail-closed emergency halt flag (blocks all new entries)
├── user_config.json                 # Atomic runtime configuration (FileLock protected)
├── tradfi/<venue>/                  # TradFi physical isolation (schwab / ibkr / alpaca / tradier)
├── crypto/<venue>/                  # Crypto physical isolation (binance / bybit / okx)
│   ├── scan_<pool_mode>.json        # Universe scan matrix snapshot
│   ├── futures_paper_ledger.json    # Isolated USD-M perpetual paper ledger
│   ├── alpha_x_state.json           # Alpha-X paper FSM state
│   ├── alpha_x_live_state.json      # Alpha-X live FSM state (physically separated from paper)
│   ├── attribution_report.json      # Regime & symbol attribution report
│   └── leverage_stress_audit.json   # Liquidation stress audit
├── prediction/                      # Polymarket Route A isolated ledger & scans
└── paper/ | live/ | logs/ | cache/  # Equity ledgers, JSONL journals, SEC/CBOE caches
```

### 5.2 Opt-In Vault & Live Dual-Confirmation

1. **Opt-in Four-Factor Zero-Trust Vault (`secrets_store.py` & `sovereign_vault.py`)**:
   - Before vault enrollment, local API secrets are still encrypted via Windows DPAPI (`AQS1`) or POSIX `AES-256-GCM` (`PQS2`).
   - Once enrolled, all `LIVE_TRADING_SECRET_KEYS` route exclusively to `SovereignVault` (`sovereign-vault.pqv`), blocking legacy `.dpapi` and environment-variable fallbacks across both CLI and Web surfaces.
2. **CLI Live Gate (`check_live_gate` in `quant_system/__main__.py`)**:
   - Requires passing `validate-paper` (`90` calendar days / `60` US trading days, ledger reconciliation error `< $0.01`), initial cap `<= $100.00` at `1.0x`, non-`paper_only` strategy status, and interactive TTY confirmation phrase.
3. **Web Live Dual-Confirmation (`POST /api/execution-mode`)**:
   - Enforces inactive `KILL_SWITCH`, TOTP step-up MFA (when vault is enabled), explicit risk acknowledgment + manual confirmation phrase (`CONFIRM LIVE`), verified exchange API credentials, `audit_exchange_api_permissions()` withdrawal-scope check, and clamped capital ceilings.

### 5.3 Spot Gate & 7-Lock Perpetual Risk Guard

- **Spot / Equities Fail-Closed Gate (`quant_system/risk/gate.py::check_order`)**: Checks `KILL_SWITCH`, market session rules, conflicting open orders, quote freshness & spread limits, dirty-price divergence (only on `BUY` — protective `SELL` exits are never blocked by stale last prints or LLM red flags), daily order/loss limits, max positions, and limit-price deviation.
- **USD-M Perpetual 7-Lock Guard (`quant_system/crypto_derivs/futures_risk_guard.py::FuturesRiskGuard`)**:
  1. **Lock 0 — Global Halt & Daily Drawdown**: Rejects if `KILL_SWITCH` is active, equity `<= $5`, or intraday drawdown `>= 5.0%`.
  2. **Lock 1 — Isolated Margin (`ISOLATED`)**: Defaults to isolated margin and flags non-isolated account modes explicitly.
  3. **Lock 2 — Tiered Leverage Ceiling**: Recommended `3x`, default sandbox cap `10x` (`<= 3x` on off-hours TradFi perps); higher exchange-compliant leverage (`<= 125x`) requires explicit opt-in and remains bounded by Lock 4.
  4. **Lock 3 — Mandatory Server Hard Stop (`STOP_MARKET`)**: Blocks naked entries lacking a valid stop loss (`>= 0.35%` distance).
  5. **Lock 4 — Liquidation Buffer Auto-Deleverage (`>= 2.2x`)**: Iteratively reduces effective leverage until `liquidation_distance / stop_distance >= 2.2` or rejects.
  6. **Lock 5 — Extreme Funding Bleed Breaker**: Blocks crowded directional entries when 8h funding exceeds `±0.15%`.
  7. **Lock 6 — Fractional Kelly & Margin Buffer**: Scales per-trade risk (`0.25%–3.0%` equity) within `95%` available margin safety buffer and exchange minimum notional (`$5`).

### 5.4 `KILL_SWITCH` Emergency Halt (Exit-Preserving & Non-Destructive)

Triggered via CLI (`pquant kill` / `pquant vault --action seal`), batch script (`scripts/windows/emergency_kill.bat`), or Web modal (`POST /api/kill`):
- Immediately blocks all new `BUY` and naked short entries while **always preserving protective `SELL` / `reduceOnly` stop exits**.
- Atomically downgrades `execution_mode` to `"paper"` with `live_auto_trade_enabled = False`.
- If `SovereignVault` is active, zeroizes the in-memory DEK `bytearray` in place, shreds persisted session tokens, and persists `emergency_locked = True`.
- **Non-destructive brute-force lockout (`VAULT_BRUTE_FORCE_LOCKED`)**: `>= 6` consecutive failures trigger a `3600s` cooldown and `CRITICAL` audit entry requiring the 160-bit `.pqkey` offline recovery key + TOTP, **never auto-deleting user vault files**.

---

## 6. Zero-Trust Security Vault, Offline MFA, Supply Chain & Audit Chain

Built under `quant_system/security/`:
1. **Three-Slot `AES-256-GCM` Vault (`sovereign_vault.py`)**: Double-envelope `PQV2` (`AQS1`/`PQS2` outer + `scrypt` + `AES-256-GCM` inner wrapping the 32B DEK across Master Password, NFKC Security Q&A, and 160-bit Base32 `.pqkey` recovery slots), supporting RAM-only (`ttl <= 0`), timed hardware-bound sessions, or opt-in permanent unseal.
2. **Offline RFC 6238 TOTP & Pure-Python ISO/IEC 18004 QR-SVG (`totp_qr.py`)**: Generates local inline SVG QR codes with zero external network calls and tracks persistent `(step, code)` replay prevention.
3. **API Withdrawal-Scope Audit & Order Velocity Breaker (`api_scope_auditor.py`)**: Blocks Binance/Bybit/OKX live activation (`403 API_SCOPE_BLOCKED`) whenever withdrawal/transfer scopes are detected; enforces 60-second velocity (`<= 8` orders) and `3.0%` price-deviation breakers.
4. **Keyed `HMAC-SHA256` Audit Chain, Ed25519 Release Signing & Host Sentinel (`audit_chain.py`, `release_manifest.py`, `host_sentinel.py`)**:
   - `TamperEvidentAuditChain` (`schema_version: 2`) chains `SHA-256` `entry_hash` + host-keyed `HMAC-SHA256` `entry_hmac` + watermark verification to detect truncation, deletion, or v1 downgrade.
   - Pure-Python RFC 8032 **Ed25519** release manifest verification against pinned public keys in `quant_system/security/release_keys.json` (`pquant verify-release`).
   - `HostSecuritySentinel` performs local plaintext leak scans, TLSv1.2+ & TOFU certificate pinning checks (`tls_cert_pins.json`), and permission audits.

---

## 7. Clean Modular Engineering & Zero-Build Frontend Architecture

Enforced in CI via AST structural contracts (`scripts/check_module_contracts.py` — 0 layer-inversion violations) and read-only frontend audits (`scripts/frontend_audit.py`):

1. **Unified Crypto Protocol Primitive (`quant_system/venues/crypto_protocol.py`)**: Consolidates HMAC-SHA256 signing, process-level clock-drift calibration, and idempotent `GET` failover (strictly prohibiting blind cross-node replay on `POST`/`DELETE`) across Binance, Bybit V5, and OKX V5.
2. **Domain Settings Service & CLI Subpackage (`settings_service.py`, `quant_system/cli/`)**: Keeps configuration snapshots, URL validation, and redacted persistence strictly independent of CLI/Web UI layers.
3. **Modular Dashboard & Zero-Build Offline Frontend (`quant_system/dashboard/`)**:
   - Backend split cleanly across `server.py`, `auth.py`, `status_builder.py`, `risk_overview.py`, `routes_security.py`, `routes_trading_settings.py`, `routes_prediction_lab.py`, `routes_research_os.py`, `routes_agent_harness.py`, and `routes_trading_terminal.py`, plus the standalone read-only `/evidence` & `/api/evidence/ledger` endpoints, pre-compressed `gzip` / `ETag` `304`, `?v=<mtime_hash>` cache busting, unified SSE (`/api/stream/events`), and SQLite WAL incremental audit indexing (`engine/event_index.py`).
   - Frontend uses **zero npm build toolchain and zero third-party CDNs**: semantic `index.html`, dual-style (`Android 16 Material You` + `Classic Aurora Glass`) `styles.css`, 8-language `i18n.js` + `locales/{de,es,fr,ja,ko}.json` (**1,044 DOM i18n keys, 0 undefined**), `kline_chart.js`, `research_os.js`, `trading_terminal.js`, `risk_center.js`, `app_core.js`, `settings_extras.js`, `app_panels.js`, and `onboarding.js` (9 deterministic modules), served through strict `STATIC_ASSET_MAP` whitelisting and `Content-Security-Policy`.

---

## 8. `v0.12.0` – `v0.30.1` Generational Architecture Upgrades

1. **A+B+C Codebase Slimming & Governance**: Audited and slimmed the legacy 180k-LOC repository by removing dead paths and redundant wrappers, tightening strict layer boundaries to **198 governed Python modules, 649 module-level edges, 0 contract violations** (`scripts/check_module_contracts.py`).
2. **Open Custom / Third-Party `.py` Strategy Plugin Engine (`quant_system/strategy/custom_loader.py`)**:
   - Users drop `.py` files into `runtime/user_strategies/`, upload/paste via Settings → Strategies & Universe, or run `strategy import <file.py>` in the CLI (`pquant console`).
   - **Mandatory AST Dual Audit (Fail-Closed)**: Static AST verification blocks dangerous system/network/IO imports & builtins (`os`, `subprocess`, `socket`, `requests`, `eval`, `exec`, `open`, dunder sandbox escapes) and rejects lookahead patterns (`.shift(-k)`, `.bfill()`, `fillna(method='bfill')`) with line-level diagnostics. Outputs are normalized to `[0, 1]` and default to `paper_only` behind all 6 hard risk layers.
3. **Zero-Bypass Local Admin Auth & 3D Optical Prism Portal (`dashboard/auth.py`, `onboarding.js`)**:
   - Optional local login protection (`scrypt` salted hash + `HttpOnly` cookies + 5-attempt lockout) reinforced by `.pq_admin_seal.json` anti-tamper sealing (`AUTH_TAMPER_LOCKED` if `dashboard_auth.json` is deleted on disk).
   - Recovery supports **Authenticator 6-digit TOTP online password reset** (`POST /api/auth/reset-totp`) or irreversible **Factory Reset** (`POST /api/auth/factory-reset` requiring `RESET-PRISMQUANT`, triggering `KILL` and zeroizing all local secrets/vaults/configs).
   - Paired with a zero-dependency 60fps pure-Canvas 3D optical glass prism login & 5-step onboarding portal plus the built-in Quant Beginner Handbook (`docs/QUANT_BEGINNER_GUIDE.md`).
4. **Lumen OS 1.5 — Irregular Dynamic Unfair LLM Scheduling (`EDFS: Event-Driven Falsification Scheduler`)**:
   - Implemented in `quant_system/research_os/edfs/` + `configs/scheduler_policy.yaml` (`SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED`), strictly disabling static-history idle polling (`allow_idle_polling: false`).
   - Reverse-biased 4-stage early-stop funnel: `L0` AST/parameter gate & `L1` `1.5×`-fee fast screen run at **0 LLM tokens**; **85% of frontier LLM compute** is concentrated solely on Top 5% survivors for delisted-inclusive PIT recomputation, `2×` slippage shock, cross-market blind testing, and global DSR gating.
   - Enforces append-only unbiased effective-`N` accounting (`L0=0.0`, `L1+=1.0`, adaptive mutation `1.5×` penalty), 4 hard circuit breakers (`50` daily L1+ cap, `max_mutation_depth=2`, `5M` token cap, `3` consecutive errors), and `2025+` holdout air-gap isolation (`HoldoutAirGapError`).
5. **Crypto Alpha-X Phase 0–2, Prediction 3-Pillar & Project Razor Performance Layer**:
   - Crypto Alpha-X adds frozen CTA versioning (`alpha_x_cta_v3_frozen_202612`), per-symbol real funding intervals (`1h/2h/4h/8h`), Paper-vs-Backtest drift audit (`paper_drift_audit.py`), delisted-inclusive PIT archive & split multipliers (`crypto_pit_universe.py`), zero-order Spot-Perp Carry shadow ledger (`carry_shadow_ledger.py`), permanent removal of `40×` leverage (`<=30×` cap + `>=5×` risk confirmation modal), and TradingView Lightweight Charts K-line rendering.
   - Prediction Markets adopt a 3-pillar mathematical stack: combinatorial/monotonicity arbitrage (`combinatorial_arb.py`), Deribit volatility surface implied probability alignment (`deribit_options_pricer.py`), and CLOB 5-layer live gates with paired Brier statistical significance (`clob_live_executor.py`).
   - **Project Razor** delivers HTTP/1.1 Keep-Alive, pre-compressed `_load_index_html_cached` (**`1.70 ms` warm HTML, 16.6× speedup**), `immutable` fingerprinted assets, cross-second `/api/status` `304`, `@lru_cache` NYSE holidays, file-mtime journal caches, `document.hidden` tab throttling, hidden-domain DOM pruning, and 0ms/10ms Stale-While-Revalidate crypto pool switching.
6. **Lumen OS 1.5 Interactive CLI & 13-Client Local MCP Hub**:
   - `quant_system/cli/` and top-level `pquant` achieve full parity with `perp [scan|alpha-x|drift|carry|pit|audit]`, `predict [scan|arb|deribit|gates|ledger]`, `scheduler [status|tick|reset]`, `survival [status|observe|clear]`, `risk`, `cta`, `strategy`, `agent`, `book`, `fast-backtest`, `auth`, `academy`, and 5-step `wizard`.
   - Native one-click MCP setup expanded to **13 local LLM clients** (adding **ZCode**, **Hermes**, and **OpenClaw**).

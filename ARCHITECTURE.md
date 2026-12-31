# PrismQuant Architecture Whitepaper

## One research report, three views

Open the lab in the desktop or web research workspace. In the console, run `lab` to list available reports or `lab us 1 1` for the first comparison. Replace `us` with `crypto` or `prediction` to switch markets. Local reports are optional. The public ledger and backtesting tools work without them.

```mermaid
flowchart TB
  A["Historical prices and filings"] --> B["Lumen OS 2.0 · Point-in-time checks"]
  B --> C["Factor research and backtests"]
  C --> D["Paper trading and fill review"]
  E["US equities · Crypto · Prediction markets"] --> F["Local research reports"]
  F --> G["Digest and arithmetic checks"]
  G --> H["Desktop"]
  G --> I["Local web dashboard"]
  G --> J["CLI lab"]
  K["User authorization and risk checks"] --> L["Trading gateway"]
```

The following component notes describe earlier designs. See the changelog for current availability.

## 1. Executive Overview

**PrismQuant (`v0.41.0`, powered by Lumen OS 2.0)** is a **local-first**, **evidence-first** quantitative research and execution operating system built around **Dual-Domain Physical Isolation**. It strictly decouples **Traditional Finance (TradFi: US equities, ETFs, OPRA options, SEC alternative data)**, **Cryptocurrency Derivatives (Crypto: 24/7 spot & USD-M perpetuals)**, and **Prediction Markets (Polymarket Route A + Binance Prediction SAPI)** across data ingestion, ledger state, math kernels, and fail-closed risk gates.

At the product layer, **Lumen OS 2.0** spans both a **native Windows 11 desktop flagship workstation (Public Preview)** and a **zero-build offline Web & CLI control plane**:
- **Windows 11 Native Desktop Client (`v0.41.0 Preview`, `desktop-win/PrismQuantDesktop/`)**: Built natively on **.NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI** (`95` source files / `49,753` LOC / `14` embedded assets (13 official venue PNG logos) + 7 external locale packs, zero web-shell). Ships PerMonitorV2 4K vector rendering, calibrated dark/light Win11 Acrylic & Mica backdrops, acrylic-adapted TradingView Lightweight Charts v5, **Lumen OS 2.0 exclusives** (Tri-Market Resonance Mission Control Wall, live-context Copilot Drawer, Spotlight Command & Order Preview, pure-PCM Trading Floor Audio Radar, Monte Carlo Empirical Block Bootstrap Stress Lab), 17-section Settings Studio with Scoped Patch saving, **12 authentic official venue PNG logos**, Schwab 7-day OAuth2 token countdown, dynamic 2026 flagship LLM presets, Windows native `.py` strategy file picker, 69 Developer Control Center parameters, persistent Notification Center, 5-step Onboarding Wizard, and Inno Setup 6 self-contained Windows Setup `.exe` distribution;
- **AlphaForge (CADS), Research Integrity Audits & Zero-Trust P0 Cleanup (`quant_system/research_os/`, `quant_system/prediction/`, `quant_system/broker/`, `quant_system/security/`)**: Added strictly causal 2D panel factor algebra (`panel_alpha_algebra.py`), factor autopsy & deterministic repair (`autopsy_synthesizer.py`), Purged WF / CPCV PBO / DSR+HLZ gates (`purged_validation.py`), per-fold retraining with incremental factor-value audit and negative-contribution pruning (`nested_validation.py`), real historical ablation & cross-generation experiments with published negative results (`research/alpha_ablation_20261222.*`, `research/generation_value_20261222.*`), Deribit barrier pricing corrections, a 40-case zero-trust P0/P1 regression suite, embedded Python 3.12.8 Windows all-in-one packaging (`bundle_embedded_engine.ps1`), a Rust companion engine (`rust/prismquant-engine/`), and a rebuilt 8-language desktop translation runtime (real-time text hooks + 331 supplementary translations).
- **Institutional Desktop Backend & Shadow Approval (`dashboard/routes_institutional.py`, `research_os/shadow_paper_bridge.py`, `trading_terminal/service.py`)**: Exposes 6 institutional endpoints (`/api/risk/portfolio-analytics` zero-synthetic ledger exposure, `/api/reconcile/{status,run}`, `/api/options/chain` real OPRA Greeks/skew, `/api/crypto/carry-overview`, `/api/copilot/chat`) plus CSRF-protected `POST /api/research/shadow/decide-candidate` human approval gates (never bypassing 6-layer hard risk);
- **Prediction Market Phase 9 Full-Stack Rebuild (`quant_system/prediction/`)**: Zero-trust CLOB live execution (`$50` hard cap, EIP-712 maker/tick/fee validation, PrismVault-only key isolation), Deribit BGK one-touch option surface pricing, Barrier L2 Top-5 tick recorder, v2 ledger accounting for authentic taker fees/gas/early-exit slippage, Cross-Coin High-Beta Hard Lock, combinatorial arb locked-profit verification, and Binance Prediction WAL tamper protection;
- **Six-Step Research OS, Top-Journal Math Kernels & EDFS Air-Gap Sandbox**: Backed by platform-first official data sources (**5 US brokers**: Schwab / IBKR / Alpaca / Tradier / Moomoo OpenD + **7 Crypto exchanges**), local DuckDB L2/L3 warehouse, PIT guards, CSCV/PBO, HRP, GP-2013 & Man AHL 2015 kernels, 14 pre-registered hypotheses, Route A/B (Delta-Neutral Carry, SEC Form 4/8-K, Almgren-Chriss × AS-OFI Execution Alpha), and OS-level Windows AppContainer/Job Object & POSIX zero-pickle EDFS sandbox;
- **Dual-Track Execution Parity & Zero-Trust Local Security**: `meta_carry_4h` 6-slot long/short parity (`eff_n ≈ 6`) alongside directional `3`-slot / recovery `1`-slot hard caps, `allweather_hrp_dual_mom` native `12`-slot preservation, `<= 30x` global leverage ceiling, `PrismVault` (scrypt + AES-256-GCM + TOTP + HMAC audit chain), `pre_auth_token`/`csrf_token` separation, 8-language Web UI (`9` pure-LF JS modules totaling `1,510,146 B`, `1,124` DOM i18n keys) + `42`-subcommand CLI + `13`-client native STDIO MCP Server (strictly read-only; LLMs never touch live order routing).

---

## 2. Dual-Domain & Dual-Kernel Architecture

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph CLIENTS["Client Presentation Tier — Lumen OS 2.0 (Local-First Loopback)"]
        direction LR
        WIN["PrismQuant Desktop (v0.41.0 Preview)<br/>.NET 10 · Avalonia 11 · Skia 120fps Acrylic<br/>Mission Wall · Copilot · Spotlight · 17 Settings"]:::desktop
        DASH["Lumen OS 2.0 Web Console<br/>9 LF JS Modules (1.50 MB) · 8 Languages · /evidence"]:::ctrl
        CLI["pquant CLI (42 Commands)<br/>8-Language Interactive REPL"]:::ctrl
        MCP["Native STDIO MCP Server<br/>13 Local AI Clients · Zero Order Privilege"]:::ctrl
    end

    subgraph GATEWAY["Local API Gateway & Zero-Trust Control Plane (127.0.0.1:8770)"]
        direction LR
        API["Modular HTTP / SSE / WS Server<br/>pre_auth_token · csrf_token · Scoped Patch"]:::ctrl
        INST["Institutional Desktop APIs (routes_institutional.py)<br/>Actual-Ledger Risk · Reconcile · OPRA Chain · Carry · Copilot"]:::research
        VAULT["PrismVault Secret Vault<br/>DPAPI · scrypt · AES-256-GCM · TOTP · HMAC Chain"]:::guard
    end

    subgraph RESEARCH["Lumen OS Research OS & EDFS Air-Gap Sandbox (quant_system/research_os/)"]
        direction LR
        RO_DATA["DuckDB Rich Warehouse<br/>pit_guard · FRED/SEC/OPRA · Shadow-Perp L2"]:::data
        RO_KERN["Institutional Math Kernels<br/>CSCV/PBO · HRP · GP-2013 · Man AHL · Causal HMM"]:::research
        RO_EDFS["EDFS Process Air-Gap Sandbox<br/>permanent_ctx · AppContainer/POSIX · Zero-Pickle"]:::guard
        RO_SHAD["Shadow-to-Live Approval Bridge<br/>decide_live_candidate · Audit Trail · 90d Freeze Guard"]:::guard
    end

    subgraph DOMAINS["Tri-Domain Physical Isolation & Deterministic Execution"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (US Equities / Options)"]
            direction TB
            T_DATA["5 US Brokers First (Yahoo Fallback)<br/>backtest/ · options/ · altdata/"]:::data
            T_KERN["All-Weather HRP (12-Slot) × Pure-Math CTA<br/>5 Core Strategies + Custom .py 6-Gate AST"]:::exec
            T_RISK["risk/gate.py + LiveBroker WAL<br/>_mutation_seq · <=1s Kill Monitor"]:::guard
            T_VENUE["Schwab · IBKR · Alpaca · Tradier · Moomoo"]:::store
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 Perps)"]
            direction TB
            C_CORE["Exchange-First (451->OKX)<br/>RFC 6455 TLS WS · 7 Perp Adapters"]:::data
            C_KERN["Meta-Carry 4h (6-Slot) × Alpha-X FSM<br/>AS-OFI / Almgren-Chriss · QueueSimulator"]:::crypto
            C_RISK["FuturesRiskGuard (7 Hard Locks)<br/>ISOLATED · <=30x · Deterministic CID"]:::guard
            C_VENUE["Binance · Bybit · OKX · Bitget · Gate · KuCoin · HL"]:::store
            C_CORE --> C_KERN --> C_RISK --> C_VENUE
        end

        subgraph PRED["Domain 3: Prediction (Phase 9)"]
            direction TB
            P_DATA["Polymarket CLOB L2 + Barrier L2 Recorder<br/>Deribit BGK One-Touch Vol Surface"]:::data
            P_KERN["v2 Real-Fee/Gas Ledger · Comb Arb<br/>Route A Slow-Book LP · Calibration"]:::pred
            P_RISK["Zero-Trust CLOB Gate ($50 Cap · EIP-712)<br/>High-Beta Lock · Binance WAL Guard"]:::guard
            P_VENUE["Polymarket CLOB · Binance Prediction SAPI"]:::store
            P_DATA --> P_KERN --> P_RISK --> P_VENUE
        end
    end

    subgraph RUNTIME["Physical Runtime Ledger Isolation (.runtime/quant_system/)"]
        direction LR
        RT_T[("tradfi/<venue>/")]:::store
        RT_C[("crypto/<venue>/")]:::store
        RT_P[("prediction/ (v2 + archives)")]:::store
        KS{{"KILL_SWITCH<br/>Cancel Entries · Preserve reduceOnly/SELL"}}:::guard
    end

    CLIENTS --> GATEWAY
    GATEWAY --> DOMAINS
    GATEWAY --> RESEARCH
    MCP -.->|"Read-Only Audit / Research / Ops"| RESEARCH
    RO_DATA --> RO_KERN --> RO_EDFS --> RO_SHAD
    RO_SHAD -->|"Human-Approved Recipes Only"| T_KERN
    RO_SHAD -->|"Human-Approved Recipes Only"| C_KERN
    TRADFI --> RT_T
    CRYPTO --> RT_C
    PRED --> RT_P
    KS -.->|"Fail-Closed <=1s"| T_RISK
    KS -.->|"Fail-Closed <=1s"| C_RISK
    KS -.->|"Fail-Closed"| P_RISK

    classDef desktop fill:#0f2942,stroke:#38bdf8,stroke-width:2px,color:#f8fafc
    classDef ctrl fill:#1e3a5f,stroke:#60a5fa,stroke-width:1.5px,color:#f8fafc
    classDef data fill:#134e4a,stroke:#2dd4bf,stroke-width:1.5px,color:#f8fafc
    classDef research fill:#1e3a4c,stroke:#38bdf8,stroke-width:1.5px,color:#f8fafc
    classDef exec fill:#3b2f63,stroke:#a78bfa,stroke-width:1.5px,color:#f8fafc
    classDef crypto fill:#432818,stroke:#fb923c,stroke-width:1.5px,color:#f8fafc
    classDef pred fill:#1f3b2c,stroke:#4ade80,stroke-width:1.5px,color:#f8fafc
    classDef guard fill:#5c1d24,stroke:#f87171,stroke-width:1.5px,color:#f8fafc
    classDef store fill:#1f2937,stroke:#94a3b8,stroke-width:1.5px,color:#f8fafc
```

### 2.2 ASCII Tri-Domain Isolation Blueprint

```text
+-----------------------------------------------------------------------------------------------------------+
|                        PrismQuant / Lumen OS 2.0 Presentation & Control Plane                             |
| [Win11 Native Desktop Preview (.NET 10 + Avalonia + Skia 120fps)] <-> [Web 8-Lang] <-> [42 CLI] <-> [MCP] |
| [127.0.0.1:8770 Gateway | pre_auth/csrf | routes_institutional.py | Shadow Decide | PrismVault Zero-Trust]|
+-----------------------------------------------------------------------------------------------------------+
                                                      |
                          +---------------------------+---------------------------+
                          |                                                       |
                          v                                                       v
+---------------------------------------------------+   +---------------------------------------------------+
|  DOMAIN A: TradFi (US Equities / Options / SEC)   |   |    DOMAIN B: Crypto (7x24 Spot / USD-M Perps)     |
|---------------------------------------------------|   |---------------------------------------------------|
| Engine: All-Weather HRP (12-Slot) & Pure-Math CTA |   | Kernel: Meta-Carry 4h (6-Slot) & Alpha-X Core     |
|  - 5 US Brokers First (Yahoo Fallback) + OPRA GEX |   |  - Exchange-First Feed (Binance 451 -> OKX)       |
|  - PIT FRED/SEC Form 4 & 8-K + EDFS Air-Gap       |   |  - AS-OFI / Almgren-Chriss Execution Alpha Lab    |
|  - CSCV/PBO + HRP + GP-2013 + Man AHL 2015        |   |  - QueueAwarePerpSimulator (Single-Deduction Fill)|
|  - 5 Core Strategies + Custom .py 6-Gate AST      |   |  - Deterministic client_order_id + Baseline Delta |
|---------------------------------------------------|   |---------------------------------------------------|
| Risk Guard: risk/gate.py + LiveBroker fsync WAL   |   | Risk Guard: FuturesRiskGuard (7 Hard Locks)       |
| Live Gate : 90d Freeze | <=$100 | <=1s Kill Watch |   | Hard Cap  : ISOLATED | 3-Slot Dir / 6-Slot Hedge  |
| Venues    : Schwab | IBKR | Alpaca | Tradier | MM |   | Venues    : Binance | Bybit | OKX + 4 Alt Perps   |
| Storage   : .runtime/quant_system/tradfi/<venue>/ |   | Storage   : .runtime/quant_system/crypto/<venue>/ |
+---------------------------------------------------+   +---------------------------------------------------+
                          ^                                                       ^
                          +---------------------------+---------------------------+
                                                      |
+-----------------------------------------------------------------------------------------------------------+
|            DOMAIN C: Prediction (Phase 9 Full-Stack) + Lumen OS 2.0 Research OS & EDFS Sandbox            |
|-----------------------------------------------------------------------------------------------------------|
| [Prediction ] CLOB ($50 Cap / EIP-712) | Deribit BGK | Barrier L2 | v2 Real-Fee Ledger | High-Beta Lock   |
| [Research OS] DuckDB + 14 Hypotheses | Route A/B (Carry / SEC / IS Lab) | Shadow-to-Live Human Approval   |
| [EDFS / Safe] permanent_ctx + AppContainer/POSIX Zero-Pickle Sandbox | DSR/HAC | 1,379 Tests / 234 Mods   |
+-----------------------------------------------------------------------------------------------------------+
```

---

## 3. Deep-Dive: Core Research, Execution & Queue Simulation Pillars

### 3.1 Top-Journal Math Kernels, PIT Guards & Overfit Metrics (`quant_system/research_os/` & `data/pit_guard.py`)

1. **Strictly Causal Point-in-Time Guardrails (`quant_system/data/pit_guard.py`)**:
   - Physically locks historical DuckDB/Parquet/CSV loaders at `<= 2024-12-31` (normalizing `datetime`/`pd.Timestamp` before date comparisons, with cache invalidation on file/glob changes) and blocks any access under sealed `holdout/`, throwing `OutOfRange` fail-closed.
   - Research syncs route **platform-first** to configured US brokers (**Schwab / IBKR / Alpaca / Tradier**) or primary crypto exchanges (**Binance / Bybit / OKX**), using Yahoo Finance or `binance.vision` strictly as fallback and automatically purging stale mixed-source rows.
2. **Gârleanu & Pedersen (2013) & Man AHL (2015) Closed-Form Kernels (`gp_rebalancer.py`, `cross_sectional.py`, `cta_engine.py`)**:
   - Implements exact closed-form dynamic optimal rebalancing ($w_{\text{aim}} = 1/(1+\phi a)$) with numerically stable Riccati solving across $\kappa \in [0, 10^{308}]$, strict 80% IS-only AR(1) decay estimation, equal-exposure `gp_comparison` parity benchmarks, and live `step_gp_weights` recursion wired directly into `latest_live_allocation`.
   - Pairs dynamic rebalancing with the non-monotonic **Man AHL (2015)** bell-curve response $u(z) = z e^{-z^2/4}/0.89$ peaking at $|z|=\sqrt{2}$ to actively de-risk overheated blow-off regimes.
3. **80% IS / 20% OOS Split, Strictly Causal 4-State HMM & Institutional Math Hardening (`hmm_regime.py`, `overfit_metrics.py`, `two_stage_sim.py`)**:
   - Hard-splits 80% in-sample / 20% out-of-sample data with forward-only causal HMM filtering $P(S_t \mid X_{1:t})$ (zero Viterbi backward leakage; anchor selection strictly restricted to `[:oos_split]` with provenance verification).
   - Hardened across 6 institutional red-team rounds: frequency-invariant Deflated Sharpe Ratio (`sigma_sr_d = sr_std_ann / sqrt(eff_ppy)`), Bartlett-kernel **Newey-West HAC** standard errors (exposing `is_t_valid`/`oos_t_valid`), parameter plateau scoring (`[-20%, ..., +20%]`), mark-to-market drifted weight turnover accounting, terminal/forced-liquidation fee modeling, and bankruptcy halt guards preventing `1e-6` equity-floor leverage explosions.

### 3.2 Alpha-X Microstructure, Queue Simulation & 7-Venue Live Parity (`quant_system/prism_core/` & `venues/perps/`)

1. **Queue-Position-Aware Simulator (`alpha_x/queue_sim.py`)**:
   - Tracks `queue_ahead_usd` per `RestingMakerOrder`; passive fills only occur after aggressive volume crosses `limit_price` and drains queue ahead, applying explicit `adverse_selection_bps` penalties alongside tiered isolated liquidation pricing (`compute_tiered_isolated_liq_price`). *(Honest boundary: documented in [`docs/EXECUTION_REALISM.md`](docs/EXECUTION_REALISM.md) and [`docs/CLAIMS.md`](docs/CLAIMS.md); CTA backtests are not yet wired to tick-level queue fills.)*
2. **Pure-Math Microstructure Reflex Shield (`alpha_x/crypto_runner.py`)**:
   - Computes rolling VPIN toxicity bucket imbalance, Hawkes cascade intensity, and spread widening safety offsets in-process (`_LocalPulseShield`), automatically widening Maker limit offsets during toxic flow or wide spreads.
3. **Zero-Dependency RFC 6455 TLS WebSocket (`realtime/ws_stream.py`) & 7 Unified Perp Adapters (`venues/perps/`)**:
   - Pure Python stdlib (`socket` + `ssl` + `struct`) framing, Ping/Pong keepalive, and server clock calibration across 7 unified perpetual adapters (**Binance, Bybit V5, OKX V5, Bitget, GateIO, KuCoin, Hyperliquid**) under `quant_system/venues/perps/`, with hardened TLS + automatic OKX fallback on Binance HTTP 451 geo-blocks (`omni_scanner.py`).
4. **Live Execution Safety Parity (`alpha_x/crypto_runner.py`, `execution_fsm.py`, `live_reconcile.py`)**:
   - Real `KILL_SWITCH` open-entry cancellation across all 7 perp venues while strictly preserving `reduceOnly` protective stops; deterministic `client_order_id` write-ahead intents + timeout order verification (`NOT_FOUND` is never treated as terminal proof); Binance pre-entry position baseline-delta rollback capping; OKX `ct_val` contract-to-base-coin conversion; fail-closed state lock timeouts; and isolated degraded live cycles that never pollute paper ledgers.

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

### 5.3 Spot Gate, `LiveBroker` Safety & 7-Lock Perpetual Risk Guard

- **Spot / Equities Fail-Closed Gate & `LiveBroker` Hardening (`quant_system/risk/gate.py`, `broker/live_broker.py`, `engine/runner.py`)**:
  - Checks `KILL_SWITCH` (re-verified at the final pre-submit layer), market session rules, conflicting open orders, quote freshness & spread limits, dirty-price divergence (only on `BUY` — protective `SELL` exits are never blocked by stale last prints, LLM red flags, or `BUY`-induced symbol blocks), daily order/loss limits, max positions, and limit-price deviation.
  - Persists `fsync` write-ahead order intents (`PREPARED`/`SUBMITTING`/`UNKNOWN`) with native `client_order_id` propagation across Alpaca, IBKR, Tradier, Bitget, GateIO, and KuCoin (local write-ahead + reconciliation for Schwab), protects `LiveBroker.sync()` with monotonic `_mutation_seq` and `_inflight_intent_ids` concurrency guards, settles strictly on `confirmed_filled` quantity, and runs an independent `<= 1s` kill-monitor thread with post-clean backoff to cancel open `BUY` entries without triggering HTTP 429 storms.
- **USD-M Perpetual 7-Lock Guard (`quant_system/crypto_derivs/futures_risk_guard.py::FuturesRiskGuard`)**:
  1. **Lock 0 — Global Halt & Daily Drawdown**: Rejects if `KILL_SWITCH` is active, equity `<= $5`, or intraday drawdown `>= 5.0%`.
  2. **Lock 1 — Isolated Margin (`ISOLATED`)**: Defaults to isolated margin and flags non-isolated account modes explicitly.
  3. **Lock 2 — Hard Global Leverage Ceiling (`<= 30x`)**: Recommended `3x`, TradFi perps capped at `<= 10x` (`<= 3x` off-hours); **hard global leverage ceiling strictly `<= 30x`** enforced across both `evaluate_entry` and `CryptoLiveGate.check` (any leverage `> 30x` is permanently blocked even under `allow_high_leverage_sandbox=True`), paired with a mandatory 8-language liquidation-risk confirmation modal for fixed leverage `>= 5x` and Lock 4 auto-deleverage.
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

## 7. Clean Modular Engineering, Native Desktop Preview & Zero-Build Web Architecture

Enforced in CI via AST structural contracts (`scripts/check_module_contracts.py` — **234** governed modules, **793** module-level edges, **0** violations), read-only frontend audits (`scripts/frontend_audit.py` — **9 pure-LF JS modules totaling `1,510,146 B`**, **1,124** DOM i18n keys, **0 WARN / 0 FAIL**), and **1,379** automated offline tests passing across Windows/Linux × Python 3.11/3.12:

1. **Native Windows 11 Desktop Client (`desktop-win/PrismQuantDesktop/`, Public Preview)**:
   - Built on **.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI** (`95` source files / `49,753` LOC / `14` embedded assets (13 official venue PNG logos) + 7 external locale packs, zero web-shell). Organized cleanly into `Views/` (`12` screens including `LumenMissionControlView`, `HomeView`, `MarketView`, `TradeView`, `CryptoView`, `ResearchView`, `PredictionView`, `RiskVaultView`, `JournalView`, `SettingsView`), `Controls/` (`19` custom Skia & UI controls), `Services/` (`27` services including `PrismApiClient`, `MotionEngine`, `DesktopCacheService`, `NotificationCenterService`, `VenueBrandLogos`, `AudioRadarService`, `BackendHostService`), and `Dialogs/` (`6` frosted modal dialogs including `OnboardingWindow` & `LoginWindow`).
   - Packaged as both a self-contained **Inno Setup 6 Windows Installer (`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`, zero prerequisites)** and a portable ZIP (`PrismQuant-Windows-x64-Preview.zip`) via `release.yml`.
2. **Unified Crypto Protocol Primitive (`quant_system/venues/crypto_protocol.py`)**: Consolidates HMAC-SHA256 signing, `sha256_hex` idempotency digests, process-level clock-drift calibration, and idempotent `GET` failover across Binance, Bybit V5, OKX V5, and Binance Prediction SAPI.
3. **Domain Settings Service & CLI Subpackage (`settings_service.py`, `quant_system/cli/`)**: Keeps configuration snapshots, 12-venue URL exfiltration guards (including Moomoo OpenD), and redacted persistence strictly independent of UI layers.
4. **Modular Dashboard & Zero-Build Offline Frontend (`quant_system/dashboard/`)**:
   - Backend split cleanly across `server.py`, `auth.py`, `status_builder.py`, `risk_overview.py`, `routes_institutional.py`, `routes_security.py`, `routes_trading_settings.py`, `routes_prediction_lab.py`, `routes_research_os.py`, `routes_agent_harness.py`, and `routes_trading_terminal.py`, with `pre_auth_token`/`csrf_token` separation, pre-compressed `gzip` / `ETag` `304`, SSE (`/api/stream/events`), and SQLite WAL incremental audit indexing (`engine/event_index.py`).
   - Frontend uses **zero npm build toolchain and zero third-party CDNs**: `index.html`, `styles.css`, lazy-loaded `locales/en_backend_rules.json` + 8-language `i18n.js` (`1,124` DOM i18n keys, `0` undefined), and `9` deterministic LF-locked JS modules (`1,510,146 B`), served through `STATIC_ASSET_MAP` whitelisting and `Content-Security-Policy`.

---

## 8. `v0.12.0` – `v0.41.0` Generational Architecture Upgrades

1. **Structural Slimming, Contract Governance & Test Baseline (`v0.20.0 – v0.35.0`)**:
   - Enforced strict unidirectional layer contracts across **220 governed Python modules** (**25** subpackages + **15** root modules, **743** module-level edges, **0** violations via `scripts/check_module_contracts.py`) backed by **1,099** automated offline tests across **161** test files (`371` Python files, `169,101` lines repo-wide).
   - Zero-bypass local admin authentication (`dashboard/auth.py`: salted `scrypt` + `HttpOnly` cookies + 5-attempt lockout + `.pq_admin_seal.json` `AUTH_TAMPER_LOCKED` anti-tamper seal + TOTP reset / `RESET-PRISMQUANT` factory reset) paired with a 60fps pure-Canvas 3D optical prism portal, 5-step onboarding wizard, and the built-in [`docs/QUANT_BEGINNER_GUIDE.md`](docs/QUANT_BEGINNER_GUIDE.md).
2. **`v0.30.0` — Lumen OS 1.5 (Razor): EDFS, Crypto Alpha-X Phase 0–2, Prediction 3-Pillar & 13-Client MCP**:
   - **EDFS (Event-Driven Falsification Scheduler)** (`quant_system/research_os/edfs/` + `configs/scheduler_policy.yaml`): Replaced 24/7 static-history idle polling (`allow_idle_polling: false`) with a 4-state event-driven machine (`SLEEPING → TRIAGING → FUNNEL_RUNNING → TRIPPED`), reverse-biased 4-stage early-stop funnel (`0` LLM tokens on L0/L1; `85%` frontier LLM compute focused on red-team falsification of Top 5% survivors), append-only effective-`N` accounting (`L0=0.0`, `L1+=1.0`, adaptive mutation `1.5×` penalty), 4 hard circuit breakers (`50` daily L1+ cap, `max_mutation_depth=2`, `5M` token cap, `3` consecutive errors), and `2025+` holdout air-gap isolation (`HoldoutAirGapError`).
   - **Crypto Alpha-X Phase 0–2 & Prediction 3-Pillar**: Frozen CTA versioning (`alpha_x_cta_v3_frozen_202612`), per-symbol real funding intervals (`1h/2h/4h/8h`), Paper-vs-Backtest drift audit (`paper_drift_audit.py`), delisted-inclusive PIT archive & multipliers (`crypto_pit_universe.py`), zero-order Spot-Perp Carry shadow ledger (`carry_shadow_ledger.py`), permanent hard leverage cap `<= 30x` + 8-language `>= 5x` risk modal, TradingView Lightweight Charts K-line rendering, and Prediction 3-Pillar overhaul (`combinatorial_arb.py`, `deribit_options_pricer.py`, `clob_live_executor.py`).
   - **Project Razor, 42-Subcommand CLI & 13-Client MCP Hub**: HTTP/1.1 Keep-Alive, pre-compressed `_load_index_html_cached` (`1.70 ms` warm HTML, `16.6×` speedup), `immutable` fingerprinted assets, cross-second `/api/status` `304`, hidden-domain DOM pruning, 0ms/10ms Stale-While-Revalidate crypto pool switching, full **42**-subcommand CLI parity (`perp`, `predict`, `scheduler`, `survival`, etc.), and native one-click MCP setup across **13 local AI clients** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`).
3. **`v0.30.1` — Platform-First Official Data & Custom `.py` 6-Gate AST Strategy Studio**:
   - Upgraded US Research OS, Footprint, and K-line feeds to route to configured **US 4 brokers (Schwab / IBKR / Alpaca / Tradier)** first and Crypto feeds to primary exchanges first (Yahoo / `binance.vision` strictly fallback, auto-purging mixed-source DuckDB rows).
   - Organized the catalog into **5 Core Strategies + Custom `.py` Plugins** (retiring legacy `prismflow_ast_rmt` with automatic migration to `pure_math_cta`) and upgraded `quant_system/strategy/custom_loader.py` into a structured **6-gate AST sandbox** (`size_syntax`, `import_whitelist`, `sandbox_escape`, `anti_lookahead`, `entry_contract`, `sandbox_load`) with frosted-glass live progress verdicts and read-only source inspection (`GET /api/strategies/custom/source`).
4. **`v0.30.2` — Institutional Quant Math & Data Integrity Hardening**:
   - Replaced fixed per-rebalance fees with actual turnover-proportional cost (`Σ|w_t - w_{t-1}| × fee_one_way`) and Gross/Net dual reporting; locked factor direction and Stage 2 rankings strictly to 80% IS; aligned US equity annualization to `252 × 6.5h` regular sessions; added Bartlett-kernel Newey-West HAC standard errors, unified DSR + paired champion comparison, monotonic LLM governance lock (`final_grade = min(rule_grade, llm_raw_grade)`), `CRYPTO_BROAD_36_UNIVERSE` (`Core 12 → Unseen 24` blind test), and DuckDB `corporate_actions` + mixed-source auto-purging.
5. **`v0.31.0` — Top-Journal Closed-Form Math Kernels & Dual-Loop Autonomous LLM Research**:
   - Shipped **Gârleanu & Pedersen (2013)** closed-form dynamic optimal rebalancing (`gp_rebalancer.py`, `rebalance_mode="gp_dynamic"`) and **Man AHL (2015)** bell-curve anti-overheat response (`trend_response_mode="man_ahl_bell"`).
   - Connected the dual autonomous LLM research loops: **Loop ①** Stage 4 live LLM AST factor generation behind a 48-bar sandbox probe (`propose_llm_factor_blueprints`), and **Loop ②** Stage 7 → next-round Stage 6 directed experiments under uniform DSR accounting (`sanitize_llm_experiment_directive`), paired with `evaluate_live_alpha_decay()` shadow-paper demotion and a custom frosted-glass date picker.
6. **`v0.31.5` — Institutional Red-Team Live Safety, Cross-Platform EDFS Sandbox & 6-Round Quant Math Hardening**:
   - **Live Execution Safety Parity**: Real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` across all 7 crypto perp adapters; deterministic `client_order_id` write-ahead intents + timeout reconciliation; Binance baseline-delta stop-failure rollback; OKX `ct_val` conversion; absolute `<= 30x` global leverage hard ceiling enforced even under `sandbox=True`; Binance HTTP 451 automatic OKX fallback; US `LiveBroker` `fsync` write-ahead intents, monotonic `_mutation_seq` concurrency guard, `confirmed_filled` settlement, protective `SELL` exemption, independent `<= 1s` kill-monitor backoff, and unified manual terminal `LiveBroker` routing.
   - **EDFS Process-Wide Air-Gap & OS-Level Sandbox (`edfs/models.py`, `edfs/sandbox.py`)**: Irreversible process-wide `permanent_ctx` blocking child-thread bypass; Windows **AppContainer + Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and POSIX **isolated process-group** (`start_new_session` / `os.killpg`) subprocess sandbox using strict zero-pickle JSON IPC, verified by **69** EDFS regression tests.
   - **6-Round Institutional Quant Math Hardening & Dashboard Auth**: Exact GP-2013 $w_{\text{aim}} = 1/(1+\phi a)$ with overflow-free Riccati solving and live `latest_live_allocation` recursion parity; frequency-invariant DSR (`sqrt(eff_ppy)`); uncapped Newey-West HAC; mark-to-market drifted turnover & bankruptcy halt; strictly causal HMM & PIT normalization; `/evidence` local admin `401` protection; and true TradFi `4h` resampling + `30m` K-line support.
7. **`v0.32.0` — Dual-Layer Alpha Decoupling, Schwab OPRA GEX Bridge, Research OS Fixes & Full-Repo 28-Item Red-Team Hardening**:
   - **Dual-Layer Alpha & Free Schwab OPRA Options Surface**: Added `compute_chain_gex_and_tail()` atomic `summary.json` + DuckDB `options_surface_snapshots` time-series bridge (`schwab_chain.py`, `tradfi_alt_factors.py`, `live_vol_signal.py`); sunk fast L3 orderflow (`microstructure_context`: VPIN/OFI/Footprint) to `plan_cta_execution_slices()` with zero-delay protective-stop pass-through; added slow orthogonal cross-sectional factors (`funding_carry_slow`, `oi_price_divergence_slow`) and Carry opportunity scoring/health reports.
   - **Research OS Full-Chain P0/P1 Hardening**: Mid-rank tie handling, Newey-West HAC in `factor_lab`, fixed `get_snapshot()` dispatcher crash & idle snapshot dedup, removed Double Z-score, added direction-sensitive real crypto funding rates, fixed `$TNX` 10× scaling & true intraday `tradfi 4h` aggregation, and aligned `#rosCsSummaryCard` Material You corner radius.
   - **Full-Repo 14 P0 + 14 P1 Red-Team Resolution**: Blocked forged EDFS L3 parameters (recomputed moments, `L3_OBS_MISMATCH`, `periods_per_year` & `trials_sharpe_std` floors) and L0 AST lookahead operators (`bfill`/`pct_change(-k)`/`diff(-k)`/`np.roll(-k)`/`rolling(center=True)`); enforced 80% IS causal HMM, pure-OOS DSR + per-fold WF resets, true stop-gap execution, prior-day intraday macro lag, and SEC Form 4 `dollar_value` PIT; preserved TradFi defensive de-leveraging and broke 100% `SHY` monthly rebalance deadlocks; eliminated circular `0.0%` crypto drift audit & `open_interest_usd` unit bug; and revived the 6-Layer Risk Center (`risk_overview.py`), K-line position/stop overlays, and Carry spot/perp basis separation.
8. **`v0.35.0` — Multi-Fund Institutional Quant Core, Overlap-Exact Multi-Pod Blueprint & All-Weather Paper Parity**:
   - **Multi-Fund Math Core (`research_os/institutional_math.py`)**: Shipped Bailey-Borwein-López de Prado-Zhu (2017) **CSCV/PBO** with boundary `purge_bars + embargo_bars` exclusion and flat-plateau diagnostics, López de Prado (2016) zero-inversion **HRP** (adaptive $N/T$ shrinkage + exact simplex projection), Two Sigma per-bar **causal cross-sectional orthogonalization**, and strictly causal **Meta-Labeling** (`s <= t - horizon - embargo`, never flipping primary direction).
   - **Institutional Portfolio Engine & Overlap-Exact Multi-Pod (`institutional_portfolio_engine.py`, `multi_pod_service.py`)**: Delivered 4 low-parameter (`<= 4`) institutional presets (`aqr_man_hrp_vol_trend`, `twosigma_ortho_multi_alpha`, `lopez_meta_crypto_carry_trend`, `bridgewater_antonacci_allweather` with `SHY/IEF/TLT/GLD` safe-haven parking), `"maker_mixed"` execution parity + mandatory `2.0×` friction stress testing, Choueifaty-Coignard common-overlap `DR >= 1.0`, independent `overlap_only_audit`, collinear pruning `select_orthogonal_pods()`, and `GET /api/research/multi-pod/blueprint` (`paper_only=True`).
   - **10-Hypothesis Registry, Live-Paper All-Weather Parity & Ops Hardening**: Expanded `configs/hypothesis_registry.yaml` to 10 schema-enforced hypotheses with cumulative `n_trials_audit`, EDFS trial ledger recording, and zero-trust server-recomputed `POST /api/research/hypotheses/promote`; registered `allweather_hrp_dual_mom` in `STRATEGY_REGISTRY` sharing identical math via `compute_live_allweather_hrp_target_weights()`; added automated `tradfi_opra_options_sync` + historical Parquet backfill, domain-decoupled `both` research (`tradfi_50 × 1d` / `crypto_broad × 1h`) + US zero-commission friction defaults, `pquant up --all-markets` venue lock isolation, and HTTP `401`-aware `probe_http()`.
9. **`v0.40.0` — Lumen OS 2.0: Windows 11 Native Desktop Public Preview, Institutional Backend APIs, Prediction Phase 9 & Dual-Track Execution Parity**:
   - **Windows 11 Native Desktop Public Preview (`desktop-win/PrismQuantDesktop/`, `71` files / `31,991` LOC)**: Debuted the zero-web-shell `.NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI` client with calibrated dark/light Win11 Acrylic backdrops, PerMonitorV2 4K rendering, acrylic-adapted TradingView Lightweight Charts v5, **Lumen OS 2.0 exclusives** (Tri-Market Resonance Mission Control Wall, Copilot Drawer, Spotlight Order Preview, PCM Audio Radar, Monte Carlo Block Bootstrap Lab), 12 official venue PNG logos, Schwab 7-day OAuth2 health bar, dynamic 2026 flagship LLM presets, native `.py` strategy file picker, 69 Developer Control Center parameters, persistent Notification Center, 5-step Onboarding Wizard, and Inno Setup 6 self-contained `PrismQuant-Setup-v0.40.0-Preview-win-x64.exe` CI packaging.
   - **Institutional Desktop Backend, Shadow Approval & 12th Venue (`routes_institutional.py`, `shadow_paper_bridge.py`, `trading_terminal/service.py`, `venues/moomoo_client.py`)**: Delivered 6 institutional endpoints (actual-ledger portfolio exposure & PnL explain with zero synthetic covariance priors, live-vs-paper reconciliation, real OPRA Greeks/skew chain, Crypto Carry radar, live-context Quant Copilot), `ShadowPaperBridge.decide_live_candidate()` human approval workflow, Fail-Closed terminal order validation, and Moomoo / Futu OpenD broker registration (`12` total venues).
   - **Prediction Market Phase 9 Full-Stack Rebuild & Execution-Layer Slot Parity (`quant_system/prediction/`, `execution_fsm.py`, `crypto_runner.py`, `runtime_config.py`)**: Rebuilt 13 prediction engines (`+4,000+` LOC) with hard `$50` CLOB caps, EIP-712 hardening, Deribit BGK one-touch pricing, Barrier L2 recording, v2 real-fee/gas/slippage ledger, Cross-Coin High-Beta Hard Lock, and Binance WAL tamper protection; aligned `meta_carry_4h` hedged execution to `6` slots (`eff_n ≈ 6`) while preserving `3`-slot directional caps, and restored `allweather_hrp_dual_mom`'s native `12`-slot allocation (`230` governed modules / `771` edges / `1,282` passing tests).
10. **`v0.41.0` — AlphaForge (CADS), Deribit Barrier Hardening, Zero-Trust P0 Cleanup & Embedded Windows All-in-One Workstation**:
   - **Research OS Scientific Integrity**: Causal 2D panel algebra, factor autopsy/graveyard with GP-2013 closed-form tau, anti-overfit gates (Purged WF, CPCV/PBO with M>=4 benchmarks, DSR+HLZ, DM/Ledoit-Wolf HAC), per-fold retraining, training-tail incremental audit, negative-factor pruning to pure baseline, and published real historical ablation/cross-generation experiments.
   - **Prediction & Execution Hardening**: Deribit 1m barrier monitoring / skew-jump de-biasing / near-touch wick guard; 40-case zero-trust P0/P1 regression suite across live/paper brokers, risk gates, prediction ledger, security sandbox, and desktop contracts.
   - **Desktop & Packaging**: Embedded Python 3.12.8 all-in-one Windows build, tiling workspace / engine dock / AlphaForge rigor panel / 8-language locale packs, and live translation hooks for data-driven UI updates.
   - Verified baseline: **234** governed Python modules, **793** module-level edges, **1,379** automated tests across **191** test files, **95** C#/AXAML desktop source files / **49,753** LOC, **9** Web JS modules totaling **1,510,146 B**.

# PrismQuant Architecture Whitepaper

> **English** · [简体中文](ARCHITECTURE_ZH.md)
>
> **PrismQuant v0.11.0 · Lumen OS 1.0 · Dual-Domain Physical Isolation · Dual Self-Developed Kernels · 10D Experimental Mathematical Manifold · Counterfactual Self-Evolution**

---

## 1. Executive Overview

**PrismQuant (`v0.11.0`, powered by Lumen OS 1.0)** is a **local-first**, **evidence-first** quantitative research and execution operating system built around **Dual-Domain Physical Isolation**. It strictly decouples **Traditional Finance (TradFi: US equities, ETFs, OPRA options, SEC alternative data)**, **Cryptocurrency Derivatives (Crypto: 24/7 spot & USD-M perpetuals)**, and **Prediction Markets (Polymarket Route A)** across data ingestion, ledger state, math kernels, and fail-closed risk gates.

At the product layer, **Lumen OS 1.0** provides the unified research and control plane:
- **Five-module Research Workbench** backed by a local DuckDB L2/L3 rich data warehouse, Point-in-Time (PIT) anti-lookahead guards, a zero-`eval` AST factor lab, a strictly causal 4-state HMM filter, and a hard-locked 80/20 out-of-sample (OOS) + multi-fold Walk-Forward evaluator;
- **Pure-Math CTA × Alpha-X v3** deterministic portfolio construction and convexity execution engine;
- **Evidence & Falsification Ledger** (`/evidence` & `pquant evidence`), exposing all 35 pre-registered hypotheses (`0/35` survived), 7,977 logged research trials, Deflated Sharpe Ratio (DSR) decay, and pinned Ed25519 signing keys;
- **8-language zero-reload Web UI & CLI**, **PrismVault** zero-trust local credential vault, isolated subprocess plugin sandbox (M2), and a native STDIO **MCP Server** (strictly read-only by default; LLMs never touch live order routing).

---

## 2. Dual-Domain & Dual-Kernel Architecture

### 2.1 Mermaid System Topology

```mermaid
flowchart TB
    subgraph UI["Control Plane & Security Boundary (127.0.0.1:8770)"]
        CLI["pquant CLI & 8-Language REPL<br/>(quant_system/__main__.py, cli_console.py)"]
        DASH["Modular DashboardServer + Lumen OS Web Console + /evidence<br/>Host/Origin/CSRF/CSP Guard<br/>(dashboard/server.py + status_builder + routes_*)"]
        VAULT["Cross-Platform Secret Vault & PrismVault<br/>Windows DPAPI (AQS1) · POSIX AES-256-GCM (PQS2 / PQV2)<br/>(secrets_store.py, security/sovereign_vault.py)"]
    end

    subgraph MATH["10D Mathematical Manifold & Self-Evolution Engine (quant_system/experimental/)"]
        GA["Group A · Geometry & Contagion<br/>rough_signature · wasserstein_manifold<br/>hawkes_contagion · tda_homology"]
        GB["Group B · Spectral & Robust Opt<br/>koopman_dmd · kalman_state_space<br/>entropic_wdro · rmt_fisher_rao"]
        GC["Group C · 3-Core Self-Evolution<br/>SE-SymEvo (self_evolving_sym)<br/>FACI-AdaHedge (conformal_eah)<br/>CSEvo (csevo_meta_ledger)"]
        V5["Frontier Lab 1.0 & Read-Only AI Gate<br/>OPRA Dealer GEX & Breeden-Litzenberger RND<br/>Adversarial IC Debate (Bull/Bear/CRO)<br/>8-Gateway LLM Risk Filter"]
    end

    subgraph DOMAINS["Dual-Domain Physical Isolation & Dual Self-Developed Kernels"]
        direction LR
        subgraph TRADFI["Domain 1: TradFi (US Equities / Options / SEC)"]
            T_KERN["PrismFlow-TradFi Kernel (quant_system/tradfi_kernel/)<br/>ast_engine.py: (T,N) Tensor AST · PitGate · DAG Cache<br/>manifold_allocator.py: SpectralManifoldAllocator (RMT MP)<br/>strategy_manifest.py: TradFiStrategyManifest · PrismFlowKernel"]
            T_DATA["Research & PIT Layer:<br/>research/pit_factors/ · quant_system/strategy/<br/>quant_system/backtest/ · options/ · altdata/"]
            T_RISK["TradFi Gate & Live Lock:<br/>quant_system/risk/gate.py (check_order)<br/>check_live_gate (90d/60td, <=$100, 1.0x)"]
            T_VENUE["Venues: Charles Schwab OAuth · IBKR · Alpaca · Tradier"]
            T_DATA --> T_KERN --> T_RISK --> T_VENUE
        end

        subgraph CRYPTO["Domain 2: Crypto (7x24 Spot / USD-M Perps)"]
            C_KERN["PrismPulse-Crypto Kernel (quant_system/prism_core/pulse_kernel/)<br/>microstructure_book.py: ContKukanovStoikovOFI · RollingVPINTracker<br/>HawkesCascadeEstimator · MicrostructureReflexShield<br/>queue_sim_engine.py: QueueAwarePerpSimulator<br/>reflex_orchestrator.py: PrismPulseOrchestrator · CryptoStrategyManifest"]
            C_CORE["Realtime & Alpha-X Core (quant_system/prism_core/)<br/>RFC 6455 TLS WS (ws_stream.py) · OmniExchangeAdapter<br/>ConvexityExecutionFSM · FuturesPaperBroker"]
            C_RISK["7-Lock Perpetual Risk Guard:<br/>FuturesRiskGuard (futures_risk_guard.py)<br/>ISOLATED · 3x/10x Sandbox (Opt-in <=125x) · STOP_MARKET · 2.2x Liq Buffer"]
            C_VENUE["Venues: Binance · Bybit V5 · OKX V5"]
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
| Kernel: PrismFlow-TradFi (tradfi_kernel/)         |   | Kernel: PrismPulse-Crypto (prism_core/pulse_kernel|
|  - Zero-dep (T,N) Tensor AST + DAG Subexpr Cache  |   |  - ContKukanovStoikovOFI + RollingVPINTracker     |
|  - Causal Operator Set + PitGate(lag>=1) Guard    |   |  - HawkesCascadeEstimator + ReflexShield          |
|  - Auto-inferred required_lookback                |   |  - QueueAwarePerpSimulator (Queue Position Fill)  |
|  - SpectralManifoldAllocator (RMT MP Denoiser)    |   |  - PrismPulseOrchestrator (Alpha-X / Carry Budget)|
|  - Unified TradFiStrategyManifest + PrismFlowKernel|  |  - Zero-Dep Pure-Python RFC 6455 TLS 1s WebSocket |
|  - Backed by research/pit_factors/ & options/     |   |  - ConvexityExecutionFSM + FuturesPaperBroker     |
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
|             10D Experimental Math Suite & 3-Core Self-Evolution (quant_system/experimental/)      |
|  [10D Manifold] Rough Sig · Sliced-W2 · Hawkes · TDA H0/H1 · Koopman DMD · Student-t Kalman       |
|                 Ledoit-Wolf Entropic WDRO · RMT Fisher-Rao · Dealer GEX & Breeden-Litzenberger RND|
|  [IC & Evolve]  Bull/Bear/CRO Bayesian+Shannon Debate · SE-SymEvo · FACI-AdaHedge · CSEvo         |
+---------------------------------------------------------------------------------------------------+
```

---

## 3. Deep-Dive: Dual Self-Developed Kernel Breakthroughs

### 3.1 `PrismFlow-TradFi` (`quant_system/tradfi_kernel/`)

Conventional open-source factor research frameworks often impose three structural friction points:
1. **Proprietary offline binary storage**: Requiring pre-compiled `.bin` dumps tied to rigid calendar indices makes it difficult to unify offline factor research with live broker snapshots (Schwab / IBKR) and Point-in-Time SEC EDGAR streams.
2. **Implicit look-ahead bias**: Hand-coded rolling windows, cross-sectional z-scoring, and fundamental `filing_date` joins easily leak subtle future data.
3. **Disconnected research vs. allocation**: Static predictive scripts rarely integrate RMT covariance denoising, distributionally robust optimization (WDRO), and counterfactual shadow ledgers natively.

**Core engineering properties of `PrismFlow-TradFi`**:
1. **Zero-heavy-dependency `(T, N)` Tensor AST Engine (`ast_engine.py`)**:
   - Constructs dense NumPy `(T, N)` (time × cross-section) `PanelTensorContext` tensors directly from aligned `Bar` streams (`$open`, `$high`, `$low`, `$close`, `$volume`).
   - `compile_expression()` parses formulas into immutable AST nodes (`ConstNode`, `FieldNode`, `UnaryOpNode`, `BinOpNode`, `OperatorNode`) supporting 17 vectorized operators (`Ref`, `Delta`, `Ret`, `Mean`, `Std`, `EMA`, `WilderRSI`, `TsMax`, `TsMin`, `Slope`, `RollingCorr`, `KaufmanER`, `CSRank`, `CSZScore`, `CSDemean`, `Winsorize`, `PitGate`).
2. **Strictly Causal Operators, Dual-Layer `PitGate(lag >= 1)` & Auto-Lookback Inference**:
   - Negative lags do not exist in the operator grammar; `PitGate(expr, lag_bars=1)` rejects `lag_bars < 1` at both compile time and runtime.
   - `OperatorSpec.lookback_fn` recursively infers `required_lookback` across the entire AST so warm-up windows are masked automatically.
3. **DAG Canonical-Key Subexpression Cache**:
   - `PanelTensorContext.eval_node()` memoizes shared subexpressions by `canonical_key()`, eliminating redundant matrix operations across multi-factor portfolios.
4. **RMT Marchenko-Pastur Denoising Allocator & Unified `TradFiStrategyManifest`**:
   - `SpectralManifoldAllocator` (`manifold_allocator.py`) applies trace-preserving Marchenko-Pastur eigenvalue clipping ($\lambda \le \lambda_+ = (1 + \sqrt{N/W_{\text{eff}}})^2$) with positive-definite shrinkage and turnover penalties.
   - `TradFiStrategyManifest` + `PrismFlowKernel` drive both vectorized backtesting (`run_vectorized_backtest`) and live target generation (`evaluate_live_targets`) from the exact same specification contract.
5. **Symbolic Factor Evolution with DSR Anti-Overfitting Gate (`symbolic_evolver.py`)**:
   - Adds `DecayLinear(x, w)` and cross-sectional orthogonalization `CSNeutralize(x, g)` and evaluates evolved AST candidates under purged train/embargo/OOS splits penalized by Bailey & López de Prado's **Deflated Sharpe Ratio (`DSR`)**.

### 3.2 `PrismPulse-Crypto` (`quant_system/prism_core/pulse_kernel/`)

Generic OHLCV crypto backtesters suffer from three well-known failure modes:
1. **OHLCV touch-fill illusion**: Assuming 100% passive limit fills whenever bar `low <= limit <= high`, ignoring queue depth ahead and adverse selection.
2. **Microstructure toxicity blindness**: Posting passive maker orders blindly into liquidation cascades or toxic informed sweeps.
3. **Heavy async dependency bloat & clock drift**: Uncalibrated exchange timestamp offsets leading to `-1021` / `10002` / `50102` signature rejections.

**Core engineering properties of `PrismPulse-Crypto`**:
1. **Order-Flow Imbalance + VPIN Toxicity + Hawkes Cascade Shield (`microstructure_book.py`)**:
   - `ContKukanovStoikovOFI`: Computes L1 top-of-book order-flow imbalance and rolling z-score (`ofi_zscore`).
   - `RollingVPINTracker`: Volume-synchronized probability of informed trading across equal-notional buckets (default `$50,000 × 20`).
   - `HawkesCascadeEstimator`: Continuous-time exponential self-exciting intensity $\lambda(t) = \mu + \sum \alpha e^{-\beta(t-t_i)}$ tracking liquidation/sweep clustering.
   - `MicrostructureReflexShield`: Synthesizes OFI, VPIN, Hawkes intensity, and spread regimes (`TOXIC_CASCADE`, `TOXIC_FLOW`, `ILLIQUID_SPREAD`, `BULLISH_OFI`, `BEARISH_OFI`, `BALANCED`), dynamically widening maker safety offsets when active.
2. **Queue-Position-Aware Simulator (`queue_sim_engine.py`)**:
   - Tracks `queue_ahead_usd` per `RestingMakerOrder`; passive fills only occur after aggressive volume crosses `limit_price` and drains queue ahead, applying explicit `adverse_selection_bps` penalties alongside tiered isolated liquidation pricing (`compute_tiered_isolated_liq_price`). *(Honest boundary: documented in [`docs/EXECUTION_REALISM.md`](docs/EXECUTION_REALISM.md) and [`docs/CLAIMS.md`](docs/CLAIMS.md); CTA backtests are not yet wired to tick-level queue fills.)*
3. **Alpha-X / Funding Carry Dynamic Risk Budget Orchestrator (`reflex_orchestrator.py`)**:
   - Allocates dynamically between directional momentum (`directional_budget_pct`) and delta-neutral funding carry (`carry_budget_pct`), switching to `PAUSE_SHIELD` / `CANCEL_MAKERS_ONLY` under stress.
4. **Zero-Dependency RFC 6455 TLS WebSocket (`quant_system/prism_core/realtime/ws_stream.py`)**:
   - Pure Python stdlib (`socket` + `ssl` + `struct`) framing, Ping/Pong keepalive, and server clock calibration across Binance / Bybit / OKX.
5. **Alpha-X v3 Multi-Horizon Convexity Execution (`prism_core/alpha_x/`)**:
   - Default `low_friction_mtf_1h_v3_derivs` (`1h/4h/1d` soft multi-horizon synthesis, geo-resilient `binance.vision` + Bybit/OKX real Funding & OI failover, 12h rebalance throttling, Maker `0.02%` entry pricing, server ATR hard stops, and `+1.80R` post-breakeven winner pyramiding).
6. **Cross-Exchange Funding Arbitrage & Almgren-Chriss Optimal Slicing (`cross_exchange_arb.py`, `almgren_chriss_exec.py`)**:
   - Evaluates live Binance / Bybit / OKX net funding APR after fees/spreads and computes optimal hyperbolic-sine execution trajectories $\sinh(\kappa(T-t_k))/\sinh(\kappa T)$ anchored on volume-weighted Micro-Price.

---

## 4. 10D Experimental Math Suite & 3-Core Self-Evolution

All modules under `quant_system/experimental/` enforce strict causal evaluation (`as_of <= t`):

### 4.1 10D Experimental Mathematical Manifold

| Group | Module | Mathematical Mechanism | Quant / Risk Role |
| --- | --- | --- | --- |
| **Group A.1** | `rough_signature.py` | Order-3 rough path signatures, Rough Hurst & Hermitian Lévy-Area lead-lag matrix | Measures path roughness and cross-asset lead-lag transmission |
| **Group A.2** | `wasserstein_manifold.py` | Sliced-Wasserstein-2 ($W_2$) distribution drift | Detects return regime shifts and tail fragility |
| **Group A.3** | `hawkes_contagion.py` | 3-kernel exponential self-exciting Hawkes process ($\beta=(0.40, 0.12, 0.04)$) | Estimates endogenous branching ratio $\eta(t) \in [0, 0.96]$ for de-risking |
| **Group A.4** | `tda_homology.py` | Vietoris-Rips $H_0 / H_1$ persistent homology ($\mathbb{Z}_2$ Elder rule) | Detects correlation-network topological tearing and cycle instability |
| **Group B.1** | `koopman_dmd.py` | SVD Koopman Dynamic Mode Decomposition (DMD) | Extracts dominant spectral eigenvalues, growth rates, and cycle periods |
| **Group B.2** | `kalman_state_space.py` | 4D Joseph-form Student-$t$ robust Kalman filter | Suppresses heavy-tail outlier contamination in trend/velocity states |
| **Group B.3** | `entropic_wdro.py` | Ledoit-Wolf correlation shrinkage + entropic Wasserstein DRO mirror descent | Solves worst-case distributionally robust portfolio weights |
| **Lab 1.0 · 1** | `rmt_fisher_rao.py` | Marchenko-Pastur eigenvalue denoising + SPD Riemannian Fisher-Rao geodesic distance | Strips sampling noise and quantifies covariance-manifold jumps |
| **Lab 1.0 · 2** | `dealer_gex_rnd.py` | OPRA dealer net Gamma exposure (GEX) & Breeden-Litzenberger RND | Extracts Zero-Gamma flip, Call/Put walls, and 30D left-tail implied crash risk |
| **Lab 1.0 · 3** | `adversarial_ic_debate.py` | Adversarial Investment Committee (Bull vs. Bear vs. CRO) | Log-odds Bayesian aggregation + Shannon disagreement entropy $H(q)$ sizing / `VETO` |

Read-only risk valves from this suite (`quant_system/strategy/lab_risk_overlay.py`) feed into Pure-Math CTA as fail-safe overlays (RMT Fisher-Rao drift, 10D crisis valve, OPRA GEX / SEC 8-K guard, and PrismChronos liquidation cascade throttle). Additional audit modules include `black_swan_sandbox.py`, `leverage_ruin_audit.py`, and `overfitting_audit.py`.

### 4.2 3-Core Self-Evolution Engines (Group C)

1. **`SE-SymEvo` (`self_evolving_sym.py`)**: AST symbolic genetic programming gated by a **Shadow Probationary Nursery** requiring OOS $t$-stat $\ge 1.6$ and minimum non-overlapping settlement steps before promotion.
2. **`FACI-AdaHedge` (`conformal_eah.py`)**: Purged-Embargo online expert aggregation (AdaHedge) coupled with Fully Adaptive Conformal Inference (FACI) finite-sample coverage bounds.
3. **`CSEvo` (`csevo_meta_ledger.py`)**: Three-track counterfactual shadow ledger (Rule Baseline `Track A`, WDRO `Track B`, 10D Symbolic Self-Evolution `Track C`) scored strictly on net-of-cost realized equity.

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
2. **Domain Settings Service & CLI Mixins (`settings_service.py`, `cli_*.py`)**: Keeps configuration snapshots, URL validation, and redacted persistence strictly independent of CLI/Web UI layers.
3. **Modular Dashboard & Zero-Build Offline Frontend (`quant_system/dashboard/`)**:
   - Backend split cleanly across `server.py`, `status_builder.py`, `kernel_handlers.py`, `routes_security.py`, `routes_trading_settings.py`, `routes_prediction_lab.py`, `routes_research_os.py`, and `routes_trading_terminal.py`, plus the standalone read-only `/evidence` & `/api/evidence/ledger` endpoints.
   - Frontend uses **zero npm build toolchain and zero third-party CDNs**: semantic `index.html`, dual-theme `styles.css`, 8-language `i18n.js` + `locales/{de,es,fr,ja,ko}.json`, `kline_chart.js`, `research_os.js`, `trading_terminal.js`, `app_core.js`, and `app_panels.js`, served through strict `STATIC_ASSET_MAP` whitelisting and `Content-Security-Policy`.

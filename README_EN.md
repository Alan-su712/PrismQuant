# PrismQuant

[简体中文](README.md) | **English**

[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?logo=python&logoColor=white)](pyproject.toml)
[![Tests: 625+ Pytest Suite](https://img.shields.io/badge/Tests-625%2B%20Pytest%20Suite-0A9EDC.svg)](.github/workflows/ci.yml)
[![Local-First: Zero-Cloud](https://img.shields.io/badge/Local--First-Zero--Cloud-10B981.svg)](SECURITY.md)
[![Tri-Track: TradFi + Crypto + Prediction](https://img.shields.io/badge/Tri--Track-TradFi%20%2B%20Crypto%20%2B%20Prediction-8B5CF6.svg)](ARCHITECTURE.md)

> **Point-in-Time Honest Research · Exact Geometric/Topological Operators · Multi-Venue Quant Terminal**  
> **Local-First · Dual-Domain Physical Isolation · Exact NumPy TDA/Signature/Sinkhorn Suite · NIST AES-256-GCM Security**

PrismQuant is an open-source, self-hosted quantitative research and execution terminal built around **anti-overfitting honesty**. All market ingestion, point-in-time (PIT) backtesting, geometric/topological inference, paper/live isolated ledgers, and NIST `AES-256-GCM` credential encryption run strictly on your **local machine** with zero cloud telemetry across **TradFi (US Equities, OPRA Options, SEC filings)**, **Crypto (7×24 Spot & USD-M Perpetual Futures)**, and **Prediction Markets (Polymarket)**.

| 🌙 Institutional Dark Theme (`Dark`) | ☀️ Swiss Light Theme (`Light`) |
| :---: | :---: |
| ![PrismQuant Institutional Dark Overview](docs/assets/dashboard_en_dark.png) | ![PrismQuant Swiss Light Overview](docs/assets/dashboard_en_light.png) |

### ⚡ 5-Second Zero-Key Quickstart (No API Keys or External Data Required)

Experience PrismQuant's exact mathematical primitives and causal anti-lookahead guards immediately after cloning — or browse the pre-executed interactive notebook with inline SVG Persistence Diagrams and DSR decay curves at [`examples/PrismQuant_Math_and_PIT_Quickstart.ipynb`](examples/PrismQuant_Math_and_PIT_Quickstart.ipynb):

```bash
python examples/quickstart_demo.py
```

In under 2 seconds, this standalone script executes and verifies:
1. **Exact Vietoris-Rips $H_0/H_1$ Persistent Homology** ($\mathbb{Z}_2$ boundary column reduction separating Gaussian noise from cyclic manifolds);
2. **Order-3 Rough Path Signatures** (Chen's identity `< 1e-16` error) & **Hermitian Lévy-Area Spectral Lead-Lag**;
3. **Log-Stabilized Debiased Sinkhorn Divergence** ($S_\varepsilon(X, X) = 0$) & **Entropic-WDRO Clone De-Crowding**;
4. **`PrismFlow` Causal Operator Set with `PitGate(lag >= 1)` Lag Guard** & **Multiple-Testing Deflated Sharpe Ratio (DSR)**;
5. **`PrismPulse` Queue-Position-Aware Maker Fill Simulation** vs. naive OHLCV touch-fill illusions.

> **Module Maturity & Known Live-Trading Limitations (`v0.10.0`)**:
> - **`Implemented`**: PIT data embargo guards, 35 pre-registered falsification dossiers + machine-readable ledger ([`docs/research/falsification_ledger.json`](docs/research/falsification_ledger.json)), lightweight NumPy/SciPy math primitives (with pure-NumPy fallbacks), local 5-tab trilingual dashboard, 27-job paper autopilot center, and zero-key multi-source AI detective agents;
> - **`Experimental` (Known Live Limitations)**: Live auto-execution paths (TradFi Live / Crypto Alpha-X Live / Prediction CLOB Live) are experimental and disabled by default. Before committing real funds, note 4 known limitations in `v0.10.0`: (1) no periodic background exchange-vs-local position reconciliation loop in crypto live mode yet; (2) `POST_ONLY` limit orders do not yet poll asynchronous fill confirmation before local state updates; (3) dynamic breakeven/trailing stop moves update local FSM state without automatically cancel-replacing exchange `STOP_MARKET` orders yet; (4) optional hardware-locked permanent vault unseal (`persist_permanent`, disabled by default) and `switch_session_policy` share the same-OS-user trust boundary — use `ttl <= 0` memory-only mode if defending against hostile same-user processes. **Validate on paper ledgers for at least 30 days before evaluating live capital.**

### Why PrismQuant Stands Out: Scientific Honesty & Survival First (`0/35` TradFi · 659-Market Prediction Audit)

Most open-source trading repos showcase cherry-picked 200% CAGR backtests riddled with look-ahead and survivorship bias. PrismQuant enforces **anti-self-deception** and **Room for Error (Survival First)** at the loader, operator, and dashboard level:
- **Hard-Sealed `holdout/` Embargo**: `research/data_layer/guard.py` enforces a strict `<= 2024-12-31` date ceiling inside DuckDB loaders; touching `2025+` `holdout/` raises `OutOfRange` immediately.
- **7,974 Logged Rows in `trials.csv` & 35 Pre-Registered Hypotheses (`0/35` Passed All 6 Gates)**: `docs/research/` publishes every hypothesis (momentum, SEC PIT fundamentals, 9 purged causal ML rounds, 1.76M SEC Form 4 insider filings, and 6 options VRP/LEAPS convexity structures), each evaluated under 6 strict out-of-sample gates with per-hypothesis Bonferroni and Bailey & López de Prado Deflated Sharpe Ratio (DSR) penalties. Because **0/35** beat `SPY/QQQ` across all 6 gates, the default TradFi baseline remains low-turnover `SPY/QQQ` equal-weight ([`STRATEGY_LIBRARY.md`](docs/research/STRATEGY_LIBRARY.md) · machine-readable ledger [`falsification_ledger.json`](docs/research/falsification_ledger.json)).
- **659-Market Live Polymarket CLOB L2 Audit & Route A Pivot**: Recording 24 MB of real Polymarket L2 books and cross-checking official Gamma resolutions revealed that 5m/15m crypto Up/Down markets settle on **Chainlink 60s TWAP** (8.74% mismatch against Binance spot close) and that REST-latency 5m taker/maker execution is negative-EV against dynamic taker fees and millisecond HFTs. PrismQuant therefore disables blind 5m taker betting by default and pivots to **Route A Multi-Alpha** (Deribit option-surface pricing, slow-event 0%-fee official LP market making, `PrismMind` slow-event execution, and full-leg-verified short-dated combinatorial arbitrage).
- **Survival-First Barbell & Anti-Tinkering Discipline (`quant_system/survival_discipline.py`)**: A zero-dependency tri-market behavioral audit card tracks Core unlevered compounding vs. Satellite experimental exposure, instant-ruin survival floor, estimated friction tax vs. a "Buy & Hold (Do-Nothing)" benchmark, and a voluntary 7/14-day forward observation window to curb overtrading and hindsight bias.
- **Lightweight NumPy/SciPy Mathematical Primitives (Zero Heavy External Solvers)**: Built cleanly on NumPy + SciPy (with pure-NumPy fallbacks for core routines): exact Vietoris-Rips $H_0$ (Prim MST) & $H_1$ ($\mathbb{Z}_2$ boundary column reduction with Elder Rule in `tda_homology.py`), depth-3 truncated path signatures via Chen's identity & Hermitian Lévy-area lead-lag eigen-decomposition (`rough_signature.py`), log-domain debiased Sinkhorn divergence (`wasserstein_manifold.py`), and analytical Ledoit-Wolf shrinkage + bounded-simplex Bregman KL mirror descent (`entropic_wdro.py`).

---

## Core Architectural Breakthroughs

1. **Dual-Domain Physical Isolation & Tri-Track Self-Developed Kernels ([`ARCHITECTURE.md`](ARCHITECTURE.md))**
   - **`PrismFlow-TradFi` & 1s US `intraday_pulse` (`quant_system/tradfi_kernel/`)**: Zero-heavy-dependency `(T, N)` Tensor AST expression engine (`ast_engine.py`) with causal operators, explicit `PitGate(lag >= 1)` lag enforcement, automatic `required_lookback` inference, `canonical_key` DAG subexpression caching, RMT Marchenko-Pastur `SpectralManifoldAllocator` (`manifold_allocator.py`), and a **1–2s US intraday momentum pulse engine (`intraday_pulse`)** featuring VWAP anchoring, order-flow imbalance, trailing profit locks, and automated rotation — eliminating Microsoft Qlib-style `.bin` lock-in.
   - **`PrismPulse-Crypto` Kernel (`quant_system/prism_core/pulse_kernel/`)**: Cont-Kukanov-Stoikov OFI + `RollingVPINTracker` toxic-flow detector + `HawkesCascadeEstimator` liquidation shield (`microstructure_book.py`), queue-position-aware `QueueAwarePerpSimulator` (`queue_sim_engine.py`), and `PrismPulseOrchestrator` Alpha-X / Funding Carry dynamic risk budgeter (`reflex_orchestrator.py`), backed by a **zero-dependency pure-Python RFC 6455 TLS WebSocket engine** (`ws_stream.py`) and **live proxy-switch auto-direct recovery** to eradicate OHLCV touch-fill illusions and stale-proxy hangs.
   - **Prediction Market Multi-Alpha Engine (`quant_system/prediction/` · PrismPredict v4.0 Route A)**:
     - **Pillar 1 · Deribit Live Option Surface (`deribit_options_pricer.py`)**: Zero-key Deribit BTC/ETH option chain ingestion with **Breeden-Litzenberger digital call-spread pricing** (full volatility-smile slope) for European strikes, **GBM reflection principle** for American one-touch barriers, and causal closed-bar `RV_7d / IV_ATM` VRP calibration;
     - **Pillar 2 · Slow-Event Official LP Market Maker (`slow_lp_maker.py`)**: Filters out 5m/15m HFT arenas and live sports to post 0%-fee two-sided Post-Only quotes on high-liquidity slow markets with active `clobRewards` pools, strictly matched with `lag >= 1` causal penetration and transparent separation of pure spread PnL vs. conservative LP rewards;
     - **Pillars 3 & 4 · `PrismMind` Slow-Event Execution & Full-Leg-Verified Arbitrage**: Zero-hallucination `PrismMind` 5-Agent debate wired directly to fractional-Kelly paper execution on slow macro/event markets, plus `combinatorial_arb.py` with `/events/{id}` 100% leg-completeness verification and `<= 14d` expiry filtering;
     - **Official Gamma Resolution & Asian 60s TWAP Telemetry**: All expired prediction positions settle against official Polymarket Gamma outcomes (`outcomePrices`) first rather than Binance spot approximations; 5m/15m monitoring uses zero-parameter Asian 60s TWAP math while live execution remains guarded by the 5-layer EIP-712 + PrismVault release checklist.
   - **Isolated Runtime Ledgers**: State, scans, and ledgers are physically partitioned under `.runtime/quant_system/tradfi/<venue>/`, `.runtime/quant_system/crypto/<venue>/`, and `.runtime/quant_system/prediction/`.

2. **V4.5 / V5 10D Experimental Math Suite & 3-Core Self-Evolution (`quant_system/experimental/`)**
   - **Group A (Path Geometry & Contagion)**: Order-3 Rough Path Signatures, Rough Hurst, & Hermitian Lévy-Area lead-lag networks (`rough_signature.py`); Sliced-Wasserstein-2 geodesics (`wasserstein_manifold.py`); 3-kernel self-exciting Hawkes criticality $\eta(t)$ (`hawkes_contagion.py`); Vietoris-Rips $H_0/H_1$ Persistent Homology (`tda_homology.py`).
   - **Group B (Spectral Dynamics & Robust Optimization)**: SVD Koopman spectral mode decomposition (`koopman_dmd.py`); 4D Joseph-form Student-$t$ Kalman kinematics (`kalman_state_space.py`); Entropic-WDRO mirror-descent allocator (`entropic_wdro.py`); Marchenko-Pastur RMT & SPD Fisher-Rao distance (`rmt_fisher_rao.py`).
   - **V5 Lab (Options Surfaces & Adversarial IC)**: OPRA Dealer GEX magnet walls & Breeden-Litzenberger Risk-Neutral Density (`dealer_gex_rnd.py`); **Adversarial Investment Committee** (Bull Researcher vs. Bear Short-Seller vs. CRO log-odds Bayesian fusion + Shannon disagreement entropy sizing in `adversarial_ic_debate.py`); Black-Swan sandbox & multiple-testing overfitting audit.
   - **Group C (3-Core Self-Evolution)**: `SE-SymEvo` symbolic genetic programming with a Shadow Probationary Nursery (requiring OOS $t \ge 1.6$ to graduate), `FACI-AdaHedge` conformal online hedging, and `CSEvo` 3-universe counterfactual shadow ledger allocation.

3. **5 Broker & Exchange Venues + Polymarket Prediction Markets**
   - **US Equities & Options**: **Charles Schwab (OAuth)** and **Interactive Brokers (IBKR Client Portal Gateway)**.
   - **7×24 Crypto Spot & Perpetuals**: **Binance**, **Bybit V5**, and **OKX V5** (`$0` unauthenticated public market feeds supported in paper mode; futures guard prefers `ISOLATED` margin [honestly reporting `UTA_ACCOUNT_MARGIN` on Bybit UTA fallback], `3x` recommended / `10x` sandbox default / up to exchange `1x–125x` ceiling when high-leverage sandbox is explicitly enabled, with `>= 2.2x` liquidation stop buffer; live execution is `Experimental`).
   - **Prediction Markets**: `quant_system/prediction/` integrates Polymarket Gamma market discovery, CLOB orderbook spread checks, and fractional-Kelly paper ledgers.

4. **8 LLM Risk-Filter Gateways (Budget-Locked, Non-Execution)**
   - Built-in presets for **DeepSeek, OpenAI, OpenRouter, Google Gemini, Alibaba Qwen (DashScope), SiliconFlow, local `$0` Ollama**, and **Custom OpenAI-compatible** endpoints.
   - LLMs act strictly as news and SEC Form 8-K risk-light filters (`green` / `yellow` half-size / `red` block new buys — **never blocking protective stop-loss exits**), with atomic USD cap locking and automatic `$0` heuristic fallback.

5. **Modular Local Security Console & PrismVault Live Defense**
   - `http://127.0.0.1:8770/` 5-tab Web Dashboard and Developer REPL supporting live `en` / `zh-CN` / `zh-TW` switching.
   - Built atop Windows DPAPI (`AQS1`) and POSIX `PBKDF2-HMAC-SHA256` (600,000 iterations) + NIST **`AES-256-GCM`** (`PQS2` / `PQV2`), **PrismVault (`SovereignVault`)** enforces 3-slot envelope encryption, offline TOTP MFA, `OrderVelocityBreaker`, `TLSv1.2+` / TOFU certificate pinning, and a host-keyed `HMAC-SHA256` tamper-evident audit chain alongside `Host`/`Origin`, per-session CSRF, and strict `Content-Security-Policy` (`connect-src 'self'`) guards.

---

## PrismVault Zero-Trust Live Security & Host Defense

To neutralize local host secret-scraping, accidental withdrawal-enabled API keys, fat-finger order loops, and destructive brute-force attacks, PrismQuant ships the **PrismVault (`quant_system/security/`)** defense architecture:

1. **User-Opt-In 4-Factor Zero-Trust Vault (`SovereignVault`)**:
   - Enabling the Sovereign Vault and TOTP MFA is **explicitly up to the user** (when not enrolled, credentials remain protected by Windows DPAPI / POSIX `AES-256-GCM`, and emergency resume does not require MFA). **Once a user opts in and completes 4-factor enrollment**, all `LIVE_TRADING_SECRET_KEYS` route exclusively into the vault and live unsealing / emergency resume require strong MFA:
     - **Master Trading Password**: $\ge 10$ characters containing both letters and digits;
     - **$\ge 2$ Bilingual Security Questions**: Full Chinese/English support with NFKC Unicode normalization and whitespace/case-insensitive matching;
     - **Offline `.pqkey` 160-bit Recovery Key**: High-entropy `PQSK-XXXX-...` key drawn from an ambiguity-free 32-character Base32 alphabet (excluding `I/O/0/1`, 32 chars × 5 bits = 160-bit entropy), downloadable locally as `prismquant-recovery.pqkey`;
     - **100% Offline Local SVG QR TOTP MFA**: Built-in pure-Python ISO/IEC 18004 Level-L encoder with GF(256) Reed-Solomon error correction renders `otpauth://totp/...` inline `<svg>` QR codes locally for **Google / Microsoft Authenticator** (RFC 6238 with persistent 30s replay cache) — TOTP secrets never leave your machine.
2. **Three-Slot NIST `AES-256-GCM` Envelope Encryption, Master-Key Separation & Zeroization**:
   - **Dual-Layer Standard Envelope**: Outer host lock uses Windows DPAPI (`AQS1`) or POSIX `PBKDF2-HMAC-SHA256` (600,000 iterations, with the master key physically separated at `~/.config/prismquant/master.key` away from `.runtime/secrets`) + **`AES-256-GCM`** (`PQS2`). Inside, `scrypt(N=16384, r=8, p=1)` + **`AES-256-GCM`** (`PQV2`) independently wraps a 32-byte random DEK across **3 unseal slots** (Master Password, Security Q&A, `.pqkey`) in `sovereign-vault.pqv`.
   - **In-Place Memory Zeroization & Bounded Session TTL (Transparent Trust Boundary)**: Unsealed DEKs reside in a mutable `bytearray`. **If your threat model includes hostile scripts running under the same OS user, use `ttl <= 0` strictly memory-only mode (zero `.session` file on disk).** Persisted session tickets (capped at `24h`, wrapped with a host-bound hardware key + `AES-256-GCM`) exist for convenience across restarts; sealing, triggering `KILL`, or expiry immediately shreds tickets and overwrites every DEK byte with `0` in place.
3. **`KILL` Preserves Protective Exits, Strong MFA Recovery & Non-Destructive Brute-Force Lockout**:
   - **Protective Exit Escape Hatch**: Confirming `KILL` arms `KILL_SWITCH`, atomically downgrades `execution_mode = "paper"`, and calls `seal_and_zeroize(emergency=True)`. Risk gates block all new `BUY` entries and naked shorts immediately **while keeping protective `SELL` / `reduceOnly` stop-loss exits open for existing positions**.
   - **MFA Resume When Enrolled & Non-Destructive Anti-DoS Lockout**: When the vault is enrolled, `POST /api/resume` enforces `403 MFA_RESUME_REQUIRED` unless both a fresh 6-digit Authenticator TOTP code and 1-of-3 recovery slots succeed. Reaching **$\ge 6$ failed attempts** triggers a **non-destructive `3600s` hard lockout (`VAULT_BRUTE_FORCE_LOCKED`)** requiring the offline 160-bit `.pqkey` recovery key + TOTP after cooldown (preventing local DoS scripts from wiping user vaults). Web `POST /api/security/factory-wipe` likewise requires `.pqkey` cryptographic proof and never clears an active `KILL_SWITCH`.
4. **API Withdrawal Red-Light Blocker, Idempotent Execution, TLS/TOFU Sentinel & Watermarked `HMAC-SHA256` Audit Chain**:
   - **Exchange Withdrawal Permission Blocker (`audit_exchange_api_permissions`)**: Probes Binance / Bybit V5 / OKX read-only permission APIs and hard-blocks (`403 API_SCOPE_BLOCKED`) any key carrying withdrawal or transfer scopes (TradFi OAuth sessions transparently disclose `scope_verifiable: false`);
   - **Idempotent Execution & Risk Guards**: All exchange orders carry idempotent `clientOrderId`s, paper daemons hard-lock `allow_live_execution=False`, live entries invoke `FuturesRiskGuard` + `OrderVelocityBreaker` (`<= 8` orders/min and `<= 3.0%` limit deviation);
   - **`TLSv1.2+` & TOFU Certificate Pinning Sentinel (`HostSecuritySentinel`)**: Runs local audits via `POST /api/security/audit-verify` (pass `check_tls: true` to actively inspect `TLSv1.2+`, X.509 validity windows, and **TOFU certificate pins `tls_cert_pins.json`** against active trading hosts);
   - **Watermarked Keyed `HMAC-SHA256` Tamper-Evident Audit Chain (`TamperEvidentAuditChain`)**: Appends redacted security events to `security_audit_chain.jsonl` with chained SHA-256 hashes + host-keyed `HMAC-SHA256` (`entry_hmac`) and a paired HMAC-signed watermark anchor detecting tail truncation, file clearing/deletion, and unsigned v1 downgrade rewrites.
5. **CLI Vault & Emergency-Stop Commands**:
   - `pquant vault --action status`: Inspect vault enrollment/seal/lock state and verify audit hash-chain integrity;
   - `pquant vault --action seal`: Immediately seal the vault, zeroize the in-memory DEK, and revert to `paper` mode;
   - `pquant vault --action wipe --confirm "WIPE VAULT"`: Irreversibly wipe the vault and hosted live venue secrets;
   - `pquant kill` / `pquant resume`: Arm or clear CLI `KILL_SWITCH` (live secret reads and Web recovery remain gated by vault seal/emergency lock and 2FA when enrolled).

---

## Quick Start (4 Deployment Modes)

### Option 1: Windows Batch Launchers (`scripts/windows/`)
Pre-configured batch launchers under `scripts/windows/` (requires initialized `.venv`):
- **`scripts/windows/start_dashboard.bat`** *(Recommended)*: Starts the local `127.0.0.1:8770` Web Dashboard.
- **`scripts/windows/start_crypto_paper.bat`**: Launches the `Alpha-X` 7×24 crypto paper evolution daemon (`$0` keys required).
- **`scripts/windows/health_check.bat`**: Read-only pre-flight health check (venues, AI gateways, news feeds, sessions).
- **`scripts/windows/emergency_kill.bat`**: Immediately arms `KILL_SWITCH` to halt all new order entries.

### Option 2: Linux / macOS POSIX Launcher (`./scripts/prismquant.sh` & `make`)

On Linux / macOS, use the unified POSIX wrapper and `Makefile` shortcuts (automatically detects `.venv/bin/python` or `python3`):

```bash
chmod +x scripts/prismquant.sh

# Makefile shortcuts
make setup          # Create .venv and install editable package + pytest
make dashboard      # Start local web dashboard (127.0.0.1:8770)
make paper          # Run paper trading loop
make crypto         # Run 7x24 Crypto Alpha-X paper evolution daemon
make bench          # Run PrismFlow + PrismPulse dual-kernel benchmark
make health         # Run read-only system health check
make test           # Run pytest test suite
make docker-up      # Start containerized dashboard via Docker Compose

# Or invoke ./scripts/prismquant.sh directly with forwarded arguments
./scripts/prismquant.sh dashboard --open
./scripts/prismquant.sh crypto-paper --venue binance --once
./scripts/prismquant.sh console --lang en
./scripts/prismquant.sh kill
```

### Option 3: Cross-Platform Python CLI (`pip install -e .` + `pquant`)

Requires **Python >= 3.11** (and **Node.js >= 18** if running the full trilingual HTML/JS test gate):

```bash
# Clone your repository copy and enter it (release v0.10.0)
cd PrismQuant

python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux / macOS: source .venv/bin/activate
pip install --upgrade pip
pip install -e .

pquant --help
pquant console                             # Interactive trilingual developer REPL
pquant dashboard --open                    # Start local dashboard at http://127.0.0.1:8770/
pquant health                              # Read-only pre-flight check (0 orders, 0 LLM cost)
pquant kernel-bench                       # Run millisecond dual-kernel vectorized AST & microstructure shield benchmark
pquant paper --venue binance --once        # Run one paper simulation cycle
pquant crypto-paper --venue binance        # Run Alpha-X 7x24 crypto paper daemon
pquant validate-paper                      # Verify 90-day / 60-trading-day paper acceptance
pquant evolve-report                       # Generate paper trading attribution & evolution report
pquant vault --action status               # Inspect PrismVault status and verify SHA-256 audit chain
pquant vault --action seal                 # Seal vault, zeroize in-memory DEK, and revert to paper mode
pquant kill                                # Arm global KILL_SWITCH
pquant resume                              # Clear CLI KILL_SWITCH flag (live secrets stay gated by vault lock)
```

### Option 4: Self-Hosted Docker Compose

```bash
# 1. Start the local-only dashboard (bound to 127.0.0.1:8770, persistent ./.runtime volume)
docker compose up -d prismquant-dashboard

# 2. Optional: run the 7x24 crypto Alpha-X paper daemon alongside the dashboard
docker compose --profile paper up -d
```

> **Container Credential & Networking Note**: Inside Docker, `pquant dashboard --host 0.0.0.0` bridges cleanly to the host-loopback mapping `127.0.0.1:8770:8770` (supporting optional `PRISMQUANT_DASHBOARD_TOKEN` auth and `PRISMQUANT_RUNTIME_DIR=/app/.runtime`); `secrets_store.py` uses NIST `AES-256-GCM` (`PQS2`, 600,000 PBKDF2 iterations, separated master key). See `docker-compose.yml` and `SECURITY.md`.

---

## 3-Month Paper-to-Live Safety Gates (Fail-Closed)

PrismQuant defaults to a `$10,000` virtual paper ledger and enforces hard programmatic gates before real capital can be touched:

1. **90-Day / 60-Trading-Day Paper Validation (`pquant validate-paper`)**:
   - US equities live mode requires 90 calendar days and 60 trading days of crash-free paper execution with strict ledger reconciliation (`error < $0.01`).
2. **CLI Live Gate (`check_live_gate`)**:
   - Enforces `validate-paper` pass, non-`paper_only` strategy eligibility, **`<= $100.00` initial live pilot cap**, **`1.0x` zero-margin** whole-share execution, and interactive terminal confirmation (`我确认使用真实资金交易`).
3. **Dashboard Dual-Confirmation (`POST /api/execution-mode`)**:
   - Requires `KILL_SWITCH` inactive, explicit risk acknowledgment, typed confirmation phrase (`CONFIRM LIVE` / `确认实盘`), verified venue credentials, and hard capital ceilings.
4. **7-Lock Crypto Perpetual Guard (`FuturesRiskGuard`)**:
   - Enforces `KILL_SWITCH`, 5% daily drawdown circuit breaker, `ISOLATED` margin preference (reporting `UTA_ACCOUNT_MARGIN` honestly on Bybit UTA fallback), tiered leverage caps (`3x` recommended / `10x` sandbox default / exchange `1x–125x` only when high-leverage sandbox is explicitly enabled, `3x` off-hours cap for TradFi perps), mandatory server-side `STOP_MARKET`, liquidation distance `>= 2.2x` stop distance (auto-deleveraging), extreme funding bleed breaker (`±0.15% / 8h`), and fractional-Kelly sizing.

---

## Research Discipline (H1–H35 & `holdout/` Sealing)

- **Pre-Registered Archive (H1–H35)**: Frozen hypotheses, audit scripts, and point-in-time factors reside in `docs/research/`, `research/archive_audits/`, and `research/pit_factors/`. Every hypothesis is pre-registered before single-shot execution and reported with raw $p$-values and Bonferroni-adjusted $p_{\text{bonf}}$.
- **Strict `holdout/` Embargo**: `holdout/` contains sealed **2025+** out-of-sample data. Reading, probing, or referencing `holdout/` in any research code or pull request is strictly prohibited; research loaders operate strictly on pre-2025 (`<= 2024-12-31`) baselines via `research/data_layer/`.

---

## Documentation

- [Architecture Whitepaper (`ARCHITECTURE.md`)](ARCHITECTURE.md)
- [Security Policy (`SECURITY.md`)](SECURITY.md)
- [Contributing Guide (`CONTRIBUTING.md`)](CONTRIBUTING.md)
- [Apache-2.0 License & Risk Disclaimer (`LICENSE`)](LICENSE)

---

## Risk & Non-Advisory Disclaimer

PrismQuant is provided strictly for **quantitative research, point-in-time backtesting, and self-hosted engineering**. Nothing in this repository constitutes investment, financial, legal, or tax advice. Past backtest or paper trading performance does not guarantee future live results. Equities, options, cryptocurrencies, leveraged perpetual futures, and prediction contracts carry substantial risk of total capital loss. You assume sole responsibility for API credentials, compliance, and live execution outcomes. See [`LICENSE`](LICENSE).

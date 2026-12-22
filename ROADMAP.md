# PrismQuant Roadmap

This roadmap describes the direction of PrismQuant (product surface: **Lumen OS**) and the evidence we require before calling a milestone done.

> **A roadmap is not a commitment.** It records current intent, not a contract, a delivery date, or a promise of support. Priorities change as issues, security reports, and real usage teach us something. Items move when the linked issue and the exit criteria say they are ready, not because a date passed. Discussion happens in GitHub Issues; process is described in [`GOVERNANCE.md`](GOVERNANCE.md).

## Status at a glance

| Milestone | Theme | Status | Window |
| --- | --- | --- | --- |
| [v0.10.0](#v0100--research-workbench-apache-20) | Research workbench, backtesting, reconciliation, data onboarding, signed releases | **Released** 2026-12-06 | Done |
| [v0.11.0 / v0.11.1](#v0110--public-launch-and-safe-extensibility) | Public launch: PyPI (`prismquant-os`), governance, plugin permissions, `pquant up`, go-live gate, extended-hours K-lines | **Released** 2026-12-08 | Done |
| [v0.12.0 / v0.13.0](#v0120--execution-realism-in-the-loop) | Standalone 6-Layer Risk Center, Stage A/B Fast Backtest with Reality Gap waterfall, Shadow-to-Live candidate queue, 12-Sector heatmap, 4D Factor Matrix, gzip/ETag/SSE & SQLite WAL | **Released** 2026-12-09 | Done |
| [v0.20.0 / v0.20.1](#v0200--v0201--generational-slimming-custom-py-plugins--zero-bypass-auth) | A+B+C codebase slimming, Custom `.py` Strategy Plugins (AST sandbox + anti-lookahead), Android 16 Material You + Classic dual UI, 3D Prism zero-bypass admin auth & 5-step onboarding, Lumen OS CLI & MCP | **Released** 2026-12-10 | Done |
| [v0.30.0](#v0300--lumen-os-15-razor-edfs-alpha-x-phase-02-prediction-3-pillar--project-razor) | **Lumen OS 1.5 (Razor)**: EDFS irregular unfair LLM scheduling, Crypto Alpha-X Phase 0–2 (PIT archive, drift audit, carry shadow ledger, hard `<= 30x` cap & `>= 5x` risk modal), Prediction 3-Pillar, Project Razor (`16.6×` warm HTML speedup), 42-command CLI & 13-client MCP | **Released** 2026-12-13 | Done |
| [v0.30.1 – v0.30.2](#v0301--v0302--platform-first-official-data-custom-py-6-gate-studio--institutional-quant-hardening) | Platform-first official data (US 4 brokers + Crypto primary exchanges), 5 Core Strategies + Custom `.py` 6-gate AST Studio (`prismflow_ast_rmt` retired), turnover-proportional cost, 80% IS lock, Newey-West HAC, monotonic LLM governance lock & Crypto 36-perp broad pool | **Released** 2026-12-13 | Done |
| [v0.31.0](#v0310--top-journal-math-kernels--dual-loop-autonomous-llm-research) | Gârleanu & Pedersen (2013) dynamic rebalancing, Man AHL (2015) bell-curve response, Stage 4 LLM AST factor mining + Stage 7→6 experiment loop, Liquid Glass date picker & Shadow Paper alpha-decay sentinel | **Released** 2026-12-13 | Done |
| [v0.35.0](#v0350--route-ab-institutional-quant-core--12-p0-red-team-hardening) | Institutional quant core (CSCV/PBO, HRP, Ortho, Meta-Labeling), PIT AltData (FRED/SEC/OPRA/Shadow-Perp L2), Route A/B (Delta-Neutral Carry, SEC Form 4/8-K, AS-OFI Execution Lab), 12-P0 red-team hardening & 233 KB frontend diet | **Released** 2026-12-18 | Done |
| [v0.41.0](#v0410--alphaforge-cads-deribit-barrier-hardening-zero-trust-p0-cleanup--research-integrity-validation) | **AlphaForge (CADS)** causal 2D panel factor algebra, factor autopsy & deterministic repair, Purged WF / CPCV PBO / DSR+HLZ gates, per-fold retraining + incremental factor audit/negative pruning, real historical ablation & cross-generation experiments, Deribit barrier hardening, 40-case zero-trust P0 suite, rebuilt 8-language desktop runtime & embedded Python all-in-one packaging (`234` modules / `1,379` tests) | **Released (Latest)** 2026-12-22 | Done |
| [v0.40.0](#v0400--lumen-os-20-windows-11-native-desktop-preview-institutional-apis--prediction-phase-9) | **Lumen OS 2.0**: Windows 11 Native Desktop **Public Preview** (`.NET 10 + Avalonia 11 + Skia 120fps`, Inno Setup `.exe` installer), 6 institutional desktop backend APIs, Shadow-to-Live human approval gate, Prediction Phase 9 full-stack rebuild, 12th venue (Moomoo OpenD) & dual-track slot parity (`230` modules / `1,282` tests) | **Released** 2026-12-19 | Done |
| [v1.0.0](#v100--isolation-and-live-adversarial-validation) | Windows Desktop GA, Android Remote companion (`PrismQuant Remote`), runtime-revocable plugin capabilities, 90-day live paper soak & SemVer API freeze | Planned, criteria-gated | Criteria-gated |

Status meanings:

- **Released** — shipped, tagged, and documented in [`CHANGELOG.md`](CHANGELOG.md).
- **In progress** — work has started and the exit criteria are being implemented.
- **Planned** — accepted as direction, not started.
- **Criteria-gated** — no date is meaningful until the exit criteria pass; the version number is reserved, not promised.

## v0.41.0 — AlphaForge (CADS), Deribit Barrier Hardening, Zero-Trust P0 Cleanup & Research Integrity Validation

**Released 2026-12-22 (Latest).** Delivered (`234` governed Python modules, `793` module-level edges, `0` violations; `1,379` collected offline tests across `191` test files; `95` native C#/AXAML desktop files / `49,753` LOC; `9` LF-locked Web JS modules totaling `1,510,146 B`):
- **AlphaForge (CADS) & Research OS Scientific Integrity**: Added strictly causal 2D panel factor algebra (`panel_alpha_algebra.py`), factor autopsy & deterministic repair (`autopsy_synthesizer.py`), Purged WF / CPCV PBO / DSR+HLZ gates (`purged_validation.py`), per-fold retraining with incremental factor-value audit and negative-contribution pruning (`nested_validation.py`), plus published real historical factor-ablation and cross-generation experiments (`research/alpha_ablation_20261222.*`, `research/generation_value_20261222.*`).
- **Prediction, Deribit Barrier Pricing & Zero-Trust P0 Cleanup**: Corrected 1m barrier monitoring, skew-jump de-biasing and near-touch wick guard; landed a 40-case zero-trust P0/P1 regression suite across brokers, risk gates, prediction ledger, security sandbox and desktop contracts.
- **Desktop 8-Language Runtime & Embedded All-in-One Packaging**: Rebuilt the 8-language runtime with live text-property hooks, source tracking, longest-match segmentation and 331 supplementary translations; embedded Python 3.12.8 into the Windows installer/portable build; added Rust companion engine and synchronized all version anchors to `v0.41.0`.

## v0.40.0 — Lumen OS 2.0: Windows 11 Native Desktop Preview, Institutional APIs & Prediction Phase 9

**Released 2026-12-19.** Delivered (`230` governed Python modules, `771` module-level edges, `0` violations; `1,282` passing offline tests; `71` native C#/AXAML desktop files / `31,991` LOC; `9` LF-locked Web JS modules totaling `1,502,011 B`):
- **Windows 11 Native Desktop Public Preview (`v0.40.0 Preview`)**: Zero-web-shell `.NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI` client with dark/light calibrated Win11 Acrylic backdrops, PerMonitorV2 4K rendering, acrylic-adapted TradingView Lightweight Charts v5, **Lumen OS 2.0 exclusives** (Tri-Market Resonance Mission Control Wall, live-context Copilot Drawer, Spotlight Order Preview, PCM Trading Floor Audio Radar, Monte Carlo Block Bootstrap Lab), 17-section Settings Studio with 12 authentic official venue PNG logos, Schwab 7-day OAuth2 token countdown, dynamic 2026 flagship LLM presets, native `.py` strategy file picker, 69 Developer Control Center parameters, persistent Notification Center, 5-step Onboarding Wizard, and self-contained **Inno Setup 6 Setup `.exe`** (`PrismQuant-Setup-v0.40.0-Preview-win-x64.exe`).
- **Institutional Backend APIs, Shadow Approval & 12 Venues**: 6 new endpoints (`routes_institutional.py`: actual-ledger exposure/PnL explain, live-vs-paper reconcile, real OPRA Greeks/skew chain, Crypto Carry radar, live-context Copilot), `ShadowPaperBridge.decide_live_candidate()` human approval gate, Fail-Closed terminal order validation, and Moomoo / Futu OpenD broker registration (`12` total venues).
- **Prediction Market Phase 9 Full-Stack Rebuild & Dual-Track Execution Parity**: Rebuilt 13 prediction engines (`$50` hard CLOB cap, EIP-712 validation, Deribit BGK pricing, Barrier L2 recorder, v2 real-fee/gas/slippage ledger, Cross-Coin High-Beta Hard Lock, Binance WAL tamper guard); aligned `meta_carry_4h` hedged cycle to `6` slots and preserved `allweather_hrp_dual_mom`'s native `12`-slot allocation.

## v0.35.0 — Route A/B, Institutional Quant Core & 12-P0 Red-Team Hardening

**Released 2026-12-16 (Latest).** Delivered (`216` governed Python modules across `25` subpackages + `15` root modules, `725` module-level edges, `0` violations; `942` automated offline tests across `142` test files; `1,124` DOM i18n keys across `8` languages):
- **Live Execution Safety Parity (Crypto 7 Perp Venues & US Equities)**: Real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` stops across all 7 perpetual adapters (**Binance, Bybit, OKX, Bitget, GateIO, KuCoin, Hyperliquid**); deterministic `client_order_id` write-ahead intents + timeout order verification (`NOT_FOUND` never treated as terminal proof); Binance pre-entry position baseline-delta rollback; OKX `ct_val` conversion; **hard global leverage ceiling `<= 30x`** enforced across both `evaluate_entry` and `CryptoLiveGate.check` (even under `sandbox=True`; TradFi `<= 10x` / off-hours `<= 3x`); Binance HTTP 451 automatic OKX fallback; US `LiveBroker` `fsync` write-ahead intents, monotonic `_mutation_seq` concurrency guard, `confirmed_filled` settlement, protective `SELL` exemption, independent `<= 1s` kill-monitor backoff, and unified manual terminal `LiveBroker` ledger routing.
- **EDFS Process-Wide Air-Gap & Cross-Platform OS Isolation (`edfs/models.py`, `edfs/sandbox.py`)**: Irreversible process-wide `permanent_ctx` blocking child-thread bypass of `_audit_hook` / `_guarded_duckdb_connect`; Windows **AppContainer + Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and POSIX **isolated process-group** (`start_new_session` / `os.killpg`) zero-pickle JSON IPC sandbox, verified by **69** EDFS regression tests.
- **6-Round Institutional Quant Math Hardening & Dashboard Auth**: Exact Gârleanu & Pedersen (2013) $w_{\text{aim}} = 1/(1+\phi a)$ with overflow-free Riccati solving and live `latest_live_allocation` recursion parity; frequency-invariant DSR (`sqrt(eff_ppy)`); uncapped Newey-West HAC; mark-to-market drifted weight turnover & bankruptcy halt; strictly causal HMM & PIT normalization; `/evidence` local admin `401 ADMIN_AUTH_REQUIRED` protection; and true TradFi `4h` resampling + `30m` K-line support.

## v0.31.0 — Top-Journal Math Kernels & Dual-Loop Autonomous LLM Research

**Released 2026-12-13.** Delivered:
- **Top-Journal Closed-Form Quant Kernels**: **Gârleanu & Pedersen (2013)** dynamic optimal rebalancing (`gp_rebalancer.py`, `rebalance_mode="gp_dynamic"`, 80% IS-only AR(1) decay estimation, paired `gp_comparison` A/B telemetry) and **Man AHL (2015)** bell-curve anti-overheat response $u(z) = z e^{-z^2/4}/0.89$ (`trend_response_mode="man_ahl_bell"`).
- **Dual-Loop Autonomous LLM Research**: Stage 4 live LLM AST factor mining behind a 48-bar sandbox probe (`propose_llm_factor_blueprints`) + Stage 7 → next-round Stage 6 directed experiments under uniform DSR accounting (`sanitize_llm_experiment_directive`).
- **Simulator, UX & Shadow Paper Upgrades**: Replaced the `-12%` permanent drawdown deadlock with cooldown recovery, fixed broad-pool 3-second polling snap-back and market-calendar depth thresholds, shipped a custom 22px Liquid Glass date picker, and added `evaluate_live_alpha_decay()` (`DECAY_DEMOTE`) on the Shadow Paper bridge.

## v0.30.1 – v0.30.2 — Platform-First Official Data, Custom `.py` 6-Gate Studio & Institutional Quant Hardening

**Released 2026-12-13.** Delivered:
- **`v0.30.1` Platform-First Official Data & Custom `.py` 6-Gate AST Studio**: Routed US Research OS, Footprint, and K-line feeds to configured **US 4 brokers (Schwab / IBKR / Alpaca / Tradier)** first and Crypto feeds to primary exchanges first (Yahoo / `binance.vision` strictly fallback with automatic mixed-source DuckDB purging); organized the strategy catalog into **5 Core Strategies + Custom `.py` Plugins** (retiring legacy `prismflow_ast_rmt`); rebuilt `custom_loader.py` with structured 6-gate AST verification (`size_syntax`, `import_whitelist`, `sandbox_escape`, `anti_lookahead`, `entry_contract`, `sandbox_load`) and read-only source inspection (`GET /api/strategies/custom/source`).
- **`v0.30.2` Institutional Quant Math & Data Integrity Hardening**: Turnover-proportional rebalancing cost (`Σ|w_t - w_{t-1}| × fee_one_way`) with Gross/Net dual reporting; 80% IS-only factor orientation & Stage 2 rankings; US regular-session Sharpe annualization (`252 × 6.5h`) & Bartlett-kernel Newey-West HAC; unified Bailey & López de Prado DSR + paired champion comparison; monotonic LLM governance lock (`final_grade = min(rule_grade, llm_raw_grade)`); `CRYPTO_BROAD_36_UNIVERSE` (`Core 12 → Unseen 24` blind gate); DuckDB `corporate_actions` table & mixed-source auto-purging; and initial write-ahead intent + `<= 1s` kill-cancel parity.

## v0.30.0 — Lumen OS 1.5 (Razor): EDFS, Alpha-X Phase 0–2, Prediction 3-Pillar & Project Razor

**Released 2026-12-13.** Delivered:
- **Irregular Dynamic Unfair LLM Scheduling (`EDFS`)**: Replaced 24/7 static-history polling with an event-driven 4-state machine (`SLEEPING / TRIAGING / FUNNEL_RUNNING / TRIPPED`), a reverse-biased 4-stage early-stop funnel (0 LLM tokens on L0/L1; 85% frontier budget focused on red-team falsification of Top 5% survivors), append-only effective-`N` ledger (`1.5×` adaptive mutation penalty), 4 hard circuit breakers, and `2025+` holdout air-gap lock (`HoldoutAirGapError`).
- **Crypto Alpha-X Phase 0–2 & Leverage Hardening**: Frozen CTA parameters (`alpha_x_cta_v3_frozen_202612`), per-symbol real funding intervals (`1h/2h/4h/8h`), Paper-vs-Backtest drift audit (`pquant perp drift`), delisted-inclusive PIT archive & multiplier table (`pquant perp pit`), zero-order Spot-Perp Carry shadow ledger (`pquant perp carry`), permanent removal of high-leverage presets above `30x` (enforcing global cap `<= 30x`), and 8-language `>= 5x` fixed-leverage risk modal.
- **Prediction Market 3-Pillar Overhaul**: Combinatorial & logical constraint arb (`pquant predict arb`), Deribit options implied probability alignment (`pquant predict deribit`), and CLOB 5-layer live gate + paired Brier significance (`pquant predict gates`) under a Material You partitioned UI.
- **Project Razor (`剃刀计划`) & 13-Client MCP + 42-Subcommand CLI Parity**: Warm `GET /` sped up **16.6×** (`28.3ms → 1.70ms`), HTTP/1.1 Keep-Alive, `immutable` fingerprinted assets, cross-second `/api/status` `304`, TradingView Lightweight Charts engine, damped spring LLM Dispatcher drawer animation, 0ms/10ms crypto pool switching with frosted veil, **13-client** MCP (`ZCode`, `Hermes`, `OpenClaw` added), and **42-subcommand** CLI parity (`perp`, `predict`, `scheduler`, `survival`).

## v0.20.0 – v0.20.1 — Generational slimming, custom `.py` plugins & zero-bypass auth

**Released 2026-12-10.** Delivered:
- **A+B+C Structural Codebase Slimming**: Consolidated redundant layers to 198 contract-governed modules (`0 violations`) and 9 deterministic offline frontend JS modules (`1,044` i18n keys across 8 languages).
- **Custom / Third-Party `.py` Strategy Plugins**: Native Web upload/paste/rescan + CLI `strategy import/template/reload/remove` backed by mandatory AST security sandbox & anti-lookahead static checks (`quant_system/strategy/custom_loader.py`).
- **Zero-Bypass Local Admin Auth & 3D Prism Portal**: Salted `scrypt`, anti-tamper seal (`AUTH_TAMPER_LOCKED`), online Authenticator TOTP reset / Factory Reset, 60fps pure-Canvas 3D optical prism login & 5-step onboarding wizard, plus the Quant Beginner Handbook.
- **Android 16 Material You + Classic Dual UI & Lumen OS CLI**: Full M3 Expressive redesign with 1-click Classic style toggle, 3×2 full-symmetry Risk Center, 12-KPI Research OS telemetry, Schwab 23H live quote merging, 1-click fast live order switch, and 10 local AI MCP clients (WorkBuddy, Qoder, Kimi Code added).
- **`v0.20.1` Hotfix**: Fixed `populateCtaStrategyGuide` `ReferenceError` that left downstream Settings Drawer panels blank and added `try/catch` isolation + regression tests.

## v0.10.0 — Research workbench (Apache-2.0)

**Released 2026-12-06.** The first public, signed release. It established the shape of the product: a local-first research workbench where every output can be traced to data, code, and a claim boundary.

Delivered:

- **Research workbench** — dataset handling, factor/hypothesis workflows, experiment records, and a local dashboard for inspecting runs.
- **Backtesting** — the CTA strategy path with deterministic fixtures and a fast, reproducible demo (`pquant backtest --mode cta`).
- **Reconciliation** — comparison of recorded results against source data and expected invariants, so silent drift becomes visible.
- **Data onboarding** — local dataset import and validation behind `pquant data init`, including the zero-key `--demo` path.
- **Release signing** — Ed25519 manifests, an append-only audit chain, pinned release keys, and the `release-audit` redaction gate described in [`docs/RELEASE_SIGNING.md`](docs/RELEASE_SIGNING.md).

**Exit criteria (all met):**

- `CHANGELOG.md` lists the release with a date and a complete change set.
- Release artifacts are covered by a signed manifest verifiable with `pquant verify-release`.
- `pquant data init --demo` followed by `pquant backtest --mode cta` succeeds with no API keys and no network market data.
- [`docs/CLAIMS.md`](docs/CLAIMS.md) publishes the 35 registered hypotheses and their results (0 of 35 passed) with boundaries.
- The test baseline recorded for this release passes.

## v0.11.0 — Public launch and safe extensibility

**Released 2026-12-08 (package `prismquant-os`).** Opened PrismQuant for public PyPI installation (`pip install prismquant-os`), inspectable Apache-2.0 history, safe plugin extensibility, and signed release verification.

Delivered:

- **PyPI (`prismquant-os`)** — signed wheels and sdist verified on Python 3.11 and 3.12 (Linux & Windows).
- **Public repository** — Apache-2.0 release with secret-scanned history, `pquant release-audit`, and Ed25519 verification (`pquant verify-release`).
- **Governance** — [`MAINTAINERS.md`](MAINTAINERS.md), [`GOVERNANCE.md`](GOVERNANCE.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), [`CITATION.cff`](CITATION.cff), [`ROADMAP.md`](ROADMAP.md), [`TRADEMARK.md`](TRADEMARK.md) published and linked from the README.
- **Plugin permission model & M2 subprocess sandbox** — declared capability manifests (`plugin.json`), audit-chain recording, `sys.addaudithook` enforcement (`pquant plugin sandbox|audit`), and explicit deny-by-default boundaries.
- **`pquant up` & `pquant service` supervision + go-live gates** — single-command local stack supervision with health checks, clean shutdown, daily paper soak (`pquant soak`), and `pquant go-live` readiness verification.

**Exit criteria (met at `v0.11.0` / `v0.11.1`):**

1. Clean Python 3.11 and 3.12 environments on Linux and Windows install `prismquant-os` from PyPI and print the release version via `pquant --version`.
2. The 60-second demo (`pquant data init --demo`, `pquant backtest --mode cta`) succeeds from a clean install with no keys and no network market data.
3. Default branch passes `pquant release-audit` with zero private data, keys, or personal paths.
4. All six governance files are merged, internally consistent, and reachable from the README.
5. The plugin permission model enforces declared capabilities, records audit-chain entries, and refuses undeclared capabilities in automated tests.
6. `pquant up` starts the stack from a fresh data directory, passes health checks, and shuts down cleanly under automated tests.
7. Issue templates, triage guidelines, and [`docs/LAUNCH_PLAYBOOK.md`](docs/LAUNCH_PLAYBOOK.md) launch checks are live.

## v0.12.0 — Execution realism in the loop

**Released 2026-12-09 (followed by `v0.13.0` and hardened through `v0.35.0`).** Brought Stage A vs Stage B friction/Reality Gap waterfalls, standalone 6-Layer Risk Command Center, Shadow-to-Live candidate promotion, queue-position simulation (`QueueAwarePerpSimulator`), and bilingual documentation parity into the standard workflow (with honest execution-realism boundaries maintained in [`docs/EXECUTION_REALISM.md`](docs/EXECUTION_REALISM.md) and [`docs/CLAIMS.md`](docs/CLAIMS.md)).

Scope delivered & ongoing boundaries:

- **Execution-realism diagnostics** — Stage A vs Stage B Reality Gap friction waterfall, turnover-proportional fees, mark-to-market drifted turnover, terminal/liquidation fee accounting, and queue-position perpetual simulation (CTA equity backtests explicitly document modeled vs. tick-observed boundaries).
- **Data onboarding & integrity** — `pquant data init|sync|status`, platform-first official broker/exchange routing, `data_snapshot_id` fingerprinting, DuckDB `corporate_actions` auditing, and mixed-source auto-purging.
- **Bilingual & multilingual documentation** — English and Chinese documentation maintained in parity alongside 8-language Web UI / CLI localization (`1,124` DOM i18n keys).

## v1.0.0 — Isolation and live adversarial validation

The 1.0 line is about not trusting plugins, strategy code, or a single exchange with the machine or the money. It is a safety milestone, not a feature milestone.

**Progress shipped as of `v0.35.0`:**
- **EDFS & Strategy Process Isolation (Shipped in `v0.30.1` / `v0.35.0`)**: Process-wide unremovable `permanent_ctx` air-gap guard, Windows **AppContainer + Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and POSIX **isolated process-group** zero-pickle JSON IPC sandbox (`edfs/sandbox.py`, 69 EDFS tests), M2 subprocess plugin sandbox (`plugin_sandbox.py`), and 6-gate static AST audit for custom `.py` strategies (`custom_loader.py`).
- **REST Live Execution Hardening (Shipped in `v0.35.0`)**: US `LiveBroker` `fsync` write-ahead intents, monotonic `_mutation_seq` concurrency protection, `confirmed_filled` settlement, independent `<= 1s` kill-monitor backoff, and 7-venue crypto `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` + deterministic `client_order_id` reconciliation + hard `<= 30x` leverage ceiling.

**Remaining scope & exit criteria for `v1.0.0` (criteria-gated):**

- **Unified runtime-revocable plugin capability isolation** — extending OS-level container/Job-Object confinement and live (no-restart) capability revocation across all third-party microkernel plugins.
- **Binance private WebSocket write path** — full user-data stream lifecycle (listen-key renewal, reconnect, gap recovery) plus signed WebSocket order placement, cancellation, and reconciliation with idempotency keys and a documented failure matrix.
- **Multi-venue live adversarial validation** — continuous live runs exercised against at least two venues under real hostile conditions (latency, partial fills, rejects, disconnects, rate limits), with reconciliation evidence and a published redacted incident log.

**Exit criteria (verifiable):**

1. *(Partially met via EDFS `sandbox.py` + M2 `plugin_sandbox.py`)* A unified hostile-plugin test suite proves undeclared filesystem, network, credential, and process access is blocked at OS/process boundaries, logged, and attributable in the audit chain.
2. *(Met for EDFS sandbox; remaining for all plugin hooks)* Killing or crashing an isolated plugin or strategy process leaves the host alive, marks the attempt failed, and leaves no partial state silently trusted by later runs.
3. *(Remaining)* Capability grants for microkernel plugins are revocable at runtime without restarting the host.
4. *(Remaining)* The Binance private WebSocket write path survives forced disconnect, missed messages, listen-key expiry, rate-limit responses, duplicate submits, and cancel/replace races — each covered by an automated test or documented adversarial run with evidence.
5. *(Remaining)* A continuous live run of at least 30 days on at least two venues reconciles orders, fills, fees, and balances within documented tolerances; every material deviation is logged and explained.
6. *(Remaining)* Zero unresolved P0 incidents from the validation period, with the incident log published in redacted form.
7. *(Remaining)* Public API and plugin interfaces are frozen; from `1.0.0` onward, backward-incompatible changes follow strict SemVer as defined in [`GOVERNANCE.md`](GOVERNANCE.md) §6.2.

## How work is chosen

1. **Correctness and honesty first.** A bug that makes a claim false, a report misleading, or a signature unverifiable outranks any feature.
2. **Security and data safety second.** Reports from [`SECURITY.md`](SECURITY.md) take priority over roadmap items.
3. **Then the milestone exit criteria.** Work that does not move a criterion is a candidate to defer, not a reason to move the milestone.
4. **Community demand is evidence, not a vote.** Issues with reproductions, use cases, and proposed acceptance tests carry more weight than reactions. Sponsorship does not buy roadmap priority ([`GOVERNANCE.md`](GOVERNANCE.md) §8).

## What is explicitly not on the roadmap

These are not "later"; they are out of scope unless the project's direction is explicitly changed through an RFC:

- A hosted, multi-tenant trading service operated by the project.
- Profit guarantees, signal sales, copy-trading, or any managed-money product.
- A mobile app, a native exchange terminal, or colocation/low-latency infrastructure.
- A paid tier whose support or features are promised in advance. The project does not offer commercial support ([`MAINTAINERS.md`](MAINTAINERS.md)).
- Buying stars, reviews, benchmark placements, or engagement, and trading sponsorship for roadmap influence.

## Changing this roadmap

Roadmap changes are ordinary governance changes: open an issue, state what moves and why, and link the evidence. Changes that affect the public API, plugin contract, security boundary, or the versioning promise require an RFC under [`GOVERNANCE.md`](GOVERNANCE.md) §3. The roadmap is amended together with the issue that justifies it, and the change is noted in the release notes of the next release.

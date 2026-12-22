# PrismQuant v0.41.0 — Asset & Module Inventory

> [<- Back to README](../README.md) | **English** · [简体中文](ASSET_INVENTORY_ZH.md)  
> Related Docs: [Quick Start Guide](QUICK_START.md) · [Quant Beginner Handbook](QUANT_BEGINNER_GUIDE.md) · [Agent & MCP Integration](AGENT_INTEGRATION.md) · [Data Specification & PIT Boundaries](DATA_SPECIFICATION.md) · [Architecture](../ARCHITECTURE.md) · [Claims & Evidence Ledger](CLAIMS.md)

This inventory catalogs the verified software, Windows 11 native desktop preview, frontend, CLI, execution-venue, security, and verification assets shipped in **PrismQuant v0.41.0 (Lumen OS 2.0)**. Every count, path, command, and boundary below is grounded directly in the repository source and reproducible audit scripts.

---

## 1. Release & Package Summary

| Attribute | Verified Value | Source of Truth |
| --- | --- | --- |
| **Version** | `0.41.0` (`Lumen OS 2.0`, 2026-12-22) | [`pyproject.toml`](../pyproject.toml) / `pquant --version` |
| **PyPI Distribution** | `prismquant-os` | [`pyproject.toml`](../pyproject.toml) |
| **Windows 11 Desktop (Public Preview)** | **95** native C#/AXAML files (`49,753` LOC, `.NET 10 + Avalonia 11.3.23 + Skia GPU + FluentAvaloniaUI`) + **14** embedded assets (`13` official venue PNG logos) + **7** external desktop locale packs + Inno Setup 6 installer (`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`) | [`desktop-win/PrismQuantDesktop/`](../desktop-win/README.md) |
| **CLI Entry Points** | `pquant`, `prismquant` (`quant_system.__main__:main`) | [`pyproject.toml`](../pyproject.toml) |
| **Runtime Requirement** | Python `>= 3.11` (CI verified on 3.11 & 3.12, Ubuntu & Windows) | [`pyproject.toml`](../pyproject.toml) |
| **Open-Source License** | **Apache License 2.0** | [`LICENSE`](../LICENSE) |
| **Backend Python Modules** | **234** governed modules under `quant_system/` (**793** module-level edges, **0** violations) | `python scripts/check_module_contracts.py` |
| **Frontend JS & Web Assets** | **9** zero-build pure-LF ordered JS files (`1,510,146 B`, **0 WARN / 0 FAIL**) + lazy-loaded `locales/en_backend_rules.json` + **5** locale packs (**8** UI languages, **1,124** DOM i18n keys, **0** undefined) | `python scripts/frontend_audit.py` |
| **CLI Subcommands** | **42** top-level subcommands across 6 functional groups (including **13**-client MCP exporter `pquant agent init`) | `quant_system/__main__.py` |
| **Execution Venue Clients** | **12** brokerage/exchange clients (5 US brokers incl. Moomoo OpenD + 7 Crypto exchanges) + `venues/perps/` (7 perp adapters) + **Polymarket CLOB Route A & Binance Prediction SAPI** (`prediction/`) | `quant_system/venues/factory.py`, `quant_system/runtime_config.py` |
| **Automated Test Suite** | **1,379** automated offline tests passing across Windows & Linux CI (incl. 40-case zero-trust P0 regression, AlphaForge scientific rigor, Deribit barrier, embedded runtime, rigor arena API, singleton/memory guard, nested factor validation & generation-value suites) | `pytest tests -q` |

---

## 2. Backend Assets: 25 Python Subpackages + 15 Root Modules (234 Governed Modules)

PrismQuant enforces strict unidirectional layering via [`scripts/check_module_contracts.py`](../scripts/check_module_contracts.py) (see [`docs/MODULE_CONTRACTS.md`](MODULE_CONTRACTS.md)):

- **L1 Foundation**: `data`, `security`, `broker`, `crypto_derivs`, `venues`
- **L2 Core Capabilities**: `net`, `ops`, `prism_core`, `research_os`
- **L3 Composition**: `backtest`
- **L4 Interaction**: `harness`, `trading_terminal`
- **L5 Agent Layer**: `agent_bridge`
- **L6 Terminal Layer**: `dashboard`

No module may import `quant_system.__main__`, and reverse edges from lower layers into higher layers fail CI unless explicitly justified or converted to lazy function-level imports.

### Complete 25-Subpackage + Root Breakdown

| Subpackage (`quant_system/`) | Modules (`.py`) | Layer / Domain | Representative Modules & Responsibilities |
| --- | ---: | --- | --- |
| `agent_bridge` | 4 | L5 · Agent | `mcp_server.py`, `proposal_queue.py`, `skill_exporter.py` — MCP stdio JSON-RPC 2.0 server, Tier-0/1/2 governance, **13-client** Agent config/SKILL exporter |
| `altdata` | 4 | Data / Alt | `sec_8k_reader.py` — Read-only SEC EDGAR 8-K corporate event scanner |
| `backtest` | 3 | L3 · Backtest | `runner.py`, `cta_cache.py` — Pure-math CTA runner, source+warehouse fingerprinted cache |
| `broker` | 6 | L1 · Execution | `base.py`, `paper_broker.py`, `live_broker.py`, `schwab_client.py`, `schwab_oauth.py` — Paper/live broker abstractions, `fsync` write-ahead intents, monotonic `_mutation_seq` concurrency guard, `confirmed_filled` settlement, Schwab OAuth2 7-day token health |
| `cli` | 5 | CLI Surface | `console.py`, `config_cmds.py`, `telemetry_cmds.py`, `i18n.py` — Interactive developer quant REPL / Live TUI mixins & 8-language localization |
| `cloud` | 3 | Network / Ops | `net_bench.py`, `remote_sync.py` — Exchange WebSocket TCP/TLS RTT probing and regional colocation hints |
| `compute` | 3 | Acceleration | `accel_ops.py`, `budget_governor.py` — Optional CPU (Numba) / CUDA (CuPy) acceleration with memory/CPU budget throttling |
| `crypto_derivs` | 4 | L1 · Crypto | `futures_paper_broker.py`, `futures_risk_guard.py`, `omni_scanner.py` — 7x24 perpetual futures paper ledger, 7-lock guardrails (hard global `<= 30x` cap), Binance HTTP 451 automatic OKX fallback, Monte Carlo leverage ruin audit |
| `dashboard` | 14 | L6 · Web UI | `server.py`, `auth.py`, `risk_overview.py`, `kline_service.py`, `routes_research_os.py`, `routes_prediction_lab.py`, `routes_agent_harness.py`, `routes_trading_terminal.py`, `autopilot_orchestrator.py` — Local HTTP/SSE server, zero-bypass local admin auth (`/api/auth/*`, `/evidence` `401` guard) & onboarding, 3×2 6-Layer Risk Center, TradFi `4h`/`30m` K-lines, Research OS & 16-job Autopilot routes |
| `data` | 4 | L1 · Data | `bars.py`, `market_data.py`, `pit_guard.py` — Unified OHLCV `Bar` / `Quote` types, platform-first loaders & `<= 2024-12-31` Point-in-Time ceiling guard |
| `engine` | 8 | Runtime | `runner.py`, `runner_support.py`, `strategy_executors.py`, `journal.py`, `event_index.py`, `paper_validation.py`, `evolution_report.py` — Main cycle loop, independent `<= 1s` kill-monitor backoff thread, parallel sidecars, daily JSONL journal, SQLite WAL index, 90-day paper validation |
| `harness` | 6 | L4 · Plugins | `protocols.py`, `registry.py`, `loader.py`, `plugin_sandbox.py`, `sandbox_worker.py` — Microkernel plugin registry, permission auditing, subprocess worker isolation |
| `llm` | 5 | AI Gateway | `provider_gateway.py`, `deepseek_client.py`, `news.py`, `risk_filter.py` — Optional cloud/Ollama LLM routing, news ingestion, AI traffic-light risk filter with fail-fast fallback |
| `net` | 3 | L2 · Network | `proxy_router.py`, `channel_doctor.py` — Domain-level direct/proxy split routing and connectivity diagnostics |
| `ops` | 5 | L2 · Ops | `init_supervisor.py`, `supervisor.py`, `soak.py`, `go_live.py` — Process supervision (`pquant up` / `service`), daily soak evidence collector, go-live readiness checker |
| `options` | 6 | Derivatives | `schwab_chain.py`, `pricing.py`, `cboe_vol.py`, `live_vol_signal.py`, `paper_options.py` — Option chain snapshots, IV surface, VIX term structure, defined-risk paper spreads |
| `prediction` | 17 | Prediction | `clob_live_executor.py`, `auto_runner.py`, `calibration_engine.py`, `combinatorial_arb.py`, `deribit_options_pricer.py`, `crypto_short_pricer.py`, `binance_prediction_client.py` — Polymarket CLOB Route A 3-pillar stack (combinatorial arb, Deribit implied probability alignment, 5-layer live gates & paired Brier tests) |
| `prism_core` | 18 | L2 · Execution | `alpha_x/` (`crypto_runner.py`, `execution_fsm.py`, `feature_bus.py`, `live_reconcile.py`, `pure_math_cta_crypto.py`, `queue_sim.py`, `regime_router.py`, `paper_drift_audit.py`, `crypto_pit_universe.py`, `carry_shadow_ledger.py`), `realtime/` (`ws_stream.py`, `mtm_service.py`, `reconciler.py`) — Core crypto execution, deterministic `client_order_id` & baseline-delta rollback, queue simulation & RFC 6455 WS |
| `research_os` | 45 | L2 · Research | `data_warehouse.py`, `gp_rebalancer.py`, `asymmetric_scheduler.py`, `crypto_cta_experiments.py`, `ai_central_dispatcher.py`, `llm_analyst.py`, `factor_lab.py`, `two_stage_sim.py`, `hmm_regime.py`, `cross_sectional.py`, `cta_engine.py`, `shadow_paper_bridge.py`, `evidence_ledger.py`, `overfit_metrics.py`, `service.py`, plus `edfs/` (9 files incl. `models.py` `permanent_ctx` air-gap & `sandbox.py` AppContainer/POSIX zero-pickle sandbox) — DuckDB warehouse, GP-2013 & Man AHL 2015 math kernels, EDFS scheduler & OS sandbox, dual-loop LLM research, causal HMM, DSR/HAC metrics, 0/35 evidence ledger |
| `risk` | 2 | Risk Gate | `gate.py` — Pre-trade fail-closed risk gate (stops, daily circuit breaker, spread/staleness/fat-finger caps, protective `SELL` exemption, US 5x23 session scaling) |
| `security` | 8 | L1 · Security | `sovereign_vault.py`, `audit_chain.py`, `totp_qr.py`, `api_scope_auditor.py`, `host_sentinel.py`, `release_manifest.py`, `release_audit.py` — PrismVault encryption, HMAC audit chain, TOTP, exchange API scope checks, Ed25519 signing, release sanitization |
| `strategy` | 19 | Strategies | `registry.py`, `custom_loader.py` (6-gate AST sandbox), `baa_canary.py`, `core_satellite_etf.py`, `causal_leader_80_20.py`, `alpha_stock_swing.py`, `intraday_pulse.py`, `lab_risk_overlay.py`, `dynamic_universe.py` — **5 Core Strategies + Custom `.py` Plugins** (`prismflow_ast_rmt` retired), 1s pulse engine, 4 read-only math risk valves |
| `tools` | 2 | Utilities | `connect_schwab.py` — Interactive OAuth helper for Schwab brokerage tokens |
| `trading_terminal` | 2 | L4 · Terminal | `service.py` — Independent manual/assisted order ticket unified via `LiveBroker` (`live_ledger.json`), Schwab 23H extended-hours live quote merging, 1-Click Fast Live Order (`fast_order: true` audit + 4 hard gates), venue isolation |
| `venues` | 23 | L1 · Venues | `base.py`, `factory.py`, `crypto_protocol.py`, `schwab_venue.py`, `ibkr_client.py`, `alpaca_client.py`, `tradier_client.py`, `binance_client.py`, `bybit_client.py`, `okx_client.py`, `perps/{base,binance_perp,bybit_perp,okx_perp,alt_perps,registry}.py` — Unified venue client factory & 7 consolidated perpetual adapters (`KILL_SWITCH` entry cancel preserving `reduceOnly`, OKX `ct_val` conversion) |
| `(root)` | 15 | Root Package | `__init__.py`, `__main__.py`, `paths.py`, `runtime_config.py`, `secrets_store.py`, `settings_service.py`, and core shared runtime/config modules directly under `quant_system/` |
| **Total** | **234** | **25 Subpackages + 15 Root** | Verified by `scripts/check_module_contracts.py` (`234 modules · 793 module-level edges · 0 violations`) |

### Companion Top-Level Directories & Handbooks

- `docs/QUANT_BEGINNER_GUIDE.md`: Built-in Quant Beginner Handbook (also rendered inside `Settings → Manuals → Quant Knowledge Handbook`) covering Zero-API Sandbox vs. Broker API launch modes, cross-sectional vs. time-series analysis, orderbook/Footprint/OFI data, factor `RankIC`/`ICIR`/`t-stat`/half-life, CTA strategy presets, and 6-layer risk control.

- `research/`: Public research verification records (`trials.csv` with 7,988 logged rows, `trial_counter.txt`, and registry template).
- `scripts/`: CI and ops tooling (`check_module_contracts.py`, `frontend_audit.py`, `sign_release_manifest.py`, `release_audit.py`, `scalability_bench.py`, `ui_layout_regression.py`).
- `examples/`: Zero-key runnable demonstrations ([`examples/quickstart_demo.py`](../examples/quickstart_demo.py) and `PrismQuant_Math_and_PIT_Quickstart.ipynb`).
- `plugins/`: First-party workspace plugin examples audited alongside core releases.
- `deploy/`: Containerization and deployment templates (`Dockerfile`, `docker-compose.yml`, `deploy/cloud-executor/`).

---

## 3. Frontend Assets: Zero-Build Modular Web Terminal

The Web Dashboard (`quant_system/dashboard/`) ships with **zero npm build steps and zero external CDN dependencies**. All UI assets are served locally by `quant_system/dashboard/server.py` and guarded by [`scripts/frontend_audit.py`](../scripts/frontend_audit.py) (see [`docs/FRONTEND.md`](FRONTEND.md)).

### Ordered Script Loading Pipeline (9 JS Modules)

`index.html` (`376 KB`, `385,487 B`, `4,759` lines) + `styles.css` (`508 KB`, `520,493 B`, `21,062` lines) load the 9 JavaScript modules in strict dependency order:

| Load Order | File (`quant_system/dashboard/`) | Size | Lines | Primary Responsibility |
| :---: | --- | ---: | ---: | --- |
| 1 | `i18n.js` | 113 KB (`115,239 B`) | 1,482 | 8-language runtime localization (`zh-CN`, `zh-TW`, `en`, `ja`, `ko`, `de`, `fr`, `es`), `t()`, `tFmt()`, DOM binder |
| 2 | `kline_chart.js` | 95 KB (`97,026 B`) | 2,314 | TradingView Lightweight Charts & native Canvas K-line candlestick rendering over Liquid Glass stage, overlays, and cursor interactions |
| 3 | `research_os.js` | 343 KB (`351,031 B`) | 6,457 | Lumen OS 6-step research pipeline, EDFS scheduler cockpit, GP-2013 & Man AHL telemetry, Liquid Glass custom date picker, Stage A/B Fast Backtest, 4D Factor Lab, HMM Regimes, CTA & Shadow Bridge |
| 4 | `trading_terminal.js` | 108 KB (`110,666 B`) | 2,767 | Independent Trading Terminal order ticket, session-scoped 1-Click Fast Live Order switch, live L1/depth feed, Schwab 23H extended-hours real-time quote clock, venue switcher |
| 5 | `risk_center.js` | 46 KB (`47,289 B`) | 909 | Dedicated top-level 3×2 full-symmetry 6-Layer Risk Command Center across All Markets / US Equities / Crypto Perps, survival gauge, full-width exposure matrix & audit stream |
| 6 | `app_core.js` | 162 KB (`166,024 B`) | 3,225 | Global state, SSE incremental sync, API wrapper, topbar & quick lock button, Notification Center, Dual UI Design Style switcher (`material` M3 Expressive ↔ `classic` Aurora Glass), theme/language controller |
| 7 | `settings_extras.js` | 107 KB (`109,388 B`) | 2,264 | 13-client Agent Hub, Custom `.py` 6-gate AST Strategy Studio & source inspector, 56-parameter developer tuning center, latency bench, GitHub updater, instant settings search |
| 8 | `app_panels.js` | 450 KB (`460,901 B`) | 8,421 | Core operational views (Overview, Settings Drawer, 5 Core Strategies + Custom Plugins guide, embedded Quant Beginner Handbook, Paper/Crypto/Prediction 3-pillar panels, Autopilot 16-job center) |
| 9 | `onboarding.js` | 51 KB (`52,582 B`) | 1,127 | 60fps pure-Canvas 3D optical prism login portal, first-run 5-step interactive onboarding wizard, TOTP reset & factory reset flows |
| **Total** | **9 Modular JS Files** | **1,510,146 B (~1.44 MiB)** | **28,966** | Audited by `frontend_audit.py`: **1,124** DOM i18n keys, **0** undefined |

### Localization Packs, Auth Routes & Modern Web Transport

- **8-Language Support & Dual UI Design Styles**: `zh-CN` and `en` live in `i18n.js` (`zh-TW` auto-derived via `toZhTW()`), paired with 5 parity-tested JSON packs in `quant_system/dashboard/locales/`: `de.json`, `es.json`, `fr.json`, `ja.json`, and `ko.json`. `Settings → General & Appearance` switches zero-reload between **Android 16 Material You (M3 Expressive)** (default) and **Classic Aurora Glass**, persisted in `localStorage` across tabs.
- **Zero-Bypass Local Admin Auth & Onboarding Routes**: `GET /api/auth/status`, `POST /api/auth/setup`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/reset-totp`, `POST /api/auth/factory-reset`, and `POST /api/onboarding/complete` power the zero-login-by-default localhost lock screen (`quant_system/dashboard/auth.py` with `.pq_admin_seal.json` `AUTH_TAMPER_LOCKED` protection) and 5-step onboarding state.
- **Automatic Cache Busting (`?v=<hash>`)**: `server.py` injects per-file `(mtime_ns, size)` version hashes into `/static/*.css` and `/static/*.js` references inside `index.html` at response time.
- **In-Memory Pre-Compressed `gzip` + `ETag` 304**: Static assets `>= 512 B` are pre-compressed once at level 5 (`~3.7x` transfer reduction) and cached alongside weak `ETag` headers (`W/"<digest>"`) for instant `304 Not Modified` revalidation, plus warm HTML caching (`1.70 ms`).
- **Unified SSE Event Stream**: `GET /api/stream/events` pushes lightweight engine heartbeats, risk alert counters, Schwab OAuth token health, and mark-to-market update ticks over Server-Sent Events.
- **Admin-Gated Evidence Route**: `GET /evidence` renders the zero-dependency interactive `0/35` Falsification Ledger (`GET /api/evidence/ledger` for raw JSON); when local admin authentication is enabled, `/evidence` and `/evidence/` enforce login and return `401 ADMIN_AUTH_REQUIRED` to unauthenticated requests.
- **Browser Defense-in-Depth**: Strict CSP locks `connect-src` to `'self'` plus whitelisted exchange public WebSocket endpoints; write endpoints enforce `Host` / `Origin` and per-boot CSRF token validation.

---

## 4. CLI Command Surface (42 Subcommands)

All 42 top-level subcommands registered in `quant_system/__main__.py` (invocable via `pquant <cmd>` or `prismquant <cmd>`):

### 4.1 Startup, Services & Interactive Shell (7)

| Command | Purpose |
| --- | --- |
| `up` | Supervise local Web Dashboard (`8770`) + paper engines (`--all-markets` for parallel US Equities + 7x24 Crypto, `--crypto` for crypto-only) |
| `dashboard` | Launch standalone local Web Dashboard (`127.0.0.1:8770`, `--host`, `--port`, `--open`) |
| `service` | Cross-terminal process supervisor control (`status` / `stop` / `logs`, `--name`, `--tail`, `--force`, `--json`) |
| `console` | Interactive developer quant REPL / Live TUI (`--simple`, `--lang`, `-c/--exec`) |
| `status` | Print concise system status summary |
| `autopilot` | Inspect all 16 automated scheduling jobs and live execution state (`--json`) |
| `scheduler` | Inspect and control the EDFS Event-Driven Falsification Scheduler (`status` / `tick` / `reset`, `--json`) |

### 4.2 Paper Trading, Derivatives, Prediction & Live Execution (10)

| Command | Purpose |
| --- | --- |
| `paper` | Run minute-level live-quote paper engine (US Equities or 7x24 Crypto Spot; `--once`, `--fake-data`, `--capital`, `--strategy`, `--venue`) |
| `reset-paper` | Archive current paper ledger & logs to cleanly restart with fresh virtual capital (default `$10,000`) |
| `crypto-paper` | Run PrismCore Alpha-X 7x24 crypto perpetual paper evolution engine (`--venue`, `--capital`, `--profile`, `--interval`, `--once`) |
| `perp` | Crypto perpetual toolkit (`scan`, `alpha-x`, `drift`, `carry`, `pit`, `audit`) |
| `predict` | Polymarket 3-pillar prediction-market CLI (`scan`, `arb`, `deribit`, `gates`, `ledger`) |
| `paper-options` | Run defined-risk options paper check (zero margin, never routes live orders) |
| `validate-paper` | Evaluate 3-month paper acceptance gate (90 calendar days / 60 trading days) |
| `soak` | Record or evaluate daily paper soak evidence (`collect` / `status`, `--min-days`, `--json`) |
| `go-live` | Execute pre-live readiness gate check (credentials, risk caps, reconciliation, kill-switch drill, soak; `--json`, `--out`) |
| `live` | Run live execution after passing paper soak, `$100` pilot cap, PrismVault TOTP/password unlock, and explicit manual confirmation |

### 4.3 Research, Backtesting & Data Onboarding (9)

| Command | Purpose |
| --- | --- |
| `data` | Data onboarding CLI (`init --demo` synthetic warehouse / `sync` real market bars / `status` coverage; `--market`, `--interval`, `--bars`, `--limit`, `--force`, `--json`) |
| `backtest` | Read-only backtesting (`--mode cta` pure-math CTA, `h1`–`h35` archived ledger lookups, or `intraday`; `--market`, `--interval`, `--limit`, `--fast`, `--no-cache`) |
| `evidence` | Build or export the `0/35` Evidence & Falsification Ledger (`--json`, `--html`, `--svg`) |
| `h19-watchlist` | Generate read-only H19 four-pillar monthly watchlist (`--source live|pre2025`, `--top`, `--json`; never opens `holdout/`) |
| `evolve-report` | Generate read-only paper execution review and attribution diagnostics (`--json`) |
| `collect-options` | Read-only Schwab live options chain snapshot + IV surface and defined-risk spread calculation |
| `scan-leaps` | Read-only scanner for deep-ITM LEAPS call replacements (`120–365 DTE`, `0.80 Delta`, zero margin) |
| `scan-8k` | Read-only SEC EDGAR 8-K corporate event scanner (optional `--deepseek` structured risk tagging) |
| `make-bench` | Run zero-lookahead Logit Avellaneda-Stoikov causal market-making backtest on recorded CLOB L2 snapshots |

### 4.4 Risk Control, Vault, Connectivity & Hardware Diagnostics (11)

| Command | Purpose |
| --- | --- |
| `kill` | Immediately engage emergency `KILL_SWITCH` and halt order routing |
| `resume` | Disengage `KILL_SWITCH` (requires TOTP + master password or `.pqkey` when vault emergency lock is active) |
| `vault` | Manage zero-trust PrismVault (`--action status|seal|wipe`) |
| `survival` | Inspect and manage runtime survival posture & drawdown circuit-breaker state (`status` / `observe` / `clear`) |
| `risk-radar` | Read-only live portfolio risk radar (zero orders, zero account numbers on disk, IV surface + concentration scenarios) |
| `connect` | Re-authorize Schwab OAuth2 via browser flow |
| `smoke` | Read-only single SPY quote probe to verify brokerage token validity |
| `health` | Pre-session read-only health check (Schwab, LLM gateway, news feeds, trading hours) |
| `net` | Measure exchange WebSocket TCP/TLS RTT and colocation recommendations (`bench --venue all|binance|bybit|okx`) |
| `channel-doctor` | Per-domain direct vs. proxy connectivity diagnostic (detects geo-blocks, HTTP 451, stale proxy settings) |
| `compute` | Inspect local hardware quotas and run CPU/GPU throttled acceleration benchmark (`status` / `bench`) |

### 4.5 AI Agents, MCP & Microkernel Plugins (3)

| Command | Purpose |
| --- | --- |
| `mcp` | Start Model Context Protocol (MCP stdio JSON-RPC 2.0) server (Tier-0 read-only by default; `--allow-paper-write` for Tier-1; Tier-2 live always proposal/kill-only) |
| `agent` | Export MCP configs and universal `SKILL.md` for all **13** local AI clients: `antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, and `kimi-code` (`pquant agent init --client all`) |
| `plugin` | Microkernel Harness management (`list`, `enable`, `disable`, `scaffold`, `audit`, `sandbox`) |

### 4.6 Supply-Chain Verification & Release Sanitization (2)

| Command | Purpose |
| --- | --- |
| `verify-release` | Verify Ed25519 signature (RFC 8032) and artifact SHA-256 hashes of a release manifest (`--manifest`, `--signature`, `--artifacts-dir`) |
| `release-audit` | Pre-release sanitization audit scanning repository and built `.whl` for proprietary data, secrets, or training artifacts (`--wheel`, `--json`) |

---

## 5. Broker & Exchange Client Maturity Matrix

PrismQuant registers **11** brokerage/exchange clients in `quant_system/venues/factory.py` (`VENUE_PRESETS`) plus the dedicated **Polymarket CLOB Route A** prediction-market stack in `quant_system/prediction/`.

| # | Venue | Market Track | Implementation Path | Maturity Level | Live Execution Status & Hard Boundaries |
| :---: | --- | --- | --- | --- | --- |
| 1 | **Charles Schwab** | US Equities / ETFs / Options | `venues/schwab_venue.py`, `broker/schwab_client.py` | **Tier 1 · Maintainer Live-Verified** | Verified by the maintainer on a real account; full OAuth2 (7-day refresh health monitoring), L1 quotes, options chain, 5x23 extended-hours phase routing, paper & gated live execution |
| 2 | **Interactive Brokers (IBKR)** | US Equities / ETFs | `venues/ibkr_client.py` | **Tier 2 · Experimental (Mock/Paper Only)** | Local Client Portal Gateway REST implemented & unit-tested, **not yet verified by the maintainer with live funds** — test in paper/tiny size first and report issues |
| 3 | **Alpaca** | US Equities | `venues/alpaca_client.py` | **Tier 3 · Client-Layer (Paper Default)** | Defaults to Paper API (`DEFAULT_ALPACA_PAPER_URL`); client-layer integration only |
| 4 | **Tradier** | US Equities / Options | `venues/tradier_client.py` | **Tier 3 · Client-Layer (Sandbox Default)** | Defaults to Sandbox API (`DEFAULT_TRADIER_SANDBOX_URL`); client-layer integration only |
| 5 | **Binance** | Crypto Spot + Perps | `venues/binance_client.py`, `venues/perps/binance_perp.py` | **Tier 1 · Maintainer Live-Verified** | Verified by the maintainer on a real account & hardened against live failure modes (`KILL_SWITCH` entry cancel preserving `reduceOnly`, baseline-delta stop rollback, HTTP 451 auto-fallback to OKX in scanner); optional opt-in read-only `userDataStream` and periodic REST position reconciliation (off by default) |
| 6 | **Bybit** | Crypto Spot + Perps | `venues/bybit_client.py`, `venues/perps/bybit_perp.py` | **Tier 1 · Maintainer Live-Verified** | Verified by the maintainer on a real account & hardened against live failure modes (full open-order pagination, `KILL_SWITCH` entry cancel preserving `reduceOnly`); supports API Key/Secret and OAuth credential loading |
| 7 | **OKX** | Crypto Spot + Perps | `venues/okx_client.py`, `venues/perps/okx_perp.py` | **Tier 2 · Experimental (Mock/Paper Only)** | Protocol signing, `ct_val` contract-to-base conversion, funding/OI failover & adversarial unit tests implemented, **not yet verified by the maintainer with live funds** — validate on paper/tiny size first and submit community feedback |
| 8 | **Bitget** | Crypto Spot + Perps | `venues/bitget_client.py`, `venues/perps/alt_perps.py` | **Tier 3 · Live Unlock Blocked** | Paper/read-only supported (`reduce_position` + isolated margin locking implemented); **live unlock is blocked by default** because withdrawal permissions cannot be verified remotely |
| 9 | **Gate.io** | Crypto Spot + Perps | `venues/gateio_client.py`, `venues/perps/alt_perps.py` | **Tier 3 · Paper / Guarded** | **Live entry opening disabled** until exchange-side stop orders are implemented |
| 10 | **KuCoin** | Crypto Spot + Perps | `venues/kucoin_client.py`, `venues/perps/alt_perps.py` | **Tier 3 · Paper / Guarded** | **Live entry opening disabled** until exchange-side stop orders are implemented |
| 11 | **Hyperliquid** | On-Chain Perp DEX | `venues/hyperliquid_client.py`, `venues/perps/alt_perps.py` | **Tier 3 · Read-Only** | On-chain public quotes and read-only account telemetry; zero live order placement |
| +1 | **Polymarket CLOB (Route A)** | On-Chain Prediction Markets | `prediction/clob_live_executor.py`, `prediction/*` (17 modules) | **Tier 2 · Experimental (Route A Rebuilt)** | Rebuilt after falsifying 5m spot-vs-PM arbitrage (659 settlements) into 3-pillar stack (combinatorial arb, Deribit surface alignment, 5-layer live gates); **live CLOB routing not yet verified on maintainer live funds** — start in paper/tiny size (optional `eth-account` extra) |

> Live execution across all venues is **disabled by default** and requires clearing `KILL_SWITCH`, PrismVault authentication, single-order caps, exact-symbol verification, manual confirmation phrases, and live-feed provenance checks. See [`docs/GO_LIVE_RUNBOOK.md`](GO_LIVE_RUNBOOK.md) and [`docs/LIVE_TRADING_MANUAL_EN.md`](LIVE_TRADING_MANUAL_EN.md).

---

## 6. Security, Sandbox & Quality Assurance Assets

| Asset | Implementation | Technical Specification & Honest Boundary |
| --- | --- | --- |
| **PrismVault (Zero-Trust Secret Store)** | `quant_system/security/sovereign_vault.py`, `totp_qr.py` | KDF: `scrypt(N=16384, r=8, p=1)`; AEAD: `AES-256-GCM` with AAD binding (outer Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256`); RFC 6238 TOTP anti-replay set + escalating lockout (`3->15s`, `4->60s`, `5->900s`, `>=6->3600s`); instant memory zeroization on seal (`seal_and_zeroize`). Local threat model only (does not defend against a compromised same-OS-user root session). |
| **Zero-Bypass Local Admin Auth & `/evidence` Guard** | `quant_system/dashboard/auth.py`, `dashboard/server.py` | Zero-login frictionless default on `localhost`; optional local admin lock screen using salted `hashlib.scrypt`, `HttpOnly; SameSite=Strict` session cookies (`pq_admin_session`, 24h sliding TTL), 5-attempt lockout, `.pq_admin_seal.json` anti-tamper sealing (`AUTH_TAMPER_LOCKED`), TOTP online reset / `RESET-PRISMQUANT` factory reset, and `401 ADMIN_AUTH_REQUIRED` protection for `/evidence` when enabled. |
| **Tamper-Evident Audit Chain** | `quant_system/security/audit_chain.py` | Append-only SHA-256 hash chain + HMAC entry authentication + `.watermark.json` head watermark; detects tampering, tail truncation, file deletion, wipe, and v1 downgrade. |
| **KILL_SWITCH, `LiveBroker` WAL & `<= 30x` Hard Locks** | `quant_system/risk/gate.py`, `broker/live_broker.py`, `crypto_derivs/futures_risk_guard.py`, `dashboard/risk_overview.py` | Fail-closed emergency circuit breaker (`pquant kill` / UI button / reconciliation critical drift); US `LiveBroker` `fsync` write-ahead intents, monotonic `_mutation_seq` concurrency guard, `confirmed_filled` settlement, protective `SELL` exemption & independent `<= 1s` kill-monitor backoff; Crypto 7-venue `KILL_SWITCH` open-entry cancel preserving `reduceOnly` & hard global leverage ceiling **`<= 30x`** (TradFi `<= 10x` / off-hours `<= 3x`, `>= 5x` 8-language risk modal). |
| **EDFS Process-Wide Air-Gap & OS-Level Sandbox** | `quant_system/research_os/edfs/models.py`, `edfs/sandbox.py` | Irreversible process-wide `permanent_ctx` air-gap guard (blocking child-thread bypass of `_audit_hook` / `_guarded_duckdb_connect`) + isolated subprocess execution using Windows **AppContainer + Job Object** (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) and POSIX **isolated process groups** (`start_new_session` / `os.killpg`) over strict zero-pickle JSON IPC, verified by **69** EDFS tests. |
| **Subprocess Plugin Sandbox (M2) & Custom `.py` 6-Gate AST** | `quant_system/harness/plugin_sandbox.py`, `sandbox_worker.py`, `strategy/custom_loader.py` | Runs external plugins in isolated worker subprocesses over line-delimited JSON IPC with `plugin.json` permission ceilings (`KNOWN_PLUGIN_PERMISSIONS`), CPython `sys.addaudithook`, and per-call timeout kill; custom `.py` strategies enforce mandatory 6-gate static AST audit before load. User plugins under `.prismquant/plugins/` never auto-run unless `PRISMQUANT_TRUST_USER_PLUGINS=1`. See [`docs/SANDBOX.md`](SANDBOX.md) and [`docs/PLUGIN_SECURITY.md`](PLUGIN_SECURITY.md). |
| **Ed25519 Release Signing** | `quant_system/security/release_manifest.py`, `release_keys.json` | Pure-Python RFC 8032 Ed25519 signature verifier + canonical JSON + artifact SHA-256 checks (`pquant verify-release`). Pinned keys fail closed when empty; signing seed stays offline. See [`docs/RELEASE_SIGNING.md`](RELEASE_SIGNING.md). |
| **Automated Regression & Contract Gates** | `tests/` (`191` files, `1,379` offline tests), `scripts/` | Hermetic offline Pytest regression suite (**1,379** tests across **191** test files; **437** Python files, **236,677** lines repo-wide); paired with `ruff`, `check_module_contracts.py` (**234** modules, **793** edges, **0** violations), `frontend_audit.py` (**9** JS files, **1,124** keys, **0** undefined), `pquant release-audit`, and `examples/quickstart_demo.py`. |

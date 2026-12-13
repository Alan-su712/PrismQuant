# PrismQuant Roadmap

This roadmap describes the direction of PrismQuant (product surface: **Lumen OS**) and the evidence we require before calling a milestone done.

> **A roadmap is not a commitment.** It records current intent, not a contract, a delivery date, or a promise of support. Priorities change as issues, security reports, and real usage teach us something. Items move when the linked issue and the exit criteria say they are ready, not because a date passed. Discussion happens in GitHub Issues; process is described in [`GOVERNANCE.md`](GOVERNANCE.md).

## Status at a glance

| Milestone | Theme | Status | Window |
| --- | --- | --- | --- |
| [v0.10.0](#v0100--research-workbench-apache-20) | Research workbench, backtesting, reconciliation, data onboarding, signed releases | **Released** 2026-12-06 | Done |
| [v0.11.0 / v0.11.1](#v0110--public-launch-and-safe-extensibility) | Public launch: PyPI (`prismquant-os`), governance, plugin permissions, `pquant up`, go-live gate, extended-hours K-lines | **Released** 2026-12-08 | Done |
| [v0.12.0 / v0.13.0](#v0120--execution-realism-in-the-loop) | Standalone 6-Layer Risk Center, Stage A/B Fast Backtest with Reality Gap waterfall, Shadow-to-Live candidate queue, 12-Sector heatmap, 4D Factor Matrix, gzip/ETag/SSE & SQLite WAL | **Released** 2026-12-09 | Done |
| [v0.20.0 / v0.20.1](#v0200--v0201--generational-slimming-custom-py-plugins--zero-bypass-auth) | A+B+C 180k-LOC slimming (198 governed modules), Custom `.py` Strategy Plugins (AST sandbox + anti-lookahead), Android 16 Material You + Classic dual UI, 3D Prism zero-bypass admin auth & 5-step onboarding, Lumen OS CLI & 10-client MCP | **Released** 2026-12-10 | Done |
| [v0.31.0 (Lumen OS 1.5)](#v0300--lumen-os-15-razor--edfs-irregular-unfair-llm-scheduling-alpha-x-phase-02--project-razor) | **Lumen OS 1.5 (Razor)**: Irregular Dynamic Unfair LLM Scheduling (`EDFS`), Crypto Alpha-X Phase 0–2 (PIT delisted archive, drift audit, carry shadow ledger, 40× removal & `>=5×` risk modal), Prediction 3-Pillar overhaul, Project Razor (`16.6×` warm HTML speedup), TradingView K-line, M3 Expressive motion & 13-client MCP + CLI parity | **Released (Latest)** 2026-12-13 | Done |
| [v1.0.0](#v100--isolation-and-live-adversarial-validation) | Process isolation, Binance private WebSocket write path, multi-venue live adversarial validation | Planned, criteria-gated | Criteria-gated |

Status meanings:

- **Released** — shipped, tagged, and documented in [`CHANGELOG.md`](CHANGELOG.md).
- **In progress** — work has started and the exit criteria are being implemented.
- **Planned** — accepted as direction, not started.
- **Criteria-gated** — no date is meaningful until the exit criteria pass; the version number is reserved, not promised.

## v0.31.0 — Lumen OS 1.5 (Razor): EDFS Irregular Unfair LLM Scheduling, Alpha-X Phase 0–2 & Project Razor

**Released 2026-12-13 (Latest).** Delivered:
- **Irregular Dynamic Unfair LLM Scheduling (`EDFS`)**: Replaced 24/7 static-history polling with an event-driven 4-state machine (`SLEEPING / TRIAGING / FUNNEL_RUNNING / TRIPPED`), a reverse-biased 4-stage early-stop funnel (0 LLM tokens on L0/L1; 85% frontier budget focused on red-team falsification of Top 5% survivors), append-only effective-`N` ledger (`1.5×` adaptive mutation penalty), 4 hard circuit breakers, and `2025+` holdout air-gap lock (`HoldoutAirGapError`).
- **Crypto Alpha-X Phase 0–2 & Leverage Hardening**: Frozen CTA parameters (`alpha_x_cta_v3_frozen_202612`), per-symbol real funding intervals (`1h/2h/4h/8h`), Paper-vs-Backtest drift audit (`pquant perp drift`), delisted-inclusive PIT archive & multiplier table (`pquant perp pit`), zero-order Spot-Perp Carry shadow ledger (`pquant perp carry`), permanent removal of `40×` leverage (global cap `<= 30×`), and 8-language `>= 5×` fixed-leverage risk modal.
- **Prediction Market 3-Pillar Overhaul**: Combinatorial & logical constraint arb (`pquant predict arb`), Deribit options implied probability alignment (`pquant predict deribit`), and CLOB 5-layer live gate + paired Brier significance (`pquant predict gates`) under a Material You partitioned UI.
- **Project Razor (`剃刀计划`) & M3 Expressive Motion**: Warm `GET /` sped up **16.6×** (`28.3ms → 1.70ms`), HTTP/1.1 Keep-Alive, `immutable` fingerprinted assets, cross-second `/api/status` `304`, TradingView Lightweight Charts engine, damped spring LLM Dispatcher drawer animation, 0ms/10ms crypto pool switching with frosted veil, and 13-client MCP (`ZCode`, `Hermes`, `OpenClaw`) + full CLI parity (`perp`, `predict`, `scheduler`, `survival`).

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

Opening a project that has so far shipped signed source releases to early users, so that strangers can install it from a package index, inspect the full history, extend it, and verify what they run.

**Status:** staged on the private `master` branch. The init-style supervision path (`pquant up` + `pquant service`), the plugin sandbox with a permission manifest (`pquant plugin sandbox|audit`), and the go-live gate (`pquant go-live check` + `pquant soak`) are implemented and covered by hermetic tests. Remaining launch blockers are external: PyPI trusted publisher configuration, the public-repository cutover, and a real publish rehearsal with the maintainer signing seed.

Scope:

- **PyPI** — `pip install prismquant-os`, signed wheels and sdist, Python 3.11 and 3.12.
- **Public repository** — full history made public under Apache-2.0, with a secret-scanned history and a clean default branch.
- **Governance** — [`MAINTAINERS.md`](MAINTAINERS.md), [`GOVERNANCE.md`](GOVERNANCE.md), [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md), [`CITATION.cff`](CITATION.cff), [`ROADMAP.md`](ROADMAP.md), [`TRADEMARK.md`](TRADEMARK.md) published and linked from the README.
- **Plugin permission model** — third-party extensions declare the capabilities they need (filesystem, network, exchange credentials, process execution); the host prompts once per grant, records grants in the audit chain, and denies everything not declared.
- **`pquant up` init process** — one command starts the local supervision path (API, worker, dashboard) with health checks, a consistent data directory, and a clean shutdown.

**Exit criteria (verifiable):**

1. A clean Python 3.11 and 3.12 environment on Linux and Windows installs `prismquant==0.11.0` from PyPI; `pquant --version` prints `0.11.0`.
2. The 60-second demo (`pquant data init --demo`, `pquant backtest --mode cta`) succeeds from that clean install with no keys and no network market data.
3. The public repository's default branch contains no private data, keys, or personal paths: a documented secret scan over full history is clean.
4. All six governance files are merged, internally consistent, and reachable from the README in at most two clicks; CI has a link checker for them.
5. The plugin permission model has: a documented manifest schema, a permission prompt with an explicit deny path, audit-chain entries for grant and revoke, and automated tests proving an undeclared capability is refused.
6. `pquant up` starts the stack from a fresh data directory, passes its health checks, and shuts down cleanly; an end-to-end smoke test runs in CI.
7. Discussion spaces, issue templates, and a triage policy are live, and the launch checks in [`docs/LAUNCH_PLAYBOOK.md`](docs/LAUNCH_PLAYBOOK.md) are complete.

## v0.12.0 — Execution realism in the loop

The current CTA backtest is honest about being a fast research path; execution-realism modeling exists in the codebase but is not yet part of the standard report. This milestone makes the report tell the truth about fills and costs by default.

Scope:

- **Execution-realism metrics in backtest reports** — fill rate, queue-position assumptions, latency assumptions, slippage decomposition, rejection/replace counts, and their sensitivity ranges appear in the standard run output and export, not in a side experiment.
- **Data onboarding v2** — versioned dataset manifests, checksums, resumable and offline-verifiable imports, schema migration for existing local stores, and clear provenance for every dataset used by a run.
- **English documentation** — the English README and docs reach parity for installation, first run, backtest semantics, claim boundaries, and extension authoring; Chinese docs remain maintained, not frozen.

**Exit criteria (verifiable):**

1. Every CTA backtest report contains an execution-realism section with the metrics above, a schema version, and the assumptions used; a golden report test fails if the section disappears.
2. The report states explicitly, in plain language, when a metric is modeled rather than observed, and links the method note.
3. `docs/CLAIMS.md` is updated so any claim that depends on the new metrics has evidence and a boundary, and any claim the metrics contradict is narrowed or removed.
4. Data onboarding v2 can import a dataset from a checksum-pinned manifest, resume an interrupted import, and reject a corrupted or modified payload with a non-zero exit code and a clear error.
5. A fresh machine with only the published package can complete onboarding and the demo using the documented commands.
6. English docs pass a link check with zero broken internal links, and a documented parity table maps each English page to its Chinese counterpart.
7. The test baseline is updated with the new report, onboarding, and documentation checks, and CI enforces them.

## v1.0.0 — Isolation and live adversarial validation

The 1.0 line is about not trusting plugins, strategy code, or a single exchange with the machine or the money. It is a safety milestone, not a feature milestone.

Scope:

- **Plugin and strategy process isolation** — untrusted extensions run in a separate process with a declared capability set, OS-level resource limits, a hard kill switch, crash containment, and no ambient credential access.
- **Binance private WebSocket write path** — user-data stream handling (listen-key lifecycle, reconnect, gap recovery) plus signed order placement, cancellation, and reconciliation, with idempotency keys and a documented failure matrix.
- **Multi-venue live adversarial validation** — the execution path exercised against more than one venue under deliberately hostile conditions (latency, partial fills, rejects, disconnects, rate limits), with reconciliation evidence and an incident log.

**Exit criteria (verifiable):**

1. A hostile-plugin test suite runs extensions that attempt undeclared filesystem, network, credential, and process access, and every attempt is blocked, logged, and attributable in the audit chain.
2. Killing or crashing an isolated plugin or strategy process leaves the host alive, marks the attempt failed, and produces a diagnosable artifact; no partial state is left that a later run silently trusts.
3. Capability grants are revocable at runtime, and revocation takes effect without restarting the host.
4. The Binance private WebSocket path survives: forced disconnect, missed messages, listen-key expiry, rate-limit responses, duplicate submits, and cancel/replace races — each covered by an automated test or a documented adversarial run with evidence.
5. A continuous live run of at least 30 days on at least two venues reconciles orders, fills, fees, and balances within documented tolerances; every material deviation is logged and explained.
6. There are no unresolved P0 incidents from the validation period, and the incident log is published in redacted form.
7. The public API and plugin interfaces are frozen; from 1.0.0 onward, backward-incompatible changes follow strict SemVer as defined in [`GOVERNANCE.md`](GOVERNANCE.md) §4.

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

# Claims & Evidence Ledger

> **English** · [简体中文](CLAIMS_ZH.md)
>
> **Baseline**: PrismQuant `v0.33.0` (`Lumen OS 1.5`, PyPI `prismquant-os`, 2026-12-16) — **220** governed modules / **743** dependency edges / **1,099** automated tests across **161** test files / **42** top-level CLI commands.
> **Purpose**: Every performance, correctness, security, and research claim across the README, Web Dashboard, and documentation is paired with its reproducible evidence (code path, test, command, artifact) and explicit boundary where it stops applying. **If a claim cannot be verified, it must be narrowed or removed.**
>
> **Measurement Discipline**: Run commands from the repository root inside the project virtualenv. Timing figures are **single-machine measurements** that vary with CPU, disk, data size, and network—never universal SLA guarantees.

---

## 0. Public vs. Private Reproducibility Matrix

To prevent ambiguity between what any open-source reader can run immediately and historical studies produced on private institutional datasets:

| Area / Claim | Public Offline Reproducible? | Reproduction Command (Zero API Keys) | Boundary & Disclosure |
| --- | :---: | --- | --- |
| **Zero-Key Math Operators, PitGate AST, DSR Collapse & Queue Simulator** | **YES (30s)** | `python examples/quickstart_demo.py` | Deterministic synthetic data; verifies Vietoris-Rips $H_0/H_1$, Order-3 Rough Path Chen's identity, Sinkhorn WDRO, `PitGate(lag>=1)`, DSR collapse (`N=1 -> 7,974`), and queue-aware partial fills. |
| **Lumen OS Demo Warehouse & Pure-Math CTA Backtest** | **YES (60s)** | `pquant data init --demo --market all && pquant backtest --mode cta --market crypto --interval 1h --limit 500` | Writes synthetic `offline_deterministic_benchmark` bars; explicitly tagged non-live and never promoted to live proposals. |
| **0/35 Falsification Ledger, 5 Failure-Mode Demos & Full H1–H35 Source Archive** | **YES (3–5s)** | `pquant evidence --json && python examples/falsification_cases/run_5_failure_modes.py` | 5 deterministic failure-mode reproductions live in `examples/falsification_cases/`; all 35 sanitized strategy audit scripts, PIT factors & configs are publicly archived at [**`PrismQuant-H1-H35-Archive`**](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive). |
| **1,099 Automated Tests (161 Files), 220 Governed Modules / 725 Edges, Security & M1–M3 Ops** | **YES (CI)** | `pytest tests -q && python scripts/check_module_contracts.py --json && pquant release-audit --json` | Hermetic offline suite verified on Ubuntu & Windows across Python 3.11 & 3.12 (including EDFS air-gap/AppContainer sandbox, subprocess plugin sandbox, Ed25519 RFC 8032, and PrismVault). |
| **H1–H35 Full Historical US Equity & Options Re-Runs (2010–2024)** | **Code: Public / Raw Data: Private** | Source code: [`PrismQuant-H1-H35-Archive`](https://github.com/Alan-su712/PrismQuant-H1-H35-Archive) · Summary: `docs/research/STRATEGY_LIBRARY.md` | All 35 sanitized strategy scripts & configs are open for inspection; raw PIT equities, SEC Form 4, and options datasets (`data_clean/pre2025/`) are excluded due to redistribution licenses and size. |
| **12-Symbol × 3,000-Bar Real Warehouse Timing Benchmark** | **BYO Data** | `pquant data sync --market crypto --interval 15m --limit 3000 && pquant backtest --mode cta --market crypto --interval 15m --limit 3000 --fast` | Requires syncing live public bars first (or running synthetic `scripts/scalability_bench.py` offline). |

---

## 0.1 Core Regression Gate

```bash
ruff check . --select E9,F63,F7,F82,F
python scripts/check_module_contracts.py --json
python scripts/frontend_audit.py
python -m quant_system release-audit --json
pytest tests -q
python examples/quickstart_demo.py
```

---

## 1. Performance Claims

| Claim | Evidence | Boundary |
| --- | --- | --- |
| Fast CTA backtest (12 symbols × 3,000 bars) ~1.4s; `--fast` ~1.0s | `pquant backtest --mode cta --market crypto --interval 15m --limit 3000 [--fast]`; `tests/quant_system/test_backtest_speedups.py`; `CHANGELOG.md` | Requires local DuckDB rich warehouse; excludes one-time Numba JIT (~0.2–0.4s); CPU-dependent. |
| Backtest cache hit ~1ms (cold run ~1.0–1.5s) | `quant_system/backtest/cta_cache.py`; disable via `PRISMQUANT_BACKTEST_CACHE=0`; key hashes 9 source files + warehouse fingerprint | Invalidates whenever source or warehouse changes; programmatic API defaults to `use_cache=False` (CLI defaults on). |
| 33 vectorized microstructure features / 3,000 bars ~15ms (~18× faster than rolling-window loop) | `quant_system/research_os/orderflow_features.py`; numerical parity max abs diff = `0.0` across all 33 fields | Depends on NumPy version; parity locked by unit tests. |
| 4-state Baum-Welch HMM on 3,000 bars ~40ms (Numba) / ~0.5–1.0s (pure NumPy fallback) | `quant_system/research_os/hmm_regime.py::_get_numba_kernels()`; `tests/quant_system/test_hmm_accel.py` | Numba is optional (`pip install -e ".[accel-cpu]"`); automatic pure-NumPy fallback preserves identical states (`gamma <= 1e-7`). |
| DuckDB rich warehouse batch load (12 symbols × 3,000 bars) ~0.55–0.62s | `resolve_universe_panel` / `load_rich_bars_many` | Affected by OS page cache and warehouse size. |
| Synthetic scalability (`--fast`): 24×400 ~0.5s; 120×1,200 ~16s; 200×1,500 ~40s; ~114MB Python peak allocation | `python scripts/scalability_bench.py --symbols 200 --bars 1500 --json`; `tests/quant_system/test_scalability_smoke.py` | Synthetic bars, single CPU, excludes disk/warehouse IO; scales approximately linearly with symbol count. |

---

## 2. Correctness & Anti-Lookahead Guards

| Claim | Evidence | Boundary |
| --- | --- | --- |
| Hard 20% blind OOS split + minimum 20-day sample gate; insufficient sample blocks live promotion | `quant_system/research_os/cta_engine.py`; `tests/quant_system/test_cta_backtest_hardening.py` | Thresholds (20 days, DSR ≥ 0.55, Sharpe ≥ 0.5, MDD ≤ 18%) are engineering heuristics, not statistical theorems. |
| Strictly causal HMM (fits only on `<= train_end`, forward-only filtering) | `hmm_regime.py::_forward_filter_causal`; future-perturbation invariance tests in `test_cta_backtest_hardening.py` | "Causal" means zero future information leakage—not that the regime model is guaranteed profitable. |
| Walk-Forward operates strictly inside OOS; short-sample fallback is explicitly labeled | `cta_engine.py` `walk_forward` (`sample_region` / `note_cn`) | Fallback mode is not strict out-of-sample and is visibly tagged. |
| Queue-aware fills: float-tolerant touch, aggressive-flow cap, zero-flow conservative hold | `quant_system/prism_core/alpha_x/queue_sim.py`; `tests/quant_system/test_queue_realism.py`; [`docs/EXECUTION_REALISM.md`](EXECUTION_REALISM.md) | Does not model full L3 book depth, cancel races, network latency, or lot sizes; **CTA backtests are not yet wired to this queue simulator**. |
| Tamper-evident audit chain detects tail truncation, wipe, file deletion, and v1 downgrade | `tests/quant_system/test_audit_credibility_fixes.py::test_audit_chain_detects_*`; `.watermark.json` HMAC | Cannot stop a privileged OS user from wiping the entire runtime directory; users own offsite backups. |
| Synthetic data never promotes champions or live proposals | `research_os/ai_central_dispatcher.py`; `tests/quant_system/test_release_hardening_round5.py` | Applies to the Research OS dispatcher/proposal pipeline; custom external scripts must enforce their own labels. |
| EDFS (Event-Driven Falsification Scheduler) append-only ledger (`edfs_trials.csv`), process-wide permanent air-gap & Windows AppContainer / POSIX isolated subprocess sandbox | `quant_system/research_os/edfs/*`; `tests/quant_system/test_edfs_security_regressions.py`, `test_edfs_funnel_and_scheduler.py`, `test_edfs_triggers_and_breakers.py`, `test_edfs_ledger_and_policy.py` | Local process/AppContainer isolation defends against accidental leakage and untrusted evaluator probes (including child threads & DuckDB external access), not kernel zero-days or same-OS-admin tampering. |
| Custom `.py` 6-gate AST sandbox plugins (`paper_only` admission) | `quant_system/strategy/custom_plugins.py`; `settings_extras.js` (6-gate frosted-glass audit modal & read-only source inspector) | Static AST gate blocks common unsafe imports/IO and lookahead constructs (`.shift(-k)`, `.bfill()`), but static analysis cannot prove economic validity or defend against deliberate C-extension evasion outside sandboxed execution. |
| US 5×23 extended-hours guardrails (`pre_market` / `after_hours` / `overnight`, `20:00–21:00 ET` maintenance halt, limit-only, spread caps 35/50 bps, 0.75×/0.50× entry scaling, auction buffer) & daily journal filtering | `quant_system/calendar.py`, `risk/gate.py`, `broker/paper_broker.py`, `broker/live_broker.py`, `engine/journal.py`; `tests/quant_system/test_us_23h_session.py`, `tests/quant_system/test_notifications_and_journal.py` | Library `Settings.us_session_mode` defaults to `"regular"`; Dashboard `UserRuntimeConfig.us_session_mode` defaults to `"23h"` (configurable to `regular`/`extended`/`23h`). Actual extended-hours fills depend on broker venue liquidity and overnight routing eligibility. |

---

## 3. Security Claims

| Claim | Evidence | Boundary |
| --- | --- | --- |
| Zero-trust local vault: `scrypt(N=16384, r=8, p=1)` + `AES-256-GCM` (outer Windows DPAPI / POSIX `PBKDF2-HMAC-SHA256`) + TOTP + brute-force lockout + fail-closed uninitialized | `quant_system/security/*`, `SECURITY.md`; RFC 6238 vectors, AES-GCM AAD binding, Host/Origin/CSRF 403 tests | **Local threat model**: does not defend against a compromised same-OS-user root session; `persist_permanent` trades convenience for same-user trust; user plugins require `PRISMQUANT_TRUST_USER_PLUGINS=1`; updater does not auto-verify signatures (run `pquant verify-release`). |
| Ed25519 release signing (RFC 8032) + artifact SHA-256 + pinned public keys | `quant_system/security/release_manifest.py`, `release_keys.json`, `docs/RELEASE_SIGNING.md`, `tests/quant_system/test_release_manifest.py` | Signing seed stays offline; key rotation ships via release; verification fails closed. |
| CSP locks `connect-src` to `'self'` + exchange public WS whitelist; zero CDN, zero npm build; optional local admin auth protects `/evidence` (`401` when unauthenticated) | `quant_system/dashboard/server.py`; `docs/FRONTEND.md`; `python scripts/frontend_audit.py` (`9` JS `1,728,820 B`, `1,124` DOM i18n keys) | Browser defense-in-depth and optional local session lock (`hashlib.scrypt` + `HttpOnly; SameSite=Strict`); localhost stays zero-login until enabled. |
| Dual-domain parallel continuity, venue hot-switch & WS lifecycle covered by tests | `tests/quant_system/test_multi_venue_parallel_continuity.py`, `test_live_security_e2e.py` | Protocol/state-machine level; not a substitute for multi-week live soak validation. |

---

## 4. Live Execution & Exchange Boundaries

- **Paper by default & leverage hard ceiling**: Live execution requires passing `KILL_SWITCH`, `PrismVault`, single-order notional caps, exact-symbol verification, manual confirmation phrase, and live-feed provenance checks (offline/fallback/proxy quotes are rejected). Global perpetual leverage is hard-capped at `<= 30x` (`40x` removed; fixed leverage `>= 5x` triggers an explicit high-risk confirmation modal). Strategy catalog ships 5 Core Strategies + Custom `.py` 6-gate sandbox plugins (`prismflow_ast_rmt` retired; 9 academic/unvalidated baselines in collapsible drawer).
- **Implemented, opt-in (disabled by default)**: Binance private `userDataStream` (read-only snapshot) and periodic REST position reconciliation (alert-only; triggers `KILL_SWITCH` on critical drift).
- **Not shipped / intentionally blocked**: Other venues' private WS write paths; Gate.io / KuCoin live entry opening (blocked until exchange-side stop orders are implemented); Bitget live unlock (blocked by default because withdrawal permissions cannot be verified remotely); Hyperliquid read-only; Alpaca / Tradier client-layer only; `deploy/cloud-executor/` is a deployment template only.
- **Out of scope**: Exchange outages, rate limits, force majeure, user key misconfiguration, or private key theft.

---

## 5. Research Falsification Claims (`0 / 35`)

- **35 pre-registered hypotheses, 0 passed all 6 gates (`pass_rate = 0.0`)**: Published in [`docs/research/falsification_ledger.json`](research/falsification_ledger.json) and visualized interactively via `pquant evidence` / `GET /evidence` (window `2010-01-01` to `2024-12-31`, `5 bps/side`, `t+1 close`, `2025+` holdout sealed).
- **Interpretation boundary**: `0/35` records that none of the 35 pre-registered candidates cleared all 6 statistical, cost, and multiple-testing gates. It proves the **falsification machinery works**—it is neither a claim that markets have no alpha nor a guarantee of future profits.
- Benchmark figures (`SPY` Sharpe `0.844`, `PIT SP500 EW` `0.740`, `QQQ` `0.936`) and all 7,977 logged trial rows (`research/trials.csv`) are shipped openly for independent inspection.

---

## 6. Wording & Honesty Discipline

- Never promise returns; label every timing benchmark as machine- and condition-dependent.
- Avoid unsupported superlatives ("zero-copy", "lock-free", "100% guaranteed", "completely eliminates") unless backed by a registered test and boundary row in this ledger.
- Any change to public claims must update this file and pass Section 0.1 gates.

---

## 7. Quick Verification Commands

```bash
python examples/quickstart_demo.py
pquant evidence --json
pquant data init --demo --market all && pquant data status --json
pquant backtest --mode cta --market crypto --interval 1h --limit 500
pquant release-audit --json
python scripts/frontend_audit.py
pytest tests -q
```

---

## 8. Process Supervision (M1)

| Claim | Evidence | Boundary |
| --- | --- | --- |
| `pquant up` supervises dashboard/paper roles with exponential-backoff restart and clean teardown | `quant_system/ops/init_supervisor.py`; `tests/quant_system/test_init_supervisor.py` (hermetic) | Local single-host process supervisor, not OS container isolation; repeated health-probe failures warn without forced kill. |
| Cross-terminal status/stop/logs per role | `.runtime/quant_system/services.json`, `services/<role>.pid`, `logs/<role>.log`; `pquant service status\|stop\|logs` | On Windows console children, `service stop` uses `taskkill /F` after persisting state. |
| Attach alive roles; Windows liveness checks exit code rather than stale handles | `InitSupervisor.start(attach=True)`, `pid_alive()` (`GetExitCodeProcess == STILL_ACTIVE`) | Indeterminate PIDs are treated as dead and cleaned up to avoid bad attaches. |

---

## 9. Plugin Sandbox (M2)

| Claim | Evidence | Boundary |
| --- | --- | --- |
| External plugins run in isolated worker subprocesses; timeouts/crashes never crash the host | `quant_system/harness/plugin_sandbox.py`, `sandbox_worker.py`; `tests/quant_system/test_plugin_sandbox.py` (14 hermetic cases) | Subprocess isolation, not kernel/container sandbox; fresh worker per CLI invocation. |
| Runtime grants must be a subset of `plugin.json` manifest; unknown permissions are rejected | `validate_permissions()`, `KNOWN_PLUGIN_PERMISSIONS` | Upper bound comes strictly from manifest JSON. |
| Undeclared fs writes, network, subprocesses, secrets, and `ctypes` imports are blocked | Worker `sys.addaudithook` + parent `host_call` checks | Cooperative CPython audit hook—cannot stop adversarial C-extension/interpreter escapes. |
| Timeout & memory limits | `SandboxLimits` (`invoke`/`startup`/`shutdown`/`memory_limit_mb`); POSIX `RLIMIT_AS` | **Windows has no equivalent `RLIMIT_AS`**, relying on timeout and crash isolation. |

---

## 10. Paper Soak & Go-Live Readiness Gate (M3)

| Claim | Evidence | Boundary |
| --- | --- | --- |
| `pquant soak collect` records auditable daily paper evidence | `quant_system/ops/soak.py`; `tests/quant_system/test_go_live_and_soak.py` | Evidence collector only; never backfills missing days or fabricates metrics. |
| `pquant go-live check` blocks promotion when evidence or guardrails are incomplete | `quant_system/ops/go_live.py` (`blocking_failures` assertions) | Local engineering readiness gate, not regulatory compliance sign-off. |
| Covers credentials, risk caps, reconcile, kill-switch drill, and soak history | `_credential_check`, `_risk_caps_check`, `_reconcile_check`, `_kill_switch_check`, `_soak_check` | Credential check verifies presence only; exchange withdrawal scope must still be verified on-exchange. |
| Auditable JSON go-live artifacts | `.runtime/quant_system/go_live_evidence/*.json` (config SHA-256 + per-check status) | Local artifacts excluded from git; users manage archival. |

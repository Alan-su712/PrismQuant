<!--
  PUBLIC README DRAFT — synchronized with v0.41.0 · Lumen OS 2.0 (2026-12-22).

  Package on PyPI: `prismquant-os` (CLI `pquant` / `prismquant`), Apache-2.0, Python >= 3.11.
  Keep the claims section linked to docs/CLAIMS.md, and keep the "What we do NOT claim"
  section honest as the product evolves.
-->

<div align="center">

# PrismQuant

**Evidence-first, local-first quant operating system.**

Research, backtest, reconcile, and verify your work on your own machine — with every claim traceable to evidence.

![PyPI](https://img.shields.io/badge/PyPI-prismquant--os%20v0.41.0-2563EB)
![CI](https://github.com/prismquant-studio/PrismQuant/actions/workflows/ci.yml/badge.svg)
![License](https://img.shields.io/badge/license-Apache--2.0-blue)
![OpenSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/prismquant-studio/PrismQuant)

</div>

PrismQuant (product surface: **Lumen OS 2.0**) is a local-first research and trading operating system for independent quants. It runs locally, keeps your data on your disk, needs no API keys for the demo, and ships with a public ledger of what it can and cannot prove.

Current status: **v0.41.0 · Lumen OS 2.0** (2026-12-22) — PyPI package **`prismquant-os`** (`pquant` / `prismquant` CLI, 42 subcommands), **234 governed Python modules** (25 subpackages, 793 module-level edges, 0 violations), **9 zero-build JS modules** (1,510,146 B, 8 languages, 1,124 DOM i18n keys), **13 local AI MCP clients**, and **1,379 automated tests** (191 test files). See [`ROADMAP.md`](../ROADMAP.md) for what comes next; a roadmap is not a commitment.

## Why another quant repository?

1. **A claims ledger, not a feature list.** Every public performance or correctness claim in [`docs/CLAIMS.md`](CLAIMS.md) is paired with the evidence that produced it and the boundary where it stops being true. If we cannot reproduce it, we do not claim it.
2. **Negative results are published.** Thirty-five hypotheses were registered before testing; **0 of 35 passed**. The failures, the multiple-testing correction, and the sealed holdout are part of the product, not a footnote. A tool that only shows winners teaches you the wrong lesson.
3. **Releases are signed and auditable.** Release manifests are Ed25519-signed with keys pinned in the repository, and a redaction gate (`release-audit`) checks artifacts before publishing. You can verify what you downloaded instead of trusting a download page.

## 60-second quickstart

Requires **Python 3.11+**. No API keys, no market-data license, no network market data.

```bash
pip install prismquant-os

pquant data init --demo --market all
pquant backtest --mode cta
```

The demo creates a deterministic local dataset, runs the CTA backtest, and writes a report you can open. Nothing leaves your machine.

Prefer a checkout? `git clone` the repository, then:

```bash
pip install -e .
pquant data init --demo --market all
pquant backtest --mode cta
```

## Architecture

A local stack with explicit boundaries. Nothing here requires a hosted backend.

```text
┌─────────────────────────────────────────────────────────────┐
│ dashboard — local web UI                                    │
│   runs, reports, reconciliation, claims inspection          │
└───────────────────────────▲─────────────────────────────────┘
                            │ local HTTP
┌───────────────────────────┴─────────────────────────────────┐
│ research_os — research workflow                             │
│   hypotheses, pre-registration, experiment runs, claims     │
└───────────────────────────▲─────────────────────────────────┘
                            │ typed contracts
┌───────────────────────────┴─────────────────────────────────┐
│ prism_core — shared foundation                              │
│   data models, config, security/signing, execution          │
│   abstractions                                              │
└───────────────────────────▲─────────────────────────────────┘
                            │
┌───────────────────────────┴─────────────────────────────────┐
│ backtest — deterministic engine and reports                 │
│   CTA mode, cost/fill assumptions, reconciliation surfaces  │
└─────────────────────────────────────────────────────────────┘

  MCP — optional local bridge exposing research tools to
  compatible agents. Runs on your machine, under your control.
```

| Component | Responsibility | Where it runs |
| --- | --- | --- |
| `research_os` | EDFS + Dual-Loop autonomous LLM research, process-wide air-gap guard, EDFS OS-level evaluator sandbox (`edfs/sandbox.py`: Windows AppContainer/Job Object & POSIX isolated subprocess, zero `pickle`, strict JSON IPC), Gârleanu & Pedersen (2013) + Man AHL (2015) kernels, 5 Core Strategies & custom `.py` 6-gate AST sandbox plugins | Local process |
| `prism_core` | Data models, platform-first official market data (US 4 brokers & Crypto primary exchanges; Binance HTTP 451 auto-fallback to OKX), signing/security primitives, execution abstractions | Local process / library |
| `backtest` | Deterministic engine, CTA × Alpha-X execution FSM, cost/fill realism, reconciliation surfaces | Local process |
| `dashboard` | 9 zero-build JS modules (1,510,146 B), 8 languages (1,124 DOM i18n keys), `/evidence` protected by local admin auth when enabled | Local web server |
| `MCP` | Native STDIO tool bridge for **13 local AI clients** (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`); zero live order-routing privilege | Local stdio transport |

The design rule is simple: **the report must be reproducible from data, code, and configuration**. If a result cannot be reproduced, it is an anecdote, not evidence.

## Honest claims

We publish a claims ledger: each claim, the evidence behind it, and the boundary where it stops applying.

- Read it: [`docs/CLAIMS.md`](CLAIMS.md).
- The current headline is a negative result: **35 registered hypotheses, 0 passed**, with the holdout sealed and the multiple-testing correction documented.
- The verified codebase & test baseline at **v0.41.0** is **1,379 automated tests across 191 test files**, **234 governed Python modules** (25 subpackages, 793 module-level edges, 0 violations), **42 CLI subcommands**, and **13 local AI MCP clients**.
- Execution realism is modeled, not clairvoyant. Where a metric is modeled rather than observed, the ledger says so.

If you find a claim that does not reproduce, that is a bug. Open an issue with the command and the environment; we will narrow or remove the claim.

## What we do NOT claim

1. **No returns, no profitability, no investment advice.** A backtest is a historical simulation under assumptions, not a forecast. PrismQuant does not recommend securities, size positions for you, or manage money.
2. **No claim that a backtest predicts live results.** Fills, queue position, latency, and costs are modeled with documented assumptions, and the model is not reality. Treat every simulated number as conditional on those assumptions.
3. **Paper-first default and honest venue live-verification tiers at v0.41.0.** Live order routing stays disabled by default behind multi-layer safety gates (7 crypto perp venues real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` stops, deterministic `client_order_id` write-ahead + timeout reconcile, hard `<= 30x` global leverage cap blocking `40x`/`125x` even in sandbox, TradFi `<= 10x`/off-hours `<= 3x`, US `LiveBroker` fsync write-ahead intents, concurrency generation protection, confirmed-fill settlement, protective `SELL` exemption, and independent `<= 1s` kill monitor). Only **Tier 1 (Charles Schwab, Binance, Bybit)** are maintainer live-verified; **Tier 2 (OKX, IBKR, Polymarket CLOB live routing)** are experimental (mock/paper tested only); Bitget, Gate.io, KuCoin, Hyperliquid, Alpaca, and Tradier remain code-locked paper/read-only/sandbox by default. Do not point live keys at an account you cannot afford to lose.
4. **No data redistribution, no commercial support, no SLA.** The demo data is synthetic or redistributable; importing your own data does not grant redistribution rights. The project is volunteer-maintained and does not sell support or promise dates.

## Contributing

Contributions are welcome. Start with [`CONTRIBUTING.md`](../CONTRIBUTING.md): local setup, the test commands, and the pre-registration rules. Good first issues are labeled and sized for a first PR. By participating you agree to the [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md).

## Security

PrismQuant is local-first and sends no telemetry by default. Please report vulnerabilities privately through GitHub's **Report a vulnerability** form — never in a public issue. See [`SECURITY.md`](../SECURITY.md) for the threat model, supported versions, and response targets.

## License

Apache-2.0. The code is open; the names and logos are governed separately by [`TRADEMARK.md`](../TRADEMARK.md).

---

If this direction is useful to you, a star helps other researchers find the project — nothing more is promised.

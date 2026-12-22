<div align="center">

# PRISM Studio

**Evidence-first, local-first quant research studio**

Research, backtest, reconcile, and sign your work on your own machine — with every claim traceable to evidence.

</div>

PRISM Studio is a small independent research studio (currently a team of one) building open, local-first tools for quantitative research and execution. The flagship is **PrismQuant** (`v0.41.0` · **Lumen OS 2.0**, Apache-2.0, Python >= 3.11): it runs locally, keeps your data on your disk, and ships with a public ledger of what it can and cannot prove.

Current verified baseline (`v0.41.0`, 2026-12-22): **234 governed Python modules** (25 subpackages, 793 module-level edges, 0 violations), **9 zero-build JS modules** (1,510,146 B, 8 languages, 1,124 DOM i18n keys), **42 CLI subcommands**, **13 local AI MCP clients**, and **1,379 automated tests** (191 test files).

We prefer published negative results over marketed backtests. If we cannot reproduce a claim, we do not make it.

## Repositories

| Repository | What it is | Status |
| --- | --- | --- |
| [PrismQuant](https://github.com/prismquant-studio/PrismQuant) | The flagship: research workbench, deterministic backtesting, reconciliation, data onboarding, signed releases. | Active |
| PrismQuant-Docs | A standalone documentation site: guides, method notes, and the claim boundary reference. | Planned |
| PrismQuant-Skills | Curated, reproducible research recipes and agent skills built on the PrismQuant API. | Planned |

Until the documentation and skills repositories exist, their material lives in [`docs/`](https://github.com/prismquant-studio/PrismQuant/tree/main/docs) and is linked from the flagship README.

## 60-second quickstart

```bash
# Python 3.11+; no API keys, no network market data required
pip install prismquant-os

pquant data init --demo --market all
pquant backtest --mode cta
```

The demo creates a deterministic local dataset, runs the CTA backtest, and writes a report you can inspect. Nothing leaves your machine.

> **PrismQuant `v0.41.0` (Lumen OS 2.0)** is published on PyPI as **`prismquant-os`** (CLI `pquant` / `prismquant`). Prefer a source checkout? Clone the repository and run `pip install -e .`, then use the same commands.

## Why another quant repository?

1. **A claims ledger, not a feature list.** Every public performance or correctness claim in [`docs/CLAIMS.md`](https://github.com/prismquant-studio/PrismQuant/blob/main/docs/CLAIMS.md) is paired with the evidence that produced it and the boundary where it stops being true. If we cannot reproduce it, we do not claim it.
2. **Negative results are published.** Thirty-five hypotheses were registered before testing; **0 of 35 passed**. The failures, the multiple-testing correction, and the sealed holdout are part of the product, not a footnote. A tool that only shows winners teaches you the wrong lesson.
3. **Releases are signed and auditable.** Release manifests are Ed25519-signed, keys are pinned in the repository, and a redaction gate (`release-audit`) checks artifacts before publishing. You can verify what you downloaded instead of trusting a download page.
4. **Honest venue tiers & paper-first safety.** Live order routing is disabled by default behind v0.41.0 safety hardening (7 crypto perp venues real `KILL_SWITCH` open-entry cancellation preserving `reduceOnly` stops, deterministic `client_order_id` write-ahead + timeout reconcile, hard `<= 30x` global leverage cap permanently blocking `40x`/`125x`, US `LiveBroker` fsync write-ahead intents & independent `<= 1s` kill monitor, M2 cooperative-hook subprocess plugin sandbox (`plugin_sandbox.py`), and EDFS OS-level evaluator sandbox (`edfs/sandbox.py`: Windows AppContainer/Job Object & POSIX isolated subprocess, zero `pickle`, strict JSON IPC)). Only **Tier 1 (Charles Schwab, Binance, Bybit)** are maintainer live-verified; **Tier 2 (OKX, IBKR, Polymarket CLOB live routing)** are experimental (mock/paper tested only).

## Start here

- [README](https://github.com/prismquant-studio/PrismQuant/blob/main/README.md) — what it does and how it is built.
- [Claims ledger](https://github.com/prismquant-studio/PrismQuant/blob/main/docs/CLAIMS.md) — what we claim, what we do not, and the evidence.
- [Security policy](https://github.com/prismquant-studio/PrismQuant/blob/main/SECURITY.md) — local-first threat model and private reporting.
- [Contributing](https://github.com/prismquant-studio/PrismQuant/blob/main/CONTRIBUTING.md) — setup, tests, and the pre-registration rules.
- [Discussions](https://github.com/prismquant-studio/PrismQuant/discussions) — questions, ideas, and research notes.

## Contact

- **Bugs and feature requests:** open an issue in the relevant repository using the templates.
- **Security reports:** use GitHub's private "Report a vulnerability" form; do not open a public issue.
- **Everything else:** GitHub Issues at https://github.com/prismquant-studio/PrismQuant/issues

We are a small studio and do not offer commercial support or investment advice. See [`MAINTAINERS.md`](https://github.com/prismquant-studio/PrismQuant/blob/main/MAINTAINERS.md) for response expectations.

---

If this direction is useful to you, a star helps other researchers find the project — nothing more is promised.

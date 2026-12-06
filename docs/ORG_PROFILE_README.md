<!--
  GitHub organization profile README template.

  Where it goes: create a public repository named `.github` in the GitHub
  organization, then add this file as `profile/README.md`.

  Placeholders to replace before publishing:
    - prismquant-labs            -> your organization slug
    - <project-domain-TODO>      -> your registered project domain
    - repository URLs            -> real URLs once the repositories exist
    - "planned" rows             -> real repository links when created

  Remove this comment and the "Template notes" section at the bottom when the
  profile is published.
-->

<div align="center">

# PrismQuant

**Evidence-first, local-first quant operating system**

Research, backtest, reconcile, and sign your work on your own machine — with every claim traceable to evidence.

</div>

PrismQuant is a research and trading workbench for independent quants. It runs locally, keeps your data on your disk, and ships with a public ledger of what it can and cannot prove. The product surface is **Lumen OS**.

## Repositories

| Repository | What it is | Status |
| --- | --- | --- |
| [PrismQuant](https://github.com/prismquant-labs/PrismQuant) | The flagship: research workbench, deterministic backtesting, reconciliation, data onboarding, signed releases. | Active |
| PrismQuant-Docs | A standalone documentation site: guides, method notes, and the claim boundary reference. | Planned |
| PrismQuant-Skills | Curated, reproducible research recipes and agent skills built on the PrismQuant API. | Planned |

Until the documentation and skills repositories exist, their material lives in [`docs/`](https://github.com/prismquant-labs/PrismQuant/tree/main/docs) and is linked from the flagship README.

## 60-second quickstart

```bash
# Python 3.11+; no API keys, no network market data required
pip install prismquant

pquant data init --demo
pquant backtest --mode cta
```

The demo creates a deterministic local dataset, runs the CTA backtest, and writes a report you can inspect. Nothing leaves your machine.

> PrismQuant is published to PyPI as part of the v0.11.0 launch. If the package is not yet available, clone the repository and run `pip install -e .`, then use the same commands.

## Why another quant repository?

1. **A claims ledger, not a feature list.** Every public performance or correctness claim in [`docs/CLAIMS.md`](https://github.com/prismquant-labs/PrismQuant/blob/main/docs/CLAIMS.md) is paired with the evidence that produced it and the boundary where it stops being true. If we cannot reproduce it, we do not claim it.
2. **Negative results are published.** Thirty-five hypotheses were registered before testing; **0 of 35 passed**. The failures, the multiple-testing correction, and the sealed holdout are part of the product, not a footnote. A tool that only shows winners teaches you the wrong lesson.
3. **Releases are signed and auditable.** Release manifests are Ed25519-signed, keys are pinned in the repository, and a redaction gate (`release-audit`) checks artifacts before publishing. You can verify what you downloaded instead of trusting a download page.

## Start here

- [README](https://github.com/prismquant-labs/PrismQuant/blob/main/README.md) — what it does and how it is built.
- [Claims ledger](https://github.com/prismquant-labs/PrismQuant/blob/main/docs/CLAIMS.md) — what we claim, what we do not, and the evidence.
- [Security policy](https://github.com/prismquant-labs/PrismQuant/blob/main/SECURITY.md) — local-first threat model and private reporting.
- [Contributing](https://github.com/prismquant-labs/PrismQuant/blob/main/CONTRIBUTING.md) — setup, tests, and the pre-registration rules.
- [Discussions](https://github.com/prismquant-labs/PrismQuant/discussions) — questions, ideas, and research notes.

## Contact

- **Bugs and feature requests:** open an issue in the relevant repository using the templates.
- **Security reports:** use GitHub's private "Report a vulnerability" form; do not open a public issue.
- **Everything else:** `hello@<project-domain-TODO>` <!-- TODO: replace with a monitored address before publishing. -->

We are a small volunteer project and do not offer commercial support or investment advice. See [`MAINTAINERS.md`](https://github.com/prismquant-labs/PrismQuant/blob/main/MAINTAINERS.md) for response expectations.

---

If this direction is useful to you, a star helps other researchers find the project — nothing more is promised.

<!--
Template notes (remove before publishing):
  - Replace `prismquant-labs` everywhere with the real organization slug.
  - Replace `<project-domain-TODO>` with the registered project domain and make
    sure the mailbox exists and is monitored.
  - Keep the "planned" status honest: delete the status column or update it only
    when the repositories actually exist.
  - The star CTA is a request, not a promise of features, support, or returns.
-->

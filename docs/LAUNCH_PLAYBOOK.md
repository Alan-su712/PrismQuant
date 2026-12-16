# Launch Playbook — Historical v0.11.0 Public Launch Archive & Current v0.32.0 Release-Gate Summary

> **Status: Historical / Completed (2026-12-08)** — The `v0.11.0` public launch covered by the playbook below has **completed**. This document is preserved as the historical launch archive and open-source messaging discipline reference.  
> For current release history and active milestones, see [`CHANGELOG.md`](../CHANGELOG.md), [`ROADMAP.md`](../ROADMAP.md), and [`docs/CLAIMS.md`](CLAIMS.md).

## Current Release-Gate Status Summary (`v0.32.0` · `Lumen OS 1.5`, 2026-12-16)

| Release Gate Dimension | Verified `v0.32.0` Baseline | Reference |
| --- | --- | --- |
| **Distribution & CLI** | PyPI package `prismquant-os` (`pquant` / `prismquant`), **42** top-level CLI commands (including `scheduler`, `perp`, `predict`, `survival`, `evidence`, `data`, `agent`, `mcp`, `plugin`, `vault`, `go-live`, `soak`, `up`, `service`) | [`docs/QUICK_START.md`](QUICK_START.md) · [`CHANGELOG.md`](../CHANGELOG.md) |
| **Code & Test Baseline** | **216** governed modules / **727** edges / **1,028** automated tests across **149** test files | [`docs/CLAIMS.md`](CLAIMS.md) |
| **Frontend Contract** | **9** zero-build JS modules (`1,714,905 B`, `30,702` lines), `index.html` 376 KB, `styles.css` 499 KB, **8** languages, **1,124** DOM i18n keys (`0` undefined), `/evidence` protected by optional local admin auth (`401` when enabled) | [`docs/FRONTEND.md`](FRONTEND.md) |
| **AI Agent & Sandbox** | **13** local AI MCP clients (`pquant agent init`), EDFS process-wide air-gap + Windows AppContainer / POSIX sandbox, Custom `.py` 6-gate AST sandbox plugins + 5 Core Strategies (`prismflow_ast_rmt` retired), global leverage ceiling `<= 30x` | [`docs/AGENT_INTEGRATION.md`](AGENT_INTEGRATION.md) |
| **Honest Evidence Ledger** | Historical pre-registered hypotheses remain **0/35** passed (`2025+` holdout sealed; zero fabricated live profit claims) | [`docs/research/STRATEGY_LIBRARY.md`](research/STRATEGY_LIBRARY.md) |

---

## Historical Archive: v0.11.0 Public Launch Playbook (Completed 2026-12-08)

This historical playbook served as the operating manual for taking PrismQuant from a private, source-distributed repository to a public project that a stranger could install, inspect, extend, and trust.

- **Historical launch target:** v0.11.0 (completed 2026-12-08; see [`ROADMAP.md`](../ROADMAP.md) & [`CHANGELOG.md`](../CHANGELOG.md) for subsequent releases through `v0.32.0`).
- **Owner:** lead maintainer, with named backups for each channel.
- **Timezone:** all times are **Asia/Shanghai (UTC+8)**. Convert for your own audience; the US East Coast is 13 hours behind in December (08:00 ET = 21:00 Beijing).
- **Launch is a project, not a moment.** The checklist below is the gate; the day is choreography; the 30 days after decide whether the launch was worth anything.

> **Ground rule:** if any item in the "Abort criteria" section is true, we postpone. A quiet delay is recoverable; a broken install, a leaked key, or a false claim on day one is not.

---

## 1. Pre-launch checklist

Every row must be demonstrably done. "Done" means a link, a command output, or a screenshot is pasted into the launch issue — not a verbal yes.

| # | Item | Owner | Evidence of done | Status |
| --- | --- | --- | --- | --- |
| 1 | **PyPI release** — `prismquant==0.11.0` wheel and sdist published; install tested on Python 3.11/3.12, Linux and Windows, in clean venvs | Release manager | PyPI project page shows 0.11.0; CI "clean install" job green; pasted `pquant --version` output from all four combinations | [ ] |
| 2 | **Public seed repository** — history secret-scanned, default branch clean, branch protection on, license and README present, private data and personal paths removed | Lead | Secret-scan report over full history attached; `git log` spot-check; repository visibility changed only after this row is checked | [ ] |
| 3 | **Governance six-pack** — [`MAINTAINERS.md`](../MAINTAINERS.md), [`GOVERNANCE.md`](../GOVERNANCE.md), [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md), [`CITATION.cff`](../CITATION.cff), [`ROADMAP.md`](../ROADMAP.md), [`TRADEMARK.md`](../TRADEMARK.md) merged, internally consistent, and linked from the README | Lead | Link-checker job green; every placeholder TODO either replaced or explicitly deferred with a date | [ ] |
| 4 | **Demo GIF/video** — 30–45 s silent loop for the README (≤10 MB) and the 3-minute narrated video for launch posts | Maintainer | GIF committed under `docs/assets/`; video uploaded unlisted and watched end-to-end on a phone; captions file included | [ ] |
| 5 | **README v2** — hero, install, 60-second demo, architecture, honest claims, what we do **not** claim, contributing and security links | Docs owner | [`docs/PUBLIC_README_DRAFT.md`](PUBLIC_README_DRAFT.md) adapted and merged; rendered page checked on desktop and mobile | [ ] |
| 6 | **English documentation** — install, first run, backtest semantics, claim boundaries, extension authoring are complete in English; Chinese docs remain maintained | Docs owner | Parity table in the docs PR; every English page has a working internal link; no "TODO" left in code blocks | [ ] |
| 7 | **CI badge** — public workflow badge on the README, and the workflow actually runs on the public default branch | Maintainer | Badge image loads in an incognito window and links to a real run | [ ] |
| 8 | **OpenSSF Scorecard** — Scorecard GitHub Action enabled, results published, badge added; any high-severity finding triaged | Security responder | Scorecard workflow run on the public repo; badge visible; findings linked in an issue with a decision | [ ] |
| 9 | **Discussions** — enabled with categories (Announcements, Q&A, Ideas, Research notes, Show and tell); welcome post published | Community owner | Category URLs; welcome post pinned; issue templates updated to point questions to Discussions | [ ] |
| 10 | **30 good-first-issues** — from §5, each with a one-sentence acceptance criterion, labels, and a clear "how to start" comment | Maintainers | 30 issues open, labeled `good first issue`, counted in the launch issue | [ ] |
| 11 | **Signature verification** — a clean machine verifies the release with the documented command | Release manager | Pasted output of `pquant verify-release --manifest <manifest> --signature <sig> --artifacts-dir dist` showing success, plus one negative test with a tampered artifact showing a non-zero exit | [ ] |
| 12 | **release-audit passes** — redaction gate green on the release artifacts; no secrets, personal paths, private hostnames, or internal URLs | Release manager | CI `release-audit` job green; the audit report is attached to the release checklist | [ ] |

### Launch gate

Do not flip the repository to public or publish the announcement until rows 1–12 are all checked and the **launch definition of done** is met:

1. A person who has never seen the project can install it from PyPI, run the demo, and view a report by following only the README, in under 5 minutes.
2. Every published claim is either in [`docs/CLAIMS.md`](../docs/CLAIMS.md) with evidence and a boundary, or clearly labeled as an observation.
3. Two maintainers have independently verified the signature and the demo on their own machines.
4. No open P0 or security issue.

### Abort criteria

Postpone the launch (and say so plainly) if any of these is true:

- A release artifact cannot be verified, or the signature does not match the published key.
- The package on PyPI differs from the tagged commit, or install fails on a supported platform.
- A secret, private key, personal data, or internal hostname is present in the repository, artifacts, or history.
- A claim in the README cannot be reproduced on a clean machine, or is contradicted by the demo.
- There is an unresolved security report or conduct incident that requires maintainer attention.
- The primary maintainer is unavailable for the 48 hours after launch.

---

## 2. Launch-day timeline

### T-7 days — freeze and rehearse

- [ ] Feature freeze; only launch blockers may merge. Every other PR waits.
- [ ] Cut a release candidate, publish to TestPyPI, and run the clean-install matrix against it.
- [ ] Rehearse the entire day on a staging branch: install, demo, video, links, posts.
- [ ] Verify the 3-minute video and the regenerated GIF show the **shipping** version, not a dev build.
- [ ] Draft all posts (§3 and §4) and get a second pair of eyes on every claim.
- [ ] Seed the 30 good-first-issues and the Discussions welcome post.
- [ ] Ask 3–5 trusted external reviewers to try the install and report friction; fix only blockers.
- [ ] Confirm channel availability: who posts to Hacker News, Reddit, X, 知乎, V2EX, B站, 公众号; who watches comments in which window.
- [ ] Prepare a FAQ document for maintainers: the questions we know are coming (data licensing, live trading, why 0/35, "is this profitable?", Windows support).

### T-1 day — lock

- [ ] Final release build; sign; run `release-audit`; verify on two machines.
- [ ] Upload PyPI artifacts and **stage** the GitHub release as a draft.
- [ ] Schedule the X thread and the 公众号 article; prepare but do not publish the rest.
- [ ] Pin the release issue and the FAQ discussion.
- [ ] Clear the maintainer calendar for T0 09:00–23:00 and the following morning.
- [ ] Final read of the README as a stranger; fix only typos and broken links.
- [ ] Confirm the rollback plan: who can yank the PyPI release, revert the README, and post a correction.

### T0 — launch day (Asia/Shanghai)

| Time | Channel | Action | Owner |
| --- | --- | --- | --- |
| 09:00 | War room | Final smoke test: PyPI install, demo, signature verification. Check the backlog is empty and confirm no P0 overnight. | Lead |
| 09:15 | GitHub | Publish the GitHub release (un-draft). Pin the launch issue. Verify the release page, asset links, and signature instructions. | Release manager |
| 09:30 | 公众号 | Publish the Chinese launch article. Include the demo video, install commands, and an explicit "not investment advice" line. | China comms |
| 09:45 | X | Publish the thread: pain → demo clip → 0/35 → claims ledger → signed releases → CTA. Pin it. Disclose affiliation in the first post. | Lead |
| 10:15 | 知乎 | Publish the long-form answer/article: "为什么我们公开 0/35 的负结果". Link the claims ledger, not a landing page. | China comms |
| 10:45 | V2EX | Post in the appropriate node (程序员/分享创造), one post only, with the demo GIF and honest limitations. Follow the node's self-promotion rules. | Maintainer B |
| 12:00 | All | Lunch check: reply to every comment that asks a question; do not argue with criticism; collect friction reports. | Rotation |
| 14:00 | B站 | Publish the 3-minute video with captions and a description containing commands and links. Pin a comment with the claims-ledger link. | Video owner |
| 16:00 | GitHub | First triage pass: label new issues, answer install failures with a reproducible next step, open a bug for every confirmed friction point. | Triage owner |
| 20:00 | Reddit | Post to r/algotrading and r/quant (separately, adapted, not identical). Follow each subreddit's self-promotion rules; answer in-thread. | Maintainer B |
| 21:00 | Hacker News | Submit "Show HN: PrismQuant – local-first quant research, signed releases, 0/35 negative results". Then stay in the thread for at least 3 hours. | Lead |
| 22:00 | All | Day-one wrap: metrics snapshot, open questions, top 3 friction points, tomorrow's owners. Do not ship fixes tired. | Lead |

**Rules for the day:**

- Reply within 30 minutes during your window. A fast, honest "I don't know yet, here is how we'll check" beats silence.
- Never argue about benchmarks in public. Ask for a reproduction and move it to an issue.
- Never ask for stars, upvotes, or "support". Never use multiple accounts or engagement groups.
- Every correction gets a visible edit or comment — no silent fixes.
- If something breaks, say what broke, what users should do, and when the next update comes.

---

## 3. Suggested launch titles

Five options, all non-absolute, all leading with evidence rather than promises. Adapt per channel; do not use the same wording everywhere.

| # | Title (English) | Chinese adaptation | Best for |
| --- | --- | --- | --- |
| 1 | **PrismQuant 0.10: a local-first quant workbench that publishes its negative results** | 一个公开负结果的本地量化工作台：PrismQuant 0.10 | README, GitHub release, blog |
| 2 | **We registered 35 hypotheses before testing. 0 passed. Here is the ledger.** | 我们在测试前注册了 35 个假设，通过 0 个：这是完整账本 | 知乎, 公众号, long-form |
| 3 | **Show HN: PrismQuant – local-first quant research with signed, auditable releases** | — (use English on HN) | Hacker News |
| 4 | **A backtesting tool where every claim has an evidence boundary** | 每个宣称都有证据边界的回测工具 | X thread, Reddit r/quant |
| 5 | **What a claims ledger looks like for a quant research tool (0/35 edition)** | 量化研究工具的"宣称账本"长什么样（0/35 版） | Reddit r/algotrading, V2EX |

Avoid: "best", "revolutionary", "profitable", "beats the market", "guaranteed", "the only tool that", "100%", "zero risk". If a title needs a number, use a verifiable one (0/35, 821 tests, 0 keys) and link the evidence.

---

## 4. Good-first-issue backlog (30)

Create all 30 before launch, each labeled `good first issue` plus its area label. Every issue must contain: context, exact acceptance criteria, the command to run, and a "how to start" note. Paths below are indicative — adjust to the repository layout before filing.

### Documentation (6)

1. **Add a troubleshooting page for `pquant data init`.** Cover the five most common failures (permissions, disk space, interrupted download, checksum mismatch, unsupported Python), quoting the exact error text; **acceptance:** each error has a cause and a copy-pasteable fix, and the page is linked from the quickstart.
2. **Verify the quickstart on a clean Windows machine.** Run README install → `pquant data init --demo` → `pquant backtest --mode cta` on a fresh Windows 11 VM; **acceptance:** a short report with commands, timings, screenshots, and any deviation, filed as a docs PR or issue with fixes.
3. **Add a glossary for the claims ledger.** Define evidence, boundary, hypothesis, pre-registration, holdout, and negative result in plain language; **acceptance:** every term used in `docs/CLAIMS.md` appears once, with a link from that page.
4. **Write a release-verification walkthrough.** Turn the signature commands into a step-by-step guide with expected output and one common failure; **acceptance:** a reader who has never used Ed25519 can verify a release without asking a question, validated by a dry run.
5. **Add a text-only architecture diagram.** Describe research/backtest/execution/dashboard/data boundaries in ASCII or Mermaid; **acceptance:** it matches the README description and renders on GitHub without external assets.
6. **Document backtest report fields.** Produce a field dictionary for the exported report (name, type, meaning, caveat); **acceptance:** every field in a sample report is covered and the doc is checked against a golden report.

### Internationalization (4)

7. **Translate the governance summary into Chinese.** Translate `MAINTAINERS.md` and `GOVERNANCE.md` summaries (not legal text) and link both versions; **acceptance:** a language switcher line at the top of each page, and no untranslated headings.
8. **Extract hard-coded user-facing strings from the CLI.** Replace inline English messages in the CLI entry points with a message catalog; **acceptance:** default output is unchanged, all strings have keys, and a test asserts no missing keys.
9. **Add an English/Chinese glossary for domain terms.** Align translations for backtest, fill, slippage, reconciliation, holdout, and claim; **acceptance:** the glossary is used by at least the two largest docs pages, with a link check.
10. **Add a docs language-parity check.** A script that lists English pages missing a Chinese counterpart (and vice versa); **acceptance:** runs in CI, exits non-zero on a missing pair, and the current exceptions are documented in an allowlist.

### Strategy operators (5)

11. **Add a session-reset VWAP operator.** Compute volume-weighted average price with an explicit session boundary; **acceptance:** unit tests cover the first bar, a session gap, and a zero-volume bar, and the operator is registered in the public operator list.
12. **Add an ATR operator with Wilder smoothing.** Include warm-up semantics and NaN handling; **acceptance:** tests compare against a hand-computed fixture, and the docstring states the warm-up period.
13. **Add a rolling z-score operator.** Parameters: window and minimum periods; **acceptance:** tests cover constant input (zero variance), short windows, and lookahead safety (no future data used).
14. **Add a Donchian-channel operator.** Expose upper, lower, and middle bands; **acceptance:** property test asserts upper ≥ middle ≥ lower for random inputs, and the operator is usable from the CTA strategy config.
15. **Add a no-lookahead invariant test for every operator.** A shared harness that feeds each registered operator and asserts output at time *t* depends only on data ≤ *t*; **acceptance:** harness discovers operators automatically and fails loudly for a deliberately leaky test operator.

### Venue adapters (4)

16. **Add a public REST candle adapter for one venue.** Read-only market data, pagination, rate-limit handling, and no credentials; **acceptance:** recorded fixtures replay offline, and a contract test validates schema and ordering.
17. **Write an adapter contract test suite.** A reusable suite every venue adapter must pass (symbols, timeframes, pagination, timestamps, error mapping); **acceptance:** at least one existing adapter passes and the suite is documented for contributors.
18. **Harden WebSocket reconnect behavior.** Add exponential backoff with jitter and gap detection for a public stream; **acceptance:** a fault-injection test drops the connection repeatedly and verifies no duplicate or missing bars.
19. **Document the venue capability matrix.** A table of supported venues × features (public data, private stream, order write, testnet) with honest gaps; **acceptance:** every adapter maps to a row, and features not implemented are marked, not omitted.

### Frontend (4)

20. **Add accessible labels to icon-only controls.** Audit the dashboard for buttons without an accessible name; **acceptance:** an automated accessibility check reports zero violations for the audited pages, with a before/after screenshot.
21. **Add useful empty states.** Replace blank panels with an explanation and a next action for no-data, no-backtest, and no-connection states; **acceptance:** each state has a test or a screenshot in the PR, and no state shows a raw stack trace.
22. **Add keyboard navigation for the main workflow.** Tab order and shortcuts for run/refresh/export; **acceptance:** the full demo workflow can be completed without a mouse, documented in a short table.
23. **Improve chart color contrast.** Meet WCAG AA for the main series and gridlines in both themes; **acceptance:** contrast ratios are listed in the PR and verified with a contrast checker.

### Tests (4)

24. **Add property-based tests for backtest invariants.** Cash never goes negative without an explicit flag, position sizes match fills, and PnL reconciles to cash plus positions; **acceptance:** at least 3 properties run over generated fixtures and fail on a seeded mutation.
25. **Add a golden-report snapshot test.** Freeze a small deterministic backtest report and diff it on every run; **acceptance:** the test fails on a single changed digit and documents how to update the golden file intentionally.
26. **Cover reconciliation edge cases.** Duplicate fills, out-of-order events, missing fees, and partial cancellations; **acceptance:** one test per case with expected discrepancy output and a clear failure message.
27. **Add CLI smoke tests.** `--version`, `--help`, unknown command, and invalid mode; **acceptance:** tests assert exit codes and key substrings, and run in CI on Linux and Windows.

### Tooling (3)

28. **Add a pre-commit configuration.** Ruff, whitespace, YAML, and the docs link check; **acceptance:** `pre-commit run --all-files` passes on a clean checkout and the setup is documented in `CONTRIBUTING.md`.
29. **Add an issue-labeler configuration.** Map paths to area labels for new issues and PRs; **acceptance:** a dry run on 5 sample titles/paths produces the expected labels, with no permission errors.
30. **Add a demo benchmark script.** Time `pquant data init --demo` and `pquant backtest --mode cta` on a fixed fixture, report median and p95, and compare against the documented baseline; **acceptance:** the script exits non-zero on a >2× regression and the baseline is committed with the hardware note.

---

## 5. Three-minute demo video script

**Format:** 1920×1080, 30 fps, screen recording plus minimal motion graphics; burned-in captions and a separate `.srt`; no music that obscures narration; no live exchange keys; synthetic demo data only.

**Voice:** calm, specific, first person plural. Roughly 140 words per minute, ~420 words total. Do not oversell; the honesty is the pitch.

| Time | Visual | Narration / on-screen text |
| --- | --- | --- |
| **0:00–0:15** | Cold open: a messy spreadsheet, a terminal with a wall of unlabeled results, a crossed-out "backtest says +40%" graphic. | **VO:** "Most quant tools show you a number and ask you to trust it. Where did the data come from? Which assumptions? What happens when the fill never came? You usually can't tell." <br>**Text:** *A backtest is a claim. Most tools don't show the evidence.* |
| **0:15–1:00** | Terminal, large font. Type `pip install prismquant`, then `pquant data init --demo`, then `pquant backtest --mode cta`. Show the report appearing. Cut to the dashboard overview. | **VO:** "PrismQuant is a local-first research workbench. One install, two commands, no API keys, no market data license, nothing leaves your machine. The demo seeds a deterministic dataset, runs the CTA backtest, and writes a report you can open. This is the same path the tests use, so what you see is reproducible." <br>**Text:** *60 seconds. Zero keys. Local.* |
| **1:00–2:00** | Report walkthrough: equity curve, trades, then scroll to the claims section. Cut to `docs/CLAIMS.md` on GitHub, highlight the claims→evidence→boundary columns and "0 / 35". | **VO:** "Here is the part that matters. Every public claim in this project lives in a claims ledger: the claim, the evidence that produced it, and the boundary where it stops being true. We registered 35 hypotheses before testing. Thirty-five. Zero passed. We publish that, because a tool that only shows winners is teaching you the wrong lesson. The holdout stays sealed, and the negative results stay in the repo." <br>**Text:** *35 hypotheses. 0 passed. Published.* |
| **2:00–2:40** | Terminal: reconciliation command, then `pquant verify-release` with success output; cut to the signed manifest and key file in the repo. | **VO:** "Results get reconciled against source data, so silent drift shows up as a discrepancy instead of a nicer chart. And releases are signed: an Ed25519 manifest, pinned keys, an audit chain, and a redaction gate before anything ships. You can verify what you downloaded. Trust the signature, not the download page." <br>**Text:** *Reconcile. Sign. Verify.* |
| **2:40–3:00** | End card: repo URL, install command, "Apache-2.0", "No returns promised. No advice." | **VO:** "PrismQuant is Apache-2.0, local-first, and honest about what it does not know. Install it, run the demo, read the claims, and tell us where the evidence is thin. The link is below." <br>**Text:** *github.com/… · `pip install prismquant` · Apache-2.0* |

**Production notes:**

- Record the terminal at 1.25–1.5× speed; keep commands readable, not frantic.
- Never show real balances, API keys, emails, or personal paths. Blur the username in the prompt.
- Re-record after any command or output changes; a stale demo is a false claim.
- Check the video against the README commands word for word before publishing.

---

## 6. The 30 days after launch

### Weekly cadence

| Week | Release notes | Blog | Community |
| --- | --- | --- | --- |
| 1 | Patch release if needed; launch retrospective in Discussions | Post 1 (below) | Daily triage; reply to every launch thread; thank contributors publicly |
| 2 | Weekly notes (fixes, docs, issues closed) | Post 2 | Office hours (one 60-minute async thread); first-time-contributor shout-outs |
| 3 | Weekly notes | Post 3 | Review every open `good first issue`; unblock or reassign |
| 4 | Monthly notes with a "what we learned" section | Post 4 | Publish a 30-day metrics and corrections post; close stale issues with a reason |

Release notes are published every week even when the release is small. "No changes" is a valid note; silence is not.

### Six technical blog topics

1. **Why 0 of 35: pre-registration, multiple testing, and the cost of a false positive.** Walk through the registration file, the correction, and what would have changed the conclusion.
2. **What our backtest does not model.** Execution realism, queue position, latency, and the exact boundary recorded in the claims ledger — with a worked example of a result that shrinks under realistic fills.
3. **Signed releases end to end: Ed25519, pinned keys, and the audit chain.** Show the commands, the failure modes, and how key rotation works.
4. **A local-first threat model for a trading workbench.** What stays on disk, what leaves the machine, what a plugin can reach, and what "zero telemetry" actually means.
5. **How to read a claims ledger.** A guide for researchers: evidence strength, boundary conditions, and the questions to ask before trusting a backtest.
6. **Writing a venue adapter without lying to yourself.** Fixtures, contract tests, pagination, reconnect, and the capability matrix — including the features deliberately left unsupported.

### Community service levels

| Channel | First response target | Resolution target |
| --- | --- | --- |
| Security report (private) | 72 hours (stricter 48-hour target in `SECURITY.md` applies) | Triage within 7 days; fix or mitigation plan within 30 days for high severity |
| Bug report with reproduction | 3 business days | Fix or documented workaround in the next patch/minor |
| Bug report without reproduction | 7 business days | Ask for a reproduction once; close after 30 days of inactivity with a clear reason |
| Pull request | 7 calendar days for a first substantive review | Merge or actionable change request within 14 days |
| Discussion/question | 5 business days | Answer, or convert to an issue if it needs work |
| Code of Conduct report | 3 business days | Per `CODE_OF_CONDUCT.md` |

### Issue triage labels

Triage means every new issue gets a type, an area, and a priority within 7 days.

- **Type:** `bug`, `feature`, `docs`, `question`, `security` (never public — route to the private advisory), `performance`, `tech-debt`.
- **Area:** `area:backtest`, `area:data`, `area:execution`, `area:ui`, `area:plugin`, `area:security`, `area:docs`, `area:packaging`.
- **Priority:** `p0` (data loss, security, false claim, or launch blocker — same day), `p1` (broken core workflow — 3 days), `p2` (important, has a workaround — 14 days), `p3` (nice to have).
- **Status:** `needs-repro`, `needs-design`, `ready`, `blocked`, `good first issue`, `help wanted`.
- **Hygiene:** one issue per problem; link duplicates and close with the canonical one; no issue closed without a comment; monthly stale review with a 14-day warning.

### What to measure

- Install-to-demo completion: how many people report a successful demo, and where they got stuck.
- Time to first response, and the fraction of questions answered in public.
- Regression escapes: issues found after release that CI should have caught.
- Documentation friction: every "how do I…" question becomes a docs issue.
- **Stars are a discovery signal, not a goal.** Never optimize for them, never buy them, and never trade roadmap influence for them.

---

## 7. Risk and messaging discipline

### Claims we never make

- **No return promises.** Never say or imply "profitable", "alpha", "beats the market", "risk-free", or an expected annualized return. Backtests are historical simulations under assumptions, not forecasts.
- **No investment advice.** The project is research software. It does not recommend securities, sizes positions for users, or manage money. Nothing in the docs or posts is personalized advice; users are responsible for their own decisions and local regulations.
- **No live-trading readiness claim.** The historical v0.11.0 launch did not claim unattended production live execution, and `v0.32.0` continues to default strictly to Paper Mode with human-in-the-loop live gates (`KILL_SWITCH`, `PrismVault`, `pquant go-live check`, and `<= 30x` leverage cap; see [`docs/CLAIMS.md`](CLAIMS.md) §4 for exact live venue boundaries).
- **No "battle-tested by thousands".** State what has actually been tested: the test baseline, the demo, and the validation record.
- **No unverified comparisons.** If we compare with another tool, link the method and date-stamp it; if we have not run it, say so.

### Approved framing

| Instead of | Say |
| --- | --- |
| "Profitable strategy included" | "A reproducible demo strategy, with its assumptions and boundaries documented" |
| "Institutional-grade" | "Designed for independent researchers; the limitations are listed" |
| "AI predicts the market" | "Local research tooling with deterministic backtests and an evidence ledger" |
| "Trust us" | "Verify the signature and reproduce the result" |
| "0/35 proves the method works" | "0/35 is the honest outcome of a pre-registered test; the method's value is that it can fail publicly" |

### No bought or gamed engagement

- No paid stars, upvotes, reviews, followers, or "engagement pods"; no multiple accounts; no asking employees or friends to upvote.
- No trading sponsorship for roadmap influence; sponsorship, if any, is disclosed and limited to infrastructure/CI ([`GOVERNANCE.md`](../GOVERNANCE.md) §8).
- Disclose affiliation in every launch post: "I maintain PrismQuant."
- Follow each platform's self-promotion rules. One post per community, then participate in the thread as a person, not a marketer.
- If a post performs badly, do not repost it in the same community. Write a different, more useful piece instead.

### Data licensing and privacy

- The demo dataset is synthetic or redistributable; state which, and never ship exchange data we do not have the right to redistribute.
- Users are responsible for the terms of service of their data providers and venues. Document that importing data does not grant redistribution rights.
- Do not ask for API keys, account credentials, or private data in issues. Debug with redacted logs and synthetic reproductions.
- Never run live trading during a demo. If a future demo uses a testnet, label it clearly and use test credentials.
- Publish a privacy note: local-first, zero telemetry by default, what the optional network features send, and how to turn them off.

### Incident and correction protocol

1. **Detect and stop.** Stop the affected workflow (yank a release, revert a README claim, disable a download) before writing the explanation.
2. **Tell users what to do.** A short pinned issue: what happened, who is affected, what to do now, when the next update comes.
3. **Fix and verify.** Patch, re-run `release-audit`, re-sign, publish. No silent edits.
4. **Write the postmortem.** Timeline, root cause, impact, what changed in CI/tests to prevent recurrence. Publish it in Discussions.
5. **Update the claims ledger.** If a claim was affected, narrow or remove it and record the correction date.

---

## 8. Definition of a successful launch

Not "front page". A launch is successful when:

- A stranger installs the package and completes the demo without asking a question.
- The first 100 issues get a first response within the published SLA.
- At least 5 external contributors get a PR merged in the first 30 days.
- The claims ledger survives scrutiny: no claim was withdrawn because it could not be reproduced.
- The negative results are still published, still 0/35, and nobody asked us to hide them.

If those hold, the launch did its job even if nobody writes a blog post about it. If they do not, fix the product and the docs, and launch the next version better.

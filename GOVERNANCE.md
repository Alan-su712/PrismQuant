# Governance

**Status:** Adopted for PrismQuant `0.11.0` (2026-12-06) · Current for PrismQuant `v0.35.0` (`Lumen OS 1.5`, PyPI `prismquant-os`, last reviewed 2026-12-16)
**Supersedes:** None — this is the first written governance model.
**See also:** [`MAINTAINERS.md`](MAINTAINERS.md) · [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) · [`SECURITY.md`](SECURITY.md) · [`ROADMAP.md`](ROADMAP.md) · [`TRADEMARK.md`](TRADEMARK.md)

---

## 1. Purpose and operating principles

PrismQuant is a local-first, evidence-first quantitative research and trading workbench. Its governance exists to keep three promises that are easy to make and hard to keep:

1. **Evidence over narrative.** No public performance, correctness, or security claim ships without a reproducible evidence path and a stated boundary. [`docs/CLAIMS.md`](docs/CLAIMS.md) is the ledger, not a marketing page.
2. **Local-first and fail-closed.** User credentials, data, and execution decisions stay on the user's machine by default. Risk gates are not loosened for convenience, and no hosted service is implied by the project's existence.
3. **Open failure.** Negative results are published. The 35 pre-registered hypotheses with 0 passes are part of the project's record, not an embarrassment to be deleted.

Governance is deliberately lightweight. It should make decisions predictable, not slow down a small team. When a rule in this document makes honest work harder without protecting users, it should be amended rather than gamed.

---

## 2. Governance stages

PrismQuant uses a staged model. The project is currently in **Stage 0**. A stage change is a governance change and requires the process in §10.

| Stage | Name | Who decides | Current status | Transition trigger |
| --- | --- | --- | --- | --- |
| **0** | BDFL (benevolent dictator for life, interim) | Lead maintainer, after public discussion and lazy consensus | **Active** | At least **three active maintainers** (including the lead), each with substantive project activity in the previous 90 days |
| **1** | Maintainer Council | All active maintainers; lazy consensus, with a two-thirds vote as fallback | Not active | Voluntary move to a foundation, or a governance RFC |
| **2** | Foundation / fiscal host (optional) | Defined by the hosting agreement and a governance RFC | Not planned | A credible host with a public, community-reviewed agreement |

### Stage 0 — BDFL (current)

- The lead maintainer is the final decision-maker when consensus cannot be reached.
- The lead is expected to follow the same public discussion and lazy-consensus rules as everyone else, and to record when they override a minority view.
- The lead cannot unilaterally change the Code of Conduct retroactively, sell user data, relicense the code, or grant exclusive commercial rights without a public RFC and a reasonable comment period.
- The lead is the release manager and security responder until those roles are delegated in `MAINTAINERS.md`.

### Stage 1 — Maintainer Council

The project must transition to Stage 1 when the trigger above is met. The lead opens a transition RFC within **30 days** of the trigger; until that RFC is accepted, Stage 0 remains in force. The transition RFC must specify:

- The roster of active maintainers and how "active" is measured.
- Quorum and voting rules (default: quorum is two-thirds of active maintainers; decisions need a simple majority unless §5 or §10 says otherwise).
- How release management, security response, and repository administration are shared.
- How deadlocks are broken (default: two-thirds vote; if still deadlocked, defer the decision for one release cycle and seek a narrower proposal).
- How the council can be dissolved or replaced if it becomes inactive.

### Stage transitions and emergencies

A stage change is never used to legitimize a *fait accompli*. If repository access, funding, or key custody changes hands, the change must be recorded in `MAINTAINERS.md` and accompanied by a public note. During a security emergency, the lead and security responder may act first and publish a summary afterward; the action expires after 30 days unless the council or community ratifies it through the normal process.

---

## 3. Roles

Roles, current holders, and service targets are defined in [`MAINTAINERS.md`](MAINTAINERS.md). For governance purposes:

- **Active maintainer** — A maintainer with substantive activity (reviews, merged changes, triage, release work, or security response) in the previous 90 days. Inactivity is not misconduct; it may lead to emeritus status under `MAINTAINERS.md` §4.
- **Release manager** — Owns the release checklist and signature ceremony for a given release. The role may rotate; the checklist does not change.
- **Security responder** — Owns private reports and coordinated disclosure. Security decisions are not put to a public vote while a vulnerability is unpatched.
- **Contributors and users** — Have no formal vote, but their bug reports, use cases, and objections are evidence. A governance model that ignores users is just a private club with a LICENSE file.

---

## 4. Decision making

### 4.1 Default: lazy consensus

Most decisions are made on the relevant issue or pull request:

1. A proposal is stated in writing, with enough context to evaluate it.
2. It stays open for at least **5 business days** for comment (longer for breaking changes; see §5).
3. If no active maintainer raises a sustained, written objection, the proposal is accepted. Silence is assent.
4. An objection must include a reason and, where possible, a counter-proposal. "I don't like it" is not a blocking objection; "this breaks the fail-closed default for live orders" is.
5. The proposer records the outcome — accepted, rejected, or deferred — in the thread.

### 4.2 Escalation

If consensus fails:

- **Stage 0:** The lead decides after hearing both sides, and records the decision and the minority view in the thread. The lead should prefer the smallest reversible step.
- **Stage 1:** The council votes. A simple majority decides ordinary technical matters; two-thirds is required for governance changes, license changes, and removal of a maintainer for cause. The vote and rationale are public (except for conduct/security matters, which remain private).
- **Neither stage:** A decision may be deferred for one release cycle to gather data. Deferral is a legitimate outcome, not a failure.

### 4.3 What always requires a public decision

The following cannot be decided by a single maintainer acting alone, even in Stage 0:

- Changing the license or the trademark policy.
- Adopting a paid support model, sponsorship policy, or foundation.
- Granting exclusive commercial rights or official endorsement.
- Removing a published negative result or editing the claims ledger to weaken evidence.
- Changing the release-signing trust model or key custody.
- Changing the Code of Conduct in a way that reduces reporter protections.

### 4.4 What can be decided quickly

Bug fixes, documentation corrections, dependency bumps that pass CI, test-only changes, and security patches prepared privately do not need a 5-day comment period. When in doubt, open the PR and ask; speed is not an excuse to skip review.

---

## 5. Request for Comments (RFC) process

### 5.1 When an RFC is required

An RFC is required before implementation for:

- A breaking change to a public API, CLI command or flag, plugin contract, configuration key, or data format.
- A new subsystem, venue integration, or execution path that can reach real orders.
- A change to the plugin permission model or sandbox boundary.
- A change to governance, licensing, trademark policy, release signing, or key custody.
- Removal or deprecation of a documented feature.
- Any proposal that the maintainers explicitly route to the RFC process.

An RFC is *recommended* for large additive features and for changes that are hard to reverse. It is *not* required for typo fixes, test-only changes, or small bug fixes.

### 5.2 Location and numbering

- RFCs live in `docs/rfcs/NNNN-title.md`, where `NNNN` is the next zero-padded number (for example `0007-plugin-permissions.md`).
- Numbers are assigned by a maintainer when a draft PR is opened; do not reserve numbers in advance.
- A rejected RFC is still merged, with status `Rejected`, so the reasoning remains searchable. Evidence of what was considered is part of the project's record.
- The RFC file is the durable design record. Implementation details may evolve, but material deviations require an amendment section or a follow-up RFC.

### 5.3 Required template

Every RFC starts with this header and sections. Sections may be brief, but they may not be deleted; write "Not applicable" with a reason if a section truly does not apply.

```markdown
# RFC NNNN: <Title>

- **Status:** Draft | Discussion | Final comment period | Accepted | Rejected | Withdrawn
- **Author(s):**
- **Created:** YYYY-MM-DD
- **Deciders:**
- **Related issues / PRs:**

## Motivation

What problem does this solve? Who is affected? What happens if we do nothing?
Include evidence (benchmarks, bug reports, user reports) and the boundaries of that evidence.

## Design

The proposed design, public interfaces, data flow, and failure modes.
Call out security, local-first, and fail-closed implications explicitly.

## Compatibility

What breaks? What remains source-compatible? What is the migration path for users,
plugins, strategies, and stored data? Which versions are affected?

## Rollback

How do we undo this if it goes wrong? Is the change reversible at runtime, at
configuration level, or only by a new release? What data migrations are irreversible?

## Test plan

Concrete tests, commands, fixtures, and acceptance criteria. Include negative tests
(for example: unpermitted plugin capability is denied; live order is blocked when a
guard is missing). "Manual testing" alone is not a test plan.

## Alternatives considered

At least one real alternative and why it was not chosen.

## Unresolved questions

What is still unknown? What would change the decision?

## Decision record

Filled in by the deciders: decision, date, participants, and any conditions.
```

### 5.4 Lifecycle and timing

| Phase | Minimum time | What happens |
| --- | --- | --- |
| Draft | — | Author opens a PR with status `Draft`; a maintainer assigns the number and applies the `rfc` label. |
| Discussion | **5 business days** | Public comment on the PR and linked issue. The author revises the document; substantive changes are summarized in the thread. |
| Final comment period | **5 business days** | The author declares the design final; only blocking objections and factual corrections are accepted. |
| Decision | — | Lazy consensus by active maintainers. If consensus fails, escalate under §4.2. |
| Implementation | — | The RFC is merged with status `Accepted`; implementation PRs link to it. |

The comment periods may be shortened for a security fix or a release-blocking regression, with the reason recorded. They may **not** be shortened for governance, licensing, or trademark changes.

### 5.5 Amendments and withdrawal

- An accepted RFC can be amended by a new PR that appends an "Amendment" section with date and rationale. Do not rewrite history in place.
- An RFC may be withdrawn by its author before a decision; the file moves to status `Withdrawn` and remains in the repository.
- A rejected RFC may be revived only with new evidence and a new number, not by editing the old decision.

---

## 6. Versioning and compatibility

PrismQuant uses semantic versioning (`MAJOR.MINOR.PATCH`) with an explicit pre-1.0 policy.

### 6.1 `0.x` series (current)

- **Minor versions may include breaking changes.** This is the standard `0.x` contract, and it is stated plainly so users can plan.
- Breaking changes must be listed in `CHANGELOG.md` under a `Breaking` heading, with a migration note and, where practical, a compatibility shim for at least one minor release.
- **Patch versions do not intentionally break public behavior.** A patch may fix a bug that some users depended on, but the change must be documented and justified.
- Significant breaking changes still require an RFC (§5), even though SemVer permits them.

### 6.2 `1.0.0` and later

- **Strict SemVer.** Breaking changes only in a major release. New functionality in a minor. Bug fixes in a patch.
- A deprecated public surface remains available for **at least one minor release and 90 days**, whichever is longer, before removal in the next major.
- Deprecation warnings must name the replacement and the planned removal version.
- Removing or renaming a public Python import path, CLI command, configuration key, plugin hook, or documented file format is a breaking change.

### 6.3 What counts as public surface

- CLI commands, flags, exit codes, and documented environment variables.
- Documented Python entry points and import paths used in examples or the plugin SDK.
- Plugin manifests, capability names, and lifecycle hooks.
- Configuration keys accepted by `runtime_config` and documented settings.
- On-disk formats that users are told to back up or migrate (warehouse layout, manifests, vault files).
- Release artifacts and signature verification behavior.

Internal modules, private functions prefixed with `_`, experimental modules marked as such, and HTML/CSS implementation details are not public surface unless documented otherwise.

### 6.4 Python and platform support

- Supported Python versions are listed in `pyproject.toml` and the README (`>= 3.11` from `0.11.0` through `v0.35.0`, distributed on PyPI as `prismquant-os`).
- Dropping a supported Python minor version is a compatibility change: it requires a minor release in the `0.x` series and a major release after `1.0`, with at least one release of notice in the changelog.
- Windows and Linux are the CI-supported platforms. macOS is best-effort unless CI coverage is added. Platform-specific behavior must be documented, not assumed.

### 6.5 Pre-releases and release candidates

Release candidates use `X.Y.ZrcN`. A release candidate may be published to TestPyPI or as a GitHub pre-release. It is not a stable release and does not start the deprecation clock. If a release candidate reveals a compatibility problem, the fix lands before the final tag.

### 6.6 Security patches

Security fixes are shipped for the latest minor release. Older versions receive best-effort fixes at the maintainers' discretion; the supported-version table in `SECURITY.md` is authoritative. A security fix may require a breaking change (for example, closing a bypass); that is allowed in a patch when necessary, with a clear advisory and migration note.

---

## 7. Releases

### 7.1 Cadence

| Release type | Target cadence | Notes |
| --- | --- | --- |
| Minor (`0.x`) | **Monthly**, best effort | Not a contractual date. A minor may slip if the evidence or tests are not ready. |
| Patch | **As needed** | Security fixes, release-blocking regressions, and documentation-critical corrections. |
| Major (`1.0.0+`) | When the compatibility and isolation goals are met | See `ROADMAP.md`. No date is promised before the exit criteria are met. |
| Pre-release | Before a risky minor | `rc.N`, announced in Discussions. |

### 7.2 Release requirements

Every release, including patches, must satisfy the following before tagging:

1. The full test suite passes (the current `v0.35.0` baseline is **942 automated offline tests across 142 test files**, alongside `python scripts/check_module_contracts.py` at **220 governed modules / 743 edges / 0 violations** and `python scripts/frontend_audit.py` at **1,124 DOM i18n keys / 0 undefined**; the original `0.11.0` launch baseline was 868 passed, 1 skipped, 14 deselected).
2. `python -m ruff check` passes on the changed surface, and the repository's fatal-error lint gate is green.
3. `pquant release-audit` passes: no proprietary data, model weights, credentials, or private keys in the tree or artifacts.
4. The `prismquant-os` wheel and sdist build, install into a clean virtual environment, and pass the zero-key demo (`pquant data init --demo`, `pquant backtest --mode cta`).
5. The release manifest is signed with the offline Ed25519 key and verified with `pquant verify-release` from a different machine or clean environment.
6. `CHANGELOG.md` is updated, `CITATION.cff` carries the new version and date, and the docs affected by the release are updated.
7. The release notes state known limitations and any breaking changes, without performance promises.

Launch-specific preparation (public repository, PyPI, announcement assets, community seeding) is tracked in [`docs/LAUNCH_PLAYBOOK.md`](docs/LAUNCH_PLAYBOOK.md). Signing mechanics are in [`docs/RELEASE_SIGNING.md`](docs/RELEASE_SIGNING.md).

### 7.3 Tags and artifacts

- Tags are `vX.Y.Z`, annotated and signed. Tags are immutable: never force-push or re-tag a published release.
- If a release is broken, publish a patch and, where appropriate, yank the affected version on PyPI. Do not silently replace an artifact under the same version.
- Release assets include the wheel, sdist, `release_manifest.json`, `release_manifest.sig`, and checksums where practical.
- A release is not "done" until the signature verification command in the release notes has been run by someone other than the signer.

### 7.4 Release manager rotation

The release manager is named in the release tracking issue. Stage 0 defaults to the lead maintainer. Once a council exists, the role rotates at least once per quarter so that more than one person can perform the ceremony. A release manager who cannot complete the checklist must hand off explicitly; a release is never signed by someone who has not read the checklist.

---

## 8. Security disclosure

Security reports are handled under [`SECURITY.md`](SECURITY.md). The governance-specific commitments are:

- **Private by default.** Reports go through GitHub Security Advisories or the private channel named in `SECURITY.md`. Do not open a public issue with exploit details or real credentials.
- **Acknowledgement within 72 hours.** `SECURITY.md` currently sets a 48-hour acknowledgement target; the stricter target applies.
- **Coordinated disclosure.** The security responder agrees on a disclosure date with the reporter, aiming for a fix or mitigation first. If a fix takes longer than 90 days, the responder explains why and gives the reporter a status update rather than going silent.
- **Credit.** Reporters are credited in the advisory unless they ask to remain anonymous.
- **No legal threats.** Good-faith security research is welcome. Do not test against other people's accounts, do not exfiltrate data, and do not run live orders.
- **Supported versions.** The table in `SECURITY.md` is authoritative. Older versions may not receive fixes.

Security work is the one area where a small group may act before public discussion. The group must publish a summary after the fix ships, and must not use the private channel to make unrelated product decisions.

---

## 9. Sponsorship, finances, and conflicts of interest

### 9.1 Current financial position

At `0.11.0` and through `v0.35.0` (2026-12-16), PrismQuant has no company, foundation, grant, or sponsor. Infrastructure, domains, and signing media are paid for by the maintainers. There is no revenue, no token, and no paid tier.

### 9.2 If sponsorship is accepted

Any sponsorship must follow these rules:

- **Purpose-limited to infrastructure.** Sponsorship may fund infrastructure only — CI runners, storage, domain, signing hardware, and documentation hosting. It does not fund contributor time, features, roadmap placement, exclusivity, or endorsement.
- **No strings on the roadmap.** A sponsor may state a use case in public; it has no more influence than any other user. Decisions are made on evidence, not invoice size.
- **Public disclosure.** Sponsors and amounts (or a clear "anonymous infrastructure sponsor" category, with the amount disclosed in aggregate) are listed publicly before funds are accepted. There is no secret sponsorship.
- **No pay-for-review.** Sponsored pull requests get the same review as any other contribution. Paid priority support is not offered under the project name.
- **Refused money.** The project will not accept funding from sources that require buying stars, fake engagement, undisclosed affiliate promotion, or influence over the claims ledger. It will not accept "investment" that implies a financial return, revenue share, or token allocation.
- **Surplus.** If the project ever runs a surplus, it is reserved for infrastructure and maintenance, or returned to sponsors under the published terms. It is not distributed to maintainers without a public policy change under §10.
- **Books.** If funds are handled, a simple public ledger (date, amount, purpose) is maintained. Expenses above a threshold set by the council require a second maintainer's approval.

### 9.3 What the project will not do

- Sell user data, telemetry, order flow, or contact lists.
- Accept payment for a positive review, a benchmark placement, or removal of a negative result.
- Run a signal marketplace, a managed fund, or a "copy trading" service under the PrismQuant name.
- Offer investment advice or promise returns, whether sponsored or not.
- Buy stars, followers, upvotes, or engagement; participate in reciprocal-star or engagement-pod schemes; or ask community members to manipulate platform rankings.

### 9.4 Conflict-of-interest policy

Maintainers and regular contributors must disclose any relationship that could reasonably affect a technical decision, including:

- Employment, consulting, equity, or advisory roles with an exchange, broker, data vendor, cloud provider, or competing quant project.
- Sponsorship, grants, paid travel, or hardware provided by such an organization.
- Personal trading accounts or strategies that could be affected by a release, security report, or venue integration decision.
- Family or close personal relationships with someone affected by a decision.

Disclosure is made in the relevant issue, PR, or a private note to the lead, and recorded when it affects a decision. A conflicted person **recuses** from the final decision and from access to private information about it. If the lead is conflicted, another maintainer (or an uninvolved advisor agreed by both sides) decides. Recusal does not prevent someone from providing technical information; it prevents them from being the deciding voice.

Maintainers may trade their own accounts, but may not:

- Use non-public information from security reports, private user data, or unreleased changes to trade.
- Front-run or copy user order flow observed through support or debugging.
- Manage money for others under the project's name.

Conflicts are reviewed at least annually and whenever a maintainer's role changes.

---

## 10. Amending this document

1. Open a PR that edits this file and includes a short "Rationale" section describing the problem and the expected effect.
2. Announce the PR in Discussions and leave it open for **5 business days** (10 business days for changes to §2, §9, or this section).
3. Decide by lazy consensus. In Stage 0, the lead's approval is required; in Stage 1, a two-thirds vote of active maintainers is required.
4. Record the effective date at the top of this file and add a line to `CHANGELOG.md` under "Governance".
5. Amendments apply prospectively. They cannot be used to retroactively bless a decision that violated the rules in force at the time.

If the community cannot agree on an amendment, the current text stands. A failed amendment is still documented, because knowing why a rule survived is useful.

---

## 11. License of governance documents

These governance documents are part of the PrismQuant repository and are licensed under the Apache License 2.0, the same as the code, unless a file states otherwise. The license does not grant trademark rights; see [`TRADEMARK.md`](TRADEMARK.md). Nothing in this document is legal advice.

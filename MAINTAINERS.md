# Maintainers

**Originally adopted:** PrismQuant `0.11.0` (2026-12-06)
**Current for:** PrismQuant `v0.35.0` (`Lumen OS 1.5`, PyPI `prismquant-os`, 2026-12-16)
**Last reviewed:** 2026-12-16
**Scope:** This file is the source of truth for who maintains PrismQuant, what each role owns, and how maintainer status is granted, renewed, or retired. Governance rules live in [`GOVERNANCE.md`](GOVERNANCE.md).

PrismQuant is an independent, self-funded open-source project. Maintainer status is a responsibility, not a rank: it comes with review load, release duties, security on-call, and a duty to keep every public claim tied to reproducible evidence.

---

## 1. Current maintainers

| Name | GitHub | Role | Primary areas |
| --- | --- | --- | --- |
| Alan | [@Alan-su712](https://github.com/Alan-su712) | Lead maintainer (interim BDFL) | Release signing and verification, security response, core architecture, `research_os`, `prism_core` |

At `0.11.0` and currently at `v0.35.0` (2026-12-16), this is a single-maintainer project. That is a real bus-factor risk, and it is stated here rather than hidden: growing the roster is an explicit project goal (see [`GOVERNANCE.md`](GOVERNANCE.md) §2), not a claim of institutional backing. No company, foundation, or sponsor currently governs the project.

There are no emeritus maintainers yet.

### Role definitions

- **Lead maintainer** — Final decision-maker during the BDFL phase (see `GOVERNANCE.md` §2). Owns repository administration, the offline release-signing key ceremony, security coordination, and maintenance of the governance files. May delegate any duty in writing (issue, PR, or this file) but remains accountable for it.
- **Maintainer** — Reviews and merges pull requests, triages issues, mentors contributors, enforces the Code of Conduct, keeps documentation and the claims ledger honest, and participates in release sign-off. All maintainers are expected to be able to run the release checklist.
- **Release manager** — Named per release. Runs the release checklist, builds and signs `prismquant-os` artifacts, verifies them from a clean machine, publishes, and writes release notes. From `0.11.0` through `v0.35.0`, this is the lead maintainer; once a council exists, the role rotates by release or quarter.
- **Security responder** — Owns private vulnerability reports, coordinates fixes and disclosure, and maintains the supported-version table in [`SECURITY.md`](SECURITY.md). From `0.11.0` through `v0.35.0`, this is the lead maintainer. The responder may pull in any maintainer with relevant expertise under a private need-to-know arrangement.
- **Area reviewer** — A trusted, non-maintainer contributor who regularly reviews a specific area. Area reviewers are credited in release notes but do not gain merge rights, release-key access, or a vote unless they become maintainers through §3.

---

## 2. Responsibilities and service targets

All times are best-effort community targets. They are **not** a commercial service-level agreement, and nothing in this repository creates a support contract.

| Channel | Target first response | Notes |
| --- | --- | --- |
| Normal pull request or issue | Within **7 calendar days** | "Response" means a substantive review, triage decision, or a clear request for information — not a drive-by "thanks". |
| Security vulnerability report | Within **72 hours** | [`SECURITY.md`](SECURITY.md) currently states a 48-hour acknowledgement target; the stricter 48-hour target applies. Report privately via GitHub Security Advisories. |
| Code of Conduct report | Within **3 business days** | See [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md). |
| Release-blocking regression | Within **7 calendar days** for a patch release | Regressions in the latest release that can corrupt data, leak secrets, or reach a live order path take priority over feature work. |
| `good first issue` mentorship | Within **7 calendar days** | Every good-first issue must have a named mentor, file pointers, and verifiable acceptance criteria. |

### What every maintainer is expected to do

1. **Review for correctness and truthfulness.** A pull request that changes a public number, performance claim, or compatibility statement must update [`docs/CLAIMS.md`](docs/CLAIMS.md) or explain why no update is needed.
2. **Keep CI green on `master`.** Do not merge with known failing required checks (including the `v0.35.0` **942**-test offline baseline across `142` test files and `scripts/check_module_contracts.py` at `216` modules / `0` violations); revert first, diagnose second.
3. **Triage, don't just close.** Label, reproduce, and either accept, request information, or decline with a reason.
4. **Enforce the Code of Conduct.** Maintainers are community leaders under the Contributor Covenant.
5. **Protect user safety.** Security and live-trading guardrails are fail-closed by default; a convenience change must never silently weaken a risk gate.
6. **Document decisions.** Technical decisions belong in issues, pull requests, or RFCs, not in private chat.
7. **Declare conflicts of interest.** See `GOVERNANCE.md` §9.

### Review service targets in context

A seven-day target is deliberately modest for a small project. It is meant to set expectations for contributors, not to pressure maintainers into low-quality reviews. If a maintainer cannot meet the target, they should say so on the thread and, where possible, name another reviewer.

---

## 3. Becoming a maintainer

Maintainer status is earned through sustained, constructive work. There is no application fee, no sponsor fast-track, and no path that bypasses review by existing maintainers.

### Eligibility

A candidate must meet **at least one** of the following, plus the shared requirements below:

- **Contribution path:** 10 or more merged pull requests across at least two areas (for example docs + tests, or venues + frontend), accumulated over at least eight weeks.
- **Sustained-activity path:** three months of regular, substantive activity — issue triage, reproducible bug reports, documentation, review comments, or community support — plus at least three merged pull requests.

### Shared requirements

- Demonstrated understanding of PrismQuant's evidence discipline: no unverifiable performance claims, no look-ahead shortcuts, no silent weakening of risk gates.
- A clean record with respect to the Code of Conduct; any unresolved enforcement matter is disqualifying until resolved.
- Willingness to enable two-factor authentication, sign release tags, and follow the least-privilege and key-handling rules in this file.
- For candidates who will touch releases or security response: completion of a walkthrough of [`docs/RELEASE_SIGNING.md`](docs/RELEASE_SIGNING.md) and the offline-key ceremony.

### Process

1. **Nomination.** Any existing maintainer opens a private nomination thread (or emails the lead if the nominee should not see early discussion). The nominee is asked whether they accept.
2. **Public comment period.** The nomination is announced in a pinned issue or Discussion for **5 business days**, with a short evidence summary: merged PRs, reviews, triage, and community conduct.
3. **Lazy consensus.** The nomination passes if no existing maintainer raises a sustained, written objection within the comment period. Silence is assent. A single objection blocks consensus and moves the decision to the lead (BDFL phase) or the council (council phase); the objection and its resolution are recorded.
4. **Onboarding.** The lead adds the maintainer to this file, grants the least-privilege GitHub role needed, and walks through release/security duties. The change is announced in the next release notes.
5. **Record.** `MAINTAINERS.md` is updated within **5 business days** of the decision, with the role and primary areas.

### What does *not* qualify

- A single large pull request, however impressive.
- Sponsoring infrastructure, donating money, or employing a contributor.
- Being the author of a popular fork or a large external project.
- Automated contributions, bulk typo fixes, or AI-generated pull requests without substantive human review and understanding.

---

## 4. Stepping down, emeritus status, and removal

- **Voluntary step-down.** A maintainer may step down at any time by opening a PR to this file. Access is removed within 24 hours of the request; the contributor is listed as an emeritus maintainer if they wish.
- **Inactivity.** After **6 months** without substantive project activity (reviews, commits, triage, or release work), the lead contacts the maintainer twice over 30 days. If there is no response or plan to return, the maintainer moves to emeritus status. Emeritus maintainers may return through the normal nomination process, with prior service counted as evidence.
- **Removal for cause.** Code of Conduct violations are handled under `CODE_OF_CONDUCT.md`; security violations (for example, mishandling the release key or user data) may result in immediate removal of access. Removal for cause is decided by the lead in the BDFL phase, or by a two-thirds vote of the council in the council phase, with a written record that respects reporter privacy.
- **Access revocation.** GitHub organization membership, repository admin, package publishing, and release-key access are revoked within **24 hours** of a maintainer leaving the roster. Keys and credentials the person held are rotated if there is any doubt about compromise.

---

## 5. Decision making (summary)

The full model is in [`GOVERNANCE.md`](GOVERNANCE.md). In short:

- Day-to-day decisions use **lazy consensus for 5 business days** on the relevant issue or pull request.
- **Breaking changes require an RFC** at `docs/rfcs/NNNN-title.md` before implementation.
- **Security decisions** are made privately by the security responder, with the lead informed, and disclosed after a fix is available.
- If consensus fails during the BDFL phase, the lead decides and records the minority view. In the council phase, a two-thirds vote of active maintainers decides.
- **No decision is made by private side channel.** The reasoning must be linkable from the repository, except for security reports and Code of Conduct matters, which stay private for safety.

---

## 6. Repository access and release-key handling

- **Two-factor authentication is mandatory** for every maintainer with write access.
- **No direct pushes to `master` or `main`.** All changes go through pull requests with required CI and at least one review. The lead may bypass only for a confirmed security emergency, and must open a follow-up PR documenting the change.
- **Release tags are signed** and are immutable. A bad release is superseded by a new patch version, never silently re-tagged.
- **The Ed25519 release private key is kept offline**, never in CI, never in the repository, and never in a chat message. The public key is pinned in `quant_system/security/release_keys.json`. The lead and one backup custodian (once appointed) are the only people with access; key rotation follows `docs/RELEASE_SIGNING.md` §5.
- **Least privilege.** Write access does not imply admin access. Admin rights are limited to the lead and one backup maintainer once the roster allows it.
- **Publishing credentials** (PyPI tokens, GitHub release tokens) are scoped to the release workflow and rotated after any suspected exposure.

---

## 7. Governance file ownership

| File | Owner | Review cadence |
| --- | --- | --- |
| `MAINTAINERS.md` | Lead maintainer | Within 5 business days of any roster or role change |
| `GOVERNANCE.md` | Lead maintainer | Each minor release, or when an RFC changes the model |
| `CODE_OF_CONDUCT.md` | Lead maintainer | Annually, and after any enforcement incident |
| `CITATION.cff` | Release manager | Every release (version and date) |
| `ROADMAP.md` | Lead maintainer | Quarterly, and at every minor release |
| `TRADEMARK.md` | Lead maintainer | Annually, or before any commercial licensing discussion |
| `SECURITY.md` | Security responder | Every release, or immediately after a disclosure |

Governance changes follow `GOVERNANCE.md` §10. They are not edited silently as part of an unrelated pull request.

---

## 8. Contact

- **Security reports:** GitHub Security Advisories on the repository (preferred), or the private channel described in [`SECURITY.md`](SECURITY.md). Do not open a public issue with exploit details.
- **Code of Conduct reports:** the private GitHub channel (https://github.com/Alan-su712/PrismQuant/security/advisories/new), or a private message to any maintainer listed in §1. If the report concerns the lead, contact another maintainer or use the GitHub private advisory channel.
- **General project questions:** GitHub Issues and GitHub Discussions. Please do not cold-email maintainers for support.

> **Contact policy:** no project e-mail domain is registered yet. Reports go through the private GitHub advisory channel above; a domain mailbox may be added later without changing this policy.

---

## 9. No commercial support

The project does not sell support, priority review, uptime guarantees, consulting, or investment advice. Maintainer response targets in §2 are community best-effort commitments and may be missed during holidays, release crunches, or personal emergencies. Sponsorships, if ever accepted, are governed by `GOVERNANCE.md` §9 and confer no roadmap influence, no priority support, and no endorsement.

If you need guaranteed response times, a supported distribution, or custom development, hire an independent contractor or vendor. Do not represent any such arrangement as official unless the maintainers have granted written permission under [`TRADEMARK.md`](TRADEMARK.md).

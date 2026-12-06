# Contributor Covenant Code of Conduct

> **Project note:** This document reproduces the Contributor Covenant, version 2.1, in full below. The PrismQuant-specific reporting and enforcement guide begins after the attribution section. The enforcement address contains a placeholder; before public launch it must be replaced with a monitored mailbox (see the TODO in the enforcement guide). Until then, use the GitHub private channels described there.

## Our Pledge

We as members, contributors, and leaders pledge to make participation in our
community a harassment-free experience for everyone, regardless of age, body
size, visible or invisible disability, ethnicity, sex characteristics, gender
identity and expression, level of experience, education, socio-economic status,
nationality, personal appearance, race, caste, color, religion, or sexual
identity and orientation.

We pledge to act and interact in ways that contribute to an open, welcoming,
diverse, inclusive, and healthy community.

## Our Standards

Examples of behavior that contributes to a positive environment for our
community include:

* Demonstrating empathy and kindness toward other people
* Being respectful of differing opinions, viewpoints, and experiences
* Giving and gracefully accepting constructive feedback
* Accepting responsibility and apologizing to those affected by our mistakes,
  and learning from the experience
* Focusing on what is best not just for us as individuals, but for the
  overall community

Examples of unacceptable behavior include:

* The use of sexualized language or imagery, and sexual attention or
  advances of any kind
* Trolling, insulting or derogatory comments, and personal or political attacks
* Public or private harassment
* Publishing others' private information, such as a physical or email
  address, without their explicit permission
* Other conduct which could reasonably be considered inappropriate in a
  professional setting

## Enforcement Responsibilities

Community leaders are responsible for clarifying and enforcing our standards of
acceptable behavior and will take appropriate and fair corrective action in
response to any behavior that they deem inappropriate, threatening, offensive,
or harmful.

Community leaders have the right and responsibility to remove, edit, or reject
comments, commits, code, wiki edits, issues, and other contributions that are
not aligned to this Code of Conduct, and will communicate reasons for moderation
decisions when appropriate.

## Scope

This Code of Conduct applies within all community spaces, and also applies when
an individual is officially representing the community in public spaces.
Examples of representing our community include using an official e-mail address,
posting via an official social media account, or acting as an appointed
representative at an online or offline event.

## Enforcement

Instances of abusive, harassing, or otherwise unacceptable behavior may be
reported to the community leaders responsible for enforcement at
the private GitHub channel (https://github.com/Alan-su712/PrismQuant/security/advisories/new).
All complaints will be reviewed and investigated promptly and fairly.

All community leaders are obligated to respect the privacy and security of the
reporter of any incident.

## Enforcement Guidelines

Community leaders will follow these Community Impact Guidelines in determining
the consequences for any action they deem in violation of this Code of Conduct:

### 1. Correction

**Community Impact**: Use of inappropriate language or other behavior deemed
unprofessional or unwelcome in the community.

**Consequence**: A private, written warning from community leaders, providing
clarity around the nature of the violation and an explanation of why the
behavior was inappropriate. A public apology may be requested.

### 2. Warning

**Community Impact**: A violation through a single incident or series
of actions.

**Consequence**: A warning with consequences for continued behavior. No
interaction with the people involved, including unsolicited interaction with
those enforcing the Code of Conduct, for a specified period of time. This
includes avoiding interactions in community spaces as well as external channels
like social media. Violating these terms may lead to a temporary or
permanent ban.

### 3. Temporary Ban

**Community Impact**: A serious violation of community standards, including
sustained inappropriate behavior.

**Consequence**: A temporary ban from any sort of interaction or public
communication with the community for a specified period of time. No public or
private interaction with the people involved, including unsolicited interaction
with those enforcing the Code of Conduct, is allowed during this period.
Violating these terms may lead to a permanent ban.

### 4. Permanent Ban

**Community Impact**: Demonstrating a pattern of violation of community
standards, including sustained inappropriate behavior, harassment of an
individual, or aggression toward or disparagement of classes of individuals.

**Consequence**: A permanent ban from any sort of public interaction within
the community.

## Attribution

This Code of Conduct is adapted from the [Contributor Covenant][homepage],
version 2.1, available at
[https://www.contributor-covenant.org/version/2/1/code_of_conduct.html][v2.1].

Community Impact Guidelines were inspired by
[Mozilla's code of conduct enforcement ladder][Mozilla CoC].

For answers to common questions about this code of conduct, see the FAQ at
[https://www.contributor-covenant.org/faq][FAQ]. Translations are available
at [https://www.contributor-covenant.org/translations][translations].

[homepage]: https://www.contributor-covenant.org
[v2.1]: https://www.contributor-covenant.org/version/2/1/code_of_conduct.html
[Mozilla CoC]: https://github.com/mozilla/diversity
[FAQ]: https://www.contributor-covenant.org/faq
[translations]: https://www.contributor-covenant.org/translations

---

# PrismQuant Enforcement Guide

This guide is **project-specific**. It is not part of the Contributor Covenant text above, and it does not override it. It explains how a small, security-sensitive open-source project handles reports in practice.

## 1. Scope

The Code of Conduct applies to:

- This repository: issues, pull requests, review comments, commit messages, wiki pages, release notes, and discussions.
- Official GitHub Discussions, and any project chat or call space that may be created later.
- Conferences, meetups, livestreams, interviews, and social-media posts where someone is representing PrismQuant or using an official project account.
- Private communication between community members that arises from project participation, when it materially affects a person's ability to participate safely. We do not police unrelated private lives, but we will not ignore credible threats or harassment that spill into the project.

Security vulnerabilities are handled under [`SECURITY.md`](SECURITY.md), not this guide. A security report may become a conduct matter if it involves harassment, doxxing, or bad-faith disclosure; the two processes may run in parallel.

## 2. Who handles reports

- The **lead maintainer** is the default Code of Conduct coordinator. Current maintainers are listed in [`MAINTAINERS.md`](MAINTAINERS.md).
- Every maintainer is responsible for stopping harmful behavior they witness, even if they are not the coordinator.
- A maintainer who is involved in the incident, or who has a close relationship with anyone involved, **must recuse** from handling it.
- If the report concerns the lead maintainer, or the lead is otherwise conflicted, the report goes to another maintainer listed in `MAINTAINERS.md`. If no uninvolved maintainer is available, the coordinator may appoint an uninvolved, trusted community member to review the report, with the consent of the reporter. The appointed reviewer has the same confidentiality obligations.
- If the report concerns **all** maintainers, the reporter may use GitHub's private "Report a vulnerability" channel on the repository and mark the report as a Code of Conduct matter. It will be routed to the repository owner rather than posted publicly.

## 3. How to report

**Preferred:** email the private GitHub channel (https://github.com/Alan-su712/PrismQuant/security/advisories/new) with the subject line `CoC report`.

> **Contact policy:** the project has no registered e-mail domain yet. Use the private GitHub advisory channel above; if a domain mailbox is provisioned later it will be added here and in `MAINTAINERS.md` without changing this policy.

**Fallback channels, in order:**

1. A private message to any maintainer listed in `MAINTAINERS.md` who is not involved in the incident.
2. GitHub's private **Report a vulnerability** form on the repository (`Security` tab), clearly labeled `Code of Conduct — private`. This is a private advisory channel; it is not a public issue.
3. If the reporter is comfortable doing so, ask a trusted third party to relay the report.

Please include, as far as you can:

- What happened, and where (URLs, screenshots, message copies).
- When it happened and whether it is ongoing.
- Who was involved (GitHub handles or names).
- Whether there is an immediate safety risk or a threat of retaliation.
- What outcome you are seeking, if you have a preference.
- Whether you want your identity kept from the reported person. We will try to honor this, but an investigation may make anonymity impractical; we will tell you before proceeding if that is the case.

Do not investigate on your own, do not publish the report, and do not confront the reported person. Preservation of evidence is useful; retaliation is not tolerated.

## 4. What happens after a report

| Step | Target time | What happens |
| --- | --- | --- |
| 1. Acknowledgement | **3 business days** | A coordinator confirms receipt, checks for conflicts, and agrees on a safe contact method. |
| 2. Immediate safety measures | **24–48 hours**, if needed | Content may be hidden or locked, a temporary interaction block may be applied, or the reporter may be moved to a private channel. These are precautionary, not findings. |
| 3. Investigation | Up to **10 business days** | The coordinator reviews evidence, speaks separately to the people involved, and consults a second uninvolved maintainer for serious cases. Extensions are communicated to the reporter with a reason. |
| 4. Decision | Within **5 business days** of the investigation closing | The coordinator and a second reviewer agree on findings and sanctions. The reporter and the reported person are notified in writing, with privacy-preserving detail. |
| 5. Appeal | Within **14 days** of the decision | Either party may appeal in writing to an uninvolved maintainer (or the appointed reviewer). The appeal is decided within **10 business days**. The appeal decision is final for the project. |
| 6. Record | After the appeal window | A minimal private record is kept: date, general category, outcome, and any recusal. No unnecessary personal data is retained, and the record is not published. |

Timelines are targets for a volunteer project. If a deadline cannot be met, the coordinator tells the reporter and gives a new estimate. Silence is not an acceptable outcome.

## 5. Possible outcomes

The Contributor Covenant's Community Impact Guidelines above are the baseline. In practice:

- **Correction** — A private written warning, an explanation of the impact, and a request for a genuine apology or correction. Suitable for a first, low-severity incident.
- **Warning** — A written warning with a defined period of no interaction with the people involved (typically **7–30 days**). The person may be asked to avoid specific threads or channels. Violation leads to a longer restriction.
- **Temporary ban** — A ban from project spaces for a defined period (typically **30–180 days**). The person may not interact with the project or the people involved, publicly or privately, during that period. Access to repository, Discussions, and chat is removed.
- **Permanent ban** — Permanent removal from all project spaces and revocation of any contributor access. Used for severe violence or threats, sustained harassment, doxxing, or a pattern of violations after warnings.

Aggravating factors include: a pattern of behavior, targeting a vulnerable person, abuse of a position of power, retaliation, and refusal to stop after being asked. Mitigating factors include: a sincere and specific apology, self-correction, and cooperation with the process. A mental-health crisis or a bad day is context, not a free pass; the priority is the safety of the community.

Interim measures are not sanctions. They are reversible and are reviewed as part of the final decision.

## 6. Confidentiality and retaliation

- Reports are handled on a need-to-know basis. The reporter's identity is shared only when necessary and, where possible, with the reporter's consent.
- The reported person is told enough to respond to the allegations, but not necessarily the reporter's identity.
- Maintainers must not disclose confidential details in public threads, social media, or private gossip.
- **Retaliation is a separate, serious violation.** This includes intimidation, coordinated reporting against the reporter, doxxing, exclusion from project spaces, or threats. Retaliation may result in immediate suspension while the original report is investigated.
- Knowingly false reports made in bad faith may themselves be treated as a conduct violation. A good-faith report that is not upheld is **not** a violation, and no one will be penalized for reporting in good faith.

## 7. Conflicts and appeals

- A coordinator with a conflict (personal, financial, employment, or a close relationship) recuses. The remaining maintainers choose a replacement.
- If the lead is the subject of a report, the appeal goes to an uninvolved maintainer. If no uninvolved maintainer exists, an external reviewer may be appointed with the reporter's consent.
- Appeals are limited to: procedural error, new material evidence, a sanction disproportionate to the findings, or a conflict of interest. An appeal is not a re-run of the whole investigation.
- The appeal decision and its rationale are recorded in the same minimal private record.

## 8. Enforcement contact summary

| Purpose | Channel |
| --- | --- |
| Code of Conduct report | the private GitHub channel (https://github.com/Alan-su712/PrismQuant/security/advisories/new) |
| Backup / conflicted coordinator | Any uninvolved maintainer in [`MAINTAINERS.md`](MAINTAINERS.md) |
| All maintainers conflicted | GitHub private **Report a vulnerability** form, labeled `Code of Conduct — private` |
| Security vulnerability | GitHub private **Report a vulnerability** form; see [`SECURITY.md`](SECURITY.md) |

The project does not provide a 24/7 hotline. If there is an immediate risk to physical safety, contact local emergency services first, then tell the maintainers.

## 9. Review of this guide

This guide is reviewed annually, after any enforcement incident, and whenever `MAINTAINERS.md` changes enough to affect the reporting path. Changes follow the governance amendment process in [`GOVERNANCE.md`](GOVERNANCE.md) §10. Changes that reduce reporter protections require the longer comment period and a two-thirds approval once the project reaches the council stage.

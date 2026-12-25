# Security review: release 0.162.0 (`99df43a2..claude/project-thread-kcg9nb`)

Release 0.162.0 shows a written consent's approval count first, lets each owner choose which texts they get, and adds two public pages: the texting terms (`/texting/`) and the privacy policy (`/privacy/`).

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.161.0 and the paths it calls. The claims reviewer re-checked the 25 claims the change could affect. The stand-in review's logic pass ran beside them, and a further round covered the fixes; the record is `regression/reviews/stand-in/claude-project-thread-kcg9nb.json`. The two folded pull requests (#471 and #473) had four and two rounds of their own before.

**Counts (first round, the three reviewers):** high 0, medium 0, low 5, info 1. The logic pass added 2 mediums (the same faults as BUG-001 and BUG-002) and 5 lows. bandit is clean; pip-audit reports nothing beyond the recorded exception. All 25 claims held.

## Fixed in this release

- **BUG-002 / SEC-001 / EXP-001 / SIR-501 (medium):** when the board declines an automatic payment or lets it expire, only people who may still pay for the home are told, by email and by text. Someone removed from the account is not.
- **BUG-001 / SIR-502 (medium):** an owner whose yearly payment the board did not approve gets the reminder for each month they must pay by hand.
- **SIR-001 / SIR-508 / SIR-509 (low, second round):** the same reminder when an approved yearly payment was never charged in time, and none for the month the next yearly payment takes.
- **EXP-002 (low):** the public privacy policy shows only the sign-in help contact's email, never the letters' contact; a help contact without an email is shown as it is (SIR-510).
- **SIR-503 (low):** the reminder can be set to at most 28 days ahead.
- **SIR-504 (low):** a seller is not reminded of a payment due on or after the day of the sale.
- **SEC-002 / SIR-506 (low):** a STOP reply found while sending a reminder or payment text is in the audit log.
- **SIR-507 (low):** the note about the old number shows while a new one waits for its code, whichever texts are on.

- **SIR-511 (low):** the audit log names a STOP as every text turned off, not only urgent ones.

- **SIR-801 / SIR-901 / SIR-902 (low, round after the first CI run):** My profile keeps its two columns with the Neighbor directory card, and the privacy policy links to Help only for someone who can open it.

## Not a fault

- **SIR-505:** an approval charges the payment method on now, so its owner is the one told.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #475: **SIR-701** (a reminder reads "monthly monthly" when the official name of the charge starts with Monthly), **SIR-601** (an approval that lapsed, then a new yearly month in the same year) and the second half of **SIR-508** (an approved yearly payment held because its total grew): only an optional reminder text is affected.

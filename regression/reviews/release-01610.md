# Security review: release 0.161.0 (`3b661f5f..claude/project-thread-uot5n6`)

Release 0.161.0 corrects a home's account periods, sales recorded ahead and yearly automatic payments, and puts a pay code in the statement emails of homes where no owner has a login.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.160.0 and the paths it calls; the claims reviewer re-checked the 24 claims the change could affect. The stand-in review's logic pass ran beside them, with further rounds on the fixes; its record is `regression/reviews/stand-in/claude-project-thread-uot5n6.json`.

**Counts (first round, the three reviewers):** high 0, medium 3, low 7, info 0. bandit is clean; pip-audit reports nothing beyond the recorded Pillow exception. 23 claims held; CLM-014 holds for the refusal itself, but its "nobody else can act" warning misses a sale recorded ahead (SEC-002).

## Fixed in this release

- **BUG-001 (medium):** a seller is not charged automatically for a special assessment installment due after the sale.
- **BUG-002 / SIR-502 / SIR-551 (medium):** a yearly payment that was returned or declined holds no months once the payer sets up another method, also when the board had approved it.
- **BUG-003 / SIR-506 / SIR-3508 (medium, low):** a sale dated before one already recorded is refused, and buyers never share the account of another sale.
- **SIR-501 (medium, from a fix in this review):** a working pay code opened an error page.
- **SIR-3501 to SIR-3505, SIR-507 (medium, low):** before the first portal charge, emails, statements and their cover letters say from which day to pay online; a code mailed before it lasts from that day.
- **SEC-001, EXP-002, SIR-503 (low):** a pay code stopped by a sign-up stays stopped after a sign-in reset; changing an email address on record ends the codes sent to it; a first address does not.
- **SEC-003 (low):** the seller's statement and payment slips keep the seller's account number until the sale.
- **BUG-004, EXP-001, SIR-505 (low):** sale and failure emails go only to people who still pay, or paid until the sale, and promise only what happens.

## Loosened on purpose (owner, 2026-12-22)

- Changing the number for sign-in codes: the one code to the new number skips the 60-second wait right after the code to the current number was typed back correctly. The hourly and daily limits, the line check, the fresh check and the 24-hour wait on a new number are unchanged (D164 addendum).

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #468: **BUG-005 / SEC-002 / SIR-3506** (older pages that treat a sale recorded ahead as done), **SIR-3507** (a second try after a same-day set-up), **SIR-504** (sign-up letter, welcome letter, slips and Help before the first portal charge), **SIR-508** (two items of #446 moved out). One item of #456 (a solo approval recorded before a refused step) moved out too.

# Security review: release 0.158.0 (`acb5dcf8..claude/project-thread-9ijvx3`)

Release 0.158.0 is the second part of the fixes from the CodeRabbit review of the whole code base: automatic payments, the books, backups and server checks, letters through the print-and-mail service, and security notices while owner sign-ups are open.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.157.0 (`acb5dcf8`) and the paths it calls. The stand-in review ran beside it, with a round on each set of fixes; its record is `regression/reviews/stand-in/claude-project-thread-9ijvx3.json`.

**Counts (first round, all reviewers):** high 0, medium 1, low 14, info 3. bandit and gitleaks are clean; pip-audit reports nothing beyond the recorded Pillow exception. 22 claims checked, all held.

## Fixed in this release

- **BUG-001 (medium):** a co-owner whose earlier contact record was still open kept access after leaving the deed. The record now ends with the ownership, also when a planned end is brought forward.
- **SEC-001 (low):** "your contact details were changed" notices reach owners while sign-ups are open under the message hold.
- **BUG-004 (low):** a statement mailed while a sale is recorded ahead is the full account statement.
- **BUG-006 (part, low):** "under the Declaration's spending limit" passes with a typographic apostrophe.
- **SEC-002, EXP-001, EXP-005 (low, info):** pay codes in emailed statements are switched off (`payments.pay_codes.EMAIL_CODES`) until the owner answers, and the decision entry states the whole trade-off.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #457: **BUG-002, BUG-003, BUG-005, BUG-007, BUG-008, BUG-009**, the rest of **BUG-006**, **EXP-001 to EXP-004, EXP-006**, **SEC-003**, **SIR-534 to SIR-536, 539, 540**, and the capital contribution in months (**SIR-529, 537, 542, 545**, medium), which part 3 fixes on every page together. A fixed contribution is not affected.
- Issue #458: the date a home's account closes when an end of ownership is changed or co-owners end on different dates (**SIR-546** and the last round, medium, older code): it needs its own change.

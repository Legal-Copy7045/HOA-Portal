# Security review: release 0.159.0 (`54de430c..claude/project-thread-3g6ro5`)

Release 0.159.0 is the third part of the fixes from the CodeRabbit review of the whole code base and older follow-ups: pay codes on statements, refund receipts and returned payments, the capital contribution in months, owner setup practice runs, and what the help assistant says and sends.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.158.0 and the paths it calls. The stand-in review ran beside it, with a round on each set of fixes; its record is `regression/reviews/stand-in/claude-project-thread-3g6ro5.json`.

**Counts (first round, the three reviewers):** high 0, medium 1, low 9, info 1. bandit and gitleaks are clean; pip-audit reports nothing beyond the recorded Pillow exception. 16 claims checked, all held; CLM-001's wording now says part of an email may show.

## Fixed in this release

- **BUG-001 (medium):** an online payment moved to another account was booked as cash in the bank and listed as undeposited, while its refund went against Stripe clearing. The moved copy counts as online everywhere.
- **BUG-002 / SIR-951 (low):** a pay page closes when the amount due changed while the page was being made.
- **BUG-003 / SIR-952 (low):** a moved payment's refund receipt opens for the account the refund is on, without the payer's card digits.
- **BUG-004 / SEC-001 / SIR-961 (low):** a board member's own-matter check covers the account a payment was moved to.
- **EXP-001 / SIR-955, SIR-962 (low):** house numbers written in words before a street name, most of a hundred or more included, are removed before a question reaches the AI.
- **SEC-002 / EXP-004 (low, info):** Make my account never shows a short mailbox name whole.
- **SEC-003 (low):** the audit log names whoever printed a pay code.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #462: **EXP-002** (no audit row for pay pages a new start closed), **EXP-003** (`/verify/` in the Cloudflare policy), **SIR-953, SIR-954, SIR-958, SIR-985, SIR-991, SIR-992, SIR-1001 to SIR-1003**.

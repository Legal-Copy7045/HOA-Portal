# Security review: release 0.171.4 (`d44a473d..claude/project-thread-8cji6v`)

Release 0.171.4 changes what owners read about their account: they activate one that exists, they don't sign up or create one. It also ties a press of "Record my decisions" to the list it was made on (#537).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.171.3 as prepared; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-8cji6v.json`. Both parts also had their own reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 0, low 8, info 9 (several reported twice; all are about words). The 23 claims the change touches held. Only `core/decisions_views.py` and `core/fresh_resume.py` change logic. bandit is clean; pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SIR-502 (low):** the sign-in page linked to the activation code page while printed letters are off, when that page does not exist.
- **SIR-503, SEC-002 (low):** forms, the pay-by-code pages and mailed letters promised an activation code or letter that the board may not be able to send. They say "an invitation".
- **SIR-501, SIR-504, SEC-003, SEC-004:** the co-owner message, voting letters and the email box on mailed letters use the same words as the pages.
- **SIR-506, SEC-001 (low):** the board manual said that an owner with a letter chooses a password.
- **SIR-507 to SIR-510, BUG-001, BUG-002:** manual checks, board texts, the co-owner badge and a missing test ID.

## Left for a catch-up (#540)

- **SIR-505 (low):** the pay-by-code pages mention automatic payments while that feature is off. Older than this release.
- **SEC-005, SIR-601, SIR-510 (the rest):** old words in code comments and two catalogue lines.

## Second round (the fixes)

Critical 0, high 0, medium 0, low 2, info 2, about words: the owner manual and the co-owner badge are corrected, the rest is in the list above.

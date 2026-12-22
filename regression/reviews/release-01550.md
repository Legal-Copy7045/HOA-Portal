# Security review: release 0.155.0 (`v0.152.0...claude/project-thread-1sgm06`)

Release 0.155.0 lets owners sign up and set up their payments before the portal takes any money: sign-ups open past the pre-launch message hold (two board members), home sign-up letters through the print-and-mail service, nothing due or charged before the first portal charge day, opening balances loaded from a checked CSV (two board members, own homes left out), and one stop button for every automatic payment.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.155 is a new minor version), scoped to the release diff and the paths it calls, with most attention on money and payments. The stand-in design and logic passes ran beside it; their record is `regression/reviews/stand-in/claude-project-thread-1sgm06.json`.

**Counts:** high 0, medium 1 (BUG-001, the same as stand-in SIR-503: the paused-autopay owner line promised nothing was needed; fixed by a truthful line, charging missed months on resume is catch-up #440), low 6, info 3. 51 of 52 claims held; CLM-006 failed on SEC-001 (the pause-all fresh check missing from the registry), fixed. bandit is clean; pip-audit reports Pillow CVE-2026-137940 with no fixed version (ImageMath is not used).

## Fixed in the release

- BUG-001 / SIR-503: My account's paused line says a payment due while paused is charged on resume only within a week of its due day.
- SEC-001: `payments.autopay_pause:pause` is in `core.fresh_mfa.REGISTRY`.
- Stand-in SIR-801: the first month the portal collects is named, so a first charge day after the due day can't be paid twice; SIR-501 guard classifications; SIR-502 a closed as-of month is refused in the dry run and at send; SIR-505 to SIR-509 lows.

## Catch-up (pre-production rule: edge cases, not blocking)

- #440 (catch-up, security): SIR-504, the rest of SIR-503 (charge missed months on resume), BUG-002 to BUG-005, EXP-001 (two-person pin for opening sign-ups, owner's call), EXP-002, SEC-002.

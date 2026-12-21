# Security review: release 0.150.0 (`v0.149.0...claude/project-thread-zjuht8`)

Release 0.150.0 folds the formal release notes, a scoping reason for the pay-code login check, Helper insights' unanswered-first section with Answer it and the helper welcome card changes, and the sign-in follow-up (Other sign-in options, neutral code page, no email to unknown addresses, passwordless owner sign-up, password on My profile with a complexity rule).

The review ran on 2026-12-21. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.150 is a new minor version), scoped to `git diff v0.149.0..HEAD` and the paths it calls. The stand-in review (five rounds, two passes each) ran before it; its record is `regression/reviews/stand-in/claude-project-thread-zjuht8.json`.

**Counts:** high 0, medium 0, low 2 (one shared by two reviewers), info 1. All 52 claims held. bandit and pip-audit are clean; the privacy guard found nothing.

## Catch-up (pre-production rule: edge cases, not blocking)

- **EXP-001 / BUG-001 (low):** with no email to unknown addresses, a known address still sends its sign-in code or reset inside the request, so it answers slower and is the only one that fails while the mail relay is down: timing tells which addresses have a login. Fix: send both from the worker (or make both paths do the same work). Issue #407.
- **BUG-002 (low):** Answer it saves the first 12 other wordings, so a group with more comes back after it is answered. Same as stand-in SIR-504, issue #378.
- **SEC-001 (info):** the comment above the password validators still says "length over composition". Issue #407.

# Security review: release 0.210.0 (`v0.209.0...claude/project-thread-anvupi`)

The manuals, help topics, how-tos and switch descriptions match today's portal, three how-tos are new, and the helper and the help search find the right how-to more often. No migration, new page, setting or outside service, and no change to who may do what.

The review ran on 2026-12-27 (UTC), scoped to this release's own changes. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`. It followed two rounds of the independent review of the pull request.

**Counts:** critical 0, high 0, medium 0; every other finding is low or for information. bandit is clean; pip-audit is clean with the one advisory already accepted.

## Fixed in 0.210.0

- **BUG-001, SEC-001 (low):** the lost-phone guide always has the lost device's passkey removed.
- **BUG-002 (low):** "log in" is read as signing in only where it means that; a payment to log is not.
- **BUG-003 to BUG-005, SEC-002 to SEC-006, EXP-002 (low and info):** the manuals and the sign-in help pages follow today's rules: a sign-in reset, a disposal and an integrity run under the Approval rules, no retired late fee setting, and a Lot map that leaves out owners who hide their details.
- **BUG-006 (info):** the monthly charge step says late fees have a step of their own.
- **EXP-001 (low):** the surname Parks is taken out of a question again before it goes to the AI.

## Left for a catch-up release

- Nothing. The helper's answers were not tried against the real AI service, only the search that chooses the how-to.

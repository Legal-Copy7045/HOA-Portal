# Security review: release 0.99.0 (`v0.98.0...claude/project-thread-i8q3e0`)

Release 0.99.0 is a small cleanup release the owner approved on 2026-12-12 ("do that"): autopay after a late bank failure (0.96.0 BUG-002), audit pages that tell people apart (0.93.0 EXP-001, 0.96.0 BUG-003), the 0.98.0 review's info notes, and a (1) on System status when a release is ready to install (owner's ask).

The review ran on 2026-12-12. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.99 is a new minor version).

**Counts:** high 0, medium 1, low 2, info 3. All 52 claims held. bandit, pip-audit, gitleaks and the privacy guard are clean. No new URL, no migration.

## Fixed in 0.99.0

- **BUG-001 (medium):** a late autopay charge that is hard-declined pauses autopay, but the same run then charged the new month on the paused card. Fix: the state is read again after a late charge, as after the annual charge. Test `test_a_late_charge_that_is_declined_stops_the_same_runs_next_charge`.
- **BUG-002 / EXP-003 (low / info):** any failed one-time bank payment, even one for a fine, could start the late charge. Fix: only a payment for that month's own charges, or a typed amount with none chosen, counts. Test `test_a_failed_payment_chosen_for_another_charge_starts_nothing`.
- **EXP-001 (low):** the shared helpers `core.delayed.name` and `core.credentials._name` had moved to `audit_name`, so the Inbox, board packets and board notices would have shown emails beside shared names. Fix: they keep the plain name; only the listed audit pages use `audit_name`.
- **EXP-002 (info):** the comment above Sysadmin activity's Who list still said "never the login's email". Fixed.

## Accepted (owner's ask for audit pages, recorded in docs/decisions.md)

- **EXP-002 / SEC-001 (info):** the auditor (Sysadmin activity and its CSV) and sysadmins (a server task's decisions) can see a board member's login email when two logins share a name.

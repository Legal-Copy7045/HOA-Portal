# Security review: release 0.111.0 (`origin/main (0.109.0)..claude/project-thread-ohzcya`)

Release 0.111.0 (owner 2026-12-15): the budget's reserve contribution due to the reserve and held in operating until the sweep (D-RESERVE-DUE), the sweep restated at any time and the target revised at once, the November sweep on the base calendar, the sweep's working as a table on the agenda item. Three independent read-only reviewers (bugs, claims, exposure) on the release diff from `run.py brief` (full audit: a new minor version). Findings JSON: `regression/out/findings/release-01110-*.json`.

**Counts:** high 0, medium 2, low 7, info 3. 52 of 52 claims held. bandit 0 issues, pip-audit clean.

## Fixed in 0.111.0

- **BUG-001 (medium):** any transfer into a reserve account (even between two reserve accounts) settled what operating owes. Only a sweep's matched transfer or a reserve-side transfer with an operating transfer out of the same amount within 5 days settles it (`reserve_due._from_operating`). Test `test_a_transfer_that_did_not_leave_operating_pays_nothing`.
- **BUG-002 (medium):** the sweep kept the reserve's money back to hold operating's minimum. What is due moves first (up to the room under the target); the minimum is tested on operating's own money. Test `test_what_is_due_moves_before_the_operating_minimum`.
- **BUG-003 (low):** the Reserve page's "earlier years" row did not add up; it now shows what was due at the start of the year, and start + recorded - paid - released = owed. Test `test_the_year_reads_start_plus_recorded_less_paid`.
- **BUG-004 (low):** settle and release take the books' lock and re-read what is owed inside it.
- **BUG-006 (low):** adoption works the sweep out again on today's money; transfer, credit and release may not exceed it.
- **EXP-001 (low):** the new scoping bypasses have their reasons in `core/scoping_allowlist.yaml`.
- **EXP-002 (low):** only a later sweep of the same fiscal year still before the board (not failed, lapsed, withdrawn or noted) supersedes an earlier one.
- **SEC-001 (info):** the release's audit row names the board member who recorded the adoption.
- Claims note: the reserve due is recorded only while the reserves feature is on.

## Accepted / queued

- **BUG-005 (low):** a transfer made when nothing was owed stays unused until later months are recorded, then pays them (a payment ahead); the unused part of a partly used transfer is not carried. Queued for the next release.
- **BUG-007 (info):** the month-close check shows today's operating shortfall, not the month end's.
- **EXP-003 (info):** everything else held (permissions, CSRF, append-only, audit metadata).

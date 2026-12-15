# Security review: release 0.109.0 (`v0.108.0..claude/project-thread-1czwha`)

Release 0.109.0 (owner 2026-12-14): November sweep and owner credit (D-NOVEMBER), the Activity log with background jobs (D-ACTIVITY), Sends and deliveries reconciled with the relays and the print service (D-SENDS), the sale day split at the moment the transfer was recorded (EXP-002 of 0.107), project standard 1.6.4. Three independent read-only reviewers (bugs, claims, exposure) on the release diff from `run.py brief` (full audit: a new minor version). Findings JSON: `regression/out/findings/release-01090-*.json`.

**Counts:** high 0, medium 4 (3 distinct: BUG-003, SEC-001 and EXP-001 are one), low 9, info 1. 51 of 52 claims held (CLM-016 failed, same as BUG-003). bandit 0 issues, pip-audit clean.

## Fixed in 0.109.0

- **BUG-003 / SEC-001 / EXP-001 (medium), EXP-002 (low):** the Activity log showed who voted and the details on a matter the viewer is recused from, and the details of records they may not read. Such rows keep their time and action only ("A matter you are recused from or may not read"), on the page and in the CSV (`audit/views._withhold`). Test `test_a_recused_board_member_sees_only_that_something_happened`.
- **BUG-001 (medium):** the November sweep could be proposed again after adoption; it now runs once a year. Test `test_the_sweep_runs_once_a_year`.
- **BUG-002 (medium):** adoption re-checks the sweep and the owner credit together against the operating money above the minimum. Test `test_a_credit_only_sweep_is_checked_again_at_adoption`.
- **EXP-005 (low):** Sends masks sends about a matter the viewer is recused from. Test `test_sends_about_a_matter_you_are_recused_from_are_masked`.
- **BUG-004 (low):** a plain SMTP batch that stopped part-way reads "Not known", never "refused". Test `test_a_plain_smtp_batch_that_stopped_part_way_is_not_called_refused`.
- **BUG-005 / EXP-003 / EXP-004 (low):** one split per sale day (the buyer's recorded moment), also for the buyer's contacts. Test `test_the_buyers_contact_splits_the_sale_day_where_the_buyer_does`.
- **BUG-006 (low):** a target ended at 0 says the sweep is off. Test `test_a_zero_target_says_the_sweep_is_off`.
- **BUG-007 (low):** scheduled jobs are told from by-hand runs by the scheduler's own record; missed nightly summaries are caught up. Test `test_missed_nights_are_caught_up`.

## Accepted

- **EXP-006 (info):** the auditor reads executive-session events: the auditor reads the whole record by role; records the auditor may not read are withheld by the BUG-003 fix.

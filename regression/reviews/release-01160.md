# Security review: release 0.116.0 (`v0.115.0..claude/project-thread-hzz5rr`)

Release 0.116.0 (owner 2026-12-15, D-LETTER-SKIP): the board may mark a year's Annual Board Letter as not being sent, with a reason. Three independent read-only reviewers (bugs, claims scoped to the change, exposure) on the diff against main 0.115.0.

**Counts:** high 0, medium 0, low 2, info 1. Claims: all held (52 portal claims, the D-LETTER-SKIP decision and the CHANGELOG entry).

## Fixed in 0.116.0

- **BUG-001 (low):** a skip and a sign-off (or Send for approval, Approve) could pass each other. Each step now checks the skip again under the letter's row lock (`_hold`), and `skip_year` locks the same row. Test `test_a_skip_that_lands_mid_step_stops_the_step`.
- **BUG-002 (low):** an AI draft already running could overwrite a letter skipped meanwhile. The draft is saved only after the same check under the lock. Same test.
- **BUG-003 (info):** a skipped letter's page still showed the stage strip's next step; it now shows "Not sending this year" and no stage strip. Test `test_a_skipped_letter_page_names_no_next_step`.

- **Aikido (low, PR 175):** the facts, text, approval, Compute again and signer steps had the same race. Every save now goes through `_touch`, which takes the row lock and checks the skip again. Test `test_every_step_that_saves_rechecks_the_skip`.
- **Aikido (low, PR 175):** starting a year could race with skipping it. `start` now takes the year's lock and checks the skip again before creating the letter. Test `test_a_skip_recorded_while_the_facts_are_computed_stops_the_start`.

## Exposure

No findings: the new POSTs are board only (`letter.manage`) with CSRF; the reason is shown only on board pages, never in audit metadata, email or logs, and is masked in the test-box copy.

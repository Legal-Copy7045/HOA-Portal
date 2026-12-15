# Security review: release 0.115.0 (`v0.112.0..claude/project-thread-sddg53`)

Release 0.115.0 (owner 2026-12-15, D-PROPOSE-AMOUNT): the budget proposes the monthly assessment (with the homes expected to pay), one reserve contribution line, and the homeowners' amount changes only by a board resolution adopting or restating a budget; restating opens the line editor with months that have begun locked as budgeted. Three independent read-only reviewers (bugs in two rounds, claims as a full audit, exposure). bandit: 0 issues; pip-audit: no known vulnerabilities.

**Counts:** high 0, medium 4, low 13, info 5.

## Fixed in 0.115.0

- **BUG-001 (medium):** migration 0077 records each draft's drafted amount as its proposed amount (`propose_drafted_amounts`). Test `test_the_migration_keeps_each_drafts_drafted_amount`.
- **BUG-002 (medium):** `adopt_budget` records the amount the draft was modeled on, so a kept amount off the rounding step is scheduled exactly. Test `test_adopting_a_kept_amount_off_the_rounding_step_schedules_nothing`.
- **BUG-101 (medium):** a restated amount replaces any later amount scheduled in the budget's year (`schedule_from_restatement`). Test `test_a_restated_amount_replaces_a_later_one_in_the_year`.
- **BUG-102 (medium):** test updated (a system step sets the scene).
- **BUG-003 (low):** a first amount is not held; while only held amounts exist a new one is a change. Test `test_a_first_amount_is_not_held_and_a_held_one_still_counts`.
- **BUG-004 (low):** `held()` lists only months still to come. Test `test_a_held_change_lapses_once_its_month_begins`.
- **BUG-005 (low):** whole-part match in `_resolution_citation`. Test `test_a_typed_reference_is_kept_beside_a_similar_one`.
- **BUG-007 (low):** a blank proposal resets the old keep box. Test `test_a_blank_proposal_means_todays_amount_again`.
- **BUG-008 (info):** the motion says "or the month after adoption if later".
- **BUG-103 (low):** the restate link looks in this and last year's fiscal years. Test `test_the_restate_link_finds_a_fiscal_year_named_for_last_year`.
- **BUG-104 (low):** in setup (nothing in effect, nothing from a budget) the first amount can be corrected (`dues.in_setup`). Test `test_a_first_amount_can_be_corrected_before_it_starts`.
- **BUG-105 (low):** a blank amount keeps today's amount; the reserve contribution takes up changed costs (`_rebalance_reserve`). Test `test_a_restatement_that_raises_the_costs_keeps_the_amount`.
- **BUG-106 (low):** giving the amount and an assessment income together is refused. Test `test_giving_the_amount_and_an_assessment_income_is_refused`.
- **EXP-002 (low):** audit metadata `resolution_id` / `resolution_ref` on scheduled and cancelled amounts. Test `test_the_audit_log_names_the_resolution`.
- **SEC-001 (low):** the owner's name removed from this release's new decision text (older mentions left as they were).

## Superseded

- **BUG-006 / EXP-001 (low):** a typed resolution reference no longer changes anything: the amount changes only by adopting or restating a budget (owner 2026-12-15).

## Not a finding

- **SEC-002 (info):** `set_proposed_amount` already refuses while the draft is with the board (`_draft` calls `refuse_while_with_the_board`).
- **EXP-003, EXP-004 (info):** no issue.

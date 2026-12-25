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

## Old owners' charges (folded in from PR 173; reviewed as release-01170)

# Security review: release 0.117.0 D-OWN-ERA (`v0.112.0..claude/project-thread-99vwal`, before the main merge)

Two independent read-only reviewers (bugs; security and exposure) on the change. **Counts:** high 0, medium 4, info 3.

## Fixed

- **BUG-001 (medium):** a move to no account from a closed month was dated today and `LedgerEntry.save` put it back on the current account. Move copies to no account now keep no account (`_no_account`). Test `test_a_closed_months_charge_moves_to_no_account_and_comes_back_on_a_date_fix`.
- **BUG-002 (medium):** `before_opening` moved entries the board had placed by hand, including payments. Now it moves only charges that the old rule placed: no account covered the date, and the entry went to the next account to open. Test `test_a_payment_the_board_put_on_the_buyers_account_stays`.
- **BUG-003 (low):** after a date correction, a no-account copy from a closed month never came back. Placement now reads the original's date. Same test as BUG-001.
- **EXP-002 (info):** the owner preview of a home with no account listed no-account money. It now shows nothing. Test `test_the_owner_preview_of_a_home_with_no_account_shows_no_money`.
- **EXP-003 / BUG-004 (info):** dead date clause removed from `payment_receipt`.

## For the owner

- **EXP-001 (medium):** a buyer entered with Add ownership, instead of Transfer to new owner, joins the seller's account. Under the household rule they then see, and are quoted, the seller's money. Asked the owner.

## Auto-pay cost cards (folded in from PR 171; reviewed in the combined release)

One reviewer on `git diff $(merge-base) 4f6f4c36`: 0 high, 1 medium, 3 low, 2 info. No cross-account exposure, CSRF or form-method problems; the payment provider is no longer named on payer pages.

- PAY-001 (medium, accepted by the owner's call): every new one-time bank payment saves the bank (hidden `save_bank=1`, no tick, no text; owner 2026-12-15). The standing debit authorization is the payment provider's mandate shown on its hosted page; later debits still need the confirm step with its authorization tick; the payer is told after paying (return page, email) and can Remove it. Raised with the owner in the release summary.
- PAY-002 (low, fixed): the customer-setup error no longer says "Pay without saving"; it says try again later or pay by card.
- PAY-003 (low, fixed): the return page no longer points at a "Save this bank" box.
- PAY-004 (low, queued): a page opened before a D58 lock or another payer's save is refused (the rules hold); the message now says to reload the page.
- PAY-005 (info, fixed): `START_FAILED` used instead of a copied string.

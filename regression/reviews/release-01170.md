# Security review: release 0.117.0 D-OWN-ERA (`v0.112.0..claude/project-thread-99vwal`, before the main merge)

Two independent read-only reviewers (bugs; security and exposure) on the change. **Counts:** high 0, medium 4, info 3.

## Fixed

- **BUG-001 (medium):** a move to no account from a closed month was dated today and `LedgerEntry.save` put it back on the current account. Move copies to no account now keep no account (`_no_account`). Test `test_a_closed_months_charge_moves_to_no_account_and_comes_back_on_a_date_fix`.
- **BUG-002 (medium):** `before_opening` moved entries the board had placed by hand, including payments. Now it moves only charges that the old rule placed: no account covered the date, and the entry went to the next account to open. Test `test_a_payment_the_board_put_on_the_buyers_account_stays`.
- **BUG-003 (low):** after a date correction, a no-account copy from a closed month never came back. Placement now reads the original's date. Same test as BUG-001.
- **EXP-002 (info):** the owner preview of a home with no account listed no-account money. It now shows nothing. Test `test_the_owner_preview_of_a_home_with_no_account_shows_no_money`.
- **EXP-003 / BUG-004 (info):** dead date clause removed from `payment_receipt`.

## For the owner

- **EXP-001 (medium):** a buyer entered with Add ownership, instead of Transfer to new owner, joins the seller's account. Under the household rule they then see, and are quoted, the seller's money. Asked Steve.

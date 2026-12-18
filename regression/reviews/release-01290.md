# Security review: release 0.129.0 (`v0.128.0..claude/project-thread-7r9gxw`)

Release 0.129.0 (owner 2026-12-17): Fees and fines (D-FEES, folded PR 191): the schedule page, each owner fee booked to its own income account (returned check fee 4120, the new optional check payment fee 4130 with append-only `CheckFee`, the 0.128.0 paper statement fee 4920 through `PaperMailFee.entry`), a budget income source per fee, ledger migrations 0080-0082. A ledger and fee change, so the diff-scoped review is required. One fresh, read-only reviewer that had not written the code covered bugs, security claims and exposure over the release diff (41 files). bandit (-ll) on the changed modules clean.

**Counts:** high 0, medium 2 (fixed), low 4 (3 fixed, 1 docs fixed), info 2.

## Findings

- BUG-001 (medium, fixed): with months closed, migrations 0080/0082 record a mapping change from 4910, and the budget comparison added that old account to the returned check and paper fee income sources, so such a budget line took every charge-back in 4910 and Other income came out too low. `closed_figures.earlier_accounts` now leaves out an old account another key still posts to. Test `test_a_fee_line_never_reads_the_charge_backs_of_closed_months`.
- BUG-002 (medium, fixed): the fee lookups matched only first entries, so a fee or payment moved to another account by a backdated sale or a reassignment (`moved_from` copies) lost its own account and a returned check on the copied payment left its check fee. `ledger.services.with_moved_copies` / `first_of` / `live_copy` follow the moves for all three fees. Test `test_a_moved_check_fee_stays_on_its_own_account_and_goes_back_with_its_check`.
- BUG-003 (low, fixed): reversing a check payment entered in error left its check fee. `reverse_entry` on a payment now takes its fee back in the same transaction. Test `test_reversing_a_check_payment_takes_its_fee_back`.
- BUG-004 (low, fixed): the check fee posted outside the payment's transaction. `record_payment` saves the payment, its audit event and its fee together. Test `test_a_check_fee_that_cannot_post_leaves_no_payment`.
- SEC-001 (low, fixed): a fee from a month closed before its account moved, taken back later, booked its reversal to the new account. A fee's reversal now uses the account mapping of the fee's own date. Test `test_reversing_a_fee_from_a_closed_month_books_to_its_old_account`.
- SEC-002 (info, fixed): the owner manual and D-FEES lists said "Since 0.126" and left out the check payment and paper statement fees; corrected.
- BUG-005 (info, queued for the owner): a check fee posts to the payment's account, so a seller's settlement check recorded on a closed former-owner account adds a small fee there. Whether settlement checks carry the fee is the owner's call; queued in the roadmap.
- Exposure: none. `/fees/` needs sign-in and `budget.view_owner`, shows association-wide data only, booking details need `finance.view`, setting links `community.manage_rules`; listed in `test_url_matrix.py`. The check fee is charged only for check payments a person records (never SYSTEM/imports), only with the rule, its citation and checks accepted, once per payment; own matters are refused before it; `CheckFee` is append-only with its trigger; audit events carry ids and amounts only.

## Aikido (PR 210)

Round 1, six mediums, all fixed in one push:
- The paper statement fee showed as charged (and on certificate item 3) before its first day; now only from that day, with "It starts on ..." (`fee_schedule._paper_fee`).
- Help (Paying, Switching to the portal) and My items' pay-by-check note did not name the check fee; they now add `check_fee_words()`.
- The returned check fee, mailing costs and collection costs showed as charged without a citation, which their posting services refuse; the schedule now requires the citation too and says why not.
- The card surcharge showed as charged while the credit card cost is zero, when checkout adds none; it now follows `surcharge_applies()`.
- A budget prepared from a historic budget put every fee account into Other income; `budget_prep._income_source` now maps each fee's own account to its source.
- Moving a check payment to another account (`reassign_entry`) left its fee on the old account; the fee now moves with it (`_move_check_fee`).

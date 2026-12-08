# Handback: B084 area, bank and payments

Branch `claude/b084-area-bank-payments` (from `claude/b083-persona-suite` at 4f12db9).

## What was walked

New file `regression/scenarios/test_area_bank_payments.py`: **230 scenarios** (229 pass, 1 strict
xfail), under 29 new `FUNCTIONS` entries in `matrix.py` (block "B084 area: bank and payments").
All 14 area files are mapped and removed from `baseline_b083` (88 to 74 lines). `BASELINE_MAX`
is still 88; the integrator can lower it once every area branch has merged.

| Catalogue file | Functions | What the personas do |
|---|---|---|
| dues_schedule_055 | dues.schedule_typed, dues.schedule_cancel, dues.schedule_budget, dues.upcoming_installments | Each board member types a new monthly amount, which starts next month (or this month if chosen; a past month is refused). Every other login is refused. Another board member cancels it through the page (append-only, audited, can't cancel twice; 404 for an unknown change; a started change can't be canceled). Adopting next year's budget schedules the per-home amount from January, and the notice and Upcoming charges show it. The manager, auditor and owners can't adopt. Special assessment installments appear on owners' own homes. |
| capital_contribution_055 | capital_contribution.charge, .exemption, .seller_credit | The buyer is charged $500.00 in integer cents, and the seller is not. Collected at closing needs a check number; a bank account number is refused. An exemption waits for a second board member (My items for the others only; the recorder is refused) and is approved through the page. A decline charges the buyer, and the records are append-only. A director can't decide on their own sale. Staff read without buttons; owners, the buyer, the tenant and the sysadmin get 404/403. The seller's credit and refund link show on the home page for the board and the manager only. |
| finance_overview | finance.overview | Cards by permission for the board, manager and auditor; every other login is refused; no home address on the page. |
| bank_position_053 | finance.bank_tiles | Feed balance and source, last four only, never the external id. Links by role: connect for the board, import for the manager, none for the auditor. A committed statement is the reserve figure, and the page writes nothing. |
| one_money_055 | finance.one_money | Before the books start, the board overview, owners' Budget and money and the reserve plan read the same typed $42,000.00, labelled. Reconcile: finance can read it, the auditor's POST is refused, nothing is recorded, and owners, the tenant and the sysadmin are refused. The resale certificate PDF shows the labelled figure and items 1-13, and no other home. |
| finance_quickfix_055 | finance.quickfix_owner_words, _home_account, _deposits, _tax_card | My account says "Charge" and breaks the amount due into $775.00 = $750.00 assessments + $25.00, for the arrears owner only. Home account: one Record payments control and the Balance column; the auditor has no control; owners are refused. Deposits start unticked and nothing ticked records nothing; Accounting is refused off the finance side. The tax card never shows a passed due date. |
| bankfeeds | bank_feed.pages, .statement_import, .reversal, .matching, .simplefin | Bank feed page actions by role. OFX import through the pages (preview, then commit once, a duplicate file adds nothing; audit has no descriptions or account digits); a file for another account is refused. The manager asks and a board member reverses (lines voided and kept, can't reverse twice, reason not in audit, DB append-only); owners, the auditor and the sysadmin can't ask or reverse. A $40 deposit is matched only by its reference, and its date doesn't move. SimpleFIN uses the unit tests' FakeBridge: a board member links an account through the page, the manager syncs, lines are stored once with exact cents, and the Access URL never appears in a page or audit. Only the board links. |
| bank_connections_055 | bank_feed.connections | The sysadmin adds a connection through Keys and connections; it's audited and every board member is emailed. The board, manager, auditor and owners can't add or remove one. |
| auto_match_checks_062 | bank_feed.auto_match_checks | A reserve transfer is never auto-matched to a same-amount check. The treasurer or manager codes both sides; the check matches once a line carries its number. Owners, the auditor and the sysadmin can't code lines. |
| bank_payments_owner_053 | payments.bank_processing | A joint-home bank payment that is still processing shows to joint_a, joint_b, authorized and view_only, never to another owner, the tenant or the former owner. The pay-form note shows to payers only. A failure before clearing sends one email to the payer only ("didn't go through", $100.00, "nothing was taken", the pay link; audit ids and codes only). A return sends one email to the payer (the authorized contact). |
| pay_panel_077 | payments.pay_panel | "Autopay: Monthly" (green) for the autopay owner and "Autopay: Off" (red) for the others; none for the tenant. The dashboard card says Pay now for the arrears owner and "Your credit covers it." with My account for the credit owner, and shows one's own home only. |
| processing_costs_b076 | payments.processing_costs | Each board member sets a cost (stored in basis points, audited by name; bad input records nothing). The manager, auditor, sysadmin and owners are refused. With costs shown, the payers see "HOA costs" under each button and exactly one Cheapest badge, on the bank card. Another owner, the board and the manager see no cards for that home. |
| saved_bank_076 | payments.saved_bank | joint_a saves a bank (event, audit, email), sees "Pay $X from CHASE", confirms the debit authorization, then pays off-session with the idempotency key; it shows as processing, then paid, and the balance reaches 0. joint_b and authorized only see "saved by another payer" and may remove it. view_only, another owner and the tenant can't pay or remove. A sale ends it, and the buyer is never offered it. |
| stripe_difference_close_070 | payments.stripe_differences | The manager or treasurer proposes through the page, the proposer (or the manager) can't confirm, and the president confirms. It's listed as closed with the reason, and the reason isn't in audit. The auditor, sysadmin and owners can't propose or confirm. A board member can't propose, confirm or see the item for a payment on their own home. |

## Bugs

- **Fixed:** none. Nothing found needed a small, safe product change.
- **xfail (strict), not fixed:**
  `test_a_transfer_recorded_by_the_system_records_the_contribution`. With a capital contribution
  rule set, a transfer recorded by `SYSTEM` (the demo seeding in `community/demo/oak_creek.py`
  and the persona world record transfers this way) raises
  `ValueError: Cannot assign "SYSTEM": "CapitalContribution.recorded_by" must be a "User"
  instance`. `record_on_transfer` already maps `SYSTEM` to `None` for the ledger lines and the
  audit row, but `recorded_by` is a non-null foreign key. The fix needs a migration (make it
  nullable) or a rule that only people record sales, so it's left for the owner. People who
  record sales through the pages aren't affected.

## Not walked, and why

- Month close "Post all late fees" (finance_quickfix_055): needs the books' month-close fixture
  (`ledger/tests/test_books.py`). The unit test covers who sees the button.
- PDF statements read by Gemini, CSV/Excel column mapping, date-format ambiguity and closed-month
  import refusal (bankfeeds): parser and preview logic with no role difference beyond the
  import permission, which is walked. Covered by the unit tests.
- Stripe financial account provider internals, the migration of an existing SimpleFIN setup and
  the per-connection key entry under the two-person and pin rules (bank_connections_055): key
  entry is Keys and connections' own two-person flow; the unit tests and `regression/manual.yaml`
  cover them.
- The setup-mode "approved alone" paths (capital contribution, Stripe differences) and the
  test-data reset auto-close: the persona world isn't in initial setup mode. Unit tests cover
  them.
- Budget restatements, the System status provider-history strip, and phone-layout and CSS items:
  no persona difference, or layout only.

## Notes for the integrator

- This branch still needs `git fetch origin claude/b083-persona-suite && git merge FETCH_HEAD`
  before handback (see the run log below). Resolve conflicts in `matrix.py` and
  `catalogue_map.yaml` by keeping both sides.
- The scenarios reuse the unit tests' fakes (`payments/tests/fake_stripe.FakeStripe`, the
  fictional test-mode key in `payments/tests/test_stripe.KEY`, and
  `ledger/tests/test_simplefin.FakeBridge`). No network, no real keys and no real bank numbers;
  all account numbers are fictional.
- Proposed IDs are in `HANDBACK_area_bank_payments_ids.yaml` (SCN-923 to SCN-1152). Other area
  builders number from the same point, so renumber on merge.

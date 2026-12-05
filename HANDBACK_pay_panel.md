# Hand-back: pay_panel (Monday list items 7 and 8)

Branch: `claude/b077-pay-panel` (from origin/main at v0.76.1). Last commit: see `git log -1` on the branch.

## What was built

**7a. Saved bank first, others behind "Choose other payment methods".** When the signed-in payer may pay from the account's saved bank (`saved_bank.for_payer(...)["usable"]`), the One-time payment's choices show the saved-bank card alone, then a `<details>` "Choose other payment methods" (closed, no JavaScript needed) holding the new bank account, debit card and credit card cards, Cheapest first. `payments/hub.py` `_pay_options` now also returns `saved_card` and `other_cards`. The Stripe-page card moved to `templates/payments/_pay_card.html` (same markup, so existing tests still parse it). With no usable saved bank, every card shows as before.

**7b. The "Saved bank: ... (saved by you for one-time payments)" line is gone.** "Remove saved bank" is now inside the saved-bank card. Forms can't nest, so there is one remove form (still `data-confirm`, same text) and the card's button points at it with `form=`. The payer can also remove it on the amount step, before the cards appear, through a short line "Saved bank: <bank> ••1234, offered on the next step. Remove saved bank". Without that line there would be no way to remove the bank when nothing is due. Another payer of the home who can't use the bank keeps the short line "(saved by another payer of this home; only they can pay from it). Remove", as D-SAVED-BANK requires. The rare case of your own saved bank that can't be used now (for example a test/live mode mismatch) keeps that line too.

**7c. Autopay chips.** My account's line now reads "Autopay: Monthly" or "Autopay: Yearly" (green, tone-success) or "Autopay: Off" (red, tone-danger), with the words in the chip, not color alone. The panel's own chips (inside Monthly or Annual auto-pay, and the switch offer) say the same. The status line no longer repeats "Automatic payments: on, …"; after the chip it reads "Paying monthly from your card ending in 4242, next on Jan 5: …". The option buttons ("Monthly auto-pay: on (change or stop)") are unchanged, since the owner said "the rest is fine".

**8. Dashboard button.** On the homeowner balance card, when nothing is owed now, the card shows "Pay now" only if the next payment is not covered by the account's credit. If the credit covers it, or nothing is upcoming, it shows "My account" (link to My account). "You owe" keeps its single Pay now route. The account button's label for payers changed from "See my account" to "My account"; view-only contacts still see "See the account". Money stays in integer cents throughout; coverage uses the existing `UpcomingCharge.covered_by_credit`.

Docs: one paragraph appended to `docs/claude/finance.md` (saved bank line). CSS: summary and 44 px tap targets for the Remove links (`static/css/site.css`).

## Owner choices made (most conservative)

- **Retry warning:** while autopay is on but its last payment failed and a retry is scheduled, the chip reads "Autopay: Monthly" or "Autopay: Yearly" in amber, not green, because the line says the payment didn't go through.
- **Paused and being set up:** paused reads "Autopay: Paused" and set-up-in-progress reads "Autopay: Being set up", both amber. The owner named only Monthly, Yearly and Off.
- **Remove on the amount step:** a one-line "Saved bank … Remove saved bank" stays on the amount step, before the cards, so removal never depends on something being due.
- **Pay now with autopay on:** the dashboard rule follows the owner's words literally. With nothing owed, Pay now shows whenever the next payment isn't covered by credit, even if autopay will pay it.
- **Start date:** the roadmap says to start none of the Monday items before Monday 10:00 ET. The coordinator dispatched this part on Saturday 2026-12-05, so I went ahead.

## New lines for regression/ids/unit.yaml (integrator numbers them)

UNIT-?????: "payments/tests/test_pay_panel_077.py::test_a_usable_saved_bank_is_shown_alone_with_the_others_behind_a_disclosure"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_without_a_saved_bank_every_card_is_shown_as_before"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_hub_splits_the_saved_card_from_the_others"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_the_saved_by_you_line_is_gone_and_remove_is_in_the_card"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_remove_from_the_card_removes_it"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_the_amount_step_names_the_saved_bank_with_remove"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_another_payer_keeps_a_short_line_with_remove_and_no_pay_card"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_another_owner_never_sees_the_saved_bank_or_its_remove_form"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_a_view_only_contact_sees_no_payment_panel_or_remove"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_autopay_off_reads_off_in_red_as_text"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_autopay_monthly_and_yearly_read_their_schedule_in_green"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_the_autopay_line_is_the_same_for_every_contact_and_never_another_homes"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_dashboard_pay_now_while_the_credit_does_not_cover_the_next_payment"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_dashboard_my_account_when_the_credit_covers_the_next_payment"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_dashboard_pay_now_when_something_is_due"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_dashboard_balance_is_only_ones_own"
UNIT-?????: "payments/tests/test_pay_panel_077.py::test_owner_balances_buttons_by_coverage"

## regression/manual.yaml entries

```yaml
- key: saved bank card alone with Choose other payment methods desktop and phone
  check: "An owner with a saved bank opens Make a one-time payment and continues: only the saved-bank card shows ('Pay $X from <bank> ••1234') with 'Remove saved bank' inside it; 'Choose other payment methods' opens the bank account, debit card and credit card cards below it, one per row, no sideways scrolling at 390 px; it works with scripts off; Remove asks to confirm first and then the bank is gone; there is no separate 'Saved bank: … (saved by you …)' line; a second payer of the home sees a short line with Remove and all cards (0.77.0)."
  steps: "POC test mode with fictional data; save a bank on a test owner, then desktop and a phone-size window; repeat as an authorized contact."
  last: "not done yet"
- key: autopay chips Monthly Yearly Off on My account
  check: "My account's automatic payments line reads 'Autopay: Off' in red with none set up, 'Autopay: Monthly' in green once monthly auto-pay is on and 'Autopay: Yearly' in green after switching to once a year; the words are readable in light and dark themes and on a phone, not color alone; the panel's Monthly/Annual auto-pay sections show the same chip (0.77.0)."
  steps: "POC test mode; test owner sets up monthly auto-pay with a test card, then switches to annual; desktop and phone-size window."
  last: "not done yet"
- key: dashboard Pay now or My account by credit
  check: "The homeowner dashboard's balance card says 'Pay now' while an amount is due, and with nothing due while the next payment is larger than the credit; once the credit covers the next payment ('Your credit covers it.') the button says 'My account' and opens My account (0.77.0)."
  steps: "POC with fictional data; board records a check payment leaving a small credit, then a larger one covering next month's dues; owner login, Dashboard, desktop and phone."
  last: "not done yet"
```

regression/ids/manual.yaml: `MAN-532: "saved bank card alone with Choose other payment methods desktop and phone"`, `MAN-533: "autopay chips Monthly Yearly Off on My account"`, `MAN-534: "dashboard Pay now or My account by credit"` (highest issued becomes MAN-534; MAN-535..539 unused). MAN-504's check text ("The Saved bank line with Remove") is now partly out of date. The integrator may want to reword it to "the saved-bank card's Remove saved bank".

## CHANGELOG lines (owner-facing)

- My account: when you have a saved bank, the one-time payment shows only "Pay from <your bank>"; "Choose other payment methods" shows a new bank account, debit card or credit card. "Remove saved bank" is now in that card, and the separate "Saved bank … (saved by you)" line is gone.
- My account: automatic payments now read "Autopay: Monthly" or "Autopay: Yearly" (green) or "Autopay: Off" (red) instead of "On".
- Dashboard: the balance card says "Pay now" only when something is due or your next payment isn't covered by your credit; otherwise it says "My account".

## Catalogue

`regression/catalogue/pay_panel_077.yaml` (since "0.77.0").

## Tests run

- New `payments/tests/test_pay_panel_077.py`: 17 tests covering authorization and cross-owner access (owner B gets 404 and never sees A's bank or remove form), another payer, a view-only contact, Remove confirms, the autopay chips per contact, and the dashboard with credit coverage.
- Existing tests updated for the owner's new wording: `test_make_payment.py` (autopay line text), `test_autopay.py` (one line), `test_saved_bank_costs.py` (the empty `_pay_options` shape).
- `pytest -n 4 payments/tests/ core/tests/test_dashboard_plain.py core/tests/test_dashboard_pay_067.py core/tests/test_dashboard_hub.py core/tests/test_dashboards_069.py core/tests/test_layout_046.py core/tests/test_modes.py core/tests/test_nav_streamline.py core/tests/test_walkthrough_067_phone.py core/tests/test_us_english.py core/tests/test_url_matrix.py community/tests/test_setup_wizard_guard.py community/tests/test_switching_help.py`: all passed (1,852 in the last combined run, plus 207 in the run before).
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `ruff format --check .`: clean. `ruff check .`: one E501 in `community/tests/test_config_transfer.py:32`, which is already on main and not from this branch.

## Left undone

- No new pages, settings, models or migrations, so there are no URL matrix, setup wizard or migration changes.
- The owner's manual checks are listed above but not done.

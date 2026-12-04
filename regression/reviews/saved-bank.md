# Security review: Pay from a saved bank (D-SAVED-BANK), 0.76.0

Diff-scoped review (Opus), 2026-12-04. Scope: `git diff a3caffd 6df371c` (`claude/b076-saved-bank`): `payments/saved_bank.py`, `checkout.py`, `views.py`, `urls.py`, `models.py`, `migrations/0008_saved_bank.py`, `sync.py`, `tasks.py`, `bank_status.py`, `stripe_api.py`, `services.py`, `hub.py`, `templates/payments/_make_payment.html`, `saved_bank_confirm.html`; and the 0.76.0 integration (`payments/hub.py` `_pay_options`, the saved-bank card with the Cheapest badge). Method: every new and changed path read against CLAUDE.md, D-SAVED-BANK, D58 and D168; the save path, the debit path, the pollers, returns, Remove, sale (`ownership_changed`) and the append-only layers traced.

## Findings

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| SB-1 | medium | Pressing Pay twice (or Back and again) debited the saved bank twice: each confirmed POST made a new checkout and idempotency key, the account lock only serialised them, and debits still on their way are not in the ledger. | Fixed: `saved_bank.start` refuses, under the account lock, while a saved-bank debit for the same charges (or the same typed amount) is open or processing; the confirm form has `data-busy`. Tests `test_saved_bank_review.py::test_pressing_pay_twice_debits_the_bank_once`, `test_the_confirm_step_stops_a_second_press`. |
| SB-2 | low | Saving a bank skipped the D58 recovery lock, and a hand-made `save_bank=1` replaced a bank already saved (another payer's, without telling them). | Fixed: `checkout.start` with the tick applies the recovery lock and refuses while a bank is saved for the account (Remove first; the page already hid the tick). Test `test_saving_needs_no_bank_already_saved_and_waits_out_a_recovery_lock`. |
| SB-3 | low | A debit Stripe never answered was resent for 20 hours even after Remove, an unusable mark or a sale. | Fixed: `poll` resends only while the checkout's bank is still the account's current one and the account is open; otherwise the board is told and the checkout is marked not found at Stripe, as after 20 hours. Test `test_an_unanswered_debit_is_not_sent_again_after_remove`. |
| SB-4 | low | A bank Stripe attached to the account's customer for a "save" payment that the portal did not keep (no match, an error, a failed first payment) stayed attached with an active mandate. | Fixed: `saved_bank.discard_unkept` detaches it (only this checkout's own customer; never the current saved bank or the auto-pay method). Tests `test_a_bank_not_kept_is_detached_from_the_customer`, `test_a_bank_kept_is_never_detached_by_the_not_kept_path`. |
| SB-5 | info | Stripe refusals that are not the bank (401/403/409, an idempotency error) made the saved bank unusable and emailed the payer that the debit failed; the description carried the home's label, so a resend after a label change could be refused as a reused key. | Fixed: those refusals mark the checkout not found at Stripe and tell the board; the bank stays saved and the payer is not emailed. The description is `HOA payment #<checkout> (saved bank)`. Tests `test_a_stripe_refusal_that_is_not_the_bank_keeps_the_bank`, `test_the_debit_description_is_fixed_for_the_checkout`. |

No fix weakens security or changes a rule.

## Checked, no finding

- Who may pay: only the saver, while the home is in their payable homes, same lot and open account (checked again under the lock); co-payers see and may remove it; former owners, tenants, view-only contacts, the manager and Homeowner view cannot pay.
- Scoping: `payments.pay`, the availability check and the payer's lot (404 outside scope); `SavedBankEvent` is scoped by lot, read through internal helpers.
- Sale and ended ownership: accounts are per ownership period; banks on closed accounts are ended and detached; `_keep` refuses when the account closed or the payer left while the first payment was on its way.
- Mandate and PaymentMethod checks on save; only Stripe ids, the bank name and four digits are stored, never account or routing numbers.
- The debit: customer, PaymentMethod and mandate named; `handle` checks id, metadata, mode, amount, currency, method and customer before recording; the idempotency key is bound to the checkout; resends stop inside Stripe's 24 hours.
- Amount: recomputed on the server from the payer's own open charges; no fee; can only fall between confirm and debit.
- Failed and returned debits make it unusable; nothing is retried.
- Append-only: model, trigger in 0008, runtime-role grants; tested.
- D58 lock on paying and removing; no fresh second factor (owner-approved, D168).
- CSRF and POST only; read-only and setup-mode refusals; audit carries ids, codes and amounts only.
- Integration: the saved-bank card is added only when usable for this payer; copies of the options are marked; exactly one Cheapest; everything autoescaped.

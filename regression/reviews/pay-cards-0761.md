# Security review: payment cards stacked, Save this bank pre-ticked, the save confirmation, 0.76.1

Diff-scoped security review and bug review (Opus, a fresh read-only reviewer), 2026-12-05. Scope: `git diff origin/main...claude/b0761-pay-cards-stack` at `ed5948c`: `payments/hub.py` (`pay_cards`), `templates/payments/_make_payment.html`, `static/css/site.css`, `payments/saved_bank.py` (`save_status`, `email_saved`), `payments/views.py` (`pay_return`), `templates/payments/return.html`, tests. bandit on the three changed modules: nothing.

## Findings

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| R-1 | medium | With the box pre-ticked, a payer under the D58 recovery lock was refused on every bank payment until they unticked it (the box ignored the lock). | Fixed: `for_payer` does not offer the box while the lock lasts and shows the lock message (`save_locked`). Test `test_under_a_recovery_lock_the_save_box_is_not_offered`. |
| R-2 | low | Two "save" payments on their way at once with the same bank: the second finds it already saved (`_keep` returns the existing row, no row of its own), and Payment status said "not saved". | Fixed: `save_status` says saved when the account's current saved bank was saved by the same payer after this checkout started. Test `test_a_second_save_of_the_same_bank_says_saved` (another person's checkout never borrows it). |
| R-3 | low | An old payment's status page still said "Saved for future payments" after the bank was removed or made unusable. | Fixed: "was saved ... is no longer saved" (`was_saved`). Test `test_after_remove_an_old_status_page_says_it_was_saved`. |
| R-4 | low | An exception inside `email_saved` (or the existing `notify_contact_change`) re-raised from `on_commit` and could stop `sync.poll_processing` for the remaining checkouts (the payment itself is already committed; a send failure is already silent). | Fixed: both `on_commit(..., robust=True)`. |
| R-5 | low | `email_saved` did not skip inactive users (as `bank_status.email_failed` does). | Fixed. |
| R-6 | info (owner) | Pre-ticking the consent box is acceptable for NACHA / Reg E because Stripe's page shows and records the mandate before anything is saved; some consumer-protection practice prefers an affirmative opt-in. | Owner's explicit request (2026-12-05); the CHANGELOG and the box's text say Stripe asks the payer to agree. Told to the owner. |

## Checked, no finding

- Scoping: `save_status` reads under `system_access` only by `checkout=` after `_own_checkout` (the signed-in payer's own, still able to pay for the home); owner_b gets 404.
- Escaping: the bank label is autoescaped and cleaned (`_clean`). The email carries bank name, last four and the home only; nothing is logged.
- `on_commit` lambdas capture unrebound locals. Cheapest-first ordering is a stable sort; ties keep the saved bank first.

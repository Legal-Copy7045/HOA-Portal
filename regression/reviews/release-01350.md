# Security review: release 0.135.0 (`v0.134.0..claude/project-thread-r9kk90`)

Release 0.135.0 (owner 2026-12-17): board and committee members' startup costs (folded PR 198, D-ADVANCES). Three fresh, read-only reviewers (bugs, claims, exposure), full audit (52 claims), bandit clean, pip-audit clean.

**Counts:** high 0, medium 1 (fixed), low 2 (1 fixed, 1 known and queued), info 1 (queued). Claims: 51 of 52 held (CLM-003: the known SEC-002 scoping gap, no new model).

## Fixed

- BUG-001 (medium): a startup cost approved while the books had no start date kept its claim date; once the start was set later, the accrual fell before the start and dropped out, so 2150 never carried it and the repayment was booked as the expense. A member's approved claim still owed on the start now enters the books on the first day after the start, with a reference (`accrual._owed_to_members_at_start`, in memory: accrual rows stay append-only); one paid back or reversed by the start stays out, as its cash does. Tests `test_a_claim_approved_before_the_books_start_is_owed_from_the_start`, `test_a_claim_paid_back_before_the_books_start_stays_out_of_the_books`.
- BUG-002 (low; Aikido PR 225 rated it medium): the payables aging and the month-end package listed members' claims as vendor bills (2100). `payables.aging` now leaves out invoices linked to a claim; what members are owed is 2150 on the balance sheet and on Reimbursements. Test `test_payables_aging_leaves_out_what_members_are_owed`.

## Queued (known)

- SEC-001 (low): lot and person models without `ScopedQuerySet` (the queued SEC-002 scoping release; the claims reviewer counts 29 models plus 13 history tables, against 25 before).
- SEC-002 (info): reword CLM-001 to name the public branding pictures and the health check (already queued).
- A claim partly paid back before the books' start enters 2150 at its full amount (rare: claims are paid in one transfer); note for the catch-up release if it ever happens.

# Security review: release 0.92.0 (`v0.91.2...claude/project-thread-i8q3e0`)

Release 0.92.0 is the first release train under the D-SPEED rules (0.91.1). It carries three features: special assessments in monthly autopay with Pay now links (PR 112, D207), the sign-in background's AVIF/WebP copies (PR 113), and the lot map on the Neighbor directory (PR 115).

The review had two parts, both run on 2026-12-11:
1. **Per branch.** Each feature branch got one read-only reviewer on its own diff against `main`.
2. **Release.** Three independent read-only reviewers (bugs, claims, exposure) worked from `run.py brief`. They were scoped to the merge `v0.91.2...HEAD` and to how the three branches fit together.

**Counts (release part):** high 0 · medium 1 · low 6 · info 1. All 52 claims held. bandit and pip-audit are clean.

## Per-branch reviews: fixed before the release review

- **Autopay installments (PR 112): M1 (medium).** A new payment method kept "installments included", but its authorization text names only the monthly charge.
  - Fix: a replaced method starts without installments.
- **Autopay installments (PR 112): M2 (medium).** Any payer of the home could add installments to someone else's card or bank.
  - Fix: only the method's holder may include them. Any payer may take them out.
- **Autopay installments (PR 112): L1 (low).** A yearly set-up kept the flag, so going back to monthly re-included the installments without asking.
  - Fix: any yearly schedule clears it.
- **Autopay installments (PR 112): L3 (low).** The statement description didn't name the installments.
- **Autopay installments (PR 112): L4 (low).** Refusal tests were added: a view-only contact, a tenant, a former owner, a GET, and a co-payer.
- **Autopay installments (PR 112): L2 (low).** Paid-early money is stranded across a sale.
  - Not changed: a sale cancels autopay (`ownership_changed`), and the closing statement's credit and refund path handles leftover credit, as for any prepayment.
- **Sign-in renditions (PR 113): edge cache.** A removed picture stayed in the tunnel's edge cache for a year.
  - Fix: `s-maxage=86400`, so a shared cache keeps it a day. Browsers still keep it a year.
- **Sign-in renditions (PR 113): image decode.** Fix: decode the stored JPEG only (`formats=["JPEG"]`), under the upload's pixel cap.
- **Sign-in renditions (PR 113): info items, accepted.** Hourly retries of a picture that cannot be converted; slow encoding in the upload request; old copies kept as history.
- **Lot map (PR 115): directory subtitle.** It now says the map names every current owner.
  - On by default is the owner's choice: "All owner names", 2026-12-10.
- **Lot map (PR 115): matching by position.** The settings page now warns when the homes don't match the drawing one for one (by count or by a gap in lot numbers).
- **Lot map (PR 115): preview.** The settings preview shows only while the directory is on.
- **Lot map (PR 115): tests.** Added a former-owner refusal test and persona walks (`regression/scenarios/test_lot_map_092.py`).

## Release review: fixed in 0.92.0

- **BUG-001 (medium): autopay charged for an installment that will never post.** If an installment's due day passed with no owner on the home (D175), it is never posted. It was still added to every monthly charge as "paid early" and then sat as credit.
  - Fix: `special_installments_not_posted` counts only installments due from today on.
  - Test: `test_an_installment_past_due_and_never_posted_is_not_paid_early`.
- **BUG-002 (low): changing the choice while a charge waits for review stopped the month's charge.**
  - Fix: the change is refused while a review waits.
- **BUG-003 (low): the board's review item named only the month's assessment.**
  - Fix: it now adds "and special assessment installments" when the amount pays them.
- **BUG-004 (low): the statement description missed installments when credit lowered the charge.**
  - Fix: it now uses `includes_installments` instead of comparing amounts.
- **BUG-006, SEC-001, EXP-001 (low, info): a `.venv` symlink was committed by the integrator's merge.**
  - Fix: removed from the index; `.gitignore` now has `.venv`, which also matches a link.

## Queued for the next release (low)

- **BUG-005: autopay ignores a Pay now bank payment that is still processing**, so the same charge can be paid twice.
  - This was already true for dues. The new Pay now links next to installments make it more likely.
  - Planned fix: leave out charges covered by a processing one-time bank payment, as `checkout.processing_cents` does for the typed limit.

# Security review: release 0.137.0 (`v0.136.0..claude/project-thread-wvri2h`)

Release 0.137.0: refund requests for online payments (folded PR 202, D-REFUND-REQUEST), an everyday name for the monthly charge (folded PR 229, D-EVERYDAY-TERM) a quicker Acorn (folded PR 230, D-ASSISTANT-THINKING, D-ASSISTANT-QUICK; its own builder review found nothing, and these reviewers saw the release without it) and CI images through Google's Docker Hub mirror (folded PR 231, D-MIRROR). Three fresh read-only reviewers (bugs, claims, exposure) on `run.py brief`; bandit and pip-audit clean.

**Counts:** high 0, medium 2 (BUG-001; BUG-002 = EXP-001), all fixed; low 5 (4 fixed, SEC-001 = EXP-002 queued); info 1 (BUG-007, accepted). Claims: 51 of 52 held (CLM-036, the pre-existing SEC-001).

## Fixed (this review)

- BUG-001 (medium): an online refund request and a check refund (Disbursements) could both take the same account credit. Each now counts the other's reservations (`disbursements.reserved_cents(include_online=)`, `payments.services.open_refund_requests_cents`, `refund_requests._check_refunds_reserved`), and asking and approving take the lot's allocation lock, as Disbursements does (also Aikido's concurrency medium). Test `test_a_check_refund_and_a_refund_request_never_share_the_same_credit`.
- BUG-002 / EXP-001 (medium, ownership transfer): the refund email went to the home's current owners, so after a sale the buyers were told about the seller's payment. A refund on a dormant account now goes to that account's owners with notice consent plus the payer (`notice_email.account_recipients`). Test `test_after_a_sale_the_refund_email_goes_to_the_sellers_not_the_buyers`.
- BUG-003 (low): an unexpected error while recording a matched refund lost the board's "Refund to record" item (the refund was already marked seen). It now falls back to the item with a note. Test `test_a_failure_while_recording_still_leaves_the_board_an_item`.
- BUG-004 (low; Aikido high): pending Stripe refunds were recorded and told to the owners. A pending refund is never recorded by itself: on a payment with an approved request it is read again on the next 15-minute check until it succeeds; without one the board is told at once, as before (Aikido round 2 medium: else a refund pending past the two-hour window could go unseen). Test `test_a_pending_refund_is_recorded_only_once_it_succeeds`.
- BUG-005 (low; Aikido medium): after a refund of another amount, "refund the rest" never closed the request and a full-amount refund could over-refund. After a mismatch nothing on the request is recorded by itself (the board records by hand and cancels; banner reworded), and the recorder refuses unless the payment part equals the approved amount. Test `test_after_a_refund_of_another_amount_nothing_more_is_recorded_by_itself`.
- BUG-006 (low): approval now rechecks the online window (170 days) and a reversal. Test `test_approval_rechecks_the_online_window`.

## Queued (catch-up)

- SEC-001 / EXP-002 (low, pre-existing): the Dockerfile's `# syntax=docker/dockerfile:1.7` frontend is pinned by tag only (now read through the mirror by tag in CI); pin by digest and extend `test_image_pins`.
- Not findings, noted by the exposure reviewer: the refund email is sent inside the recording transaction (a later rollback would leave it sent).

## Accepted

- BUG-007 (info): the account statement attached to delinquency notices and the resale certificate's statement read the everyday name, while the letter text keeps the official title. Statements follow the everyday name everywhere (D-EVERYDAY-TERM); the owner can ask for the official title there.

## Aikido (PR 235, early round)

- High (pending refunds) and two mediums (mismatch then the approved amount; concurrent requests on one account): fixed as above.
- Medium "blank everyday name falls back to Dues": not real (`RuleSpec`'s fifth field is the group; the default is None), answered.
- Round 2: medium (pending refund without a request could drop out of the two-hour window) fixed as above, test `test_a_pending_refund_without_a_request_still_reaches_the_board_at_once`; medium (quick answers unreachable while the AI is unavailable) is a new feature, not a regression, queued for catch-up.

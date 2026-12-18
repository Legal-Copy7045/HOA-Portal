# Security review: release 0.134.0 (`v0.133.0..claude/project-thread-du3220`)

Release 0.134.0 (owner 2026-12-17): email for owners without a login (folded PR 199, D-NOLOGIN). The prepared work had its own three-reviewer review (2 medium, Aikido PR 217 medium, 2 low, 1 info), all fixed in this release before this review. Three fresh, read-only reviewers (bugs, claims, exposure), full audit (52 claims), bandit clean, pip-audit clean, anonymous probe of all 833 URL patterns.

**Counts:** high 0, medium 1 (fixed), low 4 (3 fixed, 1 queued). Claims: 52 of 52 held.

## Fixed before this review (findings on the prepared work)

- MEDIUM: one board member changing Email on record for a no-login owner who chose email redirected statements and notices. A new address now resets the choice to never answered (paper) and tells the earlier address (`community.services._reset_email_choice_on_new_address`); approving a request refuses when the address changed after it was recorded, and the waiting request shows the address.
- MEDIUM (BUG-002): the voting notice email was sent with `fail_silently=True` after the home left the paper batch. Sent loudly; a home none of whose addresses took it gets a Paper mail batch of its own (`_paper_after_failed_email`).
- MEDIUM (Aikido PR 217): hard-bounced addresses now get the letter (`arc.approval_notice.email_targets`); the notice is emailed once per opening (its audit event is the record).
- LOW BUG-003 (letters to unconfirmed email on record), LOW EXP-002 (own-household step recorded), INFO EXP-004 (no Approve for a recused member).

## Fixed (this review)

- BUG-001 (medium): for an owner who chose mail, one board member could set a new email on record and then record "asked for email" alone, moving statements and notices there with nobody told. The earlier address now hears of every change, and a board member who set the email on record in the last 30 days can't also complete an email request alone (`delivery_requests._set_the_email_lately`). Test `test_whoever_set_the_email_cannot_also_move_them_to_email_alone`.
- BUG-002 (low): the after-commit send and paper fallback were unguarded and ran before the main paper batch. The batch is now made first; a backend failure sends every emailed home a letter; a failing fallback is logged and audited (`vote.notice_email_failed`, failure) instead of a 500. Test `test_when_the_mail_service_is_down_every_emailed_home_gets_a_letter`.
- BUG-003 (low): a waiting request stayed in My items after the owner signed up. `board_items` leaves out people with a login or a merged record. Test `test_a_waiting_request_leaves_my_items_once_they_sign_up`.
- EXP-001 (low): the register import's email fill and a merge's copy or undo now reset an email choice too. Test `test_an_email_the_register_fills_in_never_inherits_an_email_choice`.

## Aikido (PR 224), round 1: 5 medium, fixed in one push

- Concurrent openings could send the notice twice: `paper_voting.prepare` now runs under a per-opening advisory lock (`core.locks.lock`).
- A failed statement email to an owner without a login left them with neither: `statement_email._mail_after_failed_email` mails the home's statement at once (Send statement, Mail, by the system); a failure there is logged and audited.
- A delivery request could be applied after the owner signed up: `record` and `approve` read the person again under the lock and refuse a login, a merge or a changed address. Test `test_a_request_is_refused_once_a_login_is_linked`.
- A voting email failure before the fallback could suppress paper: the after-commit send is guarded end to end (any send failure means letters; a letters failure is audited as a failure), and the main batch is made first.
- A no-login co-owner who chose email missed the notice when another owner had a login: they get it now (no letter for that home, which the ballot link reaches). Test `test_a_no_login_co_owner_gets_the_notice_when_a_co_owner_has_a_login`.

## Aikido (PR 224), round 2: 2 medium and 1 low, fixed

- The no-login statement fallback mailed today's statement for a queued past month's run: it now mails the failed month (`_mail_after_failed_email(account, year, month)`). Test `test_a_failed_statement_email_for_a_past_month_mails_that_month`.
- An unmerge could reset the email choice of someone who signed up while it waited (stale keeper): `_reset_email_choice_on_new_address` reads the login under the person's row lock. Test `test_an_email_choice_reset_skips_someone_who_just_signed_up_and_is_audited`.
- (low) The reset is audited (`profile.delivery_reset`, had email).

## Queued for the catch-up release

- BUG-004 (low, pre-existing): general owner notices (`owner_notice_recipients`, `owner_notice_plan`, `paper_mail_groups`) still use a switched-off login's email; move them to `email_on_file`.
- From the prepared work: the one-off statement send still links My account for owners without a login; the vote deadline-extension email reaches only logins.

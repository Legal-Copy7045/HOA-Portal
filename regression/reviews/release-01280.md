# Security review: release 0.128.0 (`v0.127.0..claude/project-thread-ghh72r`)

Release 0.128.0 (owner 2026-12-17): the paper statement fee (D-PAPERFEE, folded PR 189), collection letters emailed to every owner email on file, and phone-code homeowners counted as signed in on the board's warnings (folded PR 204). A ledger and fee change, so the diff-scoped review is required. One fresh, read-only reviewer that had not written the code covered bugs, security claims and exposure over the release diff (44 code files: comms/paper_fee.py, comms/paper_statements.py, comms/papermail*.py, community profile, rules and services, ledger/notice_email.py, accounts/phone_signin.py, accounts/services.py, accounts/rollout.py and tests). bandit (-ll) clean; pip-audit found no known vulnerabilities.

**Counts:** high 0, medium 2 (fixed; EXP-001 is BUG-001's money-integrity view), low 4 (fixed), info 1.

## Findings

- BUG-001 / EXP-001 (medium, fixed): the fee was posted on the account open on the day the batch was recorded mailed, so a sale between printing and mailing charged the buyer for the seller's choice. Now it goes on the account saved with the batch (older batches: the one open on the letter's date), is skipped when a sale closed that account before mailing, and only an owner still on the deed counts as asking. Test `test_a_sale_before_the_mailing_never_charges_the_buyer`.
- BUG-002 (medium, fixed): with `statements.paper_every_home` on, My profile hides the "every month" choice, but owners who ticked it earlier kept paying with no way to untick it. While that rule is on, the choice charges nothing, prints no fee and shows no warning (`paper_fee.choice_counts`). Test `test_while_the_board_mails_every_paper_home_nobody_pays_for_asking`.
- BUG-003 (low, fixed): service mailings charged every piece; failed, cancelled and sandbox pieces are now left out (`paper_fee._went_out`). Test `test_a_piece_the_service_reported_failed_or_sandbox_is_never_charged`.
- BUG-004 (low, fixed): the collection email copy said the owner "chose to receive official notices by email", now false for owners who never agreed or have no login; it now says their email is on file for the home and the mailed letter is the official notice. Test `test_the_collection_copy_never_says_the_owner_chose_email`.
- CLM-001 (low, fixed): a letter printed before the fee's first day (saying when it starts) could be charged if recorded mailed after it; only letters printed with the fee in force are charged now. Test `test_a_letter_printed_before_the_first_day_is_never_charged`.
- CLM-002 (low, fixed): docs/claude/comms.md said "the home's current account"; it now describes the letter's account and the other fixes.
- EXP-002 (info): verified no widening. `working_user_ids` excludes staff, superusers and any elevated role now or in the last 30 days and feeds only the board's warnings and labels; `has_strong_authenticator`, `core.policy_mfa` and fresh checks are unchanged. Collection emails go only to current owners of that home (`Ownership.objects.active()` on the case's lot). The fee posts only inside `record_mailed` (`mail.print`, as SYSTEM); the owner's choice saves only on their own profile and is locked after a recovery.

## Aikido (PR 208)

- Medium (fixed): a fee changed after a batch was printed charged the new amount, and a fee set after printing charged letters that never mentioned it. The batch now keeps the fee it was printed with (`Mailing.shared_values["paper_fee"]`, `paper_fee.snapshot` / `fee_of`); its letters print it and recording it mailed charges exactly it; a batch printed with no fee never charges. Tests `test_a_fee_changed_after_printing_charges_what_the_letters_printed`, `test_a_batch_printed_before_any_fee_is_never_charged`.
- Low (queued for catch-up): the board's sign-up warnings count a phone-code number as working without a fresh line check; sign-in itself still runs the line check and fails closed, so this only affects the board's warning labels.

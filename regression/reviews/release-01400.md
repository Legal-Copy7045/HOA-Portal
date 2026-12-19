# Security review: release 0.140.0 (`v0.139.0..claude/project-thread-ps74qh`)

Release 0.140.0 folds choosable helpers (PR 278, accounts 0019), the Community guide (PR 279, community 0060), the AI check settings (PR 281), actions first + Recent online transactions (PR 262), the email follow-ups (PR 233, comms 0056, ledger 0084) and the Aikido last-word merge check (PR 246). Three fresh reviewers (bugs, claims, exposure); bandit and pip-audit clean; claims CLM-001 to CLM-052 held.

**Counts:** high 0, medium 0, low 5 (all fixed), info 2 (1 queued for catch-up, 1 accepted).

## Fixed

- BUG-001 (low): the guide import refilled a topic the board had switched off. It now keeps switched-off topics. Test `test_import_keeps_a_topic_the_board_switched_off`.
- BUG-002 (low): the import added a question repeated in the file twice and never brought back an answer the board had removed. Test `test_import_adds_a_repeated_question_once_and_brings_back_a_removed_one`.
- BUG-003 (low): a wrongly shaped import file gave a server error, and one topic with only unknown boxes rolled back the whole import. Now a form error, and that topic is skipped. Test `test_import_of_the_wrong_shape_is_a_form_error`.
- BUG-004 (low): `aikido_threads.py` crashed on an empty Aikido comment.
- EXP-001 (low): the Aikido gate took any login containing "aikido" for the bot; it now matches the app's exact logins. Test `test_only_the_aikido_app_speaks_for_aikido_and_an_empty_comment_is_no_crash`.

## Noted

- BUG-005 (info): the voting extension email to owners without a login still uses `send_now` (no kept record), and `lots_sent_letters` does not count an opening notice still being tried. Queued for the catch-up release (GitHub issue).
- EXP-002 (info): a pull request's own copy of `aikido_threads.py` decides its gate. Accepted: same-repository authors are trusted, the token is read-only and forks get no secrets.

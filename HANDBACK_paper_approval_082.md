# Handback: B082 paper-notice approval

Branch `claude/b082-paper-approval` from `claude/b082-assessment-fixes` (0d2e5b9). No PR.
VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml and
regression/RUNS.md are not touched.

Owner decision (2026-12-07): "Board approves the letters, then queue them for mailing -
a reminder should be sent if the board doesn't send them within 3 days of approval."

## What was built

A reusable approval step between **preparing** a paper mailing and **mailing** it
(`comms/letter_approval.py`). Only the special assessment notice uses it for now.

1. **Drafting.** `ledger.special_assessments.send_notice` still prepares the paper
   mailing in the notice's transaction (assessment-fixes branch), and now passes
   `approval=("special_assessment", sa.pk)` to `comms.services.prepare_notice_mailing`.
   That call records a `LetterApproval` in the same transaction. The letters are on
   Paper mail and **can be printed** (the manager prepares and prints). They **cannot**
   be marked mailed (`papermail.record_mailed`, except "Not sending this") or sent
   through the print-and-mail service (`print_mail.check_send` and `send`) until approved.
2. **Approving** (`mail.approve_letters`, new policy action, board only):
   - the manager gets 403 and owners get 403/404;
   - never the person who prepared the letters (role map PREVIOUS_STEP; "nobody approves their own work");
   - never for one's own home's matter (`LetterApproval.conflict_of_interest`: the homes
     paying an assessment levied on only some homes). A notice to every home is nobody's
     own matter. Refusals go through `conflicts.refuse`, audited `policy.own_matter_refused`;
   - security level: two board members at **High**, one at Medium and Low
     (`security_level.letter_approvals_needed`, a new row in PRESET_WORDS);
   - initial setup mode: one board member with a fresh second factor completes it alone
     (`setup_mode.may_act_alone`, `record_alone`, `decision.alone=True`).
   Approval is an append-only `LetterApprovalDecision`. **Withdraw approval** (a reason is
   required) is a new row, and the letters wait again. Once mailed, cancelled or with the
   service, there is nothing to withdraw.
3. **Queued.** Once approved, Mark as mailed and Send through the service open. My items
   shows "Send the approved letters for the special assessment notice “…”" to the board and
   the manager. The item is overdue (danger) from day 3. While letters wait, board members
   other than the preparer see "Approve the paper letters …" (the preparer sees it too in
   setup mode). The plain "Paper mail … not marked as mailed" item no longer lists held or
   approved letters.
4. **Reminders.** A new daily job, `comms.tasks.letter_approval_reminders` (07:25 community
   time; paused on the test box like the other people-facing jobs; listed in
   `core/environment.py` and `core/job_health.py`), runs `send_reminders()`:
   - it emails the board (`mail_board`, urgent so it never waits for the digest) on day 3
     after the approval that completed it, then day 6, then day 9. At most 3 reminders,
     one per run;
   - each reminder is an append-only `LetterReminder` (unique per decision and number);
   - reminders stop once the letters are marked mailed, marked not sent, or in the
     service's hands (a ProviderMailing or a pending ServiceSend). After the third
     reminder the My item stays (overdue) until mailed or cancelled;
   - a withdrawn approval stops the reminders, and a new approval starts its own count.
5. **Correction.** Letters marked "Not sending this" can be **prepared again** (`mail.print`,
   so the manager may). This makes a new mailing from the source's wording, for whoever
   gets paper today, and a new `LetterApproval` with `replaces` pointing at the old one.
   It can be done once per cancelled set.
6. **Assessment page.** The notice line links the newest letters and their state ("waiting
   for the board's approval", "approved, not sent yet", "sent", "not sent (cancelled)").
   The worker's message now says the paper copy waits on Paper mail for a board member's
   approval. The My item for sending the notice says the same.

Audit actions (ids and counts only): `letters.approval_requested`, `letters.approved`,
`letters.approval_withdrawn`, `letters.reminder_sent`.

## Files

- `comms/letter_approval.py` (new, the reusable step), `comms/models_letters.py` (new;
  imported into `comms/models.py`), `comms/migrations/0040_letter_approval.py` (three
  tables with append-only triggers; the runtime grants follow automatically)
- `comms/services.py` (`prepare_notice_mailing(approval=…)`, `register_letter_source`, `letter_status`)
- `comms/papermail.py` (`record_mailed` hold), `comms/print_mail.py` (`_refuse_held` in `check_send` and `send`)
- `comms/papermail_views.py`, `comms/urls.py` (`paper_mail_approve`, `paper_mail_withdraw_approval`,
  `paper_mail_prepare_again`, all POST), `templates/comms/paper_mail_detail.html` (Board approval card)
- `comms/tasks.py` (daily job), `core/environment.py`, `core/job_health.py`
- `core/policy.py` (`mail.approve_letters`), `core/role_map.py`, `core/security_level.py`, `audit/actions.py`
- `core/my_items.py` (letter items; held letters left out of the plain open-mailing item)
- `ledger/special_assessments.py` (`LETTER_SOURCE`, `register_letters`, `letter_matter_lots`, wording),
  `ledger/apps.py`, `ledger/background_kinds.py`, `ledger/finance_gaps_views.py`,
  `templates/ledger/special_assessment_detail.html`
- Docs: `docs/claude/comms.md`, `docs/manual/board.md`, `docs/manual/finance.md`
- Tests: `comms/tests/test_letter_approval_082.py`, `core/tests/test_url_matrix.py` (3 new URLs)
- `regression/catalogue/paper_approval_082.yaml`

No setting toggles, so nothing was added to the setup wizard. No persona suite exists on this base; the scenarios are below.

## Tests

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `comms/tests/test_letter_approval_082.py` (21) and `ledger/tests/test_assessment_fixes_082.py` (10): all pass.
- Areas changed (2,182 tests, all pass): every paper-mail, print-mail and service-send test in comms;
  core URL matrix, My items, role map, policy, board matrix, office duties, security level,
  fresh-check registry, schedule, environment, job health, audit and append-only tests;
  `community/tests/test_setup_wizard_guard.py`, `ledger/tests/test_finance_gaps.py`,
  `ledger/tests/test_dues_schedule.py`, and audit/tests.
- The full suite has not been run here (Bruce runs it).
- Unrelated: `ruff check .` flags an over-long line in `community/tests/test_config_transfer.py`.
  The file is not touched here, and the ci stage passes.

## New test node ids (for regression/ids)

- `comms/tests/test_letter_approval_082.py::test_the_notice_drafts_letters_that_wait_for_approval`
- `comms/tests/test_letter_approval_082.py::test_the_manager_prepares_and_prints_but_never_approves`
- `comms/tests/test_letter_approval_082.py::test_owners_reach_nothing`
- `comms/tests/test_letter_approval_082.py::test_a_mailing_without_approval_is_unchanged`
- `comms/tests/test_letter_approval_082.py::test_another_board_member_approves_and_queues_the_letters`
- `comms/tests/test_letter_approval_082.py::test_high_security_needs_two_board_members`
- `comms/tests/test_letter_approval_082.py::test_setup_mode_one_board_member_with_a_fresh_check_completes_alone`
- `comms/tests/test_letter_approval_082.py::test_nobody_approves_letters_for_their_own_homes_matter`
- `comms/tests/test_letter_approval_082.py::test_a_community_wide_notice_is_not_the_board_members_own_matter`
- `comms/tests/test_letter_approval_082.py::test_withdrawal_is_a_new_record_and_the_letters_wait_again`
- `comms/tests/test_letter_approval_082.py::test_cancelled_letters_are_prepared_again_by_the_manager`
- `comms/tests/test_letter_approval_082.py::test_open_letters_cannot_be_prepared_again`
- `comms/tests/test_letter_approval_082.py::test_reminders_on_day_3_then_every_3_days_at_most_3`
- `comms/tests/test_letter_approval_082.py::test_a_missed_run_sends_one_reminder_not_several`
- `comms/tests/test_letter_approval_082.py::test_the_my_item_turns_overdue_on_day_3`
- `comms/tests/test_letter_approval_082.py::test_no_reminder_once_mailed_cancelled_or_sent` (3 parameters: mailed, cancelled, service)
- `comms/tests/test_letter_approval_082.py::test_reminders_stop_after_mailing_part_way`
- `comms/tests/test_letter_approval_082.py::test_a_withdrawn_approval_stops_reminders_and_a_new_one_starts_its_own`
- `comms/tests/test_letter_approval_082.py::test_reminder_emails_and_audit_carry_no_personal_data`

## Manual checks wanted (regression/manual.yaml)

1. On a phone and a desktop, the Paper mail page of held letters shows the **Board approval**
   card. The approve button is visible only to an eligible board member. The preparer sees
   why they can't approve. The manager sees no approve button, but can print.
2. On the test box with setup mode on, the only board member approves alone after the
   passkey prompt. The approval is listed under setup mode's "approved alone" history.
3. A real reminder email arrives on day 3 (shift the server clock or wait), reads well, and
   its link opens the mailing after sign-in.
4. With DocuPost or PostGrid in test mode, Send is not offered while the letters wait, and is
   offered after approval.

## Persona scenarios (for the persona suite)

1. **Board member A sends the notice** (desktop): Expect: the progress panel says the paper copy waits for a board member's approval; Paper mail shows "Waiting for approval"; A's My items has no approve item; A pressing Approve is refused ("You prepared these letters").
2. **Board member B approves** (phone): My items → "Approve the paper letters for the special assessment notice “…”" → Approve. Expect: "Approved: the letters can now be mailed…"; My items now shows "Send the approved letters…" to A, B and the manager.
3. **Manager** prints the letters before approval (allowed) and presses Mark as mailed (not offered: "Marked mailed once the board approves the letters"). A direct POST to approve gets 403. After approval, the manager marks the letters mailed.
4. **Nobody sends them**: day 3, 6 and 9 the board gets "Reminder: approved paper letters not sent yet" (1 of 3, 2 of 3, 3 of 3); then no more emails, while My items still shows the overdue item.
5. **Withdraw**: board member C withdraws with a reason → letters wait again; B approves again → a new 3-day clock.
6. **Wrong letters**: "Not sending this" → "Prepare the letters again" (manager) → new letters wait for approval; the assessment page links the new ones.
7. **High security level**: two board members approve (neither the preparer); after the first, the page shows "1 of 2 approvals".
8. **Board member whose home is the only one charged** (custom shares): refused with the own-matter note, and gets no My item.
9. **Owner** (any home): every letter URL gets 403/404; the owner's own letter arrives only after mailing.

## Open questions for the coordinator / owner

1. **Fresh second factor.** The brief said approval needs "a fresh second factor as for other
   board actions". D168 (owner, 2026-12-01) limits fresh checks to destructive and
   security-root actions; approvals ask for none. `core/tests/test_fresh_registry.py` also
   refuses unregistered fresh checks. I followed D168: no fresh check, except in setup mode,
   where the fresh check stands in for the second person (D112). If the owner wants a fresh
   check here, it means a D168 registry entry and the role map's FRESH_MFA_ACTIONS.
2. **Who may approve at Medium/Low.** I applied "nobody approves their own work" at every
   level, so the board member who sends the notice can't approve its letters: a second board
   member always does, and two at High. Is that the owner's intent? The alternative is to let
   the sender approve at Medium/Low.
3. **Meeting and budget notices.** They can adopt the step with
   `comms.services.register_letter_source(...)` and `prepare_notice_mailing(approval=(kind, id))`,
   or `letter_approval.start(...)` after their own "Prepare paper notice" step. Not wired, as instructed.
4. **The direct (non-worker) `send_notice` path** (used by the simulation pack) also holds
   the letters for approval. Simulation scenarios that mark the notice's mailing mailed
   straight away will need an approval step first.

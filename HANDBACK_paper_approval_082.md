# Handback: owner communications (0.83.0; started as the B082 paper-notice approval)

Branch `claude/b082-paper-approval`, built on `claude/b082-assessment-fixes` (0d2e5b9). No PR.
VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml and
regression/RUNS.md are not touched.

The scope grew on 2026-12-07, in the owner's words relayed by the coordinator:
- "Board approves the letters, then queue them for mailing - a reminder should be sent if the board
  doesn't send them within 3 days of approval."
- "one notice, one approval, and consistent information through both methods"
- "ensure the scope is expanded to main communications the same, and methodology just a delivery
  mechanism"
- three more items were approved: monthly paper statements, announcements by mail, and the writer
  can't approve
- "ensure every paper communication has a very obvious encouragement to have people opt-in to email
  communications to save the HOA money"

It ships as **0.83.0**, after 0.82.0. The first design (a hold on already-prepared letters,
`comms/letter_approval.py`, its migration 0040) was never released: it is replaced, not stacked,
and its migration is replaced by `0041_owner_communications` (after 0.82.0's `0040_bring_assignments`;
the branch now merges main at v0.82.0).

## What was built

### 1. One owner-communication layer (`comms/owner_comms.py`)

**One record of content.** One append-only `OwnerCommunication` holds:
- the subject and body;
- the `facts` it states (dates and amounts, shown on its page);
- the notice date;
- `options` (needed by the source only, never content);
- `matter_lot_ids` (the homes whose own matter it is; empty for the whole community).

Email and paper are only delivery channels, both rendered from that one record:
- **Email** (`email_text`): the site's short name before the subject, the body unchanged, the
  signature after it.
- **Letter**: the same subject (after "RE:") and the same body.
- `owner_comms.clean` applies the community's terms and the one-letter length limit to both,
  so the email never says more than the letter.

**Delivery is decided per person at release, from their own choice**
(`community.services.owner_notice_plan`, the same rule as `owner_notice_recipients`):
- email under electronic-notice consent, when they have an address;
- otherwise a paper letter (`papermail.who_gets_paper`: one per home and postal address).

**A bounced email gets the same notice on paper.** `bounces.record` finds the communication from
the outgoing email's `about` tag and calls `on_bounce`. That queues the communication's letter for
that person's home, once. The D74 "Send a paper copy" item then closes, as any later mailing to
the home closes it. Notices outside the layer keep the D74 item unchanged (ARC decisions, notices
sent before 0.83.0).

**Steps.** Every step is an append-only `CommunicationDecision` row.
- **Draft** (`owner_comms.draft`, the board or the manager): through the source's own page and
  checks. One live draft per source. A budget may be noticed again. A new draft names the one it
  `replaces`.
- **Approve** (`owner_comms.approve`, board only; the manager gets 403):
  - never the person who drafted it ("the writer can't approve");
  - never a notice about one's own home (`conflict_of_interest` → `core.conflicts`, refusal
    audited `policy.own_matter_refused`);
  - two board members at the High security level, one at Medium and Low
    (`security_level.communication_approvals_needed`; a row added to the level's preset table);
  - in initial setup mode, one board member with a fresh second factor completes it alone,
    recorded through `setup_mode.record_alone` (D112);
  - see open question 1 on the fresh second factor.
- **Withdraw**: takes back partial approvals; a reason is required.
- **Cancel**: drops a draft before it goes out; a reason is required.

**Release**, in the same transaction as the approval that completes it:
- `CommunicationRelease` (counts and the paper mailing);
- `CommunicationDelivery` per home and person (ids only);
- the paper letters queued as one Paper mail mailing of the source's kind (meeting, budget or
  letter);
- the emails on the worker (`comms.owner_communication`): one email per person to their notice
  addresses, inside `mail_kind(NOTICE)` and `mail_about("owner_comm", pk)`, resumable;
- the source's own marker:
  - `SpecialAssessmentNotice`;
  - `Meeting.notice_sent_at` plus the chosen recurring deadline marked done;
  - `Budget.*_notice_sent_at`;
  - the published announcement.

**Reminders** (daily job `comms.tasks.owner_comm_reminders`, 07:25 community time; registered as a
people-facing job, so it is paused on the test box):
- They apply when the release's paper mailing is not marked mailed.
- The board is emailed on day 3, then every 3 days, at most 3 times, one per run
  (`CommunicationReminder` 1-3).
- After that, "Mail the paper letters for …" stays on My items (overdue from day 3) until the
  letters are marked mailed or not sent.
- Nothing is sent once the letters are mailed, marked not sent, or with the print-and-mail
  service.
- **Meeting notices** also warn once, the day before mailing would miss
  `meeting.owner_notice_days` (reminder number 0, reusing the rule through `notice_mail_by` next
  to `notice_shortfall_days`). The My item's due date is that rule date when it comes earlier.

**Pages** (`comms/owner_comms_views.py`, under Paper mail → **Owner notices**; board and manager):
- `owner_communications`: the list.
- `owner_communication`, the notice page. It shows:
  - the notice and its facts;
  - the email as sent;
  - the approvals and buttons;
  - the paper state;
  - **How each home gets it**: per owner, the channel, why, and where it stands (emailed, email
    bounced, letter queued, letter mailed, with the print-and-mail service).
- `owner_communication_letter`: a PDF of the letter as it will print, nothing recorded.
- `owner_communication_approve`, `_withdraw`, `_cancel`: POST only.
- The Paper mail mailing page links back to its notice.

All six pages are in the URL matrix.

**Permissions:** `owner_comms.view` and `owner_comms.draft` (board and manager), `owner_comms.approve`
(board). They are in the role map, with "not the person who drafted it" under the previous-step
rules.

### 2. Notices moved onto the layer

**Special assessment** (`ledger.special_assessments`):
- `notice_wording` is the one source of the wording.
- **Draft the owner notice** on the assessment page (`draft_notice`).
- The old Send button, `queue_notice`, `deliver_notice`, `paper_text` and the worker kind
  `ledger.special_assessment_notice` are removed.

**Meeting** (`governance.services`):
- `meeting_notice_wording` fills the D55 wording with the association and contact.
- **Draft the notice** in the workspace (`draft_notice`).
- **The manager can no longer send a meeting notice alone**; they draft it, and can still print.
- The agenda's "schedule a meeting" tick now drafts the notice.
- The worker kind `governance.meeting_notice` and `queue_notice` are removed.

**Budget** (`ledger.services`):
- `budget_notice_wording` is the one source of the wording.
- **Draft the proposed / adopted budget notice** (`draft_budget_notice`, `budget.draft`).
- Adoption through the board agenda drafts the adopted notice.
- The worker kind `ledger.budget_notice` and `queue_budget_notice` are removed.

**Existing pages keep working.**
- A meeting or budget noticed before 0.83.0 keeps its sent date, delivery counts and the "Prepare
  paper notices" link.
- `SpecialAssessmentNotice` rows and old mailings are never edited.

**Demo and simulation helpers.** `gov.send_notice`, `sa_service.send_notice` and
`ledger.send_budget_notice` remain for demo data and the simulation only. They draft, then approve
with named board members (`approver`, a member or a list: `approve_with` skips the drafter), then
email at once. The demo seed and the simulation scenarios pass approvers.

### 3. Announcements by mail

The publish form has **Also mail this to paper homes** (shown to those who may draft).
- **Ticked:** an owner communication (`comms.services.draft_mailed_announcement`). Nothing is
  published until a board member other than the writer approves it. Then it is published on the
  portal (`Announcement.communication` links it, migration comms 0042) and each home gets it by
  its chosen method (owner answer to Q2, 2026-12-07):
  - homes that chose email: the full text, identical to the letter, by the layer's email, with a
    link to the announcement's page (`Source.email_link`); no attachment; the usual link email
    is not sent for it;
  - the other homes: the paper letter.
  - The announcement's page has **Download as PDF** (`announcement_pdf`): the letter's subject,
    text and signature, with no recipient's name or address, for whoever may read the
    announcement (404 otherwise, and for announcements that were not mailed).
- **Unticked:** a quick publish exactly as before.
- Urgent texts are refused with a mailed announcement; send them with a quick one.

### 4. Monthly statements on paper

`ledger.statement_email.send_monthly_statements` now calls
`comms.services.mail_paper_statements`. It needs no approval (routine, from the books). It
prepares, as the portal:
- the period's paper batch (`comms.paper_statements.prepare`, homes per their statement choice,
  monthly or quarterly as set);
- each former owner who still owes and gets paper (`ledger.former_owners.mail_statements`, the
  Collections page's step, as the portal).

Both are recorded as one routine owner communication (`release_routine`), queued on Paper mail
with the same reminders.
- **Idempotent:** one communication per period (advisory lock), one batch per period, and
  `FormerOwnerNotice` once per account and month.
- `Mailing.created_by` became nullable: None means made by the portal (this run and the bounce
  copies).
- **Who gets one** (owner answer to Q3, 2026-12-07): by default only paper homes with a balance
  owed (`ledger.services.homes_owing`), former owners who still owe included. The Notices setting
  **Mail statements to every paper home** (`statements.paper_every_home`, off by default, in the
  Setup guide's notices step, audited as every setting) mails every paper home. It replaces
  `statements.paper_only_due_or_activity`, now in `community.rules.RETIRED`: a board that had set
  that to "every home" goes back to the default and sets the new one.
- Sending a batch through the print-and-mail service stays a board member's click each month, with
  the same reminders and My item; the portal never spends by itself.

### 5. The email invitation box, first page, on every paper letter

There is one source in `core/pdf.py`, `PreferEmailBox`. It has a heavy rule and the title
"Save the association money: get these notices by email" (12.5 pt bold). Its lines are:
- **The cost per letter**: `letter_cost_words`, the board's `print_mail.letter_cents`, shown only
  once a print-and-mail service is chosen. Printing it yourself has no recorded price, so no
  figure is shown.
- **The choice**: "It is your choice. To switch, sign in and choose email notices at
  <short address>", with the QR code.
- **Owners without a sign-in**: "No sign-in yet? Use your invitation letter's code at
  <portal>/invite/code" when printed invitations are on (otherwise ask the management office).
- **The close**: "…then choose email notices. Until you do, your letters keep coming."

It only invites:
- consent stays the owner's own choice, made by signing in (PA UPCA);
- nothing switches;
- no wording says email is required;
- no script or command is named;
- no personal data appears.

**Placement:**
- Flowed letters: `pdf.render` moves the box with `hoist_prefer_email`, after the subject, or a
  statement's amount-due box, else after the address. Every generator gets it with no change.
- Paper mail letters (`_letter_pages`, which covers notices, the President's letter, announcements
  by mail, bounce copies and D55 mailings) place it above the date.
- Post-only kinds (collection notices, violation notices, certified letters, …) still have none.

**Legibility check:** the letter's own text keeps its size and is never cut. The box pushes it
down by about 1.5 inches on page 1, so long letters run onto a page 2. That is tested: a long
letter prints every paragraph, numbered as one letter.
- The paper statement's remittance slip uses the "bottom" style and still lands at the foot of its
  page.
- A one-page invitation letter stays one page (tested).
- I found no fixed form without room. A printed statement already longer than one page puts its
  activity table a little lower.

### 6. The Annual Board Letter (was the President's letter)

Renamed (owner answer to Q5, 2026-12-07) in every page title, menu, My items group, hub tile,
email, help text, AI drafting brief, audit label, role description, doc and manual. URL names,
paths (`/board/presidents-letter/`), the model and the module keep their names, so no redirect
is needed. `governance/tests/test_presidents_letter.py` checks that no template, manual, emails
inventory or app code still says "President's letter". Left as history: CHANGELOG.md,
docs/decisions.md (D128) and the generated walkthrough IDs in `regression/ids/walkthrough.yaml`
(WALK-11585, 11614, 11724, 11753 name the old hub tile; the next walkthrough records the new
title). The catalogue still matches the manual check by its key `president's letter drafted
with live gemini on the poc` (regression/manual.yaml was not edited).

It **was not moved onto the layer**. Its approval is bound to the text's hash
and to its signer, it files a PDF, and it sends an HTML email. Moving its delivery would mean
rewriting those steps and their tests, which is not clean in this release. It keeps its own
approval and delivery. Its mailed copy goes through Paper mail's `_letter_pages`, so it gets the
first-page email box.

### 7. One owner by email is enough (D174, owner 2026-12-07)

"create a settings option to allow communication to go to just the homeowner with an email
address." Built as the governing rule `notices.one_owner_by_email_is_enough` ("A notice emailed
to one owner of a home counts for every owner of that home"):
- Off by default. It is in the Notices group, so it carries a citation, but saving without one
  is allowed, as for the other Notices rules. It is changed like every governing rule (board
  only, `community.manage_rules`, `rule_guard`, audited `community.rule_changed`). It shows on
  the Setup guide's Statements and notices step; that step's skip note now says each owner gets
  their own notice.
- **On:** for every owner communication, a home where at least one current owner gets it by
  email gets no letter for its other owners, even one at a different mailing address (said in
  the rule's help text). Each of them gets a delivery row (channel `none`, reason `one_owner`),
  and the page shows "Emailed to one owner (rule <citation>)". The rule and citation at release
  are kept on `CommunicationRelease` (migration comms 0043).
- **Paper statements** use who gets the statement email. An owner who asked for paper as well
  as the email keeps their own paper statement.
- **Bounce:** the existing fallback queues the letter for every owner of the home, at their
  mailing addresses (one letter per address, as Paper mail addresses a home's letters). Their
  rows turn into paper rows on the page.
- **Off:** each owner as before. The save-money box is unchanged.
- **Paper voting notices** are consistent: `governance.paper_voting.unreached_lot_ids` is per
  home already (one ballot per home). A home gets a paper voting notice only when no owner has an
  active login with an email address, independent of this rule and of notice consent.
- D174 (the coordinator: the mail-hold branch took D173).

## Files

**New:**
- `comms/owner_comms.py`, `comms/models_owner_comms.py`, `comms/owner_comms_views.py`
- `comms/background_kinds.py`
- `comms/migrations/0041_owner_communications.py`: five append-only tables with triggers, and
  `Mailing.created_by` made nullable
- `templates/comms/owner_communications.html`, `templates/comms/owner_communication.html`
- `comms/tests/test_owner_comms_083.py`, `comms/tests/notice_helpers.py`
- `regression/catalogue/owner_comms_083.yaml`

**Changed (layer and wiring):**
- `comms/models.py`, `comms/services.py`, `comms/urls.py`, `comms/apps.py`, `comms/tasks.py`
- `comms/bounces.py`, `comms/papermail.py`, `comms/papermail_views.py`, `comms/paper_statements.py`
- `comms/views.py` (announcement form)
- `core/policy.py`, `core/role_map.py`, `core/security_level.py`, `core/my_items.py`
- `core/navigation.py`, `core/environment.py`, `core/job_health.py`, `core/pdf.py`, `audit/actions.py`
- `community/services.py` (`owner_notice_plan`)

**Changed (sources):**
- `governance/services.py`, `governance/views.py`, `governance/agenda.py`,
  `governance/agenda_views.py`, `governance/agenda_sources.py`, `governance/apps.py`,
  `governance/background_kinds.py`
- `ledger/special_assessments.py`, `ledger/services.py`, `ledger/views.py`,
  `ledger/finance_gaps_views.py`, `ledger/background_kinds.py`, `ledger/apps.py`,
  `ledger/statement_email.py`, `ledger/former_owners.py`

**Changed (templates):** the meeting workspace, budget detail, special assessment detail, paper
mail detail and announcements.

**Demo and simulation:** `community/demo/states/governance.py`, `regression/simulation/scenario/*`.

**Docs:**
- `docs/claude/comms.md` ("Owner communications"; the email invitation box)
- `docs/claude/governance.md`, `docs/claude/finance.md`
- `docs/manual/board.md` (new section "Owner notices"), `docs/manual/finance.md`,
  `docs/manual/manager.md`

**Tests moved to the new flow:**
- `governance/tests/test_notice_background.py`, `ledger/tests/test_sa_notice_background.py`,
  `ledger/tests/test_budget_notice_background.py`: rewritten.
- `ledger/tests/test_assessment_fixes_082.py`: notice part rewritten.
- `comms/tests/test_bounces.py`: a new automatic-copy test; the D74 tests keep the manual path.
- `core/tests/test_prefer_email_box.py`: first page, wording, cost, invitation route, nothing cut.
- `operations/tests/test_compliance.py`: the manager now drafts; only the board approves.
- Call sites updated in:
  - `governance/tests/`: `test_governance`, `test_calendar_meetings`, `test_meeting_workspace_069`,
    `test_streamline`, `test_board_agenda`;
  - `community/tests/test_accounts`, `comms/tests/test_digest`, `ledger/tests/test_finance_gaps`.

## Tests

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `comms/tests/test_owner_comms_083.py`: 28 tests (authorization for every role, cross-owner
  access, writer and own-matter refusals, the High level, setup mode, audit, email/letter
  identity, bounces, reminder timing and cap, the meeting deadline warning, announcements,
  statements). All pass.
- The changed areas: about 2,400 tests across comms, governance, ledger, core, community,
  compliance and operations. After the fixes above, every failure from the first pass was re-run
  and passes.
- Full suite (local, `-n 6 --reuse-db`): 14,068 passed, 22 failed, 6 skipped (1 h 22 min). 21 were suite-wide guards the new layer had not met yet, all fixed in 299916b and the next commit, and their 11 files re-run: 1,617 passed:
  - mask-copy and reseed classification of the five new tables (`core/maskcopy_fields.py`, `core/keep_config.py`; 17 tests);
  - `docs/emails.md` rows for `owner_comms.deliver_emails` and `_remind` (the notice rows now point there);
  - US English ("canceled", "check", "mailing address"; the label also in the unreleased 0040);
  - "special assessment" explained on My account (a line from the base branch);
  - query budgets: My items reads owner notices in one query and the held mailings only when a mailing is open: board pages +2, manager pages +1, board lot list +1 more (order-dependent), with a history note.
- The 22nd, `core/tests/test_template_db.py::test_this_workers_copy_has_the_triggers_and_the_grants`, compares this run's id with the template database's: with `--reuse-db` the template is an earlier run's. Expected to pass on a fresh CI run, not confirmed locally.
- Lint: one E501 in `community/tests/test_config_transfer.py:32` is on the base branch, not this work (the ci stage passes).
- After the owner answers and the one-owner rule: core, governance, comms and community tests
  (`-n 6`) 10,132 passed, 5 failed. Fixed: the announcement PDF registered in the PDF house-style
  test. The three `core/tests/test_dr_test.py` failures were comms 0043 (then numbered 0042) being added during that
  run; they pass on a re-run. `test_template_db` fails only because the local run reused old test
  databases. Re-run of the touched files: 274 passed, plus board work orders +1 in the query
  budget (order-dependent, noted). The whole suite was not re-run after these; Bruce's run is
  the check.
- `python3 regression/run.py --stage ci` (last run after every change): 14 pass, 0 fail.

## Test IDs

**New test node IDs (for regression/ids):**
- `comms/tests/test_owner_comms_083.py::` every test in the file:
  - `test_a_drafted_notice_sends_nothing_until_approved`
  - `test_approval_sends_email_and_queues_paper_from_one_record`
  - `test_the_email_and_the_letter_carry_identical_words_and_facts`
  - `test_the_manager_drafts_and_prints_but_never_approves`
  - `test_owners_reach_nothing`
  - `test_the_writer_cannot_approve`
  - `test_high_security_needs_two_board_members`
  - `test_setup_mode_one_board_member_with_a_fresh_check_completes_alone`
  - `test_nobody_approves_a_notice_about_their_own_home`
  - `test_a_community_wide_notice_is_not_a_board_members_own_matter`
  - `test_withdraw_and_cancel_are_new_records`
  - `test_a_sent_notice_cannot_be_drafted_again`
  - `test_a_bounced_email_gets_the_same_notice_on_paper_once`
  - `test_reminders_on_day_3_then_every_3_days_at_most_3`
  - `test_a_missed_run_sends_one_reminder_not_several`
  - `test_the_my_item_turns_overdue_on_day_3`
  - `test_no_reminder_once_mailed_cancelled_or_with_the_service[mailed|cancelled|service]`
  - `test_reminders_stop_after_mailing_part_way`
  - `test_reminder_emails_and_audit_carry_no_personal_data`
  - `test_the_manager_drafts_the_meeting_notice_and_a_board_member_sends_it`
  - `test_a_meeting_notice_warns_before_the_notice_rule_is_missed`
  - `test_a_meeting_notice_already_sent_the_old_way_keeps_its_history`
  - `test_budget_notices_are_drafted_and_approved_and_may_go_again`
  - `test_an_announcement_also_mailed_waits_for_approval_then_goes_both_ways`
  - `test_an_unticked_announcement_publishes_at_once_as_before`
  - `test_paper_statements_go_out_with_the_statement_run_once_a_month`
  - `test_a_mailed_announcements_email_is_the_letters_full_text_with_a_link`
  - `test_a_mailed_announcement_offers_its_letter_as_a_pdf`
  - `test_the_announcement_pdf_names_no_owner`
  - `test_paper_mail_offers_a_hand_made_notice_only_for_one_sent_before_0_83`
  - `test_a_budget_notice_sent_before_0_83_is_offered_until_its_paper_is_prepared`
- `comms/tests/test_paper_statements.py`:
  - `test_batch_only_homes_with_a_balance_owed`
  - `test_by_default_only_homes_with_a_balance_owed_get_paper`
  - `test_the_old_due_or_activity_rule_is_retired`
- `governance/tests/test_presidents_letter.py::test_the_letter_is_called_the_annual_board_letter_everywhere_people_read`
- `governance/tests/test_notice_background.py`:
  - `test_drafting_sends_nothing[board|manager]`
  - `test_approval_queues_one_run_and_one_set_of_emails`
  - `test_the_worker_reports_progress_and_the_page_shows_it`
  - `test_a_restart_resumes_without_emailing_anyone_twice`
  - `test_others_neither_draft_approve_nor_watch[owner|auditor|anonymous]`
  - `test_an_executive_session_is_refused_before_drafting`
- `ledger/tests/test_sa_notice_background.py`:
  - `test_the_press_drafts_and_the_approval_sends_once[board|manager]`
  - `test_a_failure_part_way_resumes_without_a_second_record_or_email`
  - `test_others_neither_draft_approve_nor_watch[owner|auditor]`
- `ledger/tests/test_budget_notice_background.py`:
  - `test_the_press_drafts_and_the_approval_sends[board|manager]`
  - `test_others_neither_draft_approve_nor_watch[auditor|None]`
  - `test_the_adopted_notice_is_refused_for_a_draft`
- `ledger/tests/test_assessment_fixes_082.py`:
  - `test_the_assessment_page_links_the_notice_and_its_letters`
  - `test_only_the_board_approves_and_owners_never_reach_the_mailing`
- `comms/tests/test_bounces.py::test_an_owner_notice_that_bounces_is_mailed_on_paper_by_itself`
- `core/tests/test_prefer_email_box.py`:
  - `test_a_long_paper_mail_letter_keeps_the_box_on_its_first_page`
  - `test_the_box_invites_and_never_decides`
  - `test_the_box_states_the_cost_only_when_known`
  - `test_owners_without_a_sign_in_get_the_invitation_route`
- `operations/tests/test_compliance.py::test_the_manager_drafts_budget_notices_but_only_the_board_approves`

- `comms/tests/test_one_owner_rule.py::` every test in the file (10):
  `test_the_rule_is_off_by_default_cited_and_on_the_notices_step`,
  `test_only_the_board_changes_it_and_it_is_audited`,
  `test_off_every_owner_gets_their_own_notice`,
  `test_on_a_home_with_an_emailed_owner_gets_no_letter`,
  `test_on_an_owner_at_another_mailing_address_gets_no_letter_either`,
  `test_on_a_home_where_nobody_gets_email_still_gets_every_letter`,
  `test_on_a_bounced_email_sends_the_letter_to_the_homes_owners`,
  `test_the_rule_as_it_was_at_release_is_kept`, `test_owners_reach_none_of_it`,
  `test_paper_statements_follow_the_rule`

**Removed or renamed test node IDs** (retire their IDs; never renumber):
- `comms/tests/test_paper_statements.py::test_batch_only_homes_with_due_or_activity` (UNIT-8289;
  now `test_batch_only_homes_with_a_balance_owed`)
- `governance/tests/test_notice_background.py`:
  - `test_the_press_queues_the_notice_and_sends_nothing_inline`
  - `test_a_double_press_makes_one_run_and_one_set_of_emails`
  - `test_only_the_board_sends_or_watches_the_notice[*]`
  - `test_an_executive_session_is_refused_before_queueing`
- `ledger/tests/test_sa_notice_background.py`:
  - `test_the_press_queues_once_and_the_page_shows_progress`
  - `test_only_those_who_levy_send_or_watch`
- `ledger/tests/test_budget_notice_background.py`:
  - `test_the_press_queues_the_notice_and_the_page_shows_progress`
  - `test_a_double_press_is_one_run_and_one_email_each`
  - `test_a_failure_is_plain_and_a_second_press_resumes`
  - `test_only_the_board_sends_or_watches_it[*]`
  - `test_the_adopted_notice_is_refused_for_a_draft_before_queueing`
- `ledger/tests/test_assessment_fixes_082.py`:
  - `test_the_worker_run_queues_one_mailing_even_when_it_resumes`
  - `test_only_the_board_sends_and_owners_never_reach_the_mailing`
- `core/tests/test_prefer_email_box.py::test_a_long_paper_mail_letter_moves_the_box_to_a_new_page`
- `operations/tests/test_compliance.py::test_only_the_board_sends_budget_notices`
- The unreleased B082 approval tests (`comms/tests/test_letter_approval_082.py`) never reached
  main.

Catalogue entries were updated for the changed features in `background_work.yaml` and
`assessment_fixes_082.yaml`.

## Manual checks wanted (regression/manual.yaml)

1. **Print a letter.** Print one Paper mail notice letter and one paper statement on real paper:
   - The email box is on page 1.
   - It is obvious (heavy rule, larger title).
   - Every line reads in full.
   - The address still shows in the window envelope.
   - The statement's remittance slip still tears off at the foot.
2. **The QR code.** Scan the box's QR code with two phones:
   - It opens the portal's /email page.
   - Signed out, the sign-in page explains the invitation code.
   - Signed in, it opens My profile's email-notice choice.
3. **The cost line.** With a print-and-mail service chosen, it shows the letter price from
   Community settings. Printing it yourself shows no figure.
4. **The approval flow on a phone and a desktop.**
   - The manager drafts a meeting notice.
   - A board member approves from My items.
   - The notice page shows the email and how each home gets it.
   - Paper mail shows the queued letters linked back to the notice.
5. **Reminders.** On the test box, with a sysadmin running the paused job by hand, a reminder
   email reads well, names no owner, and its link opens the notice after sign-in.
6. **Setup mode.** The only board member approves alone after the passkey prompt. The approval is
   listed under setup mode's "approved alone".
7. **Statements.** After a month's charge posts, the paper statement batch appears by itself on
   Paper mail ("Mail the paper letters for the paper statements …"). A rerun adds nothing.
   Only homes owing are in it until **Mail statements to every paper home** is turned on.
8. **A mailed announcement.** An owner who chose email gets the full text and a working link, with
   no attachment; on a phone and a laptop, **Download as PDF** on its page opens a letter with the
   letterhead, the text and the signature, and no owner's name or address.
9. **Annual Board Letter.** On a laptop and a phone, the hub tile, the page headings, My items and
   the owner's email all say "Annual Board Letter".

## Persona scenarios (for the persona suite, now 0.84.0)

1. **Manager drafts the annual meeting notice** (manager, desktop): meeting workspace → Draft the
   notice. Expect:
   - the notice page "Waiting for approval";
   - no email sent;
   - the approve button absent; the manager sees why.
2. **Board member B approves** (board, phone): My items → "Approve the notice of …" → Approve.
   Expect:
   - "Approved and sent";
   - the progress panel finishing "Emailed N owner(s)";
   - "How each home gets it" listing email and paper homes;
   - Paper mail's queued mailing linked back.
3. **Writer tries to approve** (board member A who drafted it): refused with "You drafted this
   notice; another board member approves it."
4. **High security level**: two board members approve; after the first the page says
   "1 of 2 approvals so far".
5. **Own home** (a special assessment charged to only some homes, approver among them): refused
   with the own-matter note. Another board member approves.
6. **Nobody mails the letters**:
   - day 3, 6 and 9: the board's reminder emails "Reminder 1/2/3 of 3";
   - then no more emails; "Mail the paper letters for …" stays overdue on My items;
   - marking them mailed ends it.
7. **Meeting close to its notice rule**: approved 2 days before the rule date. Expect the warning
   email the day before ("Mail the paper notice now"), then the usual reminders.
8. **Bounced email** (an owner on email whose address bounces):
   - the same notice is queued on paper for that home;
   - My items "Mail the paper copy of …";
   - the notice page says "Email bounced: paper copy".
9. **Announcement by mail** (manager): ticks "Also mail this to paper homes". Expect:
   - nothing published until a board member approves;
   - then the dashboard, the link email, and the letters with the same text.
10. **Paper owner receives the letter** (owner on paper, desktop): the letter's page 1 box shows
    how to switch; /email leads to My profile; choosing email takes effect for the next notice.
    Nothing switches by itself.
11. **Owner B, cross-owner**: every notice URL is 403/404; the delivery rows are never visible.
12. **Monthly statements**: after posting, the paper batch appears with no approval. A former
    owner who still owes and chose paper gets their own letter in the same run.

## Open questions for the coordinator / owner

1. **Fresh second factor on approval:** resolved. The coordinator confirmed D168 (2026-12-07): no
   fresh check on approvals, except when one board member completes one alone in setup mode.
   "A board member other than the writer approves" holds at every security level (setup mode
   excepted, D112). Replacing the unreleased comms 0040 was confirmed. Built that way.
2. **Announcements by mail, email side:** answered ("yes, but with a link, and the ability to
   download a PDF version (don't email it)"). Built: section 3.
3. **Paper statements:** answered ("only for people with a balance by default, all by option";
   the service send stays a board click). Built: section 4.
4. **Hand-made meeting and budget notices:** answered ("OK"). Paper mail offers them only for a
   notice sent before 0.83.0 whose paper is still to prepare (`papermail.legacy_meetings`,
   `legacy_budget_notices`); the new-mailing page refuses the others; tested.
5. **The President's letter:** answered ("Change it to 'Annual Board Letter' - but yes"; stays
   separate for now). Renamed: section 6.
6. **The simulation:** Bruce reports on it.
7. **Mail hold (claude/b083-mail-hold):** every send here goes through Django's mail
   (`send_mail` and `comms.notify`) and Paper mail's existing service send, so a hold at the
   transport layer covers them. Nothing new sends around them.

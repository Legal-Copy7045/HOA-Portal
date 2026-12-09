# Release 0.88.0 integration

Integration branch `claude/integ-0880`, from `origin/main` 0.87.0 (`1e98586a`). Integrator: Opus. Owner: release as soon as possible, decided overnight, no hold-ups. Builders: Opus for ARC, home and profile, manager records and the nightly walkthrough; Sonnet for polish.

Every builder branched from the 0.87.0 integration branch, which was squashed into main as `1e98586a`, and carries its pre-squash commits. Each branch was therefore merged as main plus only its own diff: a 3-way merge against the integration commit it last contained (`a4e478d`, "Release 0.87.0: security review logged", has main's exact tree), so no pre-squash history reached `claude/integ-0880`, which is one commit per step on top of main. For each merge, the branch's own diff (from that base to its head) was checked to reverse-apply cleanly on the result.

| # | Branch | Head | Builder model | What |
|---|---|---|---|---|
| 1 | `claude/b088-arc` | `f0030ba` | Opus | ARC owner feedback: votes kept on referral, another reviewer asked first, Who can vote and Remind, neighbors asked by email or mail, draft file removal, upload errors in place |
| 2 | `claude/b088-home-profile` | `98b45e7` | Opus | My home, My profile and My account owner feedback: own name only, transfer request, profile redesign and photo, everything by mail without email consent, upcoming charges |
| 5 | `claude/b088-nightly-walk` | `3cd77c0` | Opus | Nightly walkthrough on the owner's PC with its own runner and report |
| 3 | `claude/b088-manager-records` | (pending) | Opus | |
| 4 | `claude/b088-polish` | (pending) | Sonnet | |

## 1. ARC (`claude/b088-arc`, Opus)

- Base `570c4c6`. Migration `arc/0024_vote_reminder_file_removal` (after `arc/0023`, with `documents/0014`).
- Conflict: `docs/manual/arc.md` (Draft and Neighbor acknowledgments). Main's menu path (My home > Home change requests (ARC) > Start a home change request) and the owner's "Send to my neighbors" button were kept, with the branch's new paragraphs (draft file removal, upload errors, the neighbor email, the one-row actions).
- For the owner (from the handback): an ARC approval no longer needs a governing citation; a denial and an appeal decision still do. This is a governance-rule change made on the owner's words; the builder asks the owner to confirm that a denial still needs one.
- IDs: UNIT-20740..20774, SCN-6285..6294 (the handback's UNIT-19600.. were taken). Manual checks MAN-780..787 in `regression/manual.yaml`. Catalogue `regression/catalogue/arc_owner_feedback_088.yaml` (by `match`, as the other catalogues).
- Gate (`run.py gate arc/tests regression/scenarios/test_area_governance.py`, tests as `nobody`): passed.

## 2. My home, My profile and My account (`claude/b088-home-profile`, Opus)

- Base `b08ee31`; merged cleanly. Migration `community/0047_transfer_request` (after `0046_one_delivery_choice`).
- Decisions: addenda to D183 and to D41/D167 only; no new D number (main's highest stays D186).
- IDs: two renamed tests keep their IDs (UNIT-19039 `test_never_answered_everything_by_mail_statements_included`, UNIT-2506 `test_the_statement_email_waits_for_the_email_choice`); removed tests keep theirs, never reused. New: UNIT-20775..20828, SCN-6295..6335. Manual checks MAN-800..807 (keys as the branch's catalogue names them).
- Found at the gate and fixed here: the board's My items (on every board page) built every paper-statement letter's address to decide whether "Prepare this period's paper statements" was due. Since every owner without the email choice now gets paper, that grew by about four queries per owner and failed the People page's query budget (`test_people_homes_roles.py::test_query_count_*`, 296 queries against 216). `comms.paper_statements.due_item` now asks `community.services.any_paper_statement` (two queries); new test `test_my_items_asks_whether_anyone_gets_paper_in_two_queries`.

## 5. Nightly walkthrough (`claude/b088-nightly-walk`, Opus)

- Base `48faad4`; merged cleanly. Adds `.github/workflows/nightly-walkthrough.yml` and `.github/scripts/nightly_walk.py`: under `.github/changes.yaml`'s pins group, so this release's pull-request tests run on GitHub's runners.
- `run.py --stage ci`: bandit B105 flagged two dictionaries of status words in `regression/nightly_report.py` as passwords; marked `# nosec B105` with the reason. Then 14/14.
- Catalogue: the first entry still said hoa-local and port 55435 (superseded by the branch's update 2: its own runner hoa-walk, Postgres in the job's container); corrected; `since` written as 0.88.0; a manual-only entry for MAN-860..866 added.
- IDs: UNIT-20829..20855. Manual checks MAN-860..866 with short keys ("nightly walkthrough: ..."), the handback's sentences as their checks.
- Action needed (optional, after installing): the owner's second runner (hoa-walk) and the repository variable NIGHTLY_WALK=on (in the changelog). The handback's two report screenshots (`HANDBACK_nightly_walk_088/*.png`) are not kept in the repository.

## Integrator's fixes (0.87.0 review lows)

- `comms/delivery.py`: an Amazon SES queue report whose `mail.timestamp` is more than five minutes in the future (`FUTURE_SKEW`) is deleted unread and stores nothing, for a known message or not; a smaller clock difference is still read. Test `comms/tests/test_ses.py::test_a_report_dated_in_the_future_is_dropped_unread`.
- `documents/retention.py`: with `records.dispose` set to one board member, a proposer confirming their own disposal once its notice is over (before the delayed step runs, or with no notice) goes through `approval_rules.starter_alone` (fresh check) and `record_alone` (recorded by name, emailed to the board), like the other one-person sites; while the pending step's notice runs, the proposer is told when it takes effect as before. Tests `test_at_one_the_proposer_confirms_alone_after_the_notice_recorded_and_emailed`, `test_at_one_the_proposer_still_waits_for_the_notice`.

## Tests

Local Postgres 16 in memory (CI's settings), Python 3.13, 16 cores.

- Gate after item 1: lint, migrations, secrets (gitleaks) pass; tests passed.
- Gate after items 1, 2 and 5 and the two fixes (`run.py gate` + `community/tests`, the branches' changed test files, `comms/tests/test_ses.py`, `documents/tests/test_retention_levels.py`, `regression/tests/test_nightly_walkthrough.py` and the changed persona modules, `-n 6`): lint, migrations, secrets pass; 6,248 passed, 4 failed: the two People query-count tests (fixed above) and two retention tests (the integrator's first version read the row's notice, which this row keeps on its delayed step; fixed, 7/7 pass). The affected files re-run after the fixes: 113 passed.
- `run.py --stage ci`: 14/14 (after the bandit note above).

## Appendix A: HANDBACK_arc_088.md (verbatim)

### Handback: b088-arc (0.88.0, owner feedback from the dev site, 2026-12-08 late evening)

Branch `claude/b088-arc` from `origin/claude/integ-0870`. Migration `arc 0024_vote_reminder_file_removal`
(two append-only tables with triggers). No comms migration. No VERSION, CHANGELOG, ids,
manual.yaml or RUNS.md edits: proposed IDs, manual checks MAN-780..787 and a catalogue entry are in
`HANDBACK_arc_088_ids.yaml`.

#### The owner's questions, answered from the code

**Q5. "If I add a new neighbor, do they get the same email as the auto-added neighbors?"**
Yes, the same email, but before this release a home added by hand after the neighbors had been
asked was not emailed at all. It stayed "not asked yet" until someone pressed "Send a reminder".
Plan neighbors and affected homes were emailed through `signoffs.send_signoffs`, and that function
was the only way any neighbor got an email. The "Add" path (`add_signoff_lot`) only put the home on
the list. Now:
- A home added once the request has left draft is asked at once: emailed if its owners have a
  login, otherwise counted as asked on the paper form.
- Every neighbor gets one new email, whichever way they were added. The deadline reminders use the
  same email (`signoffs.neighbor_request_email`). It covers:
  - a greeting by name;
  - who is asking (the association's ARC) and why this person (next door or nearby);
  - what to do: read the description and plans, then say whether they have concerns, commenting
    if they like;
  - that their view informs the committee and the committee decides;
  - the respond-by date, and what happens if they don't answer (the `arc.signoff_on_no_response`
    rule);
  - a **Review the plans and respond** button (online is the preferred way);
  - that a paper form is available, from the recorded contact.

  The email carries no plans and no personal details, only the address and the link. There was no
  legal notice text in this email.

**Q7. "Who does the decision so far go to? Are board members automatically ARC reviewers?"**
No. `arc.decide` belongs to the ARC reviewer role only (`core/policy.py`). The decision goes to the
ARC reviewers who are not recused (`arc.services.eligible_ids`). Board members have `arc.view_all`,
so they see "The decision so far" read-only. They vote only in two cases:
- when the request is referred to a board meeting (fewer eligible reviewers than
  `arc.approvals_required`);
- on an appeal (board members who took no part).

A board member becomes a reviewer only if the board appoints them to the ARC under People. My items
asked only the reviewers, and asked board members only after a referral.

#### The bugs

**Item 8 (serious): an ARC member's vote was taken away and asked for minutes.**
The cause has three parts:
- `_vote` called `refer_if_short` *before* checking the vote, outside any transaction. With one
  eligible reviewer and the rule needing two, the reviewer's own click referred the request to the
  board meeting.
- The referral then made `eligible_ids` board-only. The reviewer's vote was refused ("Only a
  committee member who is not recused can decide"), but the referral, agenda item and audit stayed:
  the half-way state.
- After that, `decide()` required `arc.appeal_decide` and the minutes reference from anyone voting.
  The owner, who is board and ARC, then got "Give the board meeting's minutes".

Separately, `_check_common` refused an approval with no citation when the review-days rule had
none.

The persona suite did not catch this because `test_a_with_too_few_reviewers_the_board_decides_at_its_meeting`
asserted the refusal as intended (BUG-005's design).

The fix:
- **A committee member not recused always votes on the review, referred or not, with no minutes
  reference.** A referral adds the board members not recused. Only a vote cast at the meeting needs
  the minutes reference (`needs_meeting_reference`: a board member who is not an eligible
  reviewer), and only that voter's form shows the field (it is required there). A committee
  member's vote never stores a meeting reference.
- The need is min(rule, eligible), as before.
- One transaction from locking the request, through the referral, to the vote. A refused vote
  leaves nothing behind: no vote, no referral, no agenda item, no audit.
- A board member voting while the committee can still decide alone is refused as before (403). If
  their vote would itself refer the request, they need `arc.appeal_decide` and the minutes.
- **Citation**: an approval needs none (the review-days rule's citation is used when it has one; an
  empty citation leaves the letter's "Governing provision" line out). A denial and an appeal's
  decision still cite the governing section. This is a governance-rule change made on the owner's
  explicit words, so please confirm the denial still needs one.
- My items: committee members keep "Your vote is needed" on referred requests. Board members get
  the meeting item. A person who is both gets one item.
- Tests: `arc/tests/test_owner_feedback_088.py` (each path). The changed tests are
  `test_two_votes_send_back.py::test_too_few_eligible_goes_on_the_board_agenda` and
  `test_vote_matching.py::test_a_referred_request_asks_the_board_and_keeps_the_reviewers`. In the
  persona suite, the too-few-reviewers scenario now walks the owner's exact path: the lone reviewer
  votes with no citation, the vote counts, a board vote without minutes is refused and changes
  nothing, and the board vote with minutes decides. The approvals-required variant changed to match.

**Item 6: "after I click send by email, it still says 'not yet asked'".** There were two faults:
1. The card's **Send by email** was the generic `{% send_document "arc_signoff_form" %}`. Its
   addressee was **the applicant** (`comms/sendable.py`: `people=[applicant]`), so the form PDF was
   emailed to the applicant and no neighbor was asked or marked asked. The roadmap had said
   "mailed to a neighbour".
2. A home added by hand after the ask was never sent anything (see Q5).

The fix:
- **Send by email** on the card is now `send_signoffs`. It emails each waiting neighbor with a
  login their review link and marks the others asked on paper. It reads "Send a reminder by email"
  once everyone has been asked.
- The `arc_signoff_form` send kind is now **mail only**. It goes to the current owners of the
  waiting homes, each at that home (new `Document.people_lots`), only while the request waits for
  its neighbors, and a mailing marks those homes asked (`Document.after_send`).
- Neighbors' names are not listed on the card (`compact`), so an ARC reviewer still sees no owner
  names (owner 2026-12-08).
- Tests cover adding a home later, Send by email, Send by mail, and that the applicant is no longer
  addressed.

#### The other items

1. "Start a home change request **(ARC)**" on the Requests page and the ARC list (button and
   heading).
2. **Upload errors beside the upload.** A refused upload's message is tagged and shown beside the
   control that failed (`partials/upload_errors.html`): the draft checklist's Add files, the Plans
   and photos card, Township permits, and the signed paper form upload (its "More options" opens).
   The top summary stays, and the redirect opens the page at that area (`#add-files`, `#arc-files`,
   `#permit`, `#signed-form-upload`). The decision form's errors open at `#decide`.
   `attach_many(error_tags=)` is a small, backward-compatible addition in `documents/attachments.py`.
3. **Remove a file, draft only.** An owner of the home (as for editing the draft; `arc.submit`),
   only in draft, from Plans and photos:
   - an append-only `ArcFileRemoval` (DB triggers);
   - the Attachment itself is never deleted (append-only, every version kept);
   - the file is hidden from the request's list, the neighbors' page, and the neighbors' file URL
     (404);
   - "Removed from the draft (n)" lists name and date;
   - acknowledgements already sent are asked again, as when a file is added;
   - audit `arc.file_removed`.

   Board, manager, reviewers and other owners are refused, and so is anyone after the draft.
4. **Acknowledgments card.**
   - The actions are one `.decide-row` like 0.86.0's approve and decline rows: Send by email, the
     mail class beside Send by mail, Print a paper form. Buttons are the same 44 px size and wrap
     to full width on a phone.
   - Status chips and badges never wrap (`white-space: nowrap` everywhere). I removed the
     `white-space: normal` overrides, including the 2026-12-04 phone rule, which is superseded by
     this owner instruction. A chip is at most its row's width, and the row moves it to its own
     line. The two CSS tests that asserted wrapping were updated.
5. The email (see Q5).
7. The decision panel now shows **Who can vote**:
   - each eligible person (never a recused one), "Committee member" or "Board member, at the board
     meeting", Voted or Not voted;
   - a **Remind** button per non-voter for board, ARC and the manager (`arc.intake`, not recused,
     never oneself);
   - the reminder is an email with the link (`send_now`), at most once a day per voter, request,
     stage and round (append-only `VoteReminder`), audited `arc.vote_reminded` with the voter's id;
   - the owner and the auditor get no button (a POST changes nothing).

   My items: see item 8.
9. The long paragraph is now one line ("On the next board meeting's agenda: too few members could
   decide it. Decided when 2 agree.") plus a **How this works** disclosure.

Staff "What do you want to do?" card for ARC: checked. The ARC steps there are Complete (start
review), Return as incomplete (its note is the reason, kept in history) and Withdraw. There is no
separate "ask the owner" step that duplicates the conversation, so the 0.86.0 "one place for
messages" pattern already holds. No change. Records requests left to their builder.

#### Docs
- `docs/claude/governance.md`: ARC workflow (removal, upload errors, voting, reminders), the
  acknowledgement email and card.
- `docs/claude/comms.md`: the neighbor form's send kind.
- `docs/manual/arc.md`.
- `regression/catalogue/arc_two_votes_056.yaml`: the BUG-005 wording.
- No new settings, so nothing for the setup wizard. Reminders and removals are not elevated actions
  (no second person, notice or wait), so nothing for the Approval rules registry.
- URL matrix: `arc_file_remove`, `arc_remind`.

#### Coordinator follow-up (owner 2026-12-08, "do all three in 0.88.0")
1. **Ask for another reviewer first.**
   - When a review is short of reviewers, a vote or the daily sweep records it
     (`ArcRequest.reviewer_short_since`, in migration 0024; audit `arc.reviewer_shortfall`).
   - The board's My items reads "ARC request #N needs another reviewer (X of Y eligible)", links to
     People, and gives the day it would go to the board.
   - The request is referred only if it is still short on `referral_date`. That date comes from a
     new cited governing rule, **`arc.refer_days_before_deadline`, default 5 business days** before
     `review_due_on` (minimum 1, maximum 30; Setup guide and Community settings, with PA guidance).
     It is never the day the review started; with no deadline, never on the first day.
   - Enough reviewers again before then (one appointed, or one no longer recused) clears it on the
     next vote or daily sweep (audit `arc.referral_cancelled`).
   - Appeals still refer at once.
   - A board member cannot vote until the referral is real (403). `refer_if_short` itself still
     refers at once; only the demo and the simulation call it directly.
2. **`arc.approvals_required` = 1** was already allowed (minimum 1). Its help now warns that one
   member decides alone with no second check, and lowering it stays a loosening (`rule_guard`).
   Unit test: one reviewer decides alone. The persona variant already walks 1, 2 and 3.
3. **Why someone can't vote**: the panel lists recused reviewers (and board members once referred,
   or on an appeal) with "Recused: the applicant", "Recused: owns or lives at the home", "Recused: a
   neighboring or affected home" or "Took part in the original decision". There is no Remind button
   for them.

Item 8 holds with all of this: a committee member not recused never needs a citation, and the
minutes reference is asked only for a vote at a board meeting after a real referral. Tests cover
the deadline-near referral, the cancel, the first-day rule, the business-day count, 1 required and
the reasons. A new persona scenario walks "ask first, appoint, cancel, the committee decides"; the
referral scenarios set the deadline near first.

Not mine, but it fails on the base branch: `community/tests/test_pa_law.py::test_every_setting_has_guidance_and_every_group_a_note`
(`email.daily_limit` and `email.monthly_limit`, added on integ-0870, have no `pa_law` guidance).

#### Checks run (Postgres 16 local, 4 cores, final head)
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest arc/tests community/tests core/tests/test_url_matrix.py`, the two CSS tests,
  `comms/tests/test_document_send.py` and `audit`: 4,257 passed. The 3 reviewer-coverage
  failures were wording and are fixed (37 of 37 re-run). The pa_law failure is the base-branch one
  above.
- Persona suite migrated from zero (`HOA_TEST_DB_TEMPLATE=0`), `--shard 0/2` and `--shard 1/2`,
  `-n auto --dist worksteal`: 3,101 + 3,102 passed. One guard failed: `test_variants_guard`
  [arc.two_votes] needed the new rule declared. It is now declared in `matrix.NOT_VARIANTS` with
  its reason, and the guard passes (55 of 55). The full persona run was not repeated after that
  one-line declaration.

## Appendix B: HANDBACK_home_profile_088.md (verbatim)

### Handback: 0.88.0 My home, My profile and My account (claude/b088-home-profile)

Owner feedback from testing (2026-12-08), items 1 to 8, plus the coordinator's
follow-ups (the owner's My profile mockup, second version, and the profile photo).
Base: `origin/claude/integ-0870`. No VERSION, CHANGELOG, `regression/ids/*`,
`regression/manual.yaml` or RUNS.md edits: proposed IDs are in
`HANDBACK_home_profile_088_ids.yaml`.

Migration: `community.0047_transfer_request` (one file: the `transfer` action and
`settlement_date`; the profile photo fields on `ContactProfile` and its history;
a data step turning a stored `statements.paper_frequency` "off" into "monthly").
No ledger migration. Nothing changes in the ledger.

#### What was built, item by item

1. **Change my name** left My home and is on My profile (About me). Each owner on the
   deed asks only for their own name (`name_changes.request_own_name_change`;
   `request_account_change` now refuses anyone else's: "You can ask to change only
   your own name"). **Behavior change:** one's own name used to change at once; it is
   now a request a board member other than the person approves (the coordinator's
   "the board still approves"). Co-owner renames are gone. 0.86.0's "Are you trying
   to change ownership?" prompt stays, now with three answers: **Yes, the home is
   being sold** (opens Request a transfer, buyer filled in), **Yes, an owner joins or
   leaves the deed** (opens the deed change, Add an owner filled in), **No, it's my
   name** (sent, flagged for the board). Household members and contacts are pointed
   to the board (`request_own_name_change` needs an owner on the deed). The old page
   `owner_name_change` (by ownership id) is removed; the new one is `my_name_change`
   (no id). Ask to add someone is above the deed change.
2. **Household members**: one list of everyone on the account, each with a role badge
   (Owner on the deed + how they hold it; Household member; View-only contact; Tenant).
3. **Request a transfer to a new owner** beside **Ask to change the owners on the
   deed** (which now says it is for corrections and adding or removing a co-owner,
   not a sale). The request (action `transfer`: expected closing date, buyers if
   known, a note; one waiting per home) goes to the board; ticked, it also asks for
   the resale certificate as the owner (`ledger.services.request_resale`, offered only
   with `resale.request` and no open certificate). It has **no Approve**: the board's
   card shows **Start the transfer** (`lot_transfer_sale?from_request=<id>`, closing
   date prefilled; hidden on one's own home), and recording the sale with Transfer to
   new owner closes it as approved by the recording board member
   (`community.services.close_transfer_requests`, audit `account.change_decided`
   `how=transfer_recorded`). Decline and withdraw work as for any request. The D167
   transfer rules are unchanged; nobody acts in another's name.
4. **Install the app** removed from My profile (the PWA manifest stays; browsers can
   still install).
5. **My profile redesign** built to the owner's mockup (second version): a header with
   the photo or initials circle, name, role and home; six cards two by two (one column
   under 820 px): About me (Change my name), How we reach you (the one delivery choice,
   a summary of what is on file, **Edit contact details** folding the full email,
   phone with text alerts, and mailing address forms; opens itself for a bounce or an
   address to check), Owner directory (owners only: listed, also email, phone, photo;
   Save listing), Email updates (summary, **Change email updates** folds the choices,
   push on this device), Sign-in and security (On/Off chips, Manage sign-in), Words and
   data (finance words, Download my data); then Appearance across with the mode as a
   segmented control and the seven schemes plus Site default as round swatches,
   centered on a phone. The mailed-letter "Get our letters by email" block stays at
   the top; tenants get no delivery choice and no directory card. The directory and
   email-update cards save separately (`update_my_profile(in_directory=None)` leaves
   the listing as it is).
   **Profile photo** (new): set, replace or remove one's own (JPEG/PNG up to 5 MB,
   type-checked, scanned before decoding, re-encoded as a square 512 px JPEG without
   EXIF or GPS, private storage, old file deleted after commit); served only to the
   person, or to `directory.view` holders while the person is a current owner listed
   with **Also show my photo** (off by default for everyone, new people included);
   anyone else 404; never in emails or the export (only `has_photo`); maskcopy CLEAR;
   audit `profile.photo_set` / `profile.photo_removed` (person id only). Photo views
   are not audited (one event per face on the directory page); say if you want them.
6. **Without email consent, everything by mail** (reverses 0.86.0): `statement_by_email`
   is a login with the email choice; mail or never answered means the paper statement
   for owners on the deed, whatever the setting; the statement email goes only to those
   who chose email (household members and contacts too; they never get paper). Removed:
   `paper_statements_on`, My profile's "we keep emailing" line, the statement email's
   "You chose mail" footer. **The paper-statements setting:** paper statements are now
   always on; `statements.paper_frequency` keeps only monthly (default) or quarterly;
   "off" is gone (a stored "off" became "monthly" with a note and a history row). The
   D178 release re-check skips a statement for anyone without "email". D44 unchanged.
   **Trade-off:** a household member or contact who never answered stops getting the
   statement email until they choose email.
7. **Upcoming charges (next 90 days)**: every charge due in the next 90 days
   (`ledger.services.upcoming_within`: dues, special assessment and payment plan
   installments; the credit drawn down as before).
8. **Special assessment card**: share, then "N of M payments made · due monthly on the
   7th · next $X on <date>" (`special_assessments.progress` / `cadence`), the schedule
   behind **Show the schedule**.

#### Tests and suites

- New: `community/tests/test_transfer_request.py`, `community/tests/test_profile_photo.py`,
  `ledger/tests/test_home_profile_088.py`; reworked `community/tests/test_owner_name_change.py`,
  `community/tests/test_delivery_choice.py`, `ledger/tests/test_statement_email.py`;
  updated `core/tests/test_url_matrix.py` (`my_name_change`, `my_photo`, `profile_photo`),
  `core/tests/test_long_pages_068.py`, `core/tests/test_walkthrough_068_words.py`,
  `comms/tests/test_pwa_push.py`. Cross-owner, ownership transfer, recusal (own home,
  own name) and audit covered.
- Persona suite: `regression/scenarios/test_home_profile_088.py`, five functions
  (`names.own_only`, `account_change.transfer_request`, `profile.cards`,
  `statements.no_consent_by_mail`, `my_account.upcoming_and_special`) with decisions;
  `statements.monthly_paper`'s variant is now monthly/quarterly.
- Catalogue: `regression/catalogue/home_profile_088.yaml` (new); `delivery_choice_086.yaml`
  entries updated for the reversal.
- Docs: `docs/manual/owners.md`, `board.md`, `finance.md`; `docs/claude/authorization.md`,
  `comms.md`, `ui-navigation.md`; `docs/decisions.md` addenda to D183 and to D41/D167.

#### Results (on the final head, base `origin/claude/integ-0870` b08ee31 merged in)

- **Gate** (`regression/run.py gate`, own test paths, tests as `nobody` as CI runs them):
  lint clean, migrations no changes, secrets (gitleaks) none, **2866 passed**.
- **Persona suite as CI**, each worker migrated from zero (`HOA_TEST_DB_TEMPLATE=0`, fresh
  database names), `--shard K/2 -n auto --dist worksteal`: shard 0 **3177 passed**, shard 1
  **3176 passed**. Shuffled once (`SCENARIO_SHUFFLE=2026`, `-n 4`): **6353 passed**.
- Changed areas' unit tests (profile, delivery, statements, paper statements, URL matrix,
  maskcopy, audit, checklist and neighbours): all pass (2448 + 162 on reruns after fixes).
- Found and fixed on the way: the Getting started "Email updates" step closed itself for anyone
  not on email (now only an explicit mail choice skips it); a scenario leak of my own (it
  refreshed the shared persona Person, so a renamed name outlived the rollback).
- Not run: the whole unit suite at once, and the mutation check for the five new functions.
- Merge note: `regression/scenarios/matrix.py` conflicted with the integration branch's B087
  walks (both appended functions and decisions at the same place); kept both, 208 functions,
  each with a decision.

#### For the integrator

- Retired test IDs and renamed tests are listed in the IDs file.
- Manual checks MAN-800..MAN-807 proposed (names match the catalogue).
- The mutation check was not run for the five new functions.

## Appendix C: HANDBACK_nightly_walk_088.md (verbatim)

### Handback: nightly walkthrough on Bruce (0.88.0, branch claude/b088-nightly-walk)

Base: origin/claude/integ-0870 (48faad4). No VERSION, CHANGELOG, regression/ids, manual.yaml or RUNS.md edits.

#### What was built
- `.github/workflows/nightly-walkthrough.yml`: 07:31 UTC daily (2:31 AM ET) on main, plus `workflow_dispatch`
  (`ref` branch name, default main; `runner` pc|github; `force`). One job, `contents: read`, 180 min,
  concurrency `nightly-walkthrough` (no overlap). Guard: this repository only, and `LOCAL_RUNNER != 'off'`
  unless runner github. Runs on `["self-hosted","hoa-local"]`, or `ubuntu-24.04` with runner github.
  The ref is validated as a plain branch name (no `refs/`, no `pull/`) before checkout; a non-main branch
  that changes the `pins` group is refused on the PC before anything is installed (EXP-001) - rerun with
  runner github. Actions reuse the repo's existing pins (checkout v7.0.1, setup-python v7.1.0,
  upload-artifact v7.0.2). Never on pull requests or pushes; not in ci-result.
- Skip when walked: `.github/scripts/nightly_walk.py due` - a marker per commit in
  `<runner work>/_hoa_nightly_walk/<repo>/<sha>`, written only after a successful upload (`mark`).
- Database: `test_database.sh` (in-memory Postgres) on port 55435 (CI 55432, sim 55433, mutation 55434);
  new `REGRESSION_PG_PORT` in `run.py`'s `_demo_site` (default 5432, unchanged behavior elsewhere).
- Walk: `python regression/run.py --stage walkthrough` (continue-on-error; failing checks are the report's job).
  Layout-check hook: every per-page check named `<role> <width>: <page> <check>` (the walkthrough.js convention)
  attaches to its page automatically, so b088-polish's new checks (round radios, chips nowrap, aligned
  action rows, event titles, phone overflow) appear with no change once merged.
- `walkthrough.js`: `readMenu` now also records `name` (the persona's display name from the sidebar).
- `regression/nightly_report.py`: builds `report.html` (header: date ET/UTC, commit, ref, version, time
  taken, counts; summary: errored pages, failing checks; index by role; per page: URL path, title, role and
  persona, desktop+phone screenshots side by side, click to enlarge, checks failures first, passes folded),
  `walkthrough.json` (schema `nightly-walkthrough/1`: roles -> pages {url, requested, title, status,
  screenshots, checks}) and `shots/` (JPEG q72, re-encoded so no metadata). URLs: path only, token-like
  parts -> `{token}`, risky query keys dropped; the demo server address is scrubbed from check details.
  Drops run.py's "not produced by this run" placeholders (11,697 of them in a short walk).
- Artifact check `nightly_walk.py artifact DIR`: removes sign-in files; fails on any file other than
  report.html, walkthrough.json and shots/*.jpg|png, links, bad image magic, image metadata, credential
  lines, PRIVACY_DENYLIST terms, local addresses or session cookies. Upload `walkthrough-<date>-<shortsha>`,
  retention 7 days. Clean-up step (always) removes sign-in files from regression/out and the container.
- Job colour: green when the walk ran and the artifact uploaded, even with failing checks (the owner reads
  them); red when the walk could not run (no inventory) or the artifact was refused.
- Docs: `docs/manual/sysadmin-setup.md` "Nightly walkthrough on your PC"; `docs/claude/development.md`
  rule (does not replace the weekly full check, D165). Catalogue: `regression/catalogue/nightly_walkthrough_088.yaml`.
- Tests: `regression/tests/test_nightly_walkthrough.py` (25: workflow shape, decision, pins with/without
  PyYAML, report builder on fictional pages, URL cleaning, sanitizer).

#### Local run
Short walk (`WALK_MAX_PAGES=12`): 12.1 min in this container, 11 roles, 167 pages, 334 screenshots,
1,777 passed, 34 failed; report built in 8 s, artifact 48 MB, 0 problems. A full walk will be larger
(roughly 3-5x the pages). Screenshots of the report: `HANDBACK_nightly_walk_088/report-top.png`,
`report-page-entry.png`.

#### For the owner / integrator
- (Superseded by update 2: nothing is installed on Bruce; the job runs in the Playwright image.)
- Changes `.github/workflows` and `.github/scripts`: this PR's tests run on GitHub's runners (EXP-001).
- IDs and manual checks proposed in `HANDBACK_nightly_walk_088_ids.yaml` (UNIT-NEW-nightly-1, MAN-860..865).

#### Update 2 (owner's decisions, 2026-12-09) on top of f530ba8
- Runner: `runs-on [self-hosted, hoa-walk]` (a second runner; CI's hoa-local untouched), or `ubuntu-24.04`
  with dispatch runner github. LOCAL_RUNNER no longer gates this job.
- Schedule gate: the job runs on `schedule` only when `vars.NIGHTLY_WALK == 'on'`; workflow_dispatch always.
- Container: the whole job runs in `mcr.microsoft.com/playwright:v1.63.0-noble@sha256:eff16c30e6f3f4af0a03fa4b706120d5e9b0891c344a27d64559aff5900a4a27`.
  Digest verified here: it is the sha256 of the multi-arch OCI index (amd64 + arm64) served by mcr.microsoft.com
  for that tag. The version matches ci.yml's PLAYWRIGHT_VERSION (a test keeps them equal). Inside the
  container only: apt git, postgresql-client, python3 (Ubuntu packages, not branch pins); setup-python 3.13;
  `npm install playwright@1.63.0` with PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uses the image's Chromium.
  Nothing installed on Bruce, no sudo; the install-deps step was removed from the manual.
- Postgres: a job service (the docker-compose pin, data on tmpfs), reached as host `postgres` on the job's
  own Docker network. No port is published on the PC at all, which is stricter than a dedicated host port
  (55435 is no longer used). Container names are the runner's own per-job names. New `REGRESSION_PG_HOST`
  in run.py (default localhost).
- Marker for "already walked": `/__w/_hoa_nightly_walk/...` inside the container = the runner's `_work`
  folder on the PC, so it persists between runs.
- Manual: "Nightly walkthrough on your PC" rewritten; new "A second runner for the nightly walkthrough"
  (free -g/nproc, .wslconfig memory, ~/actions-runner-walk with label hoa-walk, svc.sh install/start,
  NIGHTLY_WALK=on, Run workflow once); "CI on your PC" "Only one runner with that label" line now says the
  walk's runner is separate (own label, no port). development.md rule updated.
- Smoke-tested here with Docker: the pinned image pulled by digest; apt tools step OK (node 24.20,
  psql 16.16, git, python3); init-roles.sh against the service as host `postgres` OK; `nightly_walk.py due` OK;
  npm playwright@1.63.0 launches the image's Chromium (153.0.8010.12) with no download. Not run here:
  setup-python inside the container and a full walk in the container (the walk itself ran earlier on the host).
- Tests: 135 pass (nightly, image pins, full-check, mutation, local-runner, CLAUDE.md, standard contract).
- Proposed manual check MAN-866: after installing the hoa-walk runner and setting NIGHTLY_WALK=on, the first
  Run workflow on main goes green on bruce-walk while a CI test job on hoa-local runs at the same time.

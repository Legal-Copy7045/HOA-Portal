# Handback: b088-arc (0.88.0, owner feedback from the dev site, 2026-12-08 late evening)

Branch `claude/b088-arc` from `origin/claude/integ-0870`. Migration `arc 0024_vote_reminder_file_removal`
(two append-only tables with triggers). No comms migration. No VERSION, CHANGELOG, ids,
manual.yaml or RUNS.md edits: proposed IDs, manual checks MAN-780..787 and a catalogue entry are in
`HANDBACK_arc_088_ids.yaml`.

## The owner's questions, answered from the code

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

## The bugs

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

## The other items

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

## Docs
- `docs/claude/governance.md`: ARC workflow (removal, upload errors, voting, reminders), the
  acknowledgement email and card.
- `docs/claude/comms.md`: the neighbor form's send kind.
- `docs/manual/arc.md`.
- `regression/catalogue/arc_two_votes_056.yaml`: the BUG-005 wording.
- No new settings, so nothing for the setup wizard. Reminders and removals are not elevated actions
  (no second person, notice or wait), so nothing for the Approval rules registry.
- URL matrix: `arc_file_remove`, `arc_remind`.

## Coordinator follow-up (owner 2026-12-08, "do all three in 0.88.0")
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

## Checks run (Postgres 16 local, 4 cores, final head)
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

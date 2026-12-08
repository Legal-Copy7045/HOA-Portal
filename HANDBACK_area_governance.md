# Handback: governance area of the persona walk (B084)

Branch `claude/b084-area-governance`, rebased onto `claude/b083-persona-suite` at 77b62e0 (0.83.0,
with output capture, settings variants, decisions, the quality lint and the mutation check). The
scenarios and the matrix came first, with no product change; then the owner's decisions of
2026-12-08 on the questions below (relayed by the coordinator) were built as product fixes with
tests (see "Owner decisions built"). VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*,
regression/manual.yaml and RUNS.md are untouched. No PR.

## Status

- **`regression/scenarios/test_area_governance.py`: 1403 scenarios in 22 functions, all passing.**
  The file is built from four parts, each with its own prefix: A ARC (`a_`), B board meetings
  (`b_`), C e-signatures and letters (`c_`), D elections, resolutions and claims (`d_`).
- **Whole persona suite:** 2670 passed in 10 min with `-n 4`. The guards passed in the same run:
  catalogue, decisions, variants and the quality lint. The last 3 cases (no-login owners as
  meeting-notice recipients) were added after that run; they and the guards pass on their own.
- **Repeatability:** the file (1400 cases then) was run with `-n 4` in two orders: normal, then shuffled with
  `SCENARIO_SHUFFLE=8424`. Each part was also run on its own database during the work, in reverse
  order and one test at a time. Part D freezes the clock for each of its tests (`d_clock`, active
  only for `test_d_*`). The other parts pass their own dates, and nothing reads the network.
- **Lint:** `ruff check . && ruff format --check .` is clean.
- **Baseline:** 16 catalogue files left `baseline_b083`, which went from 86 to 70 entries.
  `BASELINE_MAX` in `test_catalogue_guard.py` is still 86; lower it when you merge (other area
  branches lower it too).

## Areas walked

| Function | Catalogue file | Cases | Mutants killed / equivalent |
|---|---|---|---|
| `arc.acknowledgements` | arc_affected_acknowledgements_062 (plus the ARC half of signing_capacity_142) | 81 | 2 / 0 |
| `arc.multiple_choices` | arc_multiple_choices_071 | 66 | 4 / 0 |
| `arc.paper_inbox` | arc_paper_inbox_071 | 67 | 4 / 0 |
| `arc.two_votes` | arc_two_votes_056 | 83 | 6 / 0 |
| `board.agenda` | board_agenda | 120 | 13 / 1 |
| `board.guided_meeting` | guided_meeting_071 | 34 | 8 / 0 |
| `board.meeting_workspace` | meeting_workspace_069 | 73 | 7 / 1 |
| `governance.voting_page` | governance_streamline | 78 | 11 / 1 |
| `board.actions` | board_actions_068 | 44 | 6 / 0 |
| `esign.envelope` | esign | 83 | 5 / 1 |
| `esign.verify` | esign | 42 | 1 / 0 |
| `esign.seal` | esign | 58 | 4 / 0 |
| `esign.signing_capacity` | signing_capacity_142 | 73 | 4 / 2 |
| `board.annual_letter_flow` | presidents_letter (already mapped upstream for the rename; this walks the workflow) | 57 | 5 / 1 |
| `setup.governing_docs` | governing_docs_048 | 47 | 2 / 0 |
| `election.nominations` | nominations_060 | 134 | 4 / 0 |
| `vote.paper_notices` | nominations_060 | 65 | 4 / 0 |
| `resolution.reads` | resolutions_read_060 | 31 | 2 / 0 |
| `resolution.daily_summary` | resolutions_read_060 | 51 | 2 / 0 |
| `contact.staff_change` | followups_059 | 33 | 2 / 0 |
| `transfer.sellers_notice` | followups_059 | 1 | none: no refused persona, no listed permission |
| `reimbursement.claim` | claims_044 | 82 | 7 / 1 |

- **Mutation results:** `python3 -m regression.scenarios.mutate --function <key> --no-side-effects`
  scores 100% for every function. The first runs scored 50-83% in several functions.
- **Why the first runs scored lower:** mostly the default persona was wrong. It was given a
  permission while still outside the record's scope, so it got 404 either way.
  - The fix was `targets` (the persona who really takes the step), or new scenarios: the ARC
    review CSV export, the claims list, a proxy given by the president, and the manager refused
    publishing and notice approval.
  - Every equivalent mutant has its reason in `DECISIONS`.
- **Side-effect mutants not run here:** the four whole-suite mutants (no audit, no mail, own-matter
  refusals off, scoping off) were not run on this branch.
- **Manual rule breaks:** each part also broke rules in memory with `mock.patch` plugins, touching
  no file, and saw its scenarios go red.
  - Recusal off.
  - Quorum always met.
  - The manager or the sole owner allowed everything.
  - Signer, nominee and neighbor emails skipped.
  - Paper voting notices skipped.
  - Every session treated as freshly checked.
  - The payment-plan audit row skipped.

## How the bar is met

- **Entry points:** every persona action goes through its page, signed in through the real sign-in
  pages (the password, then the authenticator code). Fresh checks come from that session, and a stale
  one from moving a frozen clock, never from switching MFA off. Services are called directly only to
  set a scene or where no page exists (worker jobs), and each such call has a comment saying so.
- **Allowed cases** assert:
  - the records, with exact fields and cents;
  - the state;
  - the audit row: event, actor, no personal data;
  - emails: recipients by persona and facts such as names, titles, dates and links, not tone
    wording, ahead of the 0.85.0 wording pass;
  - Paper mail batches and the people on each letter;
  - PDF markers: the signed PDF's footer, certificate, signers and hash; the voting notice; the
    Annual Board Letter.
- **Refused cases** assert:
  - the exact code: 403 for a step the persona may not take on a page they reach, 404 outside
    their scope, sign-in for anyone without a session, enrollment for the unenrolled login;
  - that nothing changed, with `effects.nothing_changed()` or a database read;
  - the audited refusal where the rule audits one (own matters, D65/D87; a stale fresh check).
- **Every persona is decided** for every function in `matrix.DECISIONS` (refused, allowed, or not
  applicable with a reason).
- **Variants** are declared in `matrix.VARIANTS` and walked with `@variants.cases`. They cover:
  - security level (contact changes, seal certificate, claims, meeting notice approval);
  - setup mode;
  - feature switches: esign, inbox, elections, votes, surveys, consents, renewals, reimbursements,
    summary_paper;
  - governing rules: ARC approvals and appeal approvals, answer-by days, no-response, clock on
    resubmission, resubmit days, board decision rule, consent days, open-meeting items, governance
    calendar lead time, notice days, claim second-approval threshold;
  - the owner's email or paper choice;
  - the mail hold (not production, held, open).
- **States kept local:** a few states the mechanism cannot express stay local, each with a comment:
  - one ARC approval, which loosens a control and so becomes a two-person proposal;
  - a project type switched off;
  - the Gemini key present or absent;
  - quorum by check-ins;
  - the age of the fresh check;
  - a demo citation;
  - a nominations close date set or not;
  - the weekly-digest reader.
- **Excused settings:** `NOT_VARIANTS` gives the reason for each setting read on a function's path
  that isn't walked as one of its variants.

## Bugs

None found by the walk. Seven questions went to the owner, who decided them on 2026-12-08.

## Owner decisions built (2026-12-08)

Each touches a governance or authorization rule. Each was built with unit tests, the persona
scenarios moved to the new behavior, and the docs updated: the D87 addendum in
`docs/decisions.md`, `docs/claude/authorization.md`, `docs/claude/governance.md`,
`docs/manual/arc.md`, `board.md` and `README.md`.

1. **A refused own-home signature on a written consent is audited.** It writes
   `policy.own_matter_refused` (area `agenda`, action `sign`) before any transaction
   (`governance/agenda.py` `sign`).
2. **A home on the ARC acknowledgement list recuses its people.** This covers a home added by hand,
   while it is still asked; a withdrawn one no longer recuses (`arc.services.is_recused`). Staff
   adding a home they are part of to the list is refused and audited (`signoffs.add_signoff_lot`,
   action `signoff_add`). The homeowner may still list a neighbor.
   - **Consequence for review:** an applicant who lists a reviewer's home takes that reviewer out of
     the review. With too few eligible reviewers left, the request goes to the board meeting (the
     D119 addendum). Worth knowing; it was not changed.
3. **Adding one's own home to the Affected homes card is audited** as an own-matter refusal (action
   `affected_lots`). It is checked before the transaction, so the audit row stays.
4. **An ARC reviewer's blank paper application is truly blank.** Reviewers get no owner picker and
   no register data. A person posted anyway is ignored, and the service refuses a named person
   from anyone without `lot.view_all`. The board and the manager are unchanged, and the home's
   address stays (public, D96).
5. **Kept: the manager is asked to send the paper voting notices** (`mail.print`). The catalogue
   wording is fixed.
6. **Kept: tenants get no daily resolutions summary.**
7. **The auditor no longer sees executive sessions.** A new permission, `meeting.view_executive`
   (board, manager), now gates them:
   - The meeting pages (`Meeting.objects.for_user`) return 404 to the auditor.
   - An executive session's minutes and packets are left out of the auditor's library
     (`documents.models.executive_session_document_ids`).
   - Its resolutions are left out of the activity view.
   - The auditor keeps `document.view_board` for everything else.
   - The packet builder stays 403 for the auditor on every meeting.
   - Tests: `governance/tests/test_executive_auditor.py` and the URL-matrix test
     `test_the_auditor_never_reaches_an_executive_session`.
   - Matrix: `board.meeting_workspace` now lists the permission, with a grant-to-auditor target for
     the mutation check.

**Unit tests added:**
- `arc/tests/test_affected_acknowledgements.py`: 5 tests.
- `arc/tests/test_paper_inbox.py`: 4 tests.
- `governance/tests/test_executive_auditor.py`: 13 tests.
- `core/tests/test_url_matrix.py`: the executive pages, one per page.
- `governance/tests/test_board_agenda.py`: an extended own-home test.

They need unit check IDs; `regression/ids` is untouched. Catalogue entries were added to
`arc_affected_acknowledgements_062`, `arc_paper_inbox_071` and `board_agenda`.

## Catalogue wording updated (not bugs)

All four are now edited in `regression/catalogue/`:

- **board_agenda, one confirmation for several decisions:** now matches D168 (2026-12-01). The
  batch asks for no fresh check, and each vote records whether the session had a recent one. The
  scenarios walk a recent and a stale session.
- **resolutions_read_060:** now says "New" / "Clear the new badge" / "Clear all".
- **meeting_workspace_069:** the meeting notice is drafted in the workspace and sent once a
  different board member approves it on the notice page (0.83.0).
- **nominations_060:** My items asks those who print and mail Paper mail (the board and the
  manager, `mail.print`) to send the voting notices.

## Not walked, and why

- **Covered by unit tests:**
  - the digital seal's PDF validation (pyHanko) and uploading a CA-issued PKCS#12;
  - standing acknowledgements for newly seated board members;
  - QR decoding and broken or oversized scans in the ARC inbox;
  - the Annual Board Letter's "Write" My item, which needs a closed fiscal year that the persona
    books don't have;
  - the daily summary's pause on the test box.
- **Person-only (manual.yaml):** the guided meeting's screen-share layout, multi-select and the
  upload progress bar on a phone.
- **Other areas:**
  - board_actions_068 rows about invoices, refunds, access review and RSVP "Full" belong to the
    finance, people and events areas;
  - the bounce of the seller's notice belongs to comms;
  - the budget pages belong to finance (budget adoption is walked here through the agenda).

## Check IDs

`HANDBACK_area_governance_ids.yaml`: 1403 proposed IDs (SCN-1253 to SCN-2655), numbered on from
the highest in `HANDBACK_persona_suite_ids.yaml`. Renumber on merge if other area branches used
the same range.

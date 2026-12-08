# Handback: 0.85.0 security review fixes

Branch `claude/b085-review-fixes`, from `claude/integ-0841` (0.85.0 integration).
Review: `regression/reviews/release-0850.md` (branch `claude/review-0850`).
Not touched: VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, RUNS.md.
Not changed, waiting for the owner: finding 2 (M2, ARC recusal by applicant-added homes) and
finding 3 (held payload retention).

## What changed, per finding

### M1: the auditor and executive-session content of OPEN board meetings
- `documents/models.py` `executive_session_document_ids()` now also lists
  `MeetingPublication.private_document` (the "Executive session minutes: ..." PDF a published
  open meeting files in the board folder) and documents attached only to private agenda items
  (attached to a private item, not to any public non-withdrawn item, and not owner-wide).
  `DocumentQuerySet.for_user` already excludes that list for anyone with `document.view_board`
  but not `meeting.view_executive` (the auditor), so the library, search, detail and download
  give 404 or nothing.
- The board packet's .zip already filters attachments by `Document.objects.for_user`, so the
  private items' attachments drop out for the auditor ("no longer available to you" in
  NOT-INCLUDED.txt); the board and the manager still get them.
- Tests: `governance/tests/test_executive_auditor_open_meeting.py` (a regular board meeting with
  one private item and attachments, published: the auditor gets 404 or nothing in detail,
  download, library, folder listing, search and the packet .zip; a document also on a public
  item or owner-wide stays; board member and manager still read all of it; owners 404; a refused
  download is not recorded as a download). Persona scenario
  `test_b_auditor_gets_404_on_an_open_meetings_executive_session_minutes`
  (`regression/scenarios/test_area_governance.py`).
- Left (not asked, for the owner to weigh): the board packet PDF of an open meeting itself still
  lists private items' titles in its agenda ("[Private: executive session]") and their
  attachments' titles in its index, and the auditor can open that PDF. The empty
  "Executive session minutes (board)" folder name still shows to the auditor.

### Finding 6 (0.84.0 L4): `own_matter()` is a pure check
- `core/sole_board.own_matter_override(..., record_step=False)`: records only when asked.
  `core/conflicts.own_matter()` and `shares_a_home()` never record (and so never raise from
  `sole_board.record()` when a second seat appeared mid-request).
- Recording where a step is actually taken:
  - `conflicts.refuse()` (record_step=True), as before for every service that uses it.
  - `core/workflow.Workflow.apply()`: inside the step's transaction (rolled back with it).
  - New `conflicts.record_own_step(actor, obj, area=, action=, request=, household=False)`,
    called inside the step at services that advanced a step after a plain own-matter check:
    board sets an email on record, account change decisions, interest posting, special
    assessment late fees, records request / ARC request / owner request made from the Inbox,
    saving an Inbox sender's address, suspension party check, person merge party check.
  - `conflicts.own_matter(..., record=True, area=, action=)` at the register import's run
    step (carried stage) and the Inbox "add email to a thread" step.
- Tests: `core/tests/test_sole_board_pure_checks.py` (own_matter / shares_a_home on a form sent
  write nothing; no raise when the board grew meanwhile; refuse still records; record_own_step
  once per matter, never on a page read or without the fresh check; the register import's check
  POST writes nothing and the run records; workflow `available`/`blocked` write nothing and
  `apply` records). Existing `core/tests/test_sole_board.py` kept green.

### Finding 4: held-mail decision race
- `comms/mailhold_release.review()` returns `ids` and `shown` (comma list of every waiting
  message it showed, sign-in ones included). Both forms (review and confirm) post `shown` back.
- `mail_hold_open` refuses at either step when the posted list is not exactly what waits now:
  "More messages arrived: review again." (redirect to the review, nothing changes).
- `decide(..., shown=)` (and `mailhold.switch_off(shown=)`) re-checks under the MailHold lock and
  raises `ReleaseError(CHANGED)` before anything is written; Send all sends only ids shown.
  `shown=None` (internal callers only) keeps the old behavior.
- Tests in `comms/tests/test_mailhold_release.py`: hidden field on both pages; a message held
  after the review refuses at the first POST and at confirm, for none and all (hold stays on, no
  release, outcomes, payload deletions, queueing or audit); a POST without the list is refused;
  the service refuses a changed or tampered list; Send all sends exactly the ids shown (audited).
  The two existing end-to-end page tests now post `shown`.

### Info 10: held-mail page wording
- The review page's "Before you go on" says mail for people who aren't on the register
  (vendors, outside addresses) can only be skipped, and that more mail held during the review
  means reviewing again. Test: `test_the_page_says_mail_for_people_not_on_the_register...`.

### Finding 5: ARC reviewer's blank paper application
- `arc/signoffs.application_form_pdf(..., neighbor_names=True)`; the view passes
  `neighbor_names=names_owner` (`lot.view_all`), so a reviewer's form shows the neighbors'
  homes by address only. Board and manager unchanged.
- Tests in `arc/tests/test_paper_inbox.py` (reviewer: addresses, no names; board and manager:
  names).

### Finding 7: CI pins and container names
- `.github/changes.yaml`: `'^\.github/scripts/'` added to `pins`.
- `ci.yml` and `mutation.yml`: `PG_NAME` is `hoa-ci-postgres-${{ github.run_id }}` /
  `hoa-mutation-postgres-${{ github.run_id }}`; the cleanup steps remove the same name.
  The script's header comment updated.
- Tests: `core/tests/test_ci_local_runner.py` (pins covers `.github/scripts/...`; a PR changing
  only the test database script sets pins), `core/tests/test_fixes_054_fo.py`,
  `regression/tests/test_mutation_workflow.py` (run id suffix, cleanup matches).
- Note: the port is still fixed (55432 / 55434), so a second simultaneous job on the PC now
  fails to start its database instead of deleting the first one's. A container left by a
  canceled run whose cleanup step did not run is no longer removed by the next run (different
  name); the `if: always()` cleanup normally covers cancels.

### Finding 8: hidden characters in free-text rules
- `community/rules.validate_value`: free-text rules refuse any character whose
  `unicodedata.category` is Cc, Cf, Zl or Zp: "<label>: plain text on one line, with no line
  breaks or hidden characters. Type it again rather than pasting it." (The length message is
  unchanged.)
- Tests in `community/tests/test_rule_text_values.py`: C1 controls, NEL, U+2028/2029, bidi
  overrides and isolates, zero-width space and BOM refused for two rules; ordinary accented
  letters and punctuation pass; `set_rule` refuses and records no rule audit.

### Info 14: EXEMPT capital contributions from SYSTEM
- `ledger/capital_contribution.record_on_transfer` refuses `method=EXEMPT` with `actor=SYSTEM`
  ("An exemption is recorded by a board member, never by the portal itself."). Model comment
  fixed (no register import caller).
- Tests in `ledger/tests/test_capital_contribution.py` (refused, nothing written or audited; a
  charged one by the portal still works with no recorder).

## Docs, catalogue
- `docs/claude/authorization.md` (D177 recording), `governance.md` (private items and the auditor;
  the reviewer's blank form), `comms.md` (the `shown` list, not-on-register words).
- `docs/manual/README.md`, `board.md`, `sysadmin-setup.md`, `arc.md`.
- Catalogue: `regression/catalogue/review_fixes_0850.yaml` (since "0.85.0"); no IDs issued.

## Person-only checks for regression/manual.yaml (not numbered)
1. Held mail, desktop and phone: open the review page with messages waiting; read the two new
   lines in "Before you go on"; in another tab cause one more held message, then press Next and
   confirm: the page says "More messages arrived: review again." and the hold stays on.
2. ARC reviewer prints a blank paper application for a home with recorded neighbors: the PDF
   shows the neighbors' addresses and no names; the board's form shows names.
3. As the auditor after the board publishes a regular meeting with a private item: Documents,
   the board folders and search show no "Executive session minutes: ..." and no private item's
   attachment; the board packet .zip leaves them out.

## Persona suite mapping
`regression/scenarios/matrix.py`: function `board.agenda` now lists `review_fixes_0850.yaml`
(its auditor scenario walks M1), so `test_catalogue_guard` passes.

## Checks run (local Postgres 16, ruff 0.17.6)
- `python3 -m ruff check .` and `ruff format --check .`: clean.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- pytest, every changed area plus the existing tests that mention what changed (about 4,600
  tests over three runs): governance executive/packet/agenda, sole board (old and new), setup
  mode, board matrix, workflow, review lows 0.84.1, mail hold and release, make production, ARC
  paper inbox, rules text and wizard values, capital contribution, CI runner, fixes 054,
  mutation workflow, image pins, person merge, suspension, compliance, invoices, the Inbox
  tests, register import and emails, account changes, late fees and finance options, the
  persona areas books, people setup, comms inbox, governance and owner comms; plus the gate's
  cross-cutting list (URL matrix, role map, nav, no scripts on pages, append-only coverage,
  CLAUDE.md, setup wizard guard, permission matrix, ID files, standard contract), US English
  and the catalogue guard. All pass except the pre-existing failures below.
- `run.py gate`: lint and migrations pass; its test phase was stopped by this environment's
  30-minute limit while it built a fresh database, so its test list was run directly (above).

## Pre-existing failures (same on `origin/claude/integ-0841` unchanged; not fixed here)
- Mail hold persona scenarios still written for D173 (a bare POST or `switch_off` without a
  fresh check, which D178 refuses):
  `regression/scenarios/test_owner_comms_083.py::test_a_board_member_opens_mail_and_held_mail_is_never_sent_later[president|director]`,
  `::test_a_board_member_or_the_sysadmin_switches_the_hold_back_on[sysadmin|secretary|manager|sole_owner]`,
  and the `mail_hold=open` fixture errors in `test_area_governance.py` (6 tests) and
  `test_area_comms_inbox.py::test_the_boards_reply_email_reaches_the_owner_unless_the_production_hold_is_on`.
- `regression/scenarios/test_area_people_setup.py::test_a_batch_invites_owners_without_a_login_and_stops_at_the_daily_cap`
  and `::test_people_not_on_a_deed_get_no_welcome_letter[tenant|authorized]` (welcome letter vs.
  invitation wording).
- The gate's secrets scan (main's `.gitleaks.toml`) flags `generic-api-key` at
  `regression/scenarios/test_found_bugs_ops_vendors.py:42` from integration commit a772cb0 (a
  fictional 1099 rule value), not from this branch's commit.

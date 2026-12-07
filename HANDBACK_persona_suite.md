# Handback: persona suite (B083, release 0.84.0)

Branch `claude/b083-persona-suite`: rebuilt on `main` at 0.82.0 (28c7d3b) with only this work's
commits cherry-picked (the earlier merge of the pre-squash `claude/integ-082`, which carried a gitleaks
finding, is gone); gitleaks is clean on `origin/main..HEAD`. Tests, fixtures, the regression runner, CI
config and docs only; no product code. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*,
regression/manual.yaml and regression/RUNS.md are untouched. Ships in 0.84.0, after 0.83.0.

## Status

- **921 scenarios, all passing** on this branch rebuilt on 0.82.0 (3 pytest-xdist workers, own database
  `hoa_b083r`, 8.6 min including migrations).
- **Coverage report**: 47 functions x 33 personas: 699 cells pass, 0 fail, 0 not covered
  (`python3 -m regression.scenarios.matrix --check`).
- **Both owner-reported bugs are caught and now fixed** by the merged 0.82.0 code: the
  `test_found_bugs_*` scenarios failed on 0.80.0 and pass with integ-082 (details below).
- `ruff check . && ruff format --check .` clean; bandit clean.
- Expected red until the coordinator adds `regression/ids/scenarios.yaml`:
  `regression/tests/test_ids_files.py::test_there_is_an_ids_file_per_stage`.

## What was built

- **Personas** (`regression/scenarios/personas.py`): one fictional community built through the
  services, 33 personas: president, treasurer, secretary, a board member with no office (who also
  joined a second home as joint owner today), manager, auditor, sysadmin, ARC reviewer, committee
  chair and member, a member of the social committee, sole owner (email notices), two joint owners, a
  mixed sole/joint record, an owner of two homes, a co-owner recorded as sole with no login (the
  owner's demo case), a homeowner who signs in with text-message codes only (D164), an owner on paper
  mail with and without a login, on automatic payments (enrolled through `payments.autopay._enrol` as
  the Stripe return does), in credit, in arrears with a collection case, a buyer and the former owner
  who sold, a tenant, authorized and view-only contacts, a household member without a login, an
  invited login with no second factor, a vendor, nobody signed in. Every login signs in through the
  real pages: password, then the authenticator code, or for the text-code homeowner the text-code
  page with the Verify provider faked (as `accounts/tests/test_phone_signin.py`). Nothing switches MFA
  or authorization off.
- **Scenarios** (`regression/scenarios/test_*.py`): each function walked as the personas it concerns,
  asserting pages, records, refusals (404 out of scope) and side effects: emails (after-commit work run
  as the commit would), Paper mail letters queued, background runs (`background_worker`), audit events,
  My items, second approvals.
- **Matrix and coverage report** (`matrix.py`): `FUNCTIONS` maps each function to its catalogue
  files and personas; the report is `regression/out/scenarios-coverage.md` and `.json`.
- **Guard** (`test_catalogue_guard.py`, `catalogue_map.yaml`): every `regression/catalogue/*.yaml`
  file is mapped to a function or listed with a reviewed reason; the `baseline_b083` list (88 older
  role-facing files not yet walked) is frozen and only shrinks. The five catalogue files integ-082
  added are mapped.
- **Stage** `scenarios` (`SCN-`) in `regression/run.py`, in the default lanes (not in `run.py
  check`), own database `<REGRESSION_DATABASE_URL>_scn`; in `profile.yaml`;
  `regression/tests/test_scenarios_stage.py`.
- **CI**: the scenarios are ordinary pytest files, so the existing `test` job (on Bruce, D160) runs them
  with the whole suite on every ready pull request that starts the `tests` group, and weekly. A step
  "Persona suite coverage" adds the table to the job summary (report only). No new job, `ci-result`
  unchanged. This branch changes `ci.yml`, so its own pull request's tests run on GitHub's runners
  (`pins` group).
- **Docs**: `regression/README.md` (personas, the stage, how to add a scenario for a new feature),
  `docs/manual/sysadmin-setup.md` ("CI on your PC": what the suite is, how to read the table),
  catalogue `regression/catalogue/persona_suite_084.yaml`.

## Runtime

About 2 minutes for the whole suite on 3 workers once the test databases exist; 9 minutes from nothing
on this 4-core machine, of which about 6 are migrations. On Bruce the migration is shared with the rest
of the suite, so the scenarios add a few minutes: well under 20, so they run on every ready pull
request as part of the suite, plus weekly.

## Bugs found (now fixed by the merged 0.82.0)

1. **Special assessment notice queued no paper mailing.**
   `test_found_bugs_notices.py::test_special_assessment_notice_queues_a_paper_letter_for_each_paper_owner`
   [paper_owner], [paper_no_login], [sole_no_login]. On 0.80.0 the emails went out and the run only said
   "3 home(s) need a paper copy"; no `Mailing` was created (`ledger/special_assessments.py`
   `send_notice`). Passes with integ-082.
2. **Household RSVP left out a co-owner without a login** (the owner's sole/joint report).
   `test_found_bugs_household.py` [director-demo_join], [two_lots-two_lots_1] and
   `::test_the_board_member_who_joined_answers_for_the_sole_owner_without_a_login`. The trigger was the
   missing login, not the ownership type: a long-time owner recorded as sole with no login (a demo
   person) and a board member added as joint owner today, as the demo "make me owner" does
   (`comms/rsvp.py` `_may_answer`). Passes with integ-082.

## 0.81.0 and 0.82.0 scenarios (now real, `test_features_081_082.py`, `test_stronger_signin_082.py`)

All pass on this branch:

- **Permits**: "Sometimes needed" is advice only.
- **Our community**: cards by role, no neighbor names; refused to the sysadmin and the former owner.
- **Special assessments**: the levy shows in My account.
- **Calendar**: no "Cancel this event" on the card; the event page keeps it for the board and manager.
- **Asking a home to bring something**: the named person is emailed; anyone in the household accepts;
  a decline takes the line off and tells the committee; nobody outside the home answers.
- **People sign-in methods**:
  - the column and the CSV, for the board only, with one audit event carrying `rows` only;
  - one row per login, none for people without a login, never a phone number;
  - 403 for homeowners, the manager, the sysadmin and the auditor; sign-in page for anonymous visitors.
- **Error reports**: the sysadmin's page; JSON and text exports with no personal data and one audit
  event each; 403 for the board, manager, auditor and homeowners.
- **Encourage stronger sign-in** (mfa_debug handback scenarios 13 to 20):
  - one board member switches it on, audited, no fresh check; everyone else gets 403;
  - the text-code homeowner sees the note and the My items entry;
  - they hide the note for 30 days (audited), and see it again after 30 days;
  - adding an authenticator app removes both, while the phone codes stay;
  - nobody with a passkey or app, nobody on the board or staff, is nudged; switched off, nobody is;
  - People shows counts only.

The guessed names were replaced by the real ones: `our_community`, `people_signin_methods`,
`error_reports`, `error_reports_export`.

Not covered: the "after a failure" counts (scenario 8), page search (scenario 11), and the passkey
case of scenario 17 (an authenticator app is used instead).

## Observations for the owner (documented behavior, may want a decision)

- Meeting and budget notices still need the board to press "Prepare paper notices" (0.83.0's notice
  layer may cover this).
- A violation notice reaches nobody until the board presses Send by email or Send by mail.
- A records request reaches the board only through My items, no email.
- A statement email to the owner in credit says "Amount due now: $0.00" and does not mention the credit.
- An owner with a login who chose paper for official notices still gets their statement by email.
- Board-audience announcements and events reach the manager and the auditor too (`document.view_board`).

## For the coordinator

- **IDs**: proposed `regression/ids/scenarios.yaml` is `HANDBACK_persona_suite_ids.yaml` (SCN-001 to
  SCN-922, keys `scenarios: <file area>::<test>[<persona>]` plus `scenarios: every function in the
  matrix has a scenario`, in sorted key order).
- On the rebase onto 0.83.0: if the notice layer changes how special assessment, meeting or budget
  notices queue paper letters, `test_found_bugs_notices.py` and the meeting/budget scenarios in
  `test_notices_people.py` and `test_finance_more.py` say what each owner must receive and will show
  the difference.

## TODO after 0.83.0 (coordinator, 2026-12-07)

0.83.0 changes the setup guide (sections, a new "homes" step, 7 needed-before-opening steps), adds a
production pre-launch mail hold, register email fill-in, a board "Email on record" box, and one
approval for all communications with paper as a delivery method. No scenario is written for these yet
(no placeholder tests either: a stub that passes would read as covered). To do once 0.83.0 is on main:

- `notice.*` and `budget.notice`, `statements.send`, `notice.announcement`: walk the single approval and
  paper as a delivery method; today's scenarios assert the 0.82.0 paths (worker emails, then Prepare
  paper notices, or the special assessment's own mailing) and will show what changed.
- New functions: the setup guide's homes step and needed-before-opening steps (board), the pre-launch
  mail hold (nothing leaves while it is on, as every persona), register email fill-in and "Email on
  record" (board only, other roles refused).

# Handback: persona suite (B083, release 0.84.0)

Branch `claude/b083-persona-suite`: this work's commits rebased onto `main` at 0.83.0 (3b2126a); no
merge of any other branch is in its history; gitleaks is clean on `origin/main..HEAD`. Tests,
fixtures, the regression runner, CI config and docs only; no product code. VERSION, CHANGELOG.md,
CLAUDE.md, regression/ids/*, regression/manual.yaml and regression/RUNS.md are untouched. Ships in 0.84.0.

## Status

- **1252 scenarios, all passing** on 0.83.0 (3 pytest-xdist workers, own database: about 3.5 min).
- **Mutation check** (`python3 -m regression.scenarios.mutate`; on Bruce: Actions → mutation → Run
  workflow): baseline 58.1% (72 of 124 killed); after strengthening 92.5%; final full run
  **126 mutants, 106 killed, 0 survived, 20 equivalent (each with its reason in `matrix.py`):
  100%**, all four side-effect mutants (no audit, no mail, own-matter refusals off, scoping off)
  killed.
- **Repeatability**: every one of the 240 test functions alone; seeded shuffles 11, 2026, 7, 90210,
  8421 with `-n 3`; `-n auto`: all pass. Two leaks found and fixed in the suite (roles cached on
  shared User objects across a rollback; a calendar-day job driven across local midnight); see the
  scenarios README, "Repeatability".
- **Settings variants**: 12 functions declare their settings; every declared state is walked
  (section below); guarded by `test_variants_guard.py`.
- **Quality lint**: no status-only scenario; every refusal asserts nothing changed
  (`test_scenario_quality.py`, clean).
- **Coverage report**: 59 functions x 33 personas, every persona decided per function
  (`python3 -m regression.scenarios.matrix --check`).
- `ruff check . && ruff format --check .` clean; bandit clean; gitleaks clean on the branch.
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
  file is mapped to a function or listed with a reviewed reason; the `baseline_b083` list (86 older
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

- A violation notice reaches nobody until the board presses Send by email or Send by mail.
- A records request reaches the board only through My items, no email.
- A statement email to the owner in credit says "Amount due now: $0.00" and does not mention the credit.
- An owner with a login who chose paper for official notices still gets their statement by email.
- Board-audience announcements and events reach the manager and the auditor too (`document.view_board`).

## For the coordinator

- **IDs**: proposed `regression/ids/scenarios.yaml` is `HANDBACK_persona_suite_ids.yaml` (SCN-001 to
  SCN-1252 (SCN-1072 on added 2026-12-08: variants and the quality pass; 7 earlier keys are no
  longer collected after renames and stay retired, never reused), keys `scenarios: <file area>::<test>[<persona>]` plus `scenarios: every function in the
  matrix has a scenario`, in sorted key order).
- On the rebase onto 0.83.0: if the notice layer changes how special assessment, meeting or budget
  notices queue paper letters, `test_found_bugs_notices.py` and the meeting/budget scenarios in
  `test_notices_people.py` and `test_finance_more.py` say what each owner must receive and will show
  the difference.

## 0.83.0 scenarios (`test_owner_comms_083.py`, `test_register_homes_083.py`)

All pass on this branch:

- **Owner communications** (`comms.approval`): one record, one approval by a board member who did not
  write it (the writer and the manager never approve; owners, the auditor and the sysadmin refused);
  each person by email or paper from the same record; tenants, contacts and former owners neither; a
  bounce queues the paper copy.
- **Paper reminders**: day 3, then every 3 days, at most 3; My items on the board side only.
- **Monthly paper statements** for paper homes with a balance (statements go by post only to owners
  with no statement email, as `statement_send.py` documents).
- **Mailed announcements**: the email has the full text and a link, no attachment; paper homes get the
  letter; the portal offers the PDF.
- **The one-owner rule (D174)**: off by default; on, a home whose owner was emailed gets no letter, and
  a bounce still sends one.
- **Pre-launch mail hold (D173)**: on the production stage, only board members and sysadmins get mail
  and sign-in codes; held mail is counted and never sent later; only a board member opens it; testers
  play no part; the banner shows to the board and staff.
- **Register**: homes without owners and lots without an address load; joint-owner rows; re-upload fills
  missing emails with a fresh check and never the importer's own household; differences keep the
  portal's by default; owners never change from a file; Download the current register reads back
  unchanged; board only.
- **Email on record**: before sign-up, fresh check, old invitation links cancelled, locked once signed
  up, never one's own household, board only.
- **Homes without owners (D175)**: no dues, not counted for quorum; the first owner's first month by the
  day; sales, co-owners and old deeds pay whole months.
- **Setup guide**: seven sections, Your community first, Homes and owners step, seven "Needed before
  opening"; board only.
- **Names**: "Household member" and "Annual Board Letter" where people read them.

Existing scenarios updated for 0.83.0: meeting, budget and special assessment notices now walk draft,
then approval by a different board member, then email and paper together (the separate "Prepare paper
notices" step is gone); the writer and the manager never approve; the ARC reviewer (staff) sees the mail
hold banner (`mail_hold.view`, as designed).

Not covered: two approvals at the High security level and initial setup mode for communications, the
meeting-notice deadline warning, push notifications under the hold.

## Settings variants (owner 2026-12-08, "checks on/off ... covered in the persona tests")

Pushed first as `909da16` (the mechanism, told to the coordinator for the area builders), then
`8699f99`. How it works: `regression/scenarios/README.md`, "Settings variants".

- `matrix.VARIANTS` declares, per function, the settings that change it (axes crossed within a
  group); `MODULES` the product modules on its path; `NOT_VARIANTS` settings read there that are
  not its variants, each with a reason.
- `variants.cases(function)` parametrizes the `variant` fixture, which sets each state through the
  real service as the president (audited: `set_rule`, `set_feature`, `record_notice_choice`,
  `mailhold.switch_off`, `security_level.set_initial`, `setup_mode.start`), reads it back through
  the portal's own readers, and marks `effects`; the savepoint resets it.
- `test_variants_guard.py`: every declared state has a scenario; `cases` only under its own
  function's marker; settings read in `MODULES` (rules, features and reader helpers) declared or
  excused. On its first run it caught autopay read on the collection-letter and paper-statement
  paths, now declared and walked.
- Recorded in the coverage results, the report's "Settings variants" table and `meta.json`.

Variant coverage (every declared state walked, all passing):

| Function | Settings walked |
|---|---|
| statements.send | accept checks (auto/yes/no) x online payments (off/on); autopay (with online on); delivery |
| statements.monthly_paper | paper frequency (off/monthly); every paper home; checks x online; autopay; D174 |
| collections.letter | checks x online; autopay; notice days (10/30) |
| autopay.state, special_assessment.my_account | online payments x autopay |
| notice.special_assessment, notice.meeting, budget.notice, announcement.mailed | delivery; D174 |
| notice.one_owner_rule | D174 off/on |
| comms.approval | security level (high/medium/low); setup mode (off/on) |
| mail.prelaunch_hold | not production / held / open; setup mode (off/on) |

Sensitivity check (a throwaway pytest plugin replaced one reader at a time; product code
untouched): checks_accepted, online_payments_enabled, autopay_enabled, one_owner_rule,
communication_approvals_needed, may_act_alone, mailhold.active, the notice-days text and
every_paper_home each turned scenarios red (online payments and the hold at the fixture's
"the state took" check).

Not yet declared (next, by area builders or a later pass): security level and setup mode for the
other two-person flows (charge reversal, payment plan, disbursement, nomination), go-live grace,
late fees and cure days in collections policy, proration of the first month, reservation rules.

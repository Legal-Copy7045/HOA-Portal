# Handback: persona suite (B083)

Branch `claude/b083-persona-suite`, from `main` at 0.80.0. Tests, fixtures, the regression runner,
CI config and docs only; no product code. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*,
regression/manual.yaml and regression/RUNS.md are untouched.

## What was built

- **Personas** (`regression/scenarios/personas.py`): one fictional community built through the
  services, 32 personas: president, treasurer, secretary, a board member with no office (who also
  joined a second home as joint owner today), manager, auditor, sysadmin, ARC reviewer, committee
  chair and member, a member of another (social) committee, sole owner (email notices), two joint
  owners, a mixed sole/joint record, an owner of two homes, a co-owner recorded as sole with no login
  (the owner's demo case), an owner on paper mail with and without a login, on automatic payments
  (enrolled through `payments.autopay._enrol` as the Stripe return does), in credit, in arrears with a
  collection case, a buyer and the former owner who sold, a tenant, authorized and view-only contacts,
  a household member without a login, an invited login with no second factor, a vendor, nobody signed
  in. Every login has a password and an authenticator app and signs in through the real pages
  (password, then the TOTP code); nothing switches MFA or authorization off.
- **Scenarios** (`regression/scenarios/test_*.py`, 867 checks): 46 functions walked as the personas
  they concern, asserting pages, records, refusals (404 out of scope) and side effects: emails
  (after-commit work run as the commit would), Paper mail letters queued, background runs
  (`background_worker`), audit events, My items, second approvals.
- **Matrix and coverage report** (`regression/scenarios/matrix.py`): `FUNCTIONS` maps each function
  to its catalogue files and personas; `python3 -m regression.scenarios.matrix` writes
  `regression/out/scenarios-coverage.md` and `.json`. Current local result: 46 functions x 32
  personas, 616 cells pass, 48 fail (only the found-bug and pending-feature groups below), 0 not covered.
- **Guard** (`test_catalogue_guard.py`, `catalogue_map.yaml`): every `regression/catalogue/*.yaml`
  file is mapped to a function or listed with a reviewed reason (`not_persona`: tooling, layout or
  wording, server or deployment); `baseline_b083` (88 older role-facing files not yet walked) is frozen
  (`BASELINE_MAX = 88`) and only shrinks.
- **Stage** `scenarios` (`SCN-`) in `regression/run.py`, in the default `run.py` lanes (not in
  `run.py check`), own database `<REGRESSION_DATABASE_URL>_scn`; `profile.yaml` lists it;
  `regression/tests/test_scenarios_stage.py` tests the wiring and the report.
- **CI**: the scenarios are ordinary pytest files under `regression/`, so the existing `test` job
  (on Bruce, `hoa-local`, D160) runs them with the whole suite on every ready pull request that starts
  the `tests` group, and in the weekly and manual runs. A new step "Persona suite coverage" in the test
  job writes the coverage table to the job summary (report only, `if: always()`). No new job,
  `ci-result` unchanged, no time limit added. Note: this branch changes `.github/workflows/ci.yml`, so
  its own pull request is in the `pins` group and its tests run on GitHub's runners, not Bruce.
- **Docs**: `regression/README.md` ("Personas and the scenarios stage", "How to add a scenario for a
  new feature", the stage table), `docs/manual/sysadmin-setup.md` ("CI on your PC": what the suite is
  and how to read the coverage table).

## Runtime (decides where it runs)

Measured on this 4-core build machine: the whole persona suite (867 tests) takes about 2 minutes on 3
pytest-xdist workers with a migrated test database; the `scenarios` stage from nothing took 9.1 min,
about 6 of them migrating its database. On Bruce the migration is shared with the rest of the suite
(one template database), so the scenarios add a few minutes to the test job. That is well under 20
minutes, so they run on every ready pull request as part of the suite, plus weekly; no "changes" gating
was added.

## Real bugs found (scenarios kept failing in `test_found_bugs_*.py`, marker `found_bug`)

Fix before merging; both are fixed on the 0.82.0 branches (verified below).

1. **Special assessment notice queues no paper mailing.**
   `test_found_bugs_notices.py::test_special_assessment_notice_queues_a_paper_letter_for_each_paper_owner`
   [paper_owner], [paper_no_login], [sole_no_login]. The president levies from the page and presses
   Send the owner notice; the worker run completes.
   Expected: each owner who has not agreed to email notices gets a Paper mail letter queued.
   Actual: emails go out, no `Mailing` is created; the run only says "3 home(s) need a paper copy
   (Paper mail)", and there is no Prepare paper notices path for special assessments (no mailing kind).
   Likely file: `ledger/special_assessments.py` (`send_notice`), `ledger/background_kinds.py`.
2. **Household RSVP leaves out a co-owner without a login** (the owner's sole/joint case).
   `test_found_bugs_household.py::test_each_household_lists_everyone_on_its_deed_and_its_authorized_contacts`
   [director-demo_join], [two_lots-two_lots_1] and
   `::test_the_board_member_who_joined_answers_for_the_sole_owner_without_a_login[director]`.
   Shape: a long-time owner recorded as sole, no login (a demo person), and a board member added as
   joint owner today, as `demo_make_me_owner` / the demo attach do. Expected (owner 2026-12-07):
   everyone in the household is listed and may be answered for. Actual: the household lists them but
   `Household.answering` drops anyone without a login (`comms/rsvp.py`, `_may_answer` needs a login),
   so the page offers no line for them and a posted answer for them is not saved. The same holds for an
   authorized contact without a login. Note: the ownership type itself is not the trigger on main; a
   mixed sole/joint record where both have logins works (those scenarios pass).

**Verified against the fixes**: in a scratch merge of `claude/integ-081` + `claude/b082-assessment-fixes`
+ `claude/b082-events`, every found-bug scenario passes.

## Pending-feature scenarios (`test_pending_081_082.py`, marker `pending_feature`)

Written against the documented 0.81.0/0.82.0 behavior (coordinator, 2026-12-07); they fail on main until
those branches merge. Against the scratch merge above:

| Function | Status on the merged branches |
|---|---|
| `arc.permit_advice` ("Sometimes needed" is advice only) | passes |
| `special_assessment.my_account` (levy in My account with autopay state) | passes (already passes on main: the check is loose, tighten it when 0.82.0 merges) |
| `events.calendar_card` (no "Cancel this event" on the card; the event page keeps it) | passes |
| `events.bring_assign` (`social.assign_bring_item`, the home told, others refused) | passes |
| `community.our_community` (cards by role, no directory names) | fails: no branch yet; URL name `our_community` is a guess |
| `people.signin_methods` (column and CSV on People) | fails: not on these branches; checks `people` page text and `?format=csv` (guess) |
| `sysadmin.error_reports` (7-day purge, export) | fails: no branch yet; URL name `error_reports` is a guess |

Reconcile the three guesses (URL names, CSV parameter) when those features merge.

## Observations (not product bugs as documented; owner may want to decide)

- Meeting and budget notices are emailed by the worker, then the board must press "Prepare paper
  notices" to queue the letters (by design; the scenarios walk both steps). Given the owner's
  expectation that mailings are queued, consider queuing them automatically as 0.82.0 does for
  special assessments.
- A violation notice emails nobody and queues nothing until the board presses Send by email or Send
  by mail (documented as "Not mailed"); both routes work.
- A records request reaches the board only through My items, no email.
- A statement email to the owner in credit says "Amount due now: $0.00" with no mention of the credit.
- An owner with a login who chose paper for official notices still gets their statement by email (as
  `ledger/statement_send.py` documents).
- Board-audience announcements and events reach the manager and the auditor too (`document.view_board`);
  the scenarios expect that.

## For the coordinator

- **IDs**: proposed `regression/ids/scenarios.yaml` is `HANDBACK_persona_suite_ids.yaml` (SCN-001 to
  SCN-868, keys `scenarios: <file area>::<test>[<persona>]` plus `scenarios: every function in the
  matrix has a scenario`, numbered in sorted key order). Until it is in `regression/ids/`,
  `regression/tests/test_ids_files.py::test_there_is_an_ids_file_per_stage` fails (expected).
- **Catalogue**: `regression/catalogue/persona_suite_083.yaml` maps the suite's features.
- **Expected red on this branch until fixed/merged**: the found-bug group (6 checks: 3 special
  assessment, 3 household), the pending group (43 checks) and the ids-file test above.
- Checks run: `ruff check . && ruff format --check .` clean; `python3 regression/run.py --stage ci`
  13 pass, 1 fail fixed (bandit B105 on result-count dictionaries, now `# nosec` with reasons); the
  `scenarios` stage as above; the gate (`run.py gate` with the stage, guard and sign-in tests, run as
  an unprivileged user): lint, migrations and secrets pass, tests 1925 pass and 1 fail, the expected
  `test_there_is_an_ids_file_per_stage` (no `regression/ids/scenarios.yaml` yet). The gate's first run
  showed the coverage recorder crashing a run that cannot write `regression/out/`; it now never fails a
  run (fixed in `conftest.py`).

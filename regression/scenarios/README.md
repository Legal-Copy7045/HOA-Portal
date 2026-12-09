# The Persona Walk (persona suite)

The persona suite walks every function of the portal as every person it concerns, and checks
that what should happen does happen, and nothing else: the page, the records written, who is
refused, and the system side effects (emails, Paper mail letters, background runs, audit entries,
My items). It is the owner's request of 2026-12-07 ("step through every function and check that
every outcome happens, as expected, for every role"), held to the bar of 2026-12-08: "repeatable,
robust and doing a good job. No quick and dirty."

It runs with the whole test suite in CI (on the owner's PC, D160) and as the `scenarios` stage of
`regression/run.py` (`SCN-` checks, the role x function coverage report). This file is how to keep
it up to date with every feature.

## The pieces

| File | What it is |
|---|---|
| `personas.py` | The fictional community: `PERSONAS` (key, label, group, login), `build()`, `sign_in()`, `GROUPS` (each persona's policy groups) |
| `conftest.py` | `world`, `as_(persona)` (a signed-in client), `effects` (side effects since a mark), `approve_communication`, the coverage recorder and the environment switches below |
| `matrix.py` | `FUNCTIONS` (what is walked, for whom, which catalogue files) and `DECISIONS` (every persona allowed, refused or n/a, and the permissions exercised) |
| `test_*.py` | The scenarios, one file per area |
| `test_catalogue_guard.py` | Every catalogue file mapped or reasoned; every persona decided |
| `test_scenario_quality.py`, `quality.py` | The quality bar, read from the scenarios' source |
| `mutate.py`, `mutants.py` | The mutation check |
| `outputs.py`, `outputs_index.py` | Saving the emails and PDFs to browse |

## Personas

33 people: the board's four (president, treasurer, secretary, a director who also joined a second
home as joint owner today), manager, auditor, sysadmin, ARC reviewer, a committee chair and member,
a member of the social committee, and owners and households of every shape (sole, joint, mixed
sole/joint, two homes, a co-owner without a login, text-message codes only, paper mail with and
without a login, autopay, credit, arrears with a collection case, a buyer and the former owner),
a tenant, a household member and a view-only contact, a household member without a login, an
invited login without a second factor, a vendor and nobody signed in.

Every login signs in through the real pages (password, then the authenticator code, or the
text-code page with the Verify provider faked). Nothing switches MFA or authorization off. The
world is built through the services once for each run of this package's modules on a worker
(package scope, 0.86.0; it was once per module) and rolled back when the worker leaves the
package; each test runs in a savepoint, so a scenario may change anything. Every scenario module
is marked `django_db` (`test_scenario_quality.py` checks), so nothing outlives its savepoint.

### Adding a persona

1. Add a `Spec` to `PERSONAS` (and to `OWNERS` if they are on a deed) and its policy groups to
   `GROUPS`. Keys are stable: never rename one (the IDs and the six area files use them).
2. Build them in `personas._build` through the services (as `SYSTEM` or a board persona), the way
   the register import or a board page would.
3. `test_access.py::test_the_persona_groups_match_the_roles_the_portal_computes` must pass.
4. Add the persona to the `who` of every function whose outcome differs for them, and decide them
   in `DECISIONS` (the guard says which functions are missing a decision).

## Functions and decisions

A function is one thing the portal does, with a stable key (`notice.meeting`,
`special_assessment.levy`). `FUNCTIONS` gives its area, title, catalogue files and `who`: the
personas it is walked for. `DECISIONS[key]` gives:

- `refused`: the walked personas whose outcome is a refusal or "it does not reach them"; every other
  walked persona is **allowed**;
- `na`: why the personas not walked are not applicable (required);
- `permissions`: the `core.policy` actions the scenarios exercise (the mutation check uses them);
- `equivalent`: mutants reviewed as unkillable by design, with the reason.

### Adding a function for a new feature

1. Add `F("<key>", "<Area>", "<title>", ("<catalogue file>.yaml",), (<personas>))` to `FUNCTIONS`
   and its `DECISIONS` entry. Additive only: never rename a key.
2. Write the scenarios (next section). Run them, then `python3 -m regression.scenarios.matrix
   --check` and the guard.
3. Run the mutation check for it: `python3 -m regression.scenarios.mutate --function <key>
   --no-side-effects`. Every mutant must be killed, or listed in `equivalent` with a reason.

## Writing a scenario

```python
@pytest.mark.scenario("special_assessment.levy")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_levies_and_every_home_is_charged(world, as_, effects, who):
    response = as_(who).post(reverse("special_assessment_new"), form)
    assert response.status_code == 302
    assert effects.audit("special_assessment.levied")[-1].actor_id == world.user(who).pk
    ...  # the charge on every home, the amounts


@pytest.mark.scenario("special_assessment.levy")
@pytest.mark.parametrize("who", ["manager", "sole_owner", "sysadmin"])
def test_nobody_off_the_board_levies(world, as_, effects, who):
    assert as_(who).post(reverse("special_assessment_new"), form).status_code in (403, 404)
    assert effects.nothing_changed(), effects.changes()
```

- Mark it `@pytest.mark.scenario("<function>")`; the persona is the `who` parameter, or
  `persona="<key>"` on the marker.
- Walk it as the person would: their signed-in client (`as_`) on the real pages, or the service
  with their user as the actor when the page only wraps the service.
- `effects` measures from a mark (`effects.mark()` before the step): `emails`, `emailed(persona)`,
  `mailings`, `letters_for(persona)`, `audit(action)`, `runs(kind)`, `changes()`,
  `nothing_changed()`. Work done after the transaction commits (emails sent `on_commit`) is run
  as the commit would; background runs run at once inside `background_worker()`.
- Build what the world lacks inside the test (it is rolled back), never in `personas.py` unless
  many functions need it.
- Emails and letters: assert the **facts** (recipients, the matter's name, amount, date, the status
  word, the link target) and the presence of required legal content, not whole sentences of tone:
  owner wording is being reworded (0.85.0) and the facts must survive it.
- A product bug: keep the scenario failing in `test_found_bugs_<area>.py` (marker `found_bug`) and
  report it. Never skip it or mark it expected-to-fail.

### The quality bar (`test_scenario_quality.py`)

1. Every scenario asserts an **outcome**, not only a status code: a record, an audit entry, an
   email or letter, or what the page says.
2. Every **refusal** (`pytest.raises`, 403/404, `REFUSED`) also asserts that **nothing changed**:
   `effects.nothing_changed()`, a database read, or the record's state.
3. A test that cannot meet the bar carries `@pytest.mark.quality_exempt("why")`.

## End-to-end flows (0.88.0)

Owner, 2026-12-08: "I want to make sure the process flows end-to-end not just each step in a unit
test." Each multi-person process has one `test_flow_*.py` scenario that walks the whole chain
through the pages, actor by actor, parametrized with a manager serving and with none. After every
step, `flows.handed_to(world, as_, url, expected, step=...)` checks the hand-off: exactly
`expected` have it waiting in My items (board side) and open it, nobody else with a login does.
Assert the actor's own page and the emails or letters each step sends. A new multi-person process
adds a flow here (function `flow.<name>` in `matrix.py`). `test_who_must_act_088.py` checks the
first hand-off of every request type for every persona; its guard fails on a new owner-side
permission until it is checked or reasoned.

## Settings variants

Owner, 2026-12-08: "Make sure these scenarios, such as checks on/off, are covered in the persona
tests." A function whose behavior changes with a setting, rule or feature declares it:

- `matrix.VARIANTS[function]`: groups of `Axis(setting, values=(), why="")`; the axes of a group
  are crossed (accept checks yes/no/auto x online payments on/off is six states), groups are
  walked separately. Empty `values` means every value the setting has.
- Setting names: `rule:<key>` (a `community/rules.py` rule, set with `community.services.set_rule`),
  `feature:<key>` (`core.features.set_feature`; `feature:online_payments` on also configures a
  fake restricted test Stripe key in the server's settings so online payments are really usable),
  `delivery` (the persona's own notice choice, `record_notice_choice`), `mail_hold`
  (not_production / held / open, D173), `security_level` (high/medium/low, D111), `setup_mode`
  (off/on, D112).
- `matrix.MODULES[function]`: the product modules on its path. `NOT_VARIANTS[function]`: a
  setting read there that is not a variant of this function, with the reason.

Walk them with `variants.cases`, under the scenario marker:

```python
@pytest.mark.scenario("statements.send", persona="arrears_owner")
@variants.cases("statements.send", group=0)  # or where={"feature:online_payments": ("on",)}
def test_the_statement_says_how_to_pay(world, effects, variant):
    ...
    assert ("Paying by check?" in body) is expected_checks(variant)
```

The `variant` fixture sets each state through the real service as the president (audited), reads
it back through the portal's own readers (a state that did not take fails the set-up), then marks
`effects` so the scenario sees only its own changes; the savepoint rollback and a cache clear
reset it. The variant is recorded in the coverage results, in the report's "Settings variants"
table and in each scenario's `meta.json` under `PERSONA_OUTPUTS`.

`test_variants_guard.py` fails when a declared state has no scenario, when a `cases` call sits on a
scenario of another function, and (best effort) when a module in `MODULES` reads a setting
(`rule("...")`, `rule(CONSTANT)`, `features.enabled("...")`, or readers such as
`checks_accepted()`, `online_payments_enabled()`, `autopay_on()`, `one_owner_rule()`,
`setup_mode.on()`, `communication_approvals_needed()`) that is neither declared nor excused.
Assert facts (is the check line there, who got a letter, how many approvals), not tone: a wording
pass is coming.

## Repeatability

Every scenario passes alone, in any order and on any number of workers: nothing depends on the
order, the wall clock or another test's data. Dates come from `timezone.localdate()` at run time;
codes are generated for the current 30-second window at sign-in. Checks:

```bash
SCENARIO_SHUFFLE=<seed> pytest -n 3 regression/scenarios   # modules and tests in a seeded order
pytest -n auto regression/scenarios                          # as many workers as cores
pytest "regression/scenarios/test_x.py::test_y[persona]"     # any one alone
```

The `scenarios` stage runs with a seeded shuffle (the seed is printed and in the stage's JSON, so a
failure can be repeated with the same order).

Two leaks the shuffle found (2026-12-08), and the rules they left:

- **State outside the database.** The world's `User` objects are shared by a module's scenarios
  and a savepoint rollback fires no signal, so roles cached on them (`core.policy`'s roles
  generation) outlived a scenario that changed a persona's roles. The `world` fixture now bumps the
  generation and reloads every persona's login before each scenario. Anything else a scenario
  caches in memory must be reset the same way.
- **Time of day.** A job that counts calendar days (`timezone.localdate`) was driven with
  "now + N days + 1 hour", which crosses local midnight in the last hour of the day. Drive such jobs
  at a fixed local time of a computed date (local noon), never at an offset from now.

Last measured (2026-12-08): every one of the 240 test functions alone; seeds 11, 2026, 7 and 90210
with `-n 3`; `-n auto`: all 1252 pass.

## Environment switches (all off unless set)

| Variable | Effect |
|---|---|
| `SCENARIO_FUNCTION=<key>[,<key>]` | Only those functions' scenarios |
| `SCENARIO_SHUFFLE=<seed>` | Shuffle modules and the tests within each module, seeded |
| `PERSONA_OUTPUTS=<dir>` | Save every email and PDF per scenario; `python3 -m regression.scenarios.outputs_index <dir>` writes `index.html` |
| `PERSONA_MUTANT=<json>` | One mutant for the whole run (set by `mutate.py` only) |
| `SCENARIO_RESULTS_DIR=<dir>` | Where the coverage recorder writes (default `regression/out/scenarios/`) |

## The mutation check

```bash
python3 -m regression.scenarios.mutate                     # every function, then the side effects
python3 -m regression.scenarios.mutate --function vote.ballots --no-side-effects
python3 -m regression.scenarios.mutate --list              # the plan only
```

For each permission in a function's `DECISIONS`, one persona the matrix refuses is granted it, and
one it allows loses it; only that function's scenarios run. A mutant that leaves every scenario
green **survived**: a scenario that does not really check that rule. Four side-effect mutants
(no audit, no mail, own-matter refusals off, scoping off) run the whole suite each. Report:
`regression/out/mutation-report.md` and `.json`, and one summary line with the score. Run it with
every `/regression` (the `scenarios` stage's periodic step in `profile.yaml`) and after adding a
function; fix every survivor, or record it as equivalent with the reason.

`--functions a,b` takes a comma-separated list (the workflow's input). The report also writes
`regression/out/mutation-summary.md`: the overall score, the score per function, and each surviving
mutant with where it cuts in (`core/policy.py:<line>` of the permission, or the replaced function)
and what was changed ("sole_owner given vote.cast").

### How to run it on Bruce

GitHub, **Actions → mutation → Run workflow** (`.github/workflows/mutation.yml`, manual only: never
on pull requests, pushes or the schedule, and not part of `ci-result`). Inputs: `functions` (blank:
all; comma-separated names from `matrix.py`) and `side_effects` (off by default; on adds the four
whole-suite mutants). On `main` it runs on the owner's PC like CI's tests (labels `self-hosted`,
`hoa-local`); from any other branch, or while the repository variable `LOCAL_RUNNER` is `off`, on
GitHub's runner. The database is set up by `.github/scripts/test_database.sh`, the same as CI's test
job (`regression/tests/test_mutation_workflow.py` keeps them equal). The run's summary page shows the
scores and the survivors; the full report is the `mutation-report` artifact (kept 14 days). The job
is red while any mutant survives or errors.

# Handback: 0.86.0 test speed (branch `claude/b086-test-speed`)

Owner 2026-12-08: "do 1-3". Tests, conftest and CI scripts only; no product code, no workflow
file touched (only `.github/scripts/test_database.sh`), so the pull request still runs on Bruce
(EXP-001: the `pins` group is not touched). No action changed. Every limit stays at least 3 hours
(the new `pg_dump`/`pg_restore` calls have a 3-hour timeout). Nothing dropped, skipped or run less
often: every assertion of the long tests is still made, split per page or URL, or on a shared
world inside savepoints.

## What changed

1. **Migrated template kept between runs** (`core/tests/template_db.py`,
   `.github/scripts/test_database.sh`).
   - The template's mark is now a fingerprint (not the run id): every `*/migrations/*.py`, the
     project modules they import (found by parsing the imports: `core/append_only.py`, the models
     used for defaults, `ledger/allocation.py`, `governance/sealing.py` ...), `template_db.py`,
     `docker/postgres/init-roles.sh`, every installed package and version, `SELECT version()`,
     `HOA_TEST_PG_IMAGE` and `DB_APP_ROLE`. A matching template is reused as it is; anything else
     builds afresh (the old behavior). Half-built templates are never marked.
   - On Bruce the Postgres is a tmpfs container, so `test_database.sh` (self-hosted runners only,
     `RUNNER_ENVIRONMENT=self-hosted`) writes `HOA_TEST_TEMPLATE_STORE=<_work>/_hoa_test_template`
     (mode 700), `HOA_TEST_PG_CONTAINER=$PG_NAME` and `HOA_TEST_PG_IMAGE` to `$GITHUB_ENV`. The first
     worker restores `<fingerprint>.dump` with `docker exec -i <container> pg_restore -U hoa_owner`
     (the container's own tools, the password via `-e PGPASSWORD`, never on the command line),
     checks every migration on disk is recorded in it, and otherwise (missing, broken, not fully
     migrated) deletes the dump and migrates; after a fresh build it dumps (`pg_dump -Fc`, atomic
     rename, mode 600) and keeps the newest 3. GitHub's runners get nothing (they start empty).
   - Each worker prints `[template_db]` lines past pytest's capture (lock wait, how the template was
     made and how long, the copy's time); `HOA_TEST_TEMPLATE_QUIET=1` silences them.
   - `regression/tests/test_mutation_workflow.py` still holds: both workflows call the same script,
     unchanged step. The mutation check runs pytest with `--reuse-db`, which never used the
     template, so it is unaffected.
2. **The two long tests**
   - `test_no_page_names_a_home_by_lot_number` moved to `core/tests/test_addresses_sweep.py`: one
     test per page (447 at collection: URL names without arguments, `?mine=1` views, 372 URL-matrix
     GET targets, `?view=roster`), the URL matrix's world built once per worker for the module
     (savepoint per test). `test_the_sweep_has_its_pages` guards the list (more than 400, more than
     300 targets, no duplicates, every `?mine=1` view) and proves the sweep renders HTML (five
     sample pages: each for someone, at least two for each of the three people), replacing the old
     "more than 150 rendered" count. Same three people, same `_offending` check.
   - `test_a_schema_bigger_than_one_transaction_may_lock_is_emptied`: the 857 s was creating and
     then dropping about 17,000 sparse tables (9 lockable objects each) to exceed
     `512 x 300 = 153,600`. Each table now carries 40 CHECK constraints and 8 append-only triggers
     (plus key, sequence, default, foreign key; every 20th table refers to `parent`, the others to
     the table before), and tables are added in batches of 20 until the counted objects pass the
     limit (+500): about 2,540 tables. The assertion `_objects(conn) > limit` and every check after
     the psql run are unchanged; a `DROP SCHEMA CASCADE` locks constraints and triggers just as it
     does tables, so the "bigger than one transaction may lock" case is the same.
   - Also split (from the evidence list): `test_every_operations_url_is_refused_while_switched`
     (227 s) moved to `core/tests/test_demo_review_045_walk.py`, one test per URL name, each doing
     the real-sysadmin probe and the switched GET and POST for its URL; people made once per module
     (`make_people()`, factored out of `test_demo_review_045.py`'s `w`); a guard keeps the list
     over 300 and checks the four known operations pages are still found as such. Added to the
     gate's `GATE_TESTS` beside its old module.
3. **Shared worlds**
   - Persona scenarios: `_persona_world` is package-scoped (was module): built once for each run of
     the package's modules on a worker, rolled back when the worker leaves the package, savepoint
     per test as before; the per-test `world` fixture still clears the cache, bumps the roles
     generation and reloads each persona's login. New guard
     `test_scenario_quality.py::test_every_scenario_module_runs_in_savepoints` (every module but the
     three no-database guards is `django_db`, and those use no persona fixture). README updated.
   - Default oak_creek seed checks moved into `community/tests/test_demo_coverage.py`, which already
     seeds once per module (now with `VENDOR_DOCUMENT_KEY=""` pinned and the command's output kept):
     `test_seed_demo_builds_the_fictional_community`, `..._includes_operations_and_every_page_loads`
     (test_commands.py), `test_default_is_oak_creek_and_its_output_is_unchanged` and the oak_creek
     neighbors case (test_demo_datasets.py; the check is now `check_neighbors()`, the fresh_start
     case stays there), `test_no_personal_data_in_the_sheet_of_the_demo_community`
     (test_presidents_letter.py), `test_demo_has_every_renewal_and_retention_state` (was
     documents/tests/test_demo_renewals.py, now removed), `test_without_a_key_the_demo_skips_onboarding`
     (test_vendor_onboarding_demo.py). Seeds with other settings (the vendor key, after bootstrap,
     `allocation.suspended()`, fresh_start, blank, the "naming oak_creek" comparison) stay as they
     were: their seed differs.
   - `governance/tests/test_presidents_letter.py`: its `w` world (about 14 s per test, 25 tests) is
     built once per module (`letter_world`), each test in a savepoint; `w` reloads the objects and
     drops cached roles each test.

## Measured (this container, 4 cores, Postgres 16 with CI's settings, `-n 4 --dist worksteal`)

| Files | Before (v0.85.0) | After |
|---|---|---|
| test_addresses + test_empty_database (+ new sweep, test_template_db) | 641 s wall (template 290 s, empty-db 345 s, lot sweep 275 s) | 113 s wall, template reused; empty-db 26 s; sweep spread over workers |
| empty-database test alone, quiet server | 319 s (130 s create + 189 s empty) | 19 s (11 + 8) |
| demo files (coverage, datasets, commands, presidents letter, vendor demo, renewals, 045) | 669 s wall (template ~330 s) | 216 s wall (template reused) |
| persona suite (regression/scenarios, 6,106/6,107 tests) | 1,158 s wall including a 311 s migrate: about 847 s of tests | 1,163 s wall including a fresh 354 s migrate: about 806 s of tests (-5%) |
| governance/tests/test_presidents_letter.py `w` world | 18-19 s setup on each of about 25 tests | 13 s once per worker |
| template: migrate / restore from store / reuse in server / per-worker copy | 290-354 s | restore from the store 3.6 s; reuse in the server 0 s; copy 0.1-1.1 s |

The persona suite gains little from the package scope (its world takes about 3 s to build);
its time is per test, mostly signing in (see the finding below).

The ~245 s "setup" per worker on Bruce is the migrate itself plus the wait for it: the copy
(`CREATE DATABASE ... TEMPLATE`) takes 0.1-1.1 s per worker here and the lock wait equals the
migrate time to the tenth of a second (log above). Nothing to gain on the copy.

Expected on Bruce (14 workers, 38:26 now): template ~245 s -> the restore time (once the store has
the dump; the first run after any migration or package change still migrates and stores it), the
empty-database test 857 s -> roughly 50 s, the lot-number and 045 walks spread over 14 workers
instead of 610 s and 227 s on one, about 8 seeds of 75-141 s and the presidents letter's 25 x 14 s
worlds gone. The tail of the run was the long single tests; I expect roughly 6-9 minutes off the
wall time (to about 30 minutes), more once the persona-suite sign-in finding below is fixed.

## Finding (product code, not changed here)

Profiling the persona suite (py-spy, two area files): about 30% of its time is signing in, and
three quarters of that is allauth's "Successfully signed in" message: `DefaultAccountAdapter.add_message`
renders the message template with a `RequestContext`, which runs `core.context_processors.navigation`
-> `my_items.nav_counts` (every My items query) just to make a one-line message, on every sign-in in
production too. Rendering the message without the navigation context processor (or making
`nav_counts` lazy) would cut every sign-in's cost and an estimated 20% of the persona suite. Proposed
for the next release; owner's call since it touches the sign-in path.

## Proposed IDs and changelog (not edited here)

New tests needing IDs: `core/tests/test_addresses_sweep.py::test_the_sweep_has_its_pages` and
`::test_no_page_names_a_home_by_lot_number[<page>]` (447);
`core/tests/test_demo_review_045_walk.py::test_the_walk_has_its_urls` and
`::test_every_operations_url_is_refused_while_switched[<name>]`;
`core/tests/test_template_db.py::test_the_fingerprint_covers_migrations_their_imports_and_the_server`,
`::test_the_fingerprint_follows_a_files_content`, `::test_the_store_is_off_unless_asked_and_names_dumps_by_fingerprint`,
`::test_the_container_tools_get_the_password_from_the_environment_only`, `::test_the_store_keeps_the_newest_dumps`,
`::test_a_stored_template_restores_fully_migrated_and_a_broken_one_is_refused`;
`regression/scenarios/test_scenario_quality.py::test_every_scenario_module_runs_in_savepoints`;
the moved tests under `community/tests/test_demo_coverage.py::` (seven names above) and
`community/tests/test_demo_datasets.py::test_demo_homes_have_the_houses_either_side_as_neighbors`
(no parameters now).
Retired (moved): UNIT-3610, UNIT-5029, UNIT-528, UNIT-533, UNIT-2962, UNIT-10937, UNIT-10938,
UNIT-4391, UNIT-4167, UNIT-6742 (map each to its new node id). UNIT-4970 keeps its node id.
Catalogue updated: `documents_renewals.yaml` (the moved renewals test), `fixes_045.yaml` (the walk
module).

CHANGELOG line (0.86.0):
- The test suite runs faster on the owner's PC: the migrated test database is kept between runs
  and only rebuilt when a migration or package changes; the slowest single tests are split per
  page or made smaller with the same checks; demo and persona worlds are built once and shared.

## Risks

- A schema change that comes from neither a migration file, a module a migration imports nor a
  package version (for example a migration reading a setting) would reuse a stale template. The
  fingerprint has a `FORMAT` constant to bump; `HOA_TEST_DB_TEMPLATE=0` turns it all off.
- The docker-exec path (`pg_dump`/`pg_restore` inside the container, local socket as `hoa_owner`)
  could not be run here (no Docker); the local-tools path was (store, restore, broken dump refused,
  fully-migrated check). If it fails on Bruce the template is simply migrated (fallback) and the
  `[template_db]` line says why. Please read those lines in the first two Bruce runs: the first
  should say "migrated and stored", the second "restored from ...".
- The store sits on the runner's disk: any job on Bruce could plant a dump under a fingerprint.
  Jobs there already run this repository's own code, and a dump only fills the throwaway test
  database.
- Package-scoped persona world: a future scenario module without `django_db` could leak changes
  into the next module; the new guard fails on it.

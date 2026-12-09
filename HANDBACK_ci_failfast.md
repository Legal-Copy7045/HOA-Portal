# Handback: 0.87.0 CI runs the last run's failures first (branch `claude/b087-ci-failfast`)

Owner 2026-12-08 ("Yes, do that"), via the coordinator. Base: `origin/claude/integ-0860` (3949446).
Part 1, last run's failures first: tests, conftest and `.github/scripts/test_database.sh`; no workflow change.

Part 2, widened by the coordinator: an "Affected tests first" step. This **changes
`.github/workflows/ci.yml`** (the test-shard job only: one new step, checkout `fetch-depth: 2`, and
the summary step reads the new step), so this pull request's tests run on GitHub's runners
(EXP-001). No action was added or re-pinned. Nothing is skipped: when the affected tests pass, the
whole suite runs as before. Every limit is unchanged (180 min jobs); the new subprocesses have
3-hour timeouts.

## Design

- `core/tests/failfast.py` (new), wired into the root `conftest.py`:
  - **Reading:** `HOA_TEST_FAILFAST_FILE` names a JSON file (`format`, `repository`, `failed`).
    Unset means the feature is off. A missing, unreadable, corrupt or foreign file (another format
    or `GITHUB_REPOSITORY`) gives the normal order. At most 500 ids are read or written, and only
    strings shaped like node ids are accepted.
  - **Ordering:** `pytest_collection_modifyitems` picks the shard first (unchanged), then reorders,
    so a failed test still runs in its own shard. The hook runs after the scenario shuffle and after
    pytest-django's own sort.
    - xdist 3.8's worksteal first hands each worker a contiguous slice (`pending[:len // nodes_left]`),
      so the earlier failures are placed at the start of each worker's slice. They start at once on
      all workers, and every other test keeps its relative order, so module fixtures stay together.
    - `chunk_sizes` reproduces worksteal's split; a test checks it against the algorithm.
    - Under xdist the ordering survives, so no separate "failed ids first" step was needed.
  - **Early report:** the controlling process learns the collected ids from
    `pytest_xdist_node_collection_finished`, or from its own collection without xdist. Once every
    earlier failure has finished (its teardown report), it prints
    `failfast: the N tests that failed last time ran first: K failed again, M passed`, plus the ids,
    on the terminal and in `GITHUB_STEP_SUMMARY`, minutes into the run.
  - **Recording:** at the end the controlling process replaces the file with this run's failures
    (failed setup, call or teardown). A green run empties it. An interrupted run, or one with no
    tests or a collection error, keeps the old list. Writes are atomic.
- **Bruce:** `test_database.sh` exports `HOA_TEST_FAILFAST_FILE` only when `RUNNER_ENVIRONMENT=self-hosted`
  and `GITHUB_JOB=test-shard`. That leaves out the mutation check, which shares the script and whose
  mutants fail on purpose.
  - The file is `<_work>/_hoa_test_failfast/<owner_repo>/<key>.json` (folder mode 700). The key is
    `pr-<N>` from `refs/pull/<N>/merge`, otherwise `branch-<name>`, with names sanitized.
  - It is written by this repository's runs only: the path carries the repository, and the file
    must name it.
- **GitHub's runners (not applied):** these need `actions/cache` in `ci.yml`. That is a workflow
  change, and I could not verify a commit SHA for `actions/cache` from here (this session may read
  only this repository). Until it lands, GitHub-runner runs keep the normal order, which is the same
  as today. The minimal patch, for the coordinator to pin and apply:

```yaml
      # in job test-shard, before "pytest":
      - name: Last run's failures (GitHub's runners)
        if: runner.environment == 'github-hosted'
        uses: actions/cache/restore@<sha>  # v4.x
        with:
          path: .failfast
          key: failfast-${{ github.ref }}-${{ matrix.shard }}-${{ github.run_id }}-${{ github.run_attempt }}
          restore-keys: failfast-${{ github.ref }}-${{ matrix.shard }}-
      # after "pytest":
      - name: Keep this run's failures (GitHub's runners)
        if: always() && runner.environment == 'github-hosted' && hashFiles('.failfast/last-failed.json') != ''
        uses: actions/cache/save@<sha>  # v4.x
        with:
          path: .failfast
          key: failfast-${{ github.ref }}-${{ matrix.shard }}-${{ github.run_id }}-${{ github.run_attempt }}
```

  `test_database.sh` would then also export, for `github-hosted` runners,
  `HOA_TEST_FAILFAST_FILE=$GITHUB_WORKSPACE/.failfast/last-failed.json`. One cache per shard: a
  failure that moves to the other shard after tests are added is just not put first.

## Part 2: Affected tests first

- `regression/tools/affected_tests.py` (local: `python3 regression/tools/affected_tests.py [--base origin/main] [--cap N]`)
  prints pytest arguments, strongest first, each only once:
  1. the last run's failures;
  2. changed test files that still exist;
  3. test files importing a changed module, or importing a `services.py`/`models.py` that imports
     one (from an `ast` import map built at run time, about 5 s for the repository);
  4. test files naming a changed template (`app/page.html`), a URL name added or removed in a
     `urls.py`, or a string literal added or removed in the diff (12 to 200 characters, at most 300
     literals), ordered by number of matches.
  - The cap is 2,000 tests (each file counted by its `def test_` lines), taken by kind in that order.
  - No git, or an unknown base: only the last failures. An empty diff: the same.
  - Not done yet: `run.py gate` does not call it (optional in the brief).
- In `ci.yml`, step "Affected tests first", before the full run in each test job:
  - Selection: a pull request compares with `HEAD^1` (the merge commit's base, hence checkout depth
    2); other events (dispatch, schedule) select only the last failures.
  - The run: `pytest -rfE --shard "$SHARD" -n auto --dist worksteal @affected.txt`, with no `-x`, on
    the job's same throwaway database. On Bruce the template is restored or reused, so the full run
    then reuses it.
  - If it fails, the job ends red there. The summary step writes "The full suite did not run because
    affected tests failed" and that step's failures; `test` and `ci-result` see a failed shard.
  - If it passes, the full run follows unchanged, **the affected tests included again** (not
    deselected: simpler, and the full run stays the complete gate).
  - Exit 4 or 5 (a stale id in the last-failed list, or nothing of the selection in this shard) does
    not fail the step; the full run follows.
  - The step's failures also replace the last-failed list (the recorder runs in both pytest calls).
- Measured locally (4 cores, template reused): for this branch's own change (16 files, 252 tests),
  selection about 5 s plus 31 s of tests, **37 s** in all. **Not measured on GitHub's runners**: that
  needs this branch pushed and a pull request, which this session is not cleared to do (see the
  message).
- Policy note: when an affected test fails, that run no longer reports the rest of the suite.
  Failures elsewhere show only after the fix is pushed.

## Checked

- `core/tests/test_failfast.py` has 17 tests:
  - Write and read back, deduplicated.
  - Missing, corrupt, wrong-format, other-repository and non-list files give the normal order.
  - Unset variable means no change.
  - The 500-id limit holds on write and on read.
  - The slice sizes match worksteal.
  - Failures go first with nothing lost or repeated, and the other tests keep their order.
  - Every worker's slice starts with a failure.
  - The shard is picked before the order, through the real root hook.
  - The early report fires once, also for a setup error.
  - Recording: an interrupted run keeps the list; a failed or green run replaces it.
  - Workers never record.
  - A real `pytest -n 2 --dist worksteal` subprocess over 200 tests across three runs: the first
    records 2 failures, the second starts each worker with one of them, runs all 200 and prints
    "2 failed again", the third (now passing) prints "0 failed again, 2 passed" and empties the list.
- On real suite files, with a planted list of three ids (including a shuffled persona scenario):
  `-n 4 --dist worksteal --shard 0/1` printed the report line mid-run; 240 passed and the list was
  emptied.
- Gate: see the coordinator message.

- `regression/tests/test_affected_tests.py` has 6 tests, on a throwaway git repository:
  - An empty diff selects only the failures.
  - No git or no base selects nothing but the failures.
  - A changed module selects its importers and the importers of the `services.py` that imports it,
    plus a test naming a removed literal.
  - A changed template, URL name or test file selects exactly those tests.
  - The cap holds, strongest first.
  - The command prints one argument per line.
- The CI-config tests (`test_image_pins`, `test_ci_shards`, `test_ci_local_runner`,
  `test_mutation_workflow` and the other workflow tests: 172) pass with the new step.

## Proposed IDs and changelog

New: `core/tests/test_failfast.py::*` (17) and `regression/tests/test_affected_tests.py::*` (6);
catalogue entries added in `platform.yaml`.
CHANGELOG (0.87.0): "CI runs the tests a change affects first (the last run's failures, the changed
tests, the tests importing a changed module or naming a changed template, URL or text) and stops
there when one fails; otherwise the whole suite runs as before. On the owner's PC the previous run's
failures also run first inside the full run, and a line says within minutes whether they failed
again."

## Part 3: sign-in without the navigation counts (product code, coordinator 2026-12-09)

- `accounts/adapter.py`: `AccountAdapter.add_message` renders allauth's message templates without
  the request, then hands the text to allauth's own `add_message`.
  - allauth used a RequestContext, which ran every context processor, including the sidebar's
    `my_items.nav_counts`, on each sign-in just to render the portal's "signed in" message, which
    is empty and so was thrown away.
  - Every allauth message template takes its values from the message context, so the text is
    unchanged. A missing template is still ignored, a plain `message=` still goes straight through,
    and headless requests are still handled by allauth.
- Measured:
  - The authenticator-code POST that signs in went from **164 to 78 queries**.
  - Three persona files (1,338 scenarios, `-n 4`) went from **187 s to 146 s (−22%)**.
  - Across the persona suite (about 12 to 14 minutes on Bruce) that suggests 2 to 3 minutes saved.
  - Every real sign-in is lighter too.
- `accounts/tests/test_signin_message.py` (7 tests):
  - The sign-in POST calls no `nav_counts` and stays within 110 queries. It fails against the old
    adapter.
  - Five message templates keep their text, and the portal's empty "signed in" message adds nothing.
  - A plain message is still added and a missing template is still ignored.
- Ran: all of `accounts/`, the persona sign-in, stronger sign-in and access scenarios, and the
  fresh-resume tests. 865 passed.

## Risks

- If worksteal's first split changes in a later xdist, the failures still run early (they are
  first in the order), just not at once on every worker. The test pinned to xdist's algorithm would
  show it.
- A failure list from a run that crashed mid-way is kept. That only affects order.

# Handback: 0.87.0 CI runs the last run's failures first (branch `claude/b087-ci-failfast`)

Owner 2026-12-08 ("Yes, do that"), via the coordinator. Base: `origin/claude/integ-0860` (3949446).
Tests, conftest and `.github/scripts/test_database.sh` only. **No workflow file changed**, so this
pull request still runs on Bruce (EXP-001). Nothing is skipped or deselected: the whole suite runs in
the same job, only the order changes. No new limit; the helper test's subprocess has the 3-hour
timeout.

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

## Proposed IDs and changelog

New: `core/tests/test_failfast.py::*` (17 tests; catalogue `platform.yaml` entry added).
CHANGELOG (0.87.0): "CI on the owner's PC runs the tests that failed in the previous run of the same
pull request first, in the same full run, and says within minutes whether they failed again."

## Risks

- If worksteal's first split changes in a later xdist, the failures still run early (they are
  first in the order), just not at once on every worker. The test pinned to xdist's algorithm would
  show it.
- A failure list from a run that crashed mid-way is kept. That only affects order.

# Test audit data, 2026-12-21 (Bruce)

Fresh clone of main (commit in commit.txt), own Postgres container, `pytest -n 12 --dist worksteal`, nice 10, CI sometimes running alongside.

- `junit.xml.gz`: every test with its time (pass 1).
- `pass1-output-durations.txt.gz`: pytest output with `--durations=0` (tests under 0.005 s are left out of that list; junit has them all).
- `collected.txt.gz`: `pytest --collect-only -q`.
- `wall.txt`: wall times and exit codes.
- `ci-jobs/`: slowest-25 lists and totals from 11 recent CI test jobs on Bruce (index.tsv).
- Caveat: the ~410 s "slowest" tests are each xdist worker's first test, waiting while one worker migrated the template database.

## Pass 2: coverage (`--cov=. --cov-context=test`, 54 min, 28,976 passed, 60 skipped)

- `coverage.sqlite.gz`: the raw `.coverage` database (293 MB unzipped) with a context per test phase (`<test>|setup`, `|run`, `|teardown`). Read it with coverage's API (`CoverageData`) or sqlite (tables `context`, `file`, `line_bits`; numbits via `coverage.numbits`). Paths are under `/home/steve/test-audit/`.
- `per-test-coverage.tsv.gz`: one row per context: files touched, lines touched, and a SHA-1 of the exact line set (same hash = identical product lines covered).
- The full `coverage json --show-contexts` export was 19.7 GB (3 GB gzipped), too big for git, so it isn't here. It is rebuildable from the sqlite file.
- Coverage counts product code only: pyproject omits `*/tests/*`, migrations and a few files. Tests that only read files (workflows, docs) or test test helpers share the same tiny or empty line set, so the biggest identical group (2,550 run phases) is mostly those, not real duplicates.
- Run phases: 28,982, with 19,422 distinct line sets; 11,304 share theirs with at least one other test.

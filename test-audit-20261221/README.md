# Test audit data, 2026-12-21 (Bruce)

Fresh clone of main (commit in commit.txt), own Postgres container, `pytest -n 12 --dist worksteal`, nice 10, CI sometimes running alongside.

- `junit.xml.gz`: every test with its time (pass 1).
- `pass1-output-durations.txt.gz`: pytest output with `--durations=0` (tests under 0.005 s are left out of that list; junit has them all).
- `collected.txt.gz`: `pytest --collect-only -q`.
- `wall.txt`: wall times and exit codes.
- `ci-jobs/`: slowest-25 lists and totals from 11 recent CI test jobs on Bruce (index.tsv).
- Caveat: the ~410 s "slowest" tests are each xdist worker's first test, waiting while one worker migrated the template database.

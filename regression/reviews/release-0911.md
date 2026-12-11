# Security review: release 0.91.1 (`v0.91.0...claude/project-thread-g605dr`)

Diff-scoped review, 2026-12-11, three independent read-only reviewers (bugs, claims, exposure) on `regression/run.py brief`, scoped to the 0.91.1 diff (the previous logged run's commit was on a deleted branch). Scope: the CI test job's routing (`ci.yml` step `where`, `.github/scripts/changes.py`), the `readiness` input, each test once per job (`core/tests/passed_once.py`, root `conftest.py`), the persona results tag, `WALK_ROLES`, and the D-SPEED rule docs. No product code changed.

**Counts:** high 0 · medium 1 · low 3 · info 6. All 52 claims held.

## Fixed in 0.91.1

- **BUG-001 (medium): the readiness run left out the tests that passed in its affected step**, so the last run's failures never ran in the shuffled order. The whole-suite step no longer reads the record when readiness is ticked (`test_the_full_run_leaves_out_only_what_passed_in_the_affected_step`).
- **BUG-002 (low): on GitHub's four shards the affected subset and the whole suite shard differently**, so the passed-once line over-reported. Passed-once now applies only to an unsplit run (the PC's `--shard 0/1`); split runs record and deselect nothing (`test_only_an_unsplit_run_records_or_deselects`).
- **SEC-001 (low): docs and comments still said two shards.** Updated.
- **EXP-002 (info): quoted file names missed the pins patterns.** `git -c core.quotePath=false diff -z` (`test_a_pinned_file_with_an_unusual_name_still_counts`).
- **EXP-003 (info): a branch behind a pin bump on main ran older pins on the PC.** The pins check also compares with `origin/main` itself (`test_a_branch_behind_a_pin_bump_on_main_counts_as_pins`).
- **BUG-003 (info): the readiness comment said "on the PC" only.** Corrected.
- Also, from the self-check before the reviewers: a renamed or deleted pinned file now counts by its old path (`--no-renames`, `test_a_pinned_file_moved_away_still_counts`).

## Accepted (owner's D-SPEED trade-off; no change)

- **EXP-001 (low): the pins check runs the branch's own `changes.py`.** A writer could make it say false, but a dispatched run uses the branch's own `ci.yml`, which could name the PC runner directly. The boundary was and stays write access to the repository; the check guards against accidents.
- **EXP-004 (info): code under test could write the passed-once record.** No new capability: the same change could edit `conftest.py` or `ci.yml`. Outside forgery and reuse are ruled out (record in `runner.temp`, bound to repository and commit).
- **SEC-002, SEC-003 (info):** the PC boundary as above; skipped tests never counted as passed, confirmed.

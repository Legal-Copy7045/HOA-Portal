# Security review: release 0.92.1 (`v0.92.0...claude/project-thread-i8q3e0`)

Release 0.92.1 is test code only: D-SPEED G from PR 124, the slowest tests made faster. Nothing in the portal changes, and no workflow, Dockerfile or deployment file changes.

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to this diff.

**Counts:** high 0, medium 0, low 4, info 6. All 8 claims checked held. bandit and pip-audit are clean.

## Fixed in 0.92.1

- **BUG-002 (low): derived database names were never checked against Postgres's 63-byte limit.**
  - Postgres cuts longer names short, so a long name could point a copy's DROP at another database.
  - Fix: the kept seed is turned off when a derived name would be cut (`seeded_copy.names_fit`).
- **BUG-003 (low) and EXP-002 (info): the seed's files sat in a shared `/tmp/hoa-test-seed`, and its owner and mode were never checked.**
  - Fix: the files now go in the CI job's `RUNNER_TEMP`, or else a folder of the user's own, `hoa-test-seed-<uid>`. That folder is mode 0700 and refused if another account owns it.
- **BUG-003 (low): `drop_run_seeds` built its DROP statement from a name without quoting it.**
  - Fix: `psycopg.sql.Identifier`.
- **BUG-006 and SEC-002 (info): comments, docs and the catalogue said 0.93.0.**
  - Fix: now 0.92.1.

## Accepted or queued

- **BUG-001 (low): a pull request's forward-migrated template can hide migration-order bugs.**
  - Accepted as D-SPEED G's trade-off. The readiness run before every release still migrates from zero and turns the kept seed off, so such a bug shows there before the release PR.
- **EXP-001 (low): a branch's own test code could write the kept template store** and so poison a dump that main or other pull requests later restore.
  - The boundary is not new: only this repository's own branches run on Bruce, and code there can already reach docker (0.86.0 E1). The impact is on whether test results can be trusted, not on data exposure.
  - Queued: copy main's dump into `RUNNER_TEMP` for pull requests, or keep a sha256 of each dump where a pull request cannot write it.
- **SEC-001 (info):** the template check compares trigger names only, not what the triggers do. Queued with EXP-001.
- **EXP-003 (info):** paths in a manifest should be checked before they are hashed. Queued with EXP-001.
- **BUG-004 and BUG-005 (info):**
  - The copy check compares row counts per table, not rows.
  - The seed's date is read before taking the lock.
  - A reuse test reads the seed's mark without holding the lock.
  - All are queued.

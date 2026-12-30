# Security review: release 0.234.1 (`main...claude/project-thread-e2avpm`)

"Remove old backups": a delete by version that a store without versions refuses is made again by name; a run cut off before its result is tried once more; failures name their cause. No migration, page, dependency or outbound host.

Three fresh read-only reviewers (bugs, claims, exposure) read the release on 2026-12-30 (UTC). **Counts:** critical 0, high 0, medium 0, low 8, info 3. The claims reviewer read the release's change in full and spot-checked most of the 53 claims; this was not a full audit of the whole portal.

## Fixed

- **Retry:** a run that printed its result is finished and is not repeated, so one task doesn't remove a second night's worth. A `HOLD` file is looked for before each try.
- **Failures:** an unforeseen error is named by its kind and is not called "cut off". The message fits the task's one line.

## Second round

One fresh reader checked those fixes: low 1, info 1. A database that doesn't answer no longer passes as "not set up"; the decision says what the one-line result leaves out after a cut-off.

## Left for catch-up (#838, both older than this release)

- The 400-day safety net on the server doesn't look at a `HOLD` file or a legal hold.
- The wording of one claim about the pinned payment account's wait.

# Security review: release 0.205.0 (`v0.200.0...claude/project-thread-prs538`)

One page lists every scheduled job and its time, restarts have a window of their own, and every restart lets running jobs finish first. The server's scripts, one migration (`core/0060_job_times`) and three pages for the board and sysadmins changed.

The review ran on 2026-12-26, scoped to this release's own changes. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`.

**Counts:** critical 0, high 0, medium 1, low 20, info 2 (three points were found by more than one reviewer). All 53 claims held; CLM-032 now names the restart window. bandit and pip-audit are clean.

## Fixed in 0.205.0

- **BUG-001 (medium):** the morning check could run before a missed monthly charge counts as missed, and then left it to the next day. It now runs at 6:00 AM or later and at least 30 minutes after the posting time.
- **Job times (low):** no job between 1:00 and 1:59 AM (that hour comes twice in the fall); an earlier bank feed no longer skips a day; "Owners told" follows the saved time; the last run stays shown after the job list is cleaned.
- **Restarts (low):** one whose window went by waits for the next; the weekly software update starts halfway through the window; a server restart checks again for a backup or an update after the wait; key and address changes wait for running jobs too, with time limits to match; the server agent leaves the worker alone while a script started by hand is at it.
- **Words and records (low, info):** an automatic restart says the portal asked for it, the audit entry says when a restart was set for the window, the quarterly recovery test is on the page and kept out of the window.

## Left for a catch-up release

- **BUG-005, BUG-012 in part (low):** issue #793.

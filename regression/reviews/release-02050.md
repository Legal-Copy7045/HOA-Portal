# Security review: release 0.205.0 (`v0.200.0...claude/project-thread-prs538`)

One page lists every scheduled job and its time, restarts have a window of their own, and every restart lets running jobs finish first. The server's scripts, one migration (`core/0060_job_times`) and three pages for the board and sysadmins changed.

The review ran on 2026-12-26, scoped to this release's own changes. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`.

**Counts:** critical 0, high 0, medium 1, low 20, info 2 (three points were found by more than one reviewer). All 53 claims held; CLM-032 now names the restart window. bandit and pip-audit are clean.

## Fixed in 0.205.0

- **BUG-001 (medium):** the morning check could run before a missed monthly charge counts as missed, and then left it to the next day. It now runs at 6:00 AM or later and at least 30 minutes after the posting time.
- **Job times (low):** no job between 1:00 and 1:59 AM (that hour comes twice in the fall); an earlier bank feed no longer skips a day; "Owners told" follows the saved time; the last run stays shown after the job list is cleaned.
- **Restarts (low):** one whose window went by waits for the next; the weekly software update starts halfway through the window; a server restart checks again for a backup or an update after the wait; key and address changes wait for running jobs too, with time limits to match; the server agent leaves the worker alone while a script started by hand is at it.
- **Words and records (low, info):** an automatic restart says the portal asked for it, the audit entry says when a restart was set for the window, the quarterly recovery test is on the page and kept out of the window.

## Second round, on the fixes themselves

Two fresh reviewers (design and line by line) read the fixes the same day: critical 0, high 0, medium 3, low 7 (some found by both). All fixed but one low.

- **Medium:** a failed start in the two email set-up scripts is noticed again, so the old settings go back; new database passwords wait for running jobs first; a server restart lets the background worker go on while a backup or restore runs, and gives up after three hours.
- **Low:** a waiting restart starts only while its window is open; an update set for the window moves with it; a window over midnight names its night.

## CodeRabbit, and a third round on its fixes

CodeRabbit (the same day, while a draft): major 2, minor 14 and seven notes on the design. Both majors are fixed: an update whose window went by waits for the next one, and every earlier time of a job is kept, so a past month's charge is worked out from its time then. The minor points are fixed too. Two fresh reviewers read those fixes: medium 1 (a new field not classified for the masked test copy, fixed), low 2.

## Left for a catch-up release

- **BUG-012 in part, SIR-506, SIR-511 and four of the design notes (low):** issue #793.

## Fourth look, after taking in 0.203.0 and 0.204.0

One reviewer read the last small changes and the five files both releases also changed: nothing critical, high, medium or low. One line of the reference named the old waiting time; corrected.

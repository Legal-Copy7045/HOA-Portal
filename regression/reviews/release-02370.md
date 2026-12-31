# Security review: release 0.237.0 (`main...claude/project-thread-dh8f0j`)

The portal keeps how each background job went and why its worker stopped (`core/job_log.py`, `JobRun`, `WorkerLife`, D-JOB-LOG), shows the runs on Scheduled jobs and restarts, and lets the Claude connector read them. Migration core 0061 adds two tables. No new page, no dependency changed.

Fresh read-only reviewers read the release five times on 2026-12-30 and 31 (UTC), each time after the fixes of the one before. **Counts:** critical 0, high 0, medium 5, low 20, info 1. All are fixed with tests, before anything was released.

## Fixed

- **Why the worker ended (4 medium):** a worker that lost its database, ended with an error or lost a part of itself was told as asked to stop, or as out of memory. Each is now told as what it was; a lost database is waited for, 20 seconds at most.
- **Task names (medium):** the cleaner hid half of a name such as the secret ballot's, so its runs could not be found.
- **Who sees the kind of error:** only who may see the Error reports, on the page and in the connector.
- **Sign-in help:** the result of its two jobs would tell a sysadmin whether an address typed there has a login. Only their failed runs are kept.
- **Secrets in a result:** a named value is cleaned with its name, also when it has several lines.
- **The log never harms the work:** a run that can't be kept neither fails its job nor undoes the freeing of one that was cut off, and never closes a live connection.
- **After a restore** the timeline says so instead of blaming memory.

The last fix (a live connection stays open) and CodeRabbit's points about 0.236.0 (who wrote a vendor review) were read once more by a fresh reviewer, who found nothing. A fifth one read the fix for CodeRabbit's point about this release (a stop the timeline could not take is told later): one info point, fixed.

## Checked

Arguments of a job and the message of an error are never stored. Runs go after 30 days, those of jobs that run all day after 2. Tried with a real worker: asked to stop, killed without a word, and the database stopped under it; each was told rightly.

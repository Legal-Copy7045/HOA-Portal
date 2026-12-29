# Security review: release 0.213.0 (`main...claude/project-thread-rrx0ov`)

A background job that hangs or is cut off frees itself (D-JOB-FREED). No migration, permission, sign-in rule, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-27.

**Counts:** critical 0, high 0, medium 3, low 8, info 0. Two of the mediums are one fault, found by both reviewers.

## Fixed in 0.213.0

- **SIR-001, SIR-501 (medium):** the restarted worker took the ended worker's job for its own and ended itself once more. It now counts only jobs that began since its own start. Tried with a real worker.
- **SIR-502 (medium):** a test of the simulation would have failed: its running job had no worker.
- **SIR-002, SIR-503 to SIR-506 (low):** Error reports and the trend leave cut-off jobs out; an old cut-off job that no next run makes good is still reported; the restart window gives the worker time to free a job first; the words on slow answers say what is bounded.
- **SIR-601 (low, second round):** the watch no longer needs the worker's heartbeat, which a database outage ends.

A second round by a fresh reader found every earlier fix holds.

## CodeRabbit (PR 817)

- **Major, fixed:** the worker's end is set by a timer of its own before the wait, so a database that never answers can't put it off. The watch no longer writes the "restart lets its jobs finish" mark, which hid for longer that a worker did not come back.
- **Major, fixed:** one read of a chunked answer can wait for many small pieces; the connection is now ended at the deadline. Tried against a real slow server, plain and encrypted.
- **Minor, fixed:** the sysadmin manual says that not every cut-off job runs again.
- **Minor, not changed:** a cut-off job is not shown by the health check in the minutes before Failed work frees it. A sweep that fails or is late is reported in its own right (failed, or waiting over 20 minutes).
- **Minor, not changed:** an old cut-off job whose next scheduled run does the work is quiet. If that run fails, it is reported itself.

## Third round (fresh reader, the final version)

- **SIR-701 (low), fixed:** the log and Error reports name the job that hung.
- **SIR-702 (low), fixed:** nothing is written to the database before the timer is set. If the database stops answering during the watch's own first question, the watch waits with it; the health checks then report the database.

Nothing is left open.

# Security review: release 0.213.0 (`main...claude/project-thread-rrx0ov`)

A background job that hangs or is cut off frees itself (D-JOB-FREED). No migration, permission, sign-in rule, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-27.

**Counts:** critical 0, high 0, medium 3, low 6, info 0. Two of the mediums are one fault, found by both reviewers.

## Fixed in 0.213.0

- **SIR-001, SIR-501 (medium):** the restarted worker took the ended worker's job for its own and ended itself once more. It now counts only jobs that began since its own start. Tried with a real worker.
- **SIR-502 (medium):** a test of the simulation would have failed: its running job had no worker.
- **SIR-002, SIR-503 to SIR-506 (low):** Error reports and the trend leave cut-off jobs out; an old cut-off job that no next run makes good is still reported; the restart window gives the worker time to free a job first; the words on slow answers say what is bounded.
- **SIR-601 (low, second round):** the watch no longer needs the worker's heartbeat, which a database outage ends.

A second round by a fresh reader found every earlier fix holds.

Nothing is left open.

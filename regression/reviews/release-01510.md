# Security review: release 0.151.0 (`v0.150.0...claude/project-thread-oyw9na`)

Release 0.151.0 folds the weather radar and alerts on the dashboard card, one QR code per statement with an email note worded for the home, the tunnel connector guard and weekly server software updates with rollback, and the CI test database on a free port (a second test runner).

The review ran on 2026-12-21. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.151 is a new minor version), scoped to the changes since the last run and the paths they call. The stand-in review (two passes) ran beside it; its record is `regression/reviews/stand-in/claude-project-thread-oyw9na.json`.

**Counts:** high 0, medium 0, low 5, info 3. All 52 claims held. bandit and pip-audit are clean. The stand-in logic pass found one medium (SIR-501: lifting a tunnel hold deleted `hold.yml` while a running script still named it in its compose command), fixed: a lifted hold is now an empty compose file.

## Catch-up (pre-production rule: edge cases, not blocking)

All in issue #419:

- **BUG-001 (low):** an out-of-range date number in the agent's report makes Updates and restarts fail.
- **BUG-002 (low):** one failed weekly update flags every host component.
- **EXP-001 (low):** the agent re-enables the weekly update timer every minute, so it cannot be paused.
- **EXP-002 (low):** a security update is undone when the tunnel is down for outside reasons within the check window.
- **EXP-004 (low):** each radar request reads both picture loops from the database cache, with no rate limit.
- **EXP-003 (info):** a Cloudflare outage during a cloudflared update keeps the older version 7 days (accepted in D-TUNNEL-GUARD).
- **SEC-001 (info):** CLM-001's text leaves out the pay-code pages open without sign-in (D-PAY-CODE).
- **BUG-003 (info, owner's call):** an emailed statement to a home with no account scans to /pay, but the pay code is printed only on the final mailed copy.

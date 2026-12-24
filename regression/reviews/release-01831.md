# Security review: release 0.183.1 (`v0.183.0..claude/project-thread-pj08ui`)

Release 0.183.1 is catch-up part 39: vendor approvals per version, papers of a member's own matter, half-restored servers, and tests near midnight.

The review ran on 2026-12-24 on the change against the prepared 0.183.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The part had three rounds of its own while it was built (`regression/reviews/stand-in/part39.json`). The record is `regression/reviews/stand-in/claude-project-thread-pj08ui.json`.

**Counts:** critical 0, high 0, medium 0, low 5, info 4 (two points were found by two reviewers). All 22 claims this change can affect held.

## Fixed in this release

- **SIR-501 (low):** a vendor who filled in the form could get a new name or email address between two approvals, and the first still counted.
- **SIR-502 (low):** two helpers taken off a list at once could end in an error page for one of the runners.
- **BUG-001 (low):** the nightly check of packets made a sole board member a copy without their own matter.
- **SEC-001, EXP-002 (low):** a packet the portal makes again stands in a board member's name. The audit log's line about it, which names nobody as its author, now says whose name was used.
- **SEC-002, EXP-004 (info):** the message about the kept settings file says what it holds and to delete it.

## Left for the catch-up releases

- **EXP-001 (low):** an older stored version of a member's own packet copy still names a paper withheld from them since. The paper itself stays closed. Older than this release.

## Accepted

- **EXP-003 (info):** an update by hand with `--force`, or while a service is down, builds the release the server already runs again, also when that release was taken back. That is a repair, and the decision says so.

## Not reviewed

Nothing ran on a real server: not a restart during a kept update, not a half-finished restore, not the scan reader's container.

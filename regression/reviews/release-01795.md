# Security review: release 0.179.5 (`c5bc4d00..claude/project-thread-cjonct`)

Release 0.179.5 is catch-up part 37: what the reviews of 0.175.1 to 0.177.2 left.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.4; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The part had its own two rounds while it was built (`regression/reviews/stand-in/part37.json`). The record is `regression/reviews/stand-in/claude-project-thread-cjonct.json`.

**Counts:** critical 0, high 0, medium 6, low 12, info 1, each point counted once. 19 of the 20 claims this change can affect held; own matters (CLM-015) did not, and does now but for a document attached to a private item (below). bandit is clean, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **BUG-001, EXP-001, SEC-004, SIR-502 (medium):** a long vote title or motion is read in one pass. It could hold a web process for seconds.
- **BUG-002, SEC-002 (medium):** the activity log and its spreadsheet no longer show a member the votes on their own private matter.
- **BUG-003, SEC-001, SIR-503 (medium):** a disputed phone vote on a member's own private matter is shown to, and settled by, another member.
- **SIR-501 (medium):** an owner vote whose total is over a limit is filed as a capital improvement, also when one phase is said to be under it.

A second look at those fixes found two more points, both fixed:

- **SIR-601, SIR-651 (medium):** a disputed phone vote on a member's own open matter can't hold the minutes for good when nobody else can settle it.
- **SIR-602, SIR-652 (low):** "not over one limit or above another" is read as under both.

The release was then rebuilt on 0.179.4 and read once more by two fresh reviewers, with care for merge mistakes and the seven files that came back in the rebuild: nothing above low. A section repeated in `docs/decisions.md` and one line of the release notes were corrected (SIR-801, SIR-803). The walkthrough's board vote now expects the withheld page; that change was read once more on its own.

## Left for the catch-up releases (#606)

- **BUG-004, EXP-002, SEC-003 (medium, before 1.0.0):** a board-only document attached to a private item stays listed in the library for the member whose own matter it is. Only a board member can meet it, and it is older than this release. The release notes say so.
- BUG-005 to BUG-009, EXP-003, SEC-005, SIR-504 to SIR-507, SIR-701, SIR-802: low or info.

## Not reviewed

The server scripts ran only against stand-ins, not on a real server.

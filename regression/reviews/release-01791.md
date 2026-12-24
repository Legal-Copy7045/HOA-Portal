# Security review: release 0.179.1 (`dcc0ae56..claude/project-thread-b3p3ka`)

Release 0.179.1 is catch-up part 32: the sign-in check of steps one board member finishes alone, the scan reader in its own container, and corrections to statements, the weather page, the help assistant and file moves.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.0 (then at `289868ef`); the whole codebase was audited for 0.177.0 the same day. A line-level logic pass ran beside them. The part had two reviews of its own while it was built. The record is `regression/reviews/stand-in/claude-project-thread-b3p3ka.json`.

**Counts:** critical 0, high 0, medium 2 (both failing guard lists after the merge, no fault in the product; fixed), low 8 (6 fixed, 2 queued in part), info 4. Of the 27 claims this change can affect, 25 held; the other two are SEC-002 and SEC-003 below. bandit is clean, and pip-audit reports nothing beyond the recorded exception.

The scan reader was tried with the portal's real image and compose file: healthy, no network, none of the portal's settings in its environment, a scan read and a page drawn over the socket.

## Fixed in this release

- **BUG-001, BUG-002 (medium):** the list of scoping bypasses follows the merged former owners' statements.
- **SEC-001 (low), in part:** buying an investment, where one board member is enough, asks for the check, is recorded as done alone and told to the board.
- **SIR-501, SIR-502 (low):** refusing to close a payment difference and canceling a payment plan look at the reason and the state before any check, so nothing is recorded as done alone for a step that did nothing.
- **SIR-503 (low):** the result of a file move says how many files the bucket holds that the portal doesn't.
- **BUG-003 (low):** the test of a click between the failed emails and their letter reaches that moment.
- **SEC-002, EXP-002 (info):** the scan reader's own words are never logged.

A second look at the fixes found two lows, both fixed:

- **SIR-601 (low):** the last line of a file move stays within the 200 characters the portal keeps, tunnel warning included.
- **SIR-602 (low):** a purchase its recorder may finish alone says so, on both pages and in the message.

A third review, of the release rebuilt on 0.179.0's final version, found one wording point, fixed:

- **SIR-701 (info):** a settings comment names exactly which tools run in the scan reader's container.

## Queued

- **SEC-001 (low), the rest; EXP-001 (low); SEC-003 (info):** #589.

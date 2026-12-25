# Security review: release 0.177.0 (`9432661e..claude/project-thread-ymmri5`)

Release 0.177.0 holds the older open points of 0.144 to 0.164: inspections keep the checklist they were begun with, sign-in email goes out after the page answers, and corrections to letters, refunds, the automatic payment note, Helper insights and the System administration page.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.176.0; the codebase before it was audited the same day. A line-level logic pass ran beside them, and a second round read the fixes; the record is `regression/reviews/stand-in/claude-project-thread-ymmri5.json`.

**Counts:** critical 0, high 0, medium 0, the rest low. All 53 claims hold; the ones this change touches were checked in depth. bandit is clean and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001 (low):** while the AI service is unavailable, only a person's first ten questions a day are kept.
- **SIR-042 (low):** a question kept in an outage has unknown names taken out even before the helper's library was first built.
- **SIR-041, BUG-002 (low):** a number hidden because one or two people use a helper can no longer be worked out from the page's total or a bar.
- **SIR-541 (low):** the same answer of several lines saved twice counts as the same answer.
- **SIR-543 (low):** a long note never costs a violation the words that say who pays.
- **SIR-544, BUG-001 (low):** a text joined from two people can be edited whole.
- **SIR-545, SIR-561, SIR-562 (low):** answers to an item that left the checklist are named, repeated in full and stop the filing.

## Left for a catch-up (#574)

- **SIR-542 (low):** some ordinary words about a limit make a small capital improvement vote ask for the capital improvement type.
- **SIR-042, second half (low, older):** the quick path for a person's own records has the same gap before the library was first built.

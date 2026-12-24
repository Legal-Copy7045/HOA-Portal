# Security review: release 0.179.2 (`claude/project-thread-b3p3ka..claude/project-thread-b3mk7u`)

Release 0.179.2 holds catch-up parts 33 and 34: off-site copies follow the Backup schedule wherever their storage was set up, decisions need the version the page showed, and corrections to merges, minutes, neighbor reminders, records retention and the masked test copy.

The review ran on 2026-12-24. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.1. For claims the change does not touch they only confirmed that the enforcing code is there, so this is no full audit. A design pass and a line-level logic pass ran first; the record is `regression/reviews/stand-in/claude-project-thread-b3mk7u.json`.

**Counts:** critical 0, high 0, medium 2 (both fixed), low 8, info 3. Of 53 claims, 52 held; the other is SEC-003, older and low. bandit is clean and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001 (medium):** the page people are told to check counts the newest 60 off-site copies only, and the first clean-up had no limit. One run now removes at most 31, as on the server, and the release note says what the page counts.
- **EXP-002 (medium), SEC-001 (low):** the masked test copy kept the name of an uploaded invoice file in an audit export's list. It is replaced now.
- **EXP-003 (low):** a HOLD file on the server keeps the off-site copies too.
- **EXP-005 (info):** a portal that can't answer fails the clean-up instead of passing as "not set up".
- **BUG-001 (low):** undoing a merge gives a role, seat or contact back from today also when a later one was changed since.
- **BUG-002 (low):** a minutes file that can't be read is said on the page, not a failure page.
- **BUG-004 (low):** a category code made of digits stays on the test copy.

## Left for a catch-up (#590)

- **SEC-004, EXP-004:** a board member can still act on the disposal of a document withheld from them; a recorded choice, for the owner to confirm.
- **SEC-002, SEC-003, BUG-003** and the open parts of EXP-001 and BUG-002.

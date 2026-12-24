# Security review: release 0.177.1 (`004f61da..claude/project-thread-74xnra`)

Release 0.177.1 holds catch-up part 25 and the open points of 0.169.0: a chair never reads private notes about their own matter, former owners are always told of a balance, two people never overwrite each other's minutes, and corrections to server updates, automatic payments, vendor checks and the sale day of a home. It also carries the help assistant's choice of guides by title (#582).

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.177.0; the codebase before it was audited the day before. A line-level logic pass ran beside them, and a second round read the fixes; the help assistant's change had two independent passes of its own (20 low, all fixed) and a third round read it with the rest; the record is `regression/reviews/stand-in/claude-project-thread-74xnra.json`.

**Counts:** critical 0, high 0, medium 3 (all fixed), the rest low. Of 37 claims, 35 held; the other two failed through SEC-001 and SEC-002, both fixed. bandit is clean, gitleaks finds nothing in the change, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001 (medium):** a private item taken off a running meeting, or sent elsewhere from it, still keeps the shared executive notes from the member it concerns.
- **BUG-001, BUG-002 (medium), EXP-002, EXP-003, SIR-555 (low):** the meeting page's Minutes step uses the same rule as the minutes themselves, also for withdrawn and tabled items, public items with a private action, and items made public after an executive session.
- **BUG-003, EXP-004, SEC-001 (low):** the update log hides the rest of a secret after a closing quote followed by `:`, `;` or `)`.
- **BUG-004, SIR-505 (low):** a letter to one former owner no longer hides that a statement reached another by no route.
- **SEC-002, SIR-506, SIR-556 (low, older):** for a home sold twice in one day, letters and the last buyer's yearly summary follow the hours of each owner.
- **SIR-501, SIR-553, SIR-554 (low):** whoever adds a correction to an executive session's minutes reads it back; other members kept from a part see only that it is there.
- **SIR-502, SIR-503, SIR-507, SIR-551, SIR-552 (low):** who may finish minutes, and the reason My items gives, follow whether the chair can finish them.
- **SIR-504, SIR-508 (low):** a server update check that was paused looks again later, and undoing Docker's packages leaves intrusion monitoring alone.
- **SIR-509 (low):** the live meeting's count of approved items leaves out the reader's own matter.

## Left for a catch-up (#576)

- **SEC-003 (low, older):** the agenda item page, the vote record PDF and the closing email still show a recused member their own private item. Two recorded decisions point different ways, so the owner chooses.
- **SIR-601 (low):** a guess that a task is done in Board Mode counts as an answered question in Helper insights when the AI call failed.
- **SIR-554, second half (low):** the author of an earlier correction to an executive session's minutes can't read it once another member has added one.

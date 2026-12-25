# Security review: release 0.179.3 (`80dc8e6d..claude/project-thread-oxdh6v`)

Release 0.179.3 holds catch-up part 35: bank feeds, a decision on a request to reverse an import, small server scripts, and the later points of 0.175.0, among them the privacy of the owner setup totals.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.2. A design pass and a line-level logic pass had read the change before them, and their fixes were part of what was reviewed. The record is `regression/reviews/stand-in/claude-project-thread-oxdh6v.json`.

**Counts:** critical 0, high 0, medium 0, low 7 (all fixed). All 23 claims this change can affect held. bandit is clean, gitleaks finds nothing in the change, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001 (low, privacy):** on the owner setup totals, a dash could tell that the one owner who stopped on a step had made a choice. One or two who stopped are now left out of the card whatever they chose, and the card says so. A test goes through every small case.
- **EXP-002, BUG-002 (low):** shortened release notes keep numbered and wrapped steps, and say so when the steps alone are too long to show.
- **BUG-001 (low):** a bank line reversed after the day's balance was read and imported again is not counted twice when an equal line was there before.
- **BUG-003 (low):** a restart gives up after about three hours whatever it waits for, and names other server tasks.
- **BUG-004 (low, older):** minutes of a postponed meeting include a written consent adopted up to the day it was held.
- **SEC-001 (low):** a change of the decision day on vote records is taken back, because Verify would have shown another day than records already made.

## Second round, on the version rebuilt on 0.179.2

The same three reviewers read the rebuilt change (`29bbcb67..`): critical 0, high 0, medium 0, low 2 (both fixed). The 25 claims it can affect held.

- **BUG-101 (low):** a consent could be in no meeting's minutes while a postponed meeting was still to be held. Only meetings that were held count as the one before.
- **EXP-101 (low):** the audit log also watches a backup key put back from a recovery kit, from the next backup on.

## Left for a catch-up (#595)

- **SIR-508 (low):** the PDF record of a decision keeps the planned day of a postponed meeting until the day is stored with the record.

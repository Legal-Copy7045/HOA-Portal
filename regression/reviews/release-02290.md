# Security review: release 0.229.0 (`main...claude/project-thread-8pnlt4`)

The owner's picks from the list of open points: the first-year budget comparison, the voting letter when a login's only email is dead, backup alarm wording, homes moved into a trust, the approved year-end transfer to the reserve, the 1099 list, checks cleared by mistake, small expense credits, a late fee after a special assessment installment, "last ran" on Automations, and version updates. Migrations ledger 0097, operations 0056. No anonymous page, no approval added or removed; dependencies and actions move to the versions Dependabot proposed.

Three fresh read-only reviewers (bugs and logic; security claims and the whole codebase with bandit and pip-audit; new code and deployment) read the release on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 0, medium 4, low 4, info 2 (some found by two or three). 53 of 53 security claims hold; bandit is clean; pip-audit reports only the advisory accepted earlier. All findings are fixed with tests, and the image digests and the cache action were compared with Dependabot's own pull requests: equal.

## Fixed

- **Who keeps the home:** a transfer that is no sale asks about every owner of today, not only until the first answer, so no co-owner leaves the deed unasked.
- **Year-end transfer:** a bank line counts only while its booking stands; the daily match reads the transfer again under the books' lock; the page asks nothing while the reserve feature is off.
- **First year:** a single figure in an early month no longer brings the months before it back; the board's table and the owners' page leave out the same months.
- **Backup troubles:** one a person marked as dealt with stays closed while it lasts.
- **Last ran:** a reminder counts as something done. Reserve charges from before the books are left out of what homes still owe.

## Second round

A fresh reader checked the fixes: critical 0, high 0, medium 0, low 3, info 2.

- A bank line somebody took back from a transfer is not booked again by the portal: it waits for a person. Fixed with a test.
- A backup trouble that was dealt with, ended and came back is told again. Fixed with a test.
- The board's page says from which month the budget so far counts. Fixed.
- A link a person sent is not the automation's own work. Fixed.
- In the first year only, two more readings of the journal on the budget pages: accepted, speed only.

## Third round

A fresh reader checked those fixes: critical 0, high 1, medium 0, low 4, info 1. The high one was new in the last fix and never shipped: Budget and money failed to open in January of the first year. All are fixed with tests: both tables of the board's page say when the first months are left out, a past year's sentence says so too, and a backup trouble that a more urgent one hides is not taken for over.

A last look at these fixes found two low points in one sentence's wording; the sentence was replaced.

## After the join with 0.227.0 and 0.228.0

A fresh reader checked the joined code and the last change: critical 0, high 0, medium 0, low 1. A slow read of a file is remembered as its "no" for a day now, not a month.

## Checked

Every new action asks the permission map and refuses a person's own matter; out of scope is 404. Matches and closings of a transfer, voids and credits are new records, never edits; the audit log has ids and amounts only.

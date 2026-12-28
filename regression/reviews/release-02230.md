# Security review: release 0.223.0 (`main...claude/project-thread-cori7i`)

What the last review of the whole portal found (D-FINAL-REVIEW-1228): whose records are whose after a recorded sale is changed (D-SALE-CHANGED-ERA), whose money (D-SALE-MOVED-MONEY), news of a changed sale kept by the message hold (D-SALE-CHANGE-HELD), another teller for an amendment ballot (D-AMEND-TELLER), no result without the owners' meeting (D-AMEND-MEETING-HELD), the 1099 steps for years before the portal, and the helper never stating an owner's own standing. Migrations community 0067 (two columns) and governance 0068 (one trigger function). No new address, no dependency changed, no new approval.

Two fresh read-only reviewers read the whole diff on 2026-12-28 (UTC), one for design and security claims, one line by line. **Counts:** critical 0, high 1 (found by both), medium 8 (two found by both), low 8. All are fixed.

## Fixed

- **SIR-001, SIR-501 (high):** the database refused any change of teller on an open ballot, so the new step always failed. Migration 0068 allows that one change until every question is certified; every other field of an open ballot stays fixed, tested against the database itself.
- **SIR-002, SIR-502, SIR-503 (medium):** a co-owner who had left the deed long before counted as an owner on record during the days a changed sale moved. Each person's time now begins and ends as it was recorded, for records and for the names on a letter.
- **SIR-003, SIR-504, SIR-505 (medium), SIR-507 (low):** My items could say a moved sale was called off once the kept email was 60 days old, missed the second of two owners who share an address, and kept a line after a later email arrived.
- **SIR-004 (medium):** a teller with no login can be replaced once a paper ballot waits.
- **SIR-506 (medium):** the new catalogue file was not mapped to its functions.
- **SIR-006, SIR-508 to SIR-512 (low):** more wordings of an owner's own standing; one late day for a moved month everywhere; the Bylaws vote page says why it can't be certified yet; a board member without a home is asked for another teller too; the note on a notice set aside after a changed sale.
- **SIR-005 (low):** when a sale moves, a capital contribution check already in the bank stays on the contribution: its charge is taken back and written again in one step.

## Found by CodeRabbit on the pull request

Five larger points and nine small ones, all fixed: a co-owner's last day no longer counts as theirs; a step a teller began before the board named another one is refused under the ballot's lock; the bank point above (SIR-005); a test that read the real clock; an email about a changed sale that the hold releases or drops late, an outdated "I told them" page and news older than 60 days; the day the owners a notice named really left; the late list for a month moved long after it was due; and wordings.

## Second round, on the fixes for CodeRabbit

Two fresh reviewers again: critical 0, high 0, medium 2 (one found by both), low 2. SIR-101/602 (a contribution moved out of a closed month changed that month's aging), SIR-102/601 (dues moved out of a closed month never reached the late list) and SIR-103 (the payoff page judged a moved month by its first due day too) are fixed and tested with the month closed. Left on #830: SIR-603 (low), the news for someone still to be told is taken from the home's latest changed sale, even when that is a later one.

Gitleaks, bandit, pip-audit and the linter's security rules run in the ci stage: clean.

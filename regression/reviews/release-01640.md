# Security review: release 0.164.0 (`5b88849a..claude/project-thread-aqp79r`)

Release 0.164.0 is about letters and notices: none mailed twice after an unclear answer from the mail service, none shown as sent when it was not, none addressed to the wrong owner. It is what live PostGrid mailings and the owners' sign-up letters wait for.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.163.0 and every path that sends a letter. The claims reviewer checked the 20 statements of the release notes and claims list the change could affect. The stand-in review's logic pass ran beside them, and later rounds (both passes) covered each set of fixes; the record is `regression/reviews/stand-in/claude-project-thread-aqp79r.json`.

**Counts (first round, the three reviewers):** critical 0, high 0, medium 2, low 12, info 2; the logic pass added 2 medium and 4 low. The later rounds found nothing critical or high. bandit is clean; pip-audit reports nothing beyond the recorded exception. 15 of the 20 statements held; the other five were fixed or reworded.

**Can a letter be mailed twice?** A letter PostGrid or DocuPost never answered for is asked for again with its own key within a day, so the service answers with the letter it has. After that, after a change of service or between a test and a live key, or when a cancel is not confirmed, nothing is sent and the mailing cannot be closed as not sent until a person has looked at the service's dashboard and said so. Everything was checked against simulated services: no letter was sent through the real PostGrid, DocuPost or Click2Mail.

## Fixed in this release

- **BUG-001 (medium):** pressing Send letters by mail twice mailed every sign-up letter twice and stopped the codes in the first ones. One batch goes at a time, and an owner whose letter is under way gets no second one.
- **SEC-001 / SIR-502 (medium):** the seller's collection case could still make, email and reprint a notice to the buyers, and later put its costs on their account. A sale recorded late, with a date before the case, counts too.
- **SIR-501 / BUG-002 / SEC-003 / EXP-002 (medium, low):** a mailing with an unanswered letter could be closed as not sent, and its warning went away after a day.
- **SEC-004 / EXP-004 (low):** nobody confirms the dashboard check about their own matter.
- **BUG-003, BUG-004, BUG-005, EXP-001, EXP-003, EXP-005, SIR-505, SIR-506 (low):** a send that stood still for a day, sign-up letters mailed from Paper mail, a notice's cost after a stopped worker, going back to an older version, test-mode letters, a letter canceled at DocuPost, and the words on a notice whose emails are still tried.

## Catch-up (pre-production rule: low or already in 0.163.0, not blocking)

- Issue #490: **BUG-006**, **SEC-002**, the log cleaner and backup lock test changes moved out for size, and what is left for sold homes with an open case.

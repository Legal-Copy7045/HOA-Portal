# Security review: release 0.171.3 (`f68670f2..claude/project-thread-idlv8a`)

Release 0.171.3 starts every mailing through PostGrid on its own first page, reads each finished statement before it is mailed, and brings catch-up part 27: former owners' statements, transfers to the reserve, a closed month, the forecast and the off-site lock's proof. It also has three small layout fixes.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.171.2 as prepared; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-idlv8a.json`. Both parts also had their own two-pass reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 1, low 12, info 1 (one low was reported four times). All 12 numbered claims the change touches held; two sentences of the release notes did not and were corrected. bandit is clean on the changed files.

## Fixed in this release

- **BUG-001 (medium):** a drawn (SVG) logo with words on a detailed shape made the check hold back every statement. The logo's own words no longer count as printed over it.
- **BUG-006, SEC-001, EXP-001, SIR-503 (low):** a hand-made request could mark a statement held in a test send as mailed, which charged the paper statement fee. It is refused.
- **SIR-502 (low):** "Print the letters not sent" printed held statements again that were already mailed by hand.
- **BUG-002 (low):** a long charge description was cut after four lines. It prints whole.
- **BUG-003 (low):** a name with letters the PDF fonts lack was mailed with question marks. It keeps the plain letters; one that can't be printed holds the statement.
- **BUG-004 (low):** a page between with only the tear-off slip passed the check.
- **SIR-505 (info):** a comment named the wrong release.

## Second round (the fixes)

Critical 0, high 0, medium 0, low 2, info 1, all fixed: the page's words after a test send, accents typed apart in table rows, and one more letter.

## Left for a catch-up (#538)

- **SIR-501 (low):** a former owner's paper statement marked not sent can't be replaced that month (needs a migration).
- **SEC-002 (low):** one home's statement sent on its own keeps its "enclosed" page and has the shorter check.
- **SIR-504 (low):** a home's list of paper statements for a held one in a combined mailing.
- **BUG-005 (low):** Click2Mail's statements are not checked.

## For a person

- One batch of statements with a PostGrid test key, looked at on PostGrid's dashboard, before the next live batch (MAN-1523).

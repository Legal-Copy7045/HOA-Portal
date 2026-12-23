# Security review: release 0.175.0 (`42f8fa4c..claude/project-thread-9mr3ma`)

Release 0.175.0 puts each board member's office in the meeting minutes, takes the reminders to check with counsel off the pages, opens Site use with totals of the owner setup, and adds Compare portals.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.174.0; the codebase before it was audited the same day. The stand-in review ran beside them in three rounds; the record is `regression/reviews/stand-in/claude-project-thread-9mr3ma.json`.

**Counts:** critical 0, high 0, medium 1 (fixed), the rest low or info. 21 claims were checked; the 4 that did not hold are SEC-001 to SEC-004 below. bandit is clean on the changed code, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SEC-001 (medium):** four made-up test values shaped like service keys are split, so the secrets scan passes. No real key was involved.
- **SEC-002, EXP-002 (low):** the Compare portals file holds a USPS Mailer ID, a phone number, the location and a list of lots only as filled in or blank. Their fingerprints could be tried out in seconds.
- **SEC-003 (low):** a settings file with an impossible date is refused instead of failing the page.
- **SEC-004 (low):** `docs/claude/security.md` says who sees each section of Compare portals as the code does.
- **BUG-002 (low):** publishing the agenda again after the approved live minutes adds no second list of who was there.
- **BUG-003, BUG-004, BUG-005, SIR-501 to SIR-505 (low):** Compare portals tells two bank accounts of one name apart, treats what uses a renumbered account as the same, names a changed tax mark and a missing citation, and says where to look when the chart can't be read.
- **SIR-507 (low):** a printed invitation letter that was never mailed is no longer counted as a home that did not answer.
- **SIR-508 (low):** the catalogue covers every Compare portals check.

- **SIR-001, SIR-601 (low):** a citation that is only a section number is compared as it is, and the page says which numbers are only checked for being filled in.
- **SIR-002, SIR-602 (low):** the preview of what owners will see lists the board only when the published version does.
- **SIR-604 (low):** an owner invited before stays in the totals while a replacement letter waits to be mailed.

## Left for a catch-up (#565)

- **SIR-603 (low, older):** publishing the agenda again after approved live minutes makes the agenda's own PDF the current version; the approved text stays as an older one.
- **BUG-001 (low):** a seat or office that ends on the day of a meeting counts as the new holder's in that day's minutes, as everywhere in the portal (D-MINUTES-OFFICES).
- **SIR-505, second half (low):** the person saving a file is not told that a section could not be read.

## Accepted

- **SEC-005, EXP-001 (low):** a board member who reads the setup totals before and after one named owner passes a step can tell what that owner chose. Written down in D-SETUP-FUNNEL.
- **SIR-506 (info):** reading the books adds accounts the books already name to the chart, as Export configuration does.

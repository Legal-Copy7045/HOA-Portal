# Security review: release 0.167.0 (`922108b6..claude/project-thread-ojqygq`)

Release 0.167.0 asks Amazon not to track links or opens in the portal's email, and brings review fixes to sign-in methods, phone alerts, scanned documents, online meetings, the weekly server updates and the CI's kept test databases.

The review ran on 2026-12-22. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.166.0 as prepared; the codebase before it was audited for that release the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-ojqygq.json`. Each part of the release also had its own two-pass review when it was built.

**Counts (first round):** critical 0, high 0, medium 0, low 9, info 3, several of them the same finding from two reviewers. bandit is clean; pip-audit reports nothing beyond the recorded exception. Of the 23 claims the change could affect, 21 held; CLM-023 and CLM-048 are put right below.

**Limits:** Amazon was simulated. The field, the permission and its policy were compared with Amazon's own documentation, but only a real send proves them (the manual check for Amazon SES says how).

## Fixed in this release

- **BUG-001 (low):** reading an expired mark deleted its row in the database cache and kept it locked while Twilio was called; the end of the wait is now kept in the value.
- **SEC-003, EXP-001 (low; CLM-023):** a scanned page's picture opened by its own address was not on record, and the document's access history left the check page out.
- **SEC-002, SIR-501 (low; CLM-048):** the restart may start the tunnel connector; the claim and the page's words now say so, and a failure is reported.
- **SEC-001 (low):** the message about paused updates named a server path.
- **SIR-504, SIR-505, BUG-002:** the manual check for Amazon and the release notes' words.

## Later rounds

Critical 0, high 0, medium 0. The second round's five low points (the access history's words and one record a session; a tunnel that did not start named in the restart's result) and two of the third's three info points are fixed; SIR-522 is in the catch-up.

## Left for a catch-up (#503)

- **SIR-502 (low):** one refusal still says 24 hours whatever wait the board set.
- **SIR-503 (low):** refund checks record a sole board member's own-matter step before the void can be refused (older code).
- **EXP-002 (info):** an outage at Cloudflare that still accepts connections undoes a Docker update until the next week.

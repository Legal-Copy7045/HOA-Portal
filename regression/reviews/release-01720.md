# Security review: release 0.172.0 (`a3b6bc80..claude/project-thread-8iw1qv`)

Release 0.172.0 makes SMTP2Go the automatic backup when Amazon SES cannot take an email, moves Board letters and Signatures into the side menu with the Annual Board Letter as one type of board letter, and lets the board give the help assistant guidance for questions it could not answer.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.171.4; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-8iw1qv.json`. Each part also had its own two-pass review when it was built.

**Counts (first round):** critical 0, high 0, medium 0, low 10, info 2 (several reported twice). All 53 claims held; 21 were checked against the change, which does not touch the rest. bandit is clean; pip-audit reports nothing beyond the recorded exception.

**Limits:** the backup was tested with stand-ins for Amazon SES and SMTP2Go, never with the real services (MAN-1524).

## Fixed in this release

- **BUG-003, SIR-505 (low):** the note that Amazon SES is failing was written inside the sender's transaction, so a sign-in code could wait up to 15 seconds for another email. It is written after the commit.
- **BUG-002, EXP-001 in part (low):** an answer is checked for copied words against every guidance note sent to the AI, not only those it says it used.
- **SIR-503 (low):** the Outgoing email check names the backup's daily and monthly share, and says when it is used up.
- **SIR-502 (low):** Send it after all says what happens to a letter that was already started.
- **SEC-002, SEC-003 (info):** the setup guide and the assistant's reference match the code.

## Second round (the fixes)

Critical 0, high 0, medium 0, low 4, info 1 (two reported twice). The copy check of BUG-002 refused an answer that rests on a cited rule when a guidance note repeats that rule; the rule's own words are now allowed. The words of Send it after all and one line of the release notes are corrected.

## Third and fourth rounds

The second round's fixes and the merge of 0.171.5: nothing found. Three test corrections after the full run of the changed areas: one low (the retired name of the annual letter is not a search word), kept as it is.

## Left for a catch-up (#545)

- **SIR-501, BUG-001 (low):** guidance that leads to no answer takes the question off the board's list.
- **EXP-001, SEC-001, the rest (low):** a guidance note under 8 words can be repeated whole.
- **SIR-504 (low):** unreadable delivery reports of the backup are only logged.

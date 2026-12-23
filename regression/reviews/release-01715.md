# Security review: release 0.171.5 (`base 0.171.4..claude/project-thread-i26i6t`)

Release 0.171.5 puts a small "Go paperless" code beside the address of mailed statements, makes the address and pay code of How to pay stand out, and corrects what the reviews of 0.171.0 to 0.171.2 left (#523, #530, #533, #535, #537).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`; the claims reviewer checked all 53 claims (a full audit, every fourth run). The stand-in review's logic pass ran beside them, and two more rounds read the fixes. The record is `regression/reviews/stand-in/claude-project-thread-i26i6t.json`; it also holds the 15 low findings of the two parts' own reviews, all fixed.

**Counts:** critical 0, high 0, medium 1, low 13, info 2. 52 of 53 claims held; CLM-044 (no personal details in the repository) was broken by two new lines and is kept again. bandit is clean; pip-audit reports nothing beyond the recorded exception. Twelve claims were read more lightly, not traced end to end.

## Fixed in this release

- **SIR-601 (medium), SIR-704:** someone who may finish alone a settlement they had approved saw no button for it, and neither that nor a change order was on My items.
- **SEC-001, BUG-001, SIR-701:** phone numbers with spaces around their dashes, or broken after one, reached the AI service.
- **EXP-001, SIR-803:** so did an account number after "Bank, N.A.", "1st Bank" or a bank's initials in brackets.
- **SIR-602:** a late first try of a board notice was sent to a new member but not marked as meant for them.
- **SEC-002:** two new lines in the decisions named the owner.
- **SIR-603:** the board manual on whom the Go paperless code leads where.

## Kept as decided

- **SIR-703, SIR-801, SIR-802, SIR-804 (low):** a few budget figures written like an account or phone number are taken out of a text before it goes to the AI. A missing figure is put back by hand; a number that left can't be called back (D-SWEEP-0171).

## Left for a catch-up (#543)

- **SEC-003 (info):** ballot emails promise an identity check that voting has not asked for since D168. Older than this release.
- **SIR-705 (info):** the audience of a late board notice leaves out a new member who reads a digest.

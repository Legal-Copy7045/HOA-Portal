# Security review: release 0.171.2 (`5db3e2db..claude/project-thread-o6bfdy`)

Release 0.171.2 mails signed Board letters on one page, with a certificate from the public Verify page, and brings catch-up part 26: what stopped the first Board letter (a passkey check offered where a refusal names it, the empty expense list, PostGrid's refusals, the way back to mailing after signing). It also has the first part of #527: the update log's cleaning and a test that failed before midnight.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.171.1 as prepared; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-o6bfdy.json`. Both parts also had their own two-pass reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 1, low 5, info 3 (two faults were reported twice). The 19 claims the change touches held. bandit is clean; pip-audit reports nothing beyond the recorded exception; gitleaks is clean. Two reviewers laid out 6,500 random letters: none lost text, ran into the footer or had a page with only signatures.

## Fixed in this release

- **EXP-001 (medium):** a tiny PDF with a long run of blank lines kept a web process busy for minutes on the signed-in Verify page. The page-number pattern no longer reads line breaks.
- **EXP-002, SEC-001 (low):** the public certificate address read a posted body before its per-client limit. It now checks first, as the Verify page does, and never takes a file.
- **SIR-501 (low):** a second press of Approve, or a proposer above the amount, was sent to the passkey check and refused again.
- **SIR-502 (low):** after "No match" from the certificate address, checking a file from that page always answered "No match".
- **BUG-001, SIR-503 (low):** without an expense line a letter could not be sent in PostGrid's test mode, which needs none.
- **SEC-002 (info):** claim CLM-001 names the certificate.

## Second round (the fixes)

Critical 0, high 0, medium 0, low 2, both older than this release.

## Left for a catch-up (#533)

- **SIR-561, SIR-562 (low, older):** somebody who acts alone and approved a settlement or change order without a recent check can't finish it later.
- **BUG-002 (info):** an address that needs more than six lines is cut.

## For a person

- One letter with a PostGrid test key, looked at on PostGrid's dashboard, before the next live letter (MAN-1521).

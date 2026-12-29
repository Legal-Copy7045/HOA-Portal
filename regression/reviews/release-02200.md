# Security review: release 0.220.0 (`main...claude/project-thread-moyq2e`)

What the review of the whole portal found, first part (D-FULL-REVIEW-1228): the Setup guide's step states, opening balances with two board members, automatic payments when the payer leaves, the books' start after bank lines, bank files, rules beside matches, invitations of merged records, sales recorded late, the message hold, ARC decisions by the board in writing, and the help assistant's sources shown as links (D-HELPER-SOURCES). One migration (governance 0067, one added column with a default). No new page without sign-in, no new permission, no dependency changed. No new approval.

Each fix was built against a failing proof test and read by an independent reviewer in its builder's worktree. Three fresh read-only reviewers (bugs, security claims, new code and deployment) then read the joined release on 2026-12-28 (UTC), and a fourth read the fixes made after them.

**Counts:** critical 0, high 0, medium 1, low 12, info 5. The medium one and five low ones are fixed; the others are on the leftovers issue.

## Fixed

- **EXP-001, SEC-001 (medium, low):** the text of the rows a bank file's preview left out was kept in the masked copy for the test site as it was, a payer's name with it. That field is now replaced like other typed text.
- **SEC-003 (low):** the two-member rule for opening balances applied whenever the board had at most two members, also after the sender left a board of three. It applies only while the sender and the member who agrees are the whole board.
- **BUG-003 (low):** a total row without a date switched the DEBIT/CREDIT column off, so withdrawals without a sign would have been read as money in. Only the rows that will be read decide.
- **EXP-003, SEC-005 (low):** Apply again took a posted outcome for an ARC request also where the board's decision already named one. It is taken only where none is on record, read from the newest work as applying reads it.

## Left, on the leftovers issue (#830)

- **BUG-001 (low):** held meeting and vote notices, minutes and the president's letter are not checked again for the email choice at release.
- **BUG-002 (low):** a consent whose stored outcome the request refuses at adoption can't be corrected with Apply again.
- **EXP-002, SEC-006 (low, info):** the "found twice" reason is told before the rule that a corrected mailbox is told nothing; no name or home is shown.
- **SEC-002 (low):** a board member with no login is left out of own matters by today's homes only.
- **SEC-004 (low, not proved):** a sale recorded late with different end and start dates.
- **EXP-004, BUG-004 (info):** "email not set up" on Health after opening; paper copies when held notices are discarded.
- Two points from the reader of the fixes (low, info): placeholder text for an account's last four in a masked copy's preview.

Migration governance 0067, the merged-record invitations, the buyer's and seller's times at a sale recorded late, the autopay email's recipients, the hold's release, the ARC items on My items and the assistant's conversation for the board were read closely and found sound. Of the 53 security claims, 14 were checked closely, 8 by sampling and 31 carried from the last full audit (0.219.0, the same day): code this release doesn't change. Gitleaks and the linter's security rules: clean; bandit and pip-audit run in the ci stage.

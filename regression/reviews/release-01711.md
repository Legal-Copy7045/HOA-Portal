# Security review: release 0.171.1 (`eba461e8..claude/project-thread-3pscit`)

Release 0.171.1 brings catch-up parts 23 and 24: what the reviews of 0.165 to 0.168 left in the emergency sheet, the Board agenda, motion drafts, refunds, interest and automatic payments, numbers kept from the AI, the Cloudflare set-up tool, and online payments in US dollars only.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.171.0 as prepared; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-3pscit.json`. Both parts also had their own two-pass reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 2, low 7 (one fault was reported three times). The 17 claims the change touches held. bandit is clean; pip-audit reports nothing beyond the recorded exception; gitleaks is clean.

## Fixed in this release

- **BUG-001 (medium):** a seller who kept a payment plan and paid it off at the sale was charged that month's interest afterwards. The plan is now read as it stood on the posting day.
- **EXP-001 (medium), BUG-002 and part of SEC-001 (low):** the merge dropped forms of a grouped account number that the Annual Board Letter's check refused before. Both readers are used now.
- **SEC-002, EXP-002, SIR-531 (low):** numbers below their label in a question or a document passage, and phone numbers with wide spaces, reached the AI.
- **SIR-532 (low):** after a refusal because the figures changed, the page put the old motion back.
- **SIR-533 (low):** a refund was offered for approval to a board member whom approving refuses.

## Second round (the fixes)

Critical 0, high 0, medium 0, low 4, all fixed: numbers with wide spaces in a question (**SIR-534**), a plan approved and ended after the posting day (**SIR-535**), the motion swapped after an unrelated refusal (**SIR-536**), and two dates after the word account (**SIR-537**).

## Left for a catch-up (#530)

- **SEC-001 (low, older):** some forms of a grouped account number still reach the AI in motion drafts and questions.

## CodeRabbit (before the merge)

Three major points, all fixed: a payment plan approved after the posting day is read as it stands today; a street named after a verb ("twelve reserve court") is taken out of a question; two role-by-role tests follow the emergency sheet's full number and the agenda's refusal page. Five minor points are left for a catch-up.

# Security review: release 0.178.0 (`c4ab93ea..claude/project-thread-242w9k`)

Release 0.178.0 holds Outside service costs, uploaded vendor bills read into draft invoices, and the same warnings on invoices typed in by hand.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.177.2; the whole codebase was audited for 0.177.0 the same day. A line-level logic pass ran beside them. The three parts had their own reviews while they were built. The record is `regression/reviews/stand-in/claude-project-thread-242w9k.json`.

**Counts:** critical 0, high 0, medium 3 (all fixed), the rest low or info (all fixed). All 20 claims this change can affect held. bandit is clean, gitleaks finds nothing in the change, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001 (medium), SIR-503:** a bill whose last page runs past the text limit no longer passes as read to its end, so words about changed payment details can't be hidden there.
- **SIR-501 (medium), BUG-003, SEC-001:** the decision and the manual said that a contract pre-approves an invoice with a confirmed warning. The code sends it to the board, for uploaded and typed-in invoices alike. That is safer and stays; the text is corrected and tested.
- **SIR-502 (medium):** an invoice the board approved itself counts for its contract period, so a second one that month is not pre-approved.
- **EXP-002, SIR-504 (low):** more wordings of changed payment details, and printed bank or payment app details, are noticed whatever the AI answers.
- **SEC-002 (low):** a name with a long number in it is not kept.
- **EXP-003, BUG-002, SIR-506 (low):** an endless number or a broken character no longer ends in an error page.
- **BUG-001 (low):** a vendor's new name or first address, approved through its form, counts as a changed payee.
- **SIR-505, SIR-507 (low, info):** a file that is no bill says so, and a bill waiting for its malware scan has its own name in the list.

## Second round: the paid plan answer and the fixes above

Two fresh reviewers read the change that holds vendors' bills back until a board member confirms that the Gemini key is on a paid plan, and the fixes of the first round. **Counts:** critical 0, high 0, medium 0, low 10, info 2.

- **EXP-002, SIR-509:** the usual printed forms of bank details (routing, ABA, RTN, SWIFT) are noticed too.
- **SIR-002, SIR-510:** the plan card says that only vendors' bills are held back, not the other papers Gemini reads yet.
- **SIR-003, SIR-508:** the texts name the one exception, the routine reminder to compare bank details with the last bill.
- **SIR-513, SIR-516:** ordinary names with figures are kept; the manual check starts with the plan.
- Left for a catch-up release (#591): SIR-511, SIR-512, SIR-514, SIR-515, none a security matter.

## Final round, on top of 0.177.2

One fresh reviewer read what changed since the second round and how the release fits 0.177.1 and 0.177.2. **Counts:** critical 0, high 0, medium 0, low 2, info 1.

- **SIR-601, SIR-602:** the guide for a new vendor's invoice uses the upload, and a question about paying a bill finds its own guide.
- Left for a catch-up release (#591): SIR-603, rare printed forms of bank details.

## After the first CI run

The fixes for what CI and CodeRabbit found had a fresh reviewer of their own. **Counts:** critical 0, high 0, medium 0, low 1, info 3.

- The PDF reader starts on a Python that finds its own library through the environment (the test computer's); it is given nothing else.
- The key that was checked as paid is the one the bill is sent with; a masked test copy keeps no name from a bill; a changed Cloudflare answer is an error, never a zero.
- **SIR-701, SIR-703, SIR-704:** an overlong bill number is refused before it is searched for; guides name the button in full.
- Left for a catch-up release (#591): SIR-702.

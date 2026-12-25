# Security review: release 0.185.0 (`v0.184.0..claude/project-thread-mair9x`)

Release 0.185.0 is paying and matching bills: the Automations page, routine bills within limits the board approved, clear bills entered by themselves, bank lines that record a bill's payment, the expense line an approver may change, and a member's own amount for bills they entered. Every part ships switched off.

The first review ran on 2026-12-25 on the change against the prepared 0.184.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 on 2026-12-24. A line-level logic pass ran beside them. A second round, by four fresh reviewers, ran the same day on the code rebuilt on 0.184.0 with the first round's fixes. The record is `regression/reviews/stand-in/claude-project-thread-mair9x.json`.

**First round:** critical 0, high 0, medium 9 (some found by two reviewers), the rest low. 23 of the 24 claims this change can affect held; the last (CLM-015, own matters) holds since the fix of SEC-001.

**Second round:** critical 0, high 0, medium 0, low 14, info 1. 19 of the 20 claims checked held; CLM-015's bar on own matters works everywhere, but the audit record of some refusals is lost (SEC-011).

## Fixed in this release

- **SEC-001, EXP-001 (medium):** a board member whose own name or email is the vendor's could set up that vendor's routine bills.
- **EXP-002 (medium):** whoever forwarded a bill by email could approve it when somebody else opened it from the Inbox.
- **EXP-003 (medium):** a bank line that names the vendor only beside another payee was recorded as that vendor's payment.
- **EXP-004 (medium):** a routine bill typed in by hand was approved with nobody else looking. Only a bill the portal read itself now is.
- **BUG-001 (medium):** a payment recorded by hand on another date could be paid onto the vendor's next bill.
- **BUG-002, SIR-502 (medium):** another vendor's recorded payment of the same amount hid the line that paid a bill.
- **BUG-003, SIR-501 (medium):** the own amount let one person complete a bill fixed at two approvals when it was submitted.
- **Low:** BUG-004, BUG-005, EXP-005, EXP-006 and SIR-503 to SIR-507: card payments and Form 1099, old open bills, printed bank details, a vendor's legal and trade names, who stands behind an automation, one that is on but can't work, and what the approver's lists show.
- **Found by checking the automation releases together (medium):** a bill whose payment the bank had already taken, booked as an expense, was approved with nobody told.
- **Second round (low):** BUG-011 and EXP-012 (a payee with a very short name beside the vendor's), EXP-011 (a quote, a statement or a paid bill on the routine list) and SIR-526 (lowering a limit while the automation can't work).

## Left for the catch-up releases (#645)

- **SEC-002 (low):** reversing a whole statement import skips the conflict check that Undo makes.
- **EXP-007 (low):** the waiting days for one's own bill count from the draft, not from when it was submitted.
- **EXP-008 (low):** a bill paid before it was approved is recorded without telling anyone.
- **Second round (low or info):** BUG-012, EXP-013, EXP-014, SEC-011 to SEC-013 and SIR-521 to SIR-525. The main ones: a refused approval of one's own vendor's bill isn't audited, an invoicing service's shared address counts as the vendor's, and one member's own routine list skips the fresh sign-in check on that member's bills.

## Not reviewed

No real bill (MAN-1620) or real bank feed line (MAN-1621) was tried.

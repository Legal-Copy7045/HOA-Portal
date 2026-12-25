# Security review: release 0.185.0 (`v0.184.0..claude/project-thread-mair9x`)

Release 0.185.0 is paying and matching bills: the Automations page, routine bills within limits the board approved, clear bills entered by themselves, bank lines that record a bill's payment, the expense line an approver may change, and a member's own amount for bills they entered. Every part ships switched off.

The first review ran on 2026-12-25 on the change against the prepared 0.184.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 on 2026-12-24. A line-level logic pass ran beside them. The record is `regression/reviews/stand-in/claude-project-thread-mair9x.json`.

**Counts:** critical 0, high 0, medium 9 (some found by two reviewers), the rest low. 23 of the 24 claims this change can affect held; the last (CLM-015, own matters) holds since the fix of SEC-001.

## Fixed in this release

- **SEC-001, EXP-001 (medium):** a board member whose own name or email is the vendor's could set up that vendor's routine bills.
- **EXP-002 (medium):** whoever forwarded a bill by email could approve it when somebody else opened it from the Inbox.
- **EXP-003 (medium):** a bank line that names the vendor only beside another payee was recorded as that vendor's payment.
- **EXP-004 (medium):** a routine bill typed in by hand was approved with nobody else looking. Only a bill the portal read itself now is.
- **BUG-001 (medium):** a payment recorded by hand on another date could be paid onto the vendor's next bill.
- **BUG-002, SIR-502 (medium):** another vendor's recorded payment of the same amount hid the line that paid a bill.
- **BUG-003, SIR-501 (medium):** the own amount let one person complete a bill fixed at two approvals when it was submitted.
- **Low:** BUG-004, BUG-005, EXP-005, EXP-006 and SIR-503 to SIR-507: card payments and Form 1099, old open bills, printed bank details, a vendor's legal and trade names, who stands behind an automation, one that is on but can't work, and what the approver's lists show.

## Left for the catch-up releases (#645)

- **SEC-002 (low):** reversing a whole statement import skips the conflict check that Undo makes.
- **EXP-007 (low):** the waiting days for one's own bill count from the draft, not from when it was submitted.
- **EXP-008 (low):** a bill paid before it was approved is recorded without telling anyone.

## Not reviewed

No real bill (MAN-1620) or real bank feed line (MAN-1621) was tried.

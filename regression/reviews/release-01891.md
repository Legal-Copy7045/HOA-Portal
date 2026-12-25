# Review of 0.189.1 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass, on c9b31263: the money part, the online payment bookkeeping (PR 724), the last note of the restore fix (PR 727) and the scanned W-9 patch, together on 0.189.0's branch. Each part had its own review before (`stand-in/part-money.json`, `stand-in/claude-project-thread-016ze6.json`, `stand-in/w9-scan.json`).

**Counts:** critical 0, high 0, medium 0, low 11, info 6 (several found by more than one reviewer). All 15 claims checked held. bandit and pip-audit found nothing.

## Fixed in this release

- **SIR-501 (low):** My items still asked the board to make an approved refund after the payment was taken back. It now says to cancel the refund.
- **BUG-001, SIR-503 (low):** credit stayed kept for a refund the board had recorded by hand, and nothing said to cancel the request.
- **BUG-002 (low):** a month posted late could be charged again after it was paid by hand, when a special assessment installment was open.
- **EXP-001 (low):** a card or bank account set up after the email about a month posted late was charged without an email of its own.
- **SIR-504, BUG-003, SEC-002 (low):** a home whose opening balance still waits was promised a charge day.
- **SIR-506 (low):** My account called next month's charge unpaid while automatic payments were about to pay it.
- **EXP-002, SEC-001 (low):** a tax number printed without its usual dashes didn't stop a certificate from being read.

## Left for the catch-up releases (#744)

SIR-502, SIR-505, SIR-507, SIR-508, SIR-509, EXP-003.

## Not tried

A payment taken back by a bank in the processor's own test mode (MAN-1690).

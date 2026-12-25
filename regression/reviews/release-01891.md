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

Second round, on the fixes above and on 0.188.0 and 0.189.0's latest commits (257acb59): 1 medium, 6 low, 2 info, all fixed.

- **SIR-511, SIR-521 (medium):** an approved refund already made at Stripe, but not recorded by itself, was still asked for on My items, the request's page and by email. They now say not to make it again.
- **SIR-512, SIR-522, SIR-513 (low):** a refund that failed at Stripe let go of the kept credit, and the board was told to record it by hand.
- **SIR-514, SIR-523 (low):** My account called an installment unpaid that the usual month's automatic payment was about to take.
- **SIR-515, SIR-524 (info):** more ways of writing "tax ID" stop a certificate from being read.

Third round, on those fixes with 0.189.0 joined: 4 low, 5 info. Fixed: SIR-531 and SIR-541 (a refund made before the approval was still asked for), SIR-543 (the page's heading and status still said to make it), SIR-532 and SIR-545, SIR-533 and SIR-546. Left: SIR-542, SIR-544.

CodeRabbit: 16 comments. Four fixed (a reserve part that took the balance below zero in between, the daily check that finished without an answer about a payment, a charge sent again while the opening balance waits, credit let go after a refund of another amount), the rest are in #744.

Fourth round, on those four: 2 low, 7 info. Fixed: SIR-551 and SIR-561 (a refund already made could still be approved), SIR-553 and SIR-564 (the reserve step stops at once when nothing is owed). Left: SIR-552, SIR-554, SIR-562, SIR-563, SIR-565.

## Left for the catch-up releases (#744)

SIR-542 (a refund Stripe still calls pending is asked for again after 3 days), SIR-544, SIR-502, SIR-505, SIR-507, SIR-508, SIR-509, EXP-003.

## Not tried

A payment taken back by a bank in the processor's own test mode (MAN-1690).

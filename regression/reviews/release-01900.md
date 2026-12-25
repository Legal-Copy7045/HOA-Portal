# Review of 0.190.0 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of the payment order (68 Pa.C.S. § 5315(i)), the payoff page, Pennsylvania's 1099 copy and the new officers' list, on 0.189.8. Six more fresh reads followed the fixes, one after the other, the last five on the version joined with 0.189.8's branch and the last one on the final code.

**Counts, with the later reads:** critical 0, high 0, medium 19 (several found twice), low 25, info 1. All 36 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory. Two throwaway checks on made-up accounts in memory (4,000 histories; 36,000 months): the total owed never changed, and no month paid in full in time was called late.

## Fixed in this release

- **Late fees, "was this month paid in full?"** (`ledger/allocation.py` `month_paid`): an installment's check was given to the next month's dues (BUG-001); refunded money still counted (BUG-002, SIR-503), and a refund then took a payment that came after it (SIR-601); money sent for a fee excused a later month (BUG-003), also when it was one check for the whole balance (SIR-602, SIR-701); an open installment took a year's dues paid ahead (SIR-702); a moved payment, a late one, one that came before its installment, and a fee paid on top of ticked dues were misread (BUG-005, SIR-504, SIR-801, SIR-803, SIR-901, SIR-902, SIR-1001). A month posted late and paid in full in its own grace days got a fee.
- **The payoff total**, which binds the association: fees the daily job never posts (SIR-501, SIR-604, BUG-007), this month's dues not posted yet (SIR-502), dues taken back on purpose (SIR-605).
- **The closing's check** (BUG-008, SEC-001, EXP-002, SIR-507): one check pays a page; a later one is an everyday payment and keeps the first one's protection.
- **EXP-001 (low):** a refinance page is never sent once the home was sold.
- **Payment plans** (SIR-506, BUG-009, SIR-603): a plan paid in full ends although a fee took part of it; a fee the owner chose to pay is not the plan's money, nor is its undoing.
- **Money paid ahead** short by a raise and an old fee together (BUG-006), also when sent in two payments (SIR-802, SIR-903, SIR-1002).
- **Words and lists** (SIR-508 to SIR-512).

## Left for later (#763)

BUG-004, SIR-505, SIR-703, SIR-904, SIR-905, SIR-1101 to SIR-1103 (all low or info), and one word in a refusal.

## Not tried

A printed page at a real closing, the mail service, and real bank payments.

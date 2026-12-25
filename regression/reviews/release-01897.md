# Review of 0.189.7 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of the practice-year fixes (PR 723) and the four choices built on them, on 0.189.6's branch. Two more fresh reviewers read the fixes, and two read the whole once it stood on 0.189.4 to 0.189.6.

**Counts, with the later reads:** critical 0, high 0, medium 5 (one privacy point; two tests that had not followed a change of words; one fault found twice), low 28, info 3. One of 22 claims didn't hold: CLM-001 (what carries a pay code, SEC-001). bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **EXP-001 (medium):** the resale certificate's copy of the statement told the buyer about the seller's payment plan and yearly automatic payment.
- **SIR-801, SIR-901 (medium), SIR-802, SIR-902 (low):** the statement email could say "paid automatically" and leave out how to pay while nothing was charged: the board's pause of every automatic payment, a restore, or opening balances still to load. Reminders and collection steps waited for such a charge too.
- **SEC-001 (low):** friendly reminders carried a pay code, which opens a page without signing in and was approved for statements only. They carry none now.
- **EXP-002, BUG-006 (low):** a failed invitation reminder was tried again after the invitee had sold; a buyer before closing got none.
- **BUG-002, SIR-501, SIR-705 (low):** the printed statement called money in a kept payment plan past due.
- **BUG-003, BUG-004, SIR-503, SIR-504, SIR-505, SIR-602, SIR-603, SIR-703, SIR-704 (low):** reminders left out or asked for the wrong amount beside a plan, a held opening balance, a second try or a month posted late.
- **BUG-001, BUG-005, SIR-506 (low):** the raise's difference and the paid-ahead shortfall counted money that does not pay the coming months.
- **SIR-502, SIR-507 to SIR-509, SIR-706, SIR-707, BUG-007 (low, info):** a date already past, the weekly sign-up email, and words in pages and manuals.
- **SIR-803, SIR-903 (low), SIR-904 (info):** new board members invited while sign-ups are closed got no last-days reminder; the ARC emails now say a permit still has to be checked.
- **SIR-601, SIR-701, SIR-702:** tests.

## Not tried

A real mail service and a real bank payment.

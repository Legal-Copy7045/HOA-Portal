# Security review: release 0.218.0 (`main...claude/project-thread-4obsuq`)

What the review of security and money code before launch found (D-LAUNCH-REVIEW). No migration, permission or dependency changed, and no page's address. No new approval. New servers download the portal from the association's own address (D-UPDATES-ADDRESS; the owner approved the trade-off on 2026-12-27).

Two more reviewers read the finished release, joined with 0.216.0, on the same day, and a last one the parts reworked after them.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-27, and a third read the reworked payment plan part.

A fresh reviewer read the new download address, with a local git server in place of the real one.

**Counts:** critical 0, high 0, medium 15, low 33, info 0 (several found by two reviewers, the last ten by CodeRabbit; all fixed but SIR-902, SIR-903, UPD-004 and SIR-1008 to 1010 and 1103, which are rare and in the leftovers issue).

## Fixed in 0.218.0

- **SIR-001, SIR-501 (medium):** a payment plan's installment read as paid on its due day although only the monthly charges had been paid. What was paid is now read in the order it came (`ledger/plan_money.py`).
- **SIR-002, SIR-502 (medium):** the printed statement could name a month already paid as past due.
- **SIR-003 (medium), SIR-505 (low):** a seller's plan paid in full waited for the buyer's account.
- **SIR-004, SIR-506 (low):** during the period without late fees, a home on a plan got no friendly reminder for an unpaid month.
- **SIR-503, SIR-504 (low):** a collection cost was asked for before the plan's end; a plan could end on the day a new month was charged.
- **SIR-507 (low):** an email that bounces after its meeting was canceled makes no letter.
- **SIR-601 (medium), SIR-603 (low):** a check from before the plan that bounced during it was left out of the friendly reminder.
- **SIR-602 (medium):** credit kept for a refund when a plan was prepared was read wrong once the refund was sent or canceled. A plan is never in default while the account owes nothing.
- **SIR-701, SIR-801 (medium):** money sent a few days before a month was charged went to a later installment, so the month was asked for again.
- **SIR-702, SIR-803 (medium):** a seller whose case the previous manager had handed to the attorney got a first notice after the sale.
- **SIR-802 (medium):** closing the seller's case with the attorney starts statements to them again. Collections now says so before anyone closes it.
- **SIR-703, SIR-805, SIR-804 (low):** a returned check's unused credit, and a payment made twice and refunded, read as new debt on a plan.
- **SIR-704 (low):** a citation the board corrected was put back by uploading the register again.
- **SIR-806, SIR-807, SIR-808 (low):** a former owner's paper statement and notices took no account of a bank payment on its way, and asked for a check when nothing was due.
- **SIR-901 (low):** a cost added during a plan could leave the last installment of an owner who pays early short by that cost.

- **BUG-001 (medium):** an owner with an old balance who pays the dues more than ten days early would have got a late fee. The amount now says that it was for the months.

- **UPD-001, UPD-002 (low):** the emergency sheet named the GitHub address only beside the second command, and didn't say to paste the token when asked.
- **UPD-003 (low):** the installer fell back to GitHub for its download, not when an earlier run had stopped right after it.
- **UPD-005 (low):** the disaster recovery guide didn't name the new address.

- **SIR-1001 (medium):** money an owner on a payment plan sent for a charge dated later counted toward the installments, so the plan could end with that much unpaid.
- **SIR-1002 (medium):** two co-owners who split a month paid well ahead got a late fee that one payment of the same amount didn't.
- **SIR-1003 (low):** the search for payments that add up to a bank line had no limit. Past it, a person books the line.
- **SIR-1004 (low):** a merge approved in the moment an election is certified would have put the seat on the hidden record.
- **SIR-1101, SIR-1102 (low):** found by a fresh reviewer in those two fixes: a small payment on the same day could hide a late fee, and money on its way for a later charge was not set aside.
- **SIR-1005, SIR-1006, SIR-1007 (low):** a bank payment on its way was not always counted for the charge it was sent for, nor in what a seller's plan still asks for, and the last installment was demanded although its payment was on its way.

## Left for later

- **SIR-1103 (low):** the words on a seller's last installment say that a payment on its way covers it, also when it was sent for something else; the amount is right.
- **SIR-1008, SIR-1009, SIR-1010 (low):** an email that bounces after its meeting was canceled still asks for a paper copy on My items; an installation cut off right after falling back to GitHub keeps GitHub as its address for updates; a collection stage corrected in the moment a register is imported can be replaced.

- **UPD-004 (low, unlikely):** an address that accepts the connection and never answers holds a new installation until it is stopped by hand.
- **SEC-001 (low, older):** inviting a co-owner whose email already has a login tells the inviting owner so.
- **SIR-902 (low):** a seller whom the previous manager had handed to the attorney can't be taken off "with counsel" while that balance is open.
- **SIR-903 (low):** a collection stage corrected before the books began can be reported as kept when it no longer applies.

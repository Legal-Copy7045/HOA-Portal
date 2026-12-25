# Security review: release 0.187.0 (`v0.186.0..claude/project-thread-0n0wwq`)

Release 0.187.0 is ten automations, each off until the board turns it on: meetings prepared ahead, rules learned for bank lines, complete home change requests checked in, owners' requests acknowledged, next year's budget drafted, the recovery test counted as the restore drill, and one board member for small things (four switches).

The first review ran on 2026-12-24 on the change against the prepared 0.186.0: two independent read-only reviewers side by side, a security pass and a line-level logic pass. The record is `stand-in/claude-project-thread-0n0wwq.json`.

**Counts:** critical 0, high 0, medium 3, low 16; three points were found by both. All are fixed in this release.

## Fixed in this release

- **SIR-501 (medium):** the year-end allowance and PostGrid's correcting entry were finished by one person at once, while their pages said that a second board member approves. Only an entry a person types on Journal entries, or its reversal, can be finished alone.
- **SIR-502 (medium):** one packet that failed to build stopped every meeting's draft notice that morning, silently. Each step stands alone, notices come first, and both are listed when missing.
- **SIR-001, SIR-512 (medium):** top-ups of a prepaid service that a person confirmed taught a general rule without the top-up limits.
- **SIR-002 (low):** a writer could agree a letter to themself, their home or a vendor they have an interest in.
- **SIR-003 (low):** a learned rule ignored that people had put the money in the reserve fund.
- **SIR-004, SIR-511 (low):** the drafted budget counted a contract's whole total, not what is left of it.
- The other low points: words that promised a second approver, a failed scan reading that held a request for good, items the meeting preparation left out without saying so, a packet not built again, the wording of a closed records request, lines booked late, the board's email about a small entry, and the monthly list of rules.

## Not reviewed

No real meeting, owner request or bank line was tried (MAN-1635 to MAN-1639).

## After the review: the automation drafts checked together (2026-12-25)

- **Medium, fixed:** a coding rule (learned, or made by a person) booked a vendor's bank line as an expense while that vendor's bill was still a draft, waiting for approval or an upload not entered yet, so the cost was in the books twice and could be paid twice. `coding._vendor_bill_open` now leaves such a line to a person, whether or not bills are recorded from the bank statement.
- **Low, fixed:** three owner payments booked by mistake started a rule that hid later deposits from the check for owners' payments. The portal learns from money out only.

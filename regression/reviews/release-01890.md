# Security review: release 0.189.0 (`v0.188.0..claude/project-thread-jk2tu9`)

Release 0.189.0 lets the portal mail the first two collection notices, post late fees and send the standard notices (budget, board and special meetings, new rules) by itself. Each part is off until one board member proposes it and another approves it. A home can be put on hold, which stops reminders, notices and late fees.

The feature had its own review while it was built (`stand-in/claude-project-thread-f94pkb.json`). The first release review ran on 2026-12-24 on the change against the prepared 0.188.0: two independent read-only reviewers side by side, a security pass and a line-level logic pass. The record is `stand-in/claude-project-thread-jk2tu9.json`.

**Counts:** critical 0, high 0, medium 3 (one of them found by both), low 6. All are fixed in this release.

## Fixed in this release

- **SIR-001, SIR-501 (medium):** the check that the bank information is recent accepted a feed that had only reached the bridge between the portal and the bank. The bank's own balance date counts now.
- **SIR-002 (medium):** a late fee the board posted on a special assessment counted as the home's late fee of that month.
- **SIR-003 (medium):** switching late fees on would have charged every old special assessment installment at once. Installments that were late before that day stay with people.
- **SIR-502 (low):** a stop stayed on the page after a day that ran.
- **SIR-503, SIR-504 (low):** reasons and requests to act showed while the portal was only waiting for its own day.
- **SIR-505 (low):** an already mailed notice printed blank while its home was on hold.
- **SIR-506 (low):** the email about a notice stopped by a hold didn't say PostGrid may still have the letter.
- **SIR-507 (low):** a stop caused by special assessment late fees linked to an empty list.

## Found after the first review

Two other checks of the money code sent five points on 2026-12-25; all are fixed here with tests. A third independent reviewer then read those fixes and found four medium and one low point, fixed too.

- A bank payment sent in time and still on its way brought a late fee.
- A late fee whose grace days ended in the next month was never posted, also when the automation was switched on later or a payment failed after the month's end.
- The paper statement that mails itself went to a home on hold, and the monthly email to an owner in bankruptcy.
- An unnamed bank deposit of exactly what a home owes didn't stop its notice, and one recorded deposit explained every bank line of the same amount.
- An expense claim still to be credited didn't stop the notice.

## Not reviewed

No real notice was mailed through PostGrid and no real bank feed was read (MAN-1630 to MAN-1632).

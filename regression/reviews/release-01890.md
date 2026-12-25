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

## Second round, on the release as rebuilt on 0.188.0 (2026-12-25)

Three security reviewers (bugs, claims, exposure) and the line-level logic pass read the rebuilt release.

**Counts:** critical 0, high 0, medium 3, low 24 (several found by more than one reviewer). All 53 claims held; the claims reviewer checked many of those about older code only in part, and says so in its notes. bandit and pip-audit found nothing.

- **BUG-001 (medium), fixed:** a notice that could not be sent took one of the day's places every day, so the homes behind it waited with nobody asked.
- **EXP-001 (medium), fixed:** a bankruptcy hold ended with the sale, and the portal then wrote to the former owner by itself about the old balance.
- **BUG-008, SIR-508 (medium), fixed:** a board meeting's notice stopped, with nobody told, when the member who called the meeting left the board.
- **BUG-007, SEC-002, EXP-003, SIR-516 (low), fixed:** the manager could replace the board's hold with another reason, which started the statement emails again in a bankruptcy.
- **SEC-001, EXP-004 (low), fixed:** a board member or manager read the reason and note of a hold on their own home.
- **BUG-002, BUG-003 (low), fixed:** a bank line with its own reference could lose its deposit to another line, and a line coded in the books still counted as unexplained.
- **EXP-002 (low), fixed in part:** a new paper copy of a notice is refused while the home is on hold. The reprint is left for #743.
- **SIR-511, SIR-512, SIR-518, SIR-519 (low), fixed:** a reminder the mail service refused left no record, a second reminder in one month became a task, the masked copy scrambled a reason the code compares, and the manual named people where nobody is asked.
- **BUG-004, SIR-509 (low), decided and written down:** a late fee still waiting at the end of the next month is not charged by itself.
- **BUG-005 (left for the owner's decision), BUG-006, EXP-005, SIR-510, SIR-513, SIR-514, SIR-515, SIR-517 (low):** left for the catch-up releases (#743).
- **The fixes, read by a fifth reviewer:** 2 medium and 4 low, all fixed. The bankruptcy stop on a former owner's account couldn't be lifted and the pages still asked for the letter; a reminder one address always refuses kept its home waiting with nobody asked; the case page showed a board member the reason of the hold on their own home; a coded bank line that names an owner still counted; a button and a sentence promised what is refused. A hold that stands is no longer replaced: the board lifts it first.

## Third round, on what the second round's fixes added (2026-12-25)

Two fresh reviewers (design and line-level logic) read everything added since the reviewed commit, with 0.188.0's last changes.

**Counts:** critical 0, high 0, medium 1 (found by both), low 4.

- **SIR-520, SIR-523 (medium), fixed:** lifting a former owner's bankruptcy hold also ended a hold on the home's current owners.
- **SIR-521 (low), fixed:** a board member or manager read the bankruptcy hold on their own former account.
- **SIR-522 (low), fixed:** a notice prepared before a bankruptcy hold could be sent by hand after the sale.
- **SIR-524, SIR-525 (low):** left for the catch-up releases (#743).
- **The fixes, read by two more fresh reviewers:** 2 low, both fixed. A hold placed while a home had no owner's account came back at the next sale after it was lifted, and a stopped notice named the bankruptcy on the mailing page. A third point (a button on one's own row) was not real: the button isn't shown there, and a test now says so.

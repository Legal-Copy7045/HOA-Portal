# Review of 0.191.0 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of meeting notices, owners' votes, elections and violation hearings, on 0.190.0. Three more fresh reads followed the fixes, one after the other, the last one on the points of CodeRabbit's review.

**Counts, with the later reads:** critical 0, high 0, medium 13 (several found twice), low 17, info 1. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **A violation decided for the seller stays the seller's** (BUG-001, SEC-001, EXP-001, SIR-503, SIR-601, SIR-701): marking it fixed after the sale opened the whole record to the buyer and emailed them; the decision letter was addressed to them too.
- **The seller's hearing letter never reaches the buyer** (BUG-002, SEC-002, EXP-002), nor the hearing's place a former owner's My items (SEC-003).
- **A co-owner told of a decision keeps it** once the board closes the matter or they sell (BUG-004, SIR-509, SIR-603, SIR-702).
- **The independent teller never votes for another home by proxy** (EXP-003), and isn't offered it (SIR-605).
- **A second meeting notice** can be drafted when a vote was added later (SIR-501) or the first one's letters were never sent (BUG-003, SIR-502, SIR-606).
- **A budget typed in too late for the automatic notice** gets its owners' notice drafted (SIR-505).
- **Exactly two-thirds** approves a capital improvement and its special assessment alike (SIR-510).
- **After a restore**, a payment still being recorded is named beside the missing ones (BUG-005, SIR-508).
- **The changelog's step for draft votes** can be done (SIR-506).

## From CodeRabbit's review of PR 767

Fixed: an election at a meeting still to come can't be decided by "those who attend are a quorum"; a decision at a meeting started live late carries the day it was held; a budget too old after the weekend gets its notice drafted; a notice drafted before this release is drafted again when the meeting has votes; a second notice's unmailed letters are asked for; the hearing letter prints the board's note. Six low points are in #765.

## Left for later (#765)

EXP-004 (proxies revoked unseen), SIR-507 (a home first owned between two clicks), SIR-602 (a notice sent between the deed's date and a sale recorded late), SIR-604 (the seller can't download their own hearing letter again after the sale), SIR-801 (a late meeting's planned day in two records).

## Not tried

A real violation hearing's letters (MAN-1670), a real owners' meeting, and the mail service.

# Review of 0.189.8 (2026-12-25)

Diff-scoped review of the follow-ups for collection notices, late fees, automations and expense claims, on 0.189.7's branch: bugs, security claims, and the line-level logic pass, each by a fresh reader. The late-fee change that counts the grace days from the day a month was posted had not been read independently before; this review read it whole.

**Counts, all rounds:** critical 0, high 0, medium 3 (one found twice), low 16, info 1. Four more rounds read the whole branch again and each set of fixes. The security claims held. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Exposure pass:** the first try was cut short, a second one read all of the release's changes, with operations, payments and the templates first. One low point (EXP-001), nothing else.

## Fixed in this release

- **BUG-001, SIR-501 (medium):** a late fee a person typed for a month posted late could be charged a second time by the portal, because the portal looked for typed fees only from its own later day. It looks from the due day now, for monthly charges and special assessments.
- **SIR-502 (medium), BUG-002 (low):** a hold, or the time without late fees, on the later day a late-posted month really falls late was not counted.
- **SIR-503 (low):** a former owner's bankruptcy hold goes on after the sale, so no late fee goes on that account.
- **BUG-003, SIR-504, SIR-505, SEC-001 (low):** late fees, collection notices and automatic statements ask again, as each one is saved or sent, whether the automation is still on with the same limits; late fees also whether the home was put on hold.
- **BUG-004 (low):** the release notes said the board's list always goes by the due day. While the portal charges the fees, it goes by the portal's day.

- **SIR-601 (low), SIR-701 (medium):** the first fix of BUG-001 stopped counting a typed fee too early for a month posted more than a month late. It counts as long after the portal's own day as for a month posted on time.
- **SIR-702 (low):** a bankruptcy hold placed after the fee fell due also keeps it off the former owner's account once the home is sold.
- **SIR-602 (low):** a held notice the mail service may still print stays on My items, as something to cancel.
- **SIR-801 (low):** one typed fee could spare two months when one of them was posted late. It counts for one, the oldest still to be charged, until the calendar month turns; the rest is in catch-up #759.
- **SIR-802 (low):** that entry on My items is never shown to a board member for their own home.

- **CodeRabbit:** a statement email asks again for a bankruptcy hold right before each email goes. A hold ends the day before the sale, not on it. When a decision on an expense request declines an item, another board member counts only if they could decline too.

## Left

- **CodeRabbit, minor points:** five filed as catch-up #759 (points 5 to 9), two answered as no change.

- **SIR-506 (low):** a bank payment returned about two months later doesn't bring its month back to Late this month. Filed as catch-up #759.
- **SEC-002 (info, older code):** the refusal to mail a held notice is worded differently for a bankruptcy. Only the sole board member could read it about their own home. Filed as catch-up #759.

- **SIR-902 (low):** a fee typed for a month's dues also spares the home's late special assessment installments. Filed as catch-up #759.

- **EXP-001 (low):** a hold the manager places also keeps the month's late fee off for good, although only the board waives a fee on Month close. The hold is audited and the board sees it. Written down in docs/decisions.md; the owner can choose otherwise.

- **SIR-951, SIR-952, SIR-953 (low), last round on the code joined with 0.189.7:** a decision with one declined item is judged as a decline as a whole; the pages show no decline form to a co-owner who may only decline; a hold placed after a statement email failed doesn't stop the letter prepared in its place, which waits in Paper mail for a person. Filed as catch-up #759.

## Not tried

A real mail service, PostGrid and a real bank payment.

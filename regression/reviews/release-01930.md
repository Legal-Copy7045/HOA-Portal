# Review of 0.193.0 (2026-12-25)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up part 40, on 0.192.0. The part itself had two review rounds of 26 findings before (`stand-in/part40.json`).

**Counts:** critical 0, high 0, medium 0, low 8 (two found twice), info 2. All 53 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory. A second read of the fixes, on 0.192.0's own branch, followed.

## Fixed in this release

- **A bill from a neighbor's email about a board member's own home** is closed to that member as the email is, on its page and in the lists (SEC-002, EXP-001).
- **An insurance receipt typed with its check and claim numbers** is recognized when its deposit is linked, so it isn't counted twice (BUG-001).
- **A Cloudflare invoice typed by hand answers for one month only** when two months in a row have no billing period (BUG-002).
- **"We have moved the deposits to another credit union"** raises the changed-payment warning again (BUG-003).
- **A payment difference already marked done** isn't listed again when the day's check runs once more (SIR-501, from the second read).
- **The words about bills of one's own private matter** (SEC-001, EXP-002): the notes and the decision now say that an entered invoice is open to the whole board, as before.

## Left for later (#768)

Whether an entered invoice's file should be withheld too (SEC-001, the owner's choice), an audit event for an infected file refused by a form (SEC-003), and a slow pattern on a crafted PDF, contained by its time limit (EXP-003).

## Not tried

Real emails, bills and bank lines.

## Outside review (CodeRabbit) and the second round

CodeRabbit read the draft on 2026-12-25: 12 comments and 4 in its summary. Fixed: a repeated bank line marked twice once
its month reopens, two matches of insurance checks to their deposits, renewal papers cut off while being read, another
file of the same name and size, direct debits as a payment change, phone notifications by person, the next round of an
ARC request, and one open item for the day's Stripe check. Left for #768: four small points. A fresh reader read these
fixes: 0 critical, high or medium, 1 low (SIR-502), fixed.

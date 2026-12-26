# Review of 0.192.0 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of failed work (D-FAILED-WORK) and statements sent again (D-REACH), on 0.191.0. The owner approved this review for this release, although other reviews are paused. The claims part checked the 16 security claims the change touches, not all 53.

**Counts:** critical 0, high 0, medium 5 (three points, two of them found twice), low 18 (four from the later reads of the fixes, three of them fixed). All 16 claims held. bandit and pip-audit found nothing but the one accepted advisory.

## Fixed in this release

- **Dealt with** did not end a single job the portal had already run again: it came back and was sent again (BUG-001, SIR-501).
- **Jobs cut off before this release** would all have run at its first start, however old. They are now only ended (BUG-002).
- **A bounced statement** made no letter when a co-owner shared the address and had no contact profile (SEC-001, BUG-004, SIR-502), and made one for a home in bankruptcy (SEC-002).
- The board's item says how many homes a statement reached nobody in, and homes added later are told too (BUG-007, SIR-505).
- The daily payment check, run again, emails about the same Stripe differences once a day, and compares nothing when Stripe gave no balance (SIR-503).
- A letter still waiting when the board places a bankruptcy hold is not made (SIR-509, second read of the fixes).
- Reviewers' deadline reminders that fail are tried again (SIR-508). After a restore the page says to look first (EXP-001).

## From the outside review of the draft (CodeRabbit)

Fixed: approval reminders refused for every address are tried again the same day; a letter marked Not sent no longer counts as sent; a missed job that found an older one waiting starts after it; a bounce that could not be taken in is read again; two bounces at once make one letter each; no link to a page that is switched off; no statement goes again by itself on the day after a restore.

Left for later (#766): the small points on timing, the 200-difference limit and wording.

## Left for later (#766)

BUG-003, BUG-005, BUG-006, EXP-002, SIR-504, SIR-506, SIR-507, SIR-510, all low.

## Not tried

A real server that stops, and a real mail service that refuses (MAN-1700).

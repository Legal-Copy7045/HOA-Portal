# Review of 0.196.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up parts 43 and 46 and the month close's late fees, on 0.195.0. The parts had their own review rounds before (`stand-in/part43.json`, `stand-in/part46.json`).

**Counts:** critical 0, high 0, medium 3 (two are the same point), low 12, info 2; several points were found more than once. 52 of 53 claims held; the one that did not (CLM-024, a log line with an exception's text) is fixed. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **One member could have a unanimous written consent adopted alone** by ending the other directors' seats (EXP-001, medium). Someone who left is still not waited for, but a majority of the directors first asked must have approved; otherwise the consent can only go to a meeting.
- **Charge again** goes on the account of whoever owned the home that month, also when a sale recorded late had moved the charge or moves it later, and never for a month before the portal's first charge (BUG-001, SEC-001, EXP-002 medium; BUG-002, EXP-003).
- **The day a meeting was held** also in the owners' archive, the approval note and the packet (BUG-003, SEC-006).
- **A director whose seat starts later** is emailed about an open consent that morning (BUG-004, SEC-003).
- **One architectural request that can't be settled** stops no other, and one its votes deny is never approved by the clock (EXP-005).
- **Verify** tells the public only of a replacement that was signed (SEC-005, EXP-006), and the privacy policy says which parts of an email are kept (SEC-004).

## Second read of the fixes

Four low points, all fixed: the agenda page offers the way to a meeting also when too few of the directors first asked are left (SIR-001), votes that reach both answers don't stop the review clock (SIR-002), the public Verify page keeps telling of a signed replacement while a further one is being signed (SIR-003), and a failed meeting preparation leaves no director unasked (SIR-004).

## After CodeRabbit's review

Nine comments. Fixed: a new director who approved and left no longer stands in for one still missing, two merged records count as one approval, a month nobody's account covers is never charged to today's owner, a recovery follows a charge a late sale moved, no sale is recorded while a month is charged again, and the owner is emailed when the daily job settles votes that ask for a permit. A fresh read of these fixes found two low points, both fixed (SIR-601: the same month could go to the former owner; SIR-602: the vote record listed a merged director twice).

## Left for later (#775)

A recused director could read a private consent's title in later live minutes when an earlier meeting is marked held afterward (EXP-004), and an older log line in `comms/paper_fee.py`.

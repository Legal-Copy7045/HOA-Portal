# Review of 0.199.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of fewer approvals and shorter waits, on 0.198.0. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Counts:** critical 0, high 0, medium 10, low 14, info 1; several were found by more than one reviewer, so 7 different medium points. 51 of 53 claims held; CLM-004 and CLM-050 hold after the fixes.

## Fixed in this release

- **The High level** kept too little: four waits and two sign-in checks had been loosened there too. High keeps what applied before.
- **The "This wasn't me" link** stopped working once the new passkey was removed, and left a changed sign-in phone. It now undoes everything added since, once.
- **A vendor's first bill** could pass with one person through a contract they had approved, after the waiting days, or after an earlier bill that was rejected.
- **A rule the board set** for notices no longer applied to announcements. It does until the board sets the new rule.
- **An announcement's price** was shown with the mail service switched off.
- Wording on My items, the reopening message, the vendor and announcement lines of the security level table.

A second look at these fixes found 1 medium and 5 low points: a removed passkey still vouched for the next one, and a used link worked again. Fixed too.

A third look, at the last fixes, found 3 low points and 1 info; the review of 0.200.0 and CodeRabbit found 1 medium (an earlier link refused after a later one was used, fixed) and 5 minor ones.

## Left

A last look at the version joined with 0.198.0 found 1 low point.

- Nine small points: #780.

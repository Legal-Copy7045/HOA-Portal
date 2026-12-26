# Review of 0.200.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of automations on from the start, on 0.199.0. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Counts:** critical 0, high 0, medium 8, low 14, info 2; several were found by more than one reviewer, so 5 different medium points. 51 of 53 claims held; CLM-004 and CLM-050 hold after a fix in 0.199.0.

## Fixed in this release

- **Posting the assessment** was on by default and could have charged every home on the morning after the update. The default stays off; recording the first charge date turns it on, as before.
- **High security, or a board rule that wants another board member**: the four automations that spare a second approver stayed on. They stop counting at once and end with one email.
- **The manager's payment plan** could start under terms no board member had approved. It waits for the board.
- **Records and emails** said the board approved limits that were on from the start.
- **The transfer page** says whether the welcome letter was really emailed.
- One resolution for all covers only what the page showed; vendors under a contract aren't suggested; people tied to the mail service aren't offered its automations.

A second look at these fixes found 5 low points and 2 remarks. Fixed too. A last look at the fixes for CodeRabbit's 5 minor points found one that would have broken the page after a home changes hands when an owner stays; fixed and tested before it was pushed.

## Left

- Five low points: #783.

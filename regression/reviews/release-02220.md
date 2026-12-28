# Security review: release 0.222.0 (`main...claude/project-thread-fa7yr3`)

A signed board letter goes by mail, by the portal's email to an owner who chose email, or is marked as emailed by a board member; a letter can be marked as one that has to go by mail (D-LETTER-WAYS). Migration documents 0029 (three columns, two choices). No new page and no dependency changed. No new approval.

Three fresh read-only reviewers (bugs line by line, security claims, exposure) read the release's changes on 2026-12-28 (UTC). **Counts:** critical 0, high 0, medium 4, low 8, info 1. All are fixed but one low.

## Fixed

- **EXP-001 (medium), SEC-001 (low):** a board member could agree, send or put aside a letter addressed to themselves. Now another board member does it, except in setup mode or on a board of one. Most of this gap was older than the release.
- **BUG-001, BUG-002 (medium):** a letter's email that came back was asked for as a bounced notice instead of on the letter, and with a plain mail relay the letter's page never said so. Both now lead to the letter, once.
- **BUG-003 (medium):** a letter to an owner whose double record was merged was taken for one to a former owner.
- **BUG-004, SEC-002, BUG-005, BUG-006, BUG-008, BUG-009, EXP-002 (low, info):** the writer's household at another home counts as their own; a typed address is kept when an owner is chosen later; an emailed letter that still needs something stays in My items; the page warns when the letter names somebody else than the owner chosen; two messages say what is true.

## Second round

A fourth reader checked the fixes: critical 0, high 0, medium 5, low 4, all fixed but one low. The person a letter is to can't change it either and so take it over; a returned email is matched to the letter's own message; a home number inside a longer one (2 and 12 on one street) no longer counts as the same home, an old fault; a step taken alone is recorded with the step.

## Third round

Three low points on the second fixes; two fixed (somebody who started a letter to themself keeps it only until its wording is agreed, and a refused agreement is audited).

## Left, on the leftovers issue (#830)

- **BUG-007 (low):** if the server stops in the second between sending the email and recording it, the letter can be emailed twice.
- **SIR-506 (low):** My items reads every home, person and vendor for each open letter to tell whose own it is.
- **SIR-603 (low):** a returned email is matched to a letter by address and a two-minute window, so another document emailed to the same owner in the two minutes before a letter, with both returned, is not asked for on paper.

Of the 53 security claims, 16 were checked closely and 37 carried from the audit of 0.221.0 the same day: code this release doesn't change. The deployment and workflow surface is unchanged. Gitleaks, bandit and pip-audit: clean in the ci stage.

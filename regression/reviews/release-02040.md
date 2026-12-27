# Review of 0.204.0 (2026-12-26)

Diff-scoped security review (bugs, the line-level logic pass, claims, exposure) of the catch-up after 0.189.8, the three fixes left from 0.191.0 and the agenda's tax link. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Counts:** critical 0, high 0, medium 4, low 15, info 1, each finding counted once; several were found by more than one reviewer. 52 of 53 claims held; CLM-050 (what the "This wasn't me" link of a new sign-in method undoes) did not in one case and does again. The diff doesn't touch most of the others.

## Fixed in this release

- Signing out the other devices never ends the emailed "This wasn't me" link of a sign-in method that was added and removed again.
- The bank line of a check that a finished statement has counts as handled: it can't be given a category, and it no longer waits for one.
- A due day or interest day saved before the limits were lowered no longer holds up its setup step or a settings file.
- A refund on its way can't be canceled while the bank has it, so its credit is never spent twice.
- A former owner's letter and the statement enclosed with it give the same way to pay.
- The second look (4 low, all fixed): the books count such a check as cleared; a card surcharge that went through no longer keeps its request waiting; a consent that lapses or an item tabled tells the owner of its topic the new meeting; the citation of an older due day can be corrected.
- The interest page offers its button from the day after the posting day. A month closed again is filed again. An owner's topic that leaves its meeting for a written consent or another meeting is followed. A decided record's own note gives the day the meeting was held. An area already out of use can be edited. The permit request is recorded once.

## Left

- Six small points of the last looks, each needing an unusual order of events: #796.

- Findings open: SEC-001 (one member records a board seat; mitigated, board decision), SEC-002 (ballot secrecy in storage; counsel), SEC-003 (malware scanning off on the POC). Fixed findings: docs/security-review-2026-11.md.

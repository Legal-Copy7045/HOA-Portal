# Review of 0.202.0 (2026-12-26)

Diff-scoped security review (bugs, the line-level logic pass, claims, exposure) of the question before a formal send and of communications that need no second approval, on 0.201.0. An earlier round of the same change, before it was put on 0.201.0, found 19 points, all fixed. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Counts:** critical 0, high 0, medium 1, low 10, info 5; several were found by more than one reviewer. 51 of 53 claims held.

## Fixed in this release

- **A board letter to its own writer** could have its wording agreed by that writer alone, where one board member is enough. A letter to its writer, their home or a vendor they have an interest in waits for another board member at every level (claim CLM-015).
- An approval pressed on a page opened before somebody else's approval sent the notice without the question. The page now comes back with the question first.
- A notice that has enough approvals after the rule was loosened shows in My items for its writer and for whoever approved it.
- The question before a mailing counts only the letters the mail service takes.
- The Help guide for board letters says who may agree the wording.

A second look at these fixes, on its own by a fresh reviewer, found 1 medium and 5 small points: where the board lets one member finish after some days, those days let a writer agree a letter to themselves. That is closed too. Whether an approval sends or publishes is now decided under the lock, so two members who approve at the same moment never send a notice, or publish minutes, unasked.

A third look, at the last small edits only, found 1 low point (a missing test, added) and 1 note (#788).

## Left

- Low points: #788. Claim CLM-006 still names two approvals of a pre-launch send; the owner decided on one (D-ASK), and the wording follows with the next release.

# Review of 0.203.0 (2026-12-26)

Diff-scoped security review (bugs, the line-level logic pass, claims, exposure) of Save as draft for announcements, corrections, urgent texts and message replies, and of the wording left from 0.202.0. bandit found nothing; pip-audit nothing but the one accepted advisory.

**Counts:** critical 0, high 0, medium 0, low 11, info 4; several were found by more than one reviewer. All 53 claims held; 18 were read against the changed code, the diff doesn't touch the other 35.

## Fixed in this release

- A draft is removed 60 days after it was last saved, so words never stay behind when their writer leaves the board.
- A reply draft shows, to copy or delete, where its writer can't post any more, and never in Preview as owner.
- After a refused send the page knows its words aren't saved. A correction refused because another came first gives its words back and says why.
- Urgent text words in an announcement draft are shown when texting has been switched off since.
- Drafts stand at the top of Announcements, as the manual says. The reference pages and claim CLM-006 say who sends a notice since D-ASK.

A second look at these fixes, on its own by a fresh reviewer, found 2 low points and 1 info; all three are fixed.

A third look, after CodeRabbit's points, found 1 medium and 4 low. Fixed: a save from a page opened earlier no longer replaces a newer draft (it becomes its own draft, or goes below the newer words of a reply or correction), an older correction's title no longer takes the newer one's place, and the page says which words are the newer ones.

A last look at those fixes, and at what came in with 0.202.0's final branch, found 1 low point, left for later.

## Left

- Low points: #789 (a reply being written when its topic closes, or longer than 20,000 characters, isn't kept; Delete draft pressed on a page opened earlier; a correction's title saved from an older page when only the title differs; an urgent text refused after its announcement went out; a page still open, or drafts left behind, when the server goes back to an older version).

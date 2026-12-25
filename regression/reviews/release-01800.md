# Security review: release 0.180.0 (`1d47bee6..claude/project-thread-hrqvw2`)

Release 0.180.0 warns before a restart while someone uses the portal (D-BUSY) and lets the help assistant quote the board's manuals (D-ASSISTANT-MANUALS).

The review ran on 2026-12-24. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.7; the bugs reviewer also did the line-level logic pass and the exposure reviewer the stand-in design pass. Each feature had its own two-pass review while it was built (`regression/reviews/stand-in/claude-project-thread-py1vt5.json`, `claude-project-thread-enph0q.json`). The record is `regression/reviews/stand-in/claude-project-thread-hrqvw2.json`.

**Counts:** critical 0, high 0, medium 2, low 6, info 1, each point counted once. None of the 53 claims was found broken; the claims this change touches were read in depth, many others only spot-checked. pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **BUG-001 (medium):** the manager's table was quoted without its columns' headings, so "Approve" read as something the manager can do.
- **EXP-001, SEC-003 (medium):** three passages about the AI key, reworded in 0.179.7, passed the filter that leaves keys out.
- **BUG-002 (low):** a feature that is off is marked on its own part, and the manual's own "(off)" is not quoted.
- **BUG-003 (low):** the line under an answer from a manual says that the board can change who approves a step.
- **BUG-004 (low):** the server restart page no longer offers "now" while a restart is scheduled.
- **EXP-002 (low):** a passage that leans on one left out is left out too.
- **EXP-003, SEC-001 (low):** the standard privacy policy names the short-lived record of who is using the portal.
- **EXP-004 (low):** the release notes no longer name a command.

A second look at those fixes found three lows in the marks for features that are off (SIR-601 to SIR-603), all fixed, and one info point left as it is (SIR-604): a few quoted passages still follow one that was left out.

## After the rebuild on 0.179.7

Two more rounds, two reviewers each, found one medium and a few lows. SIR-501 (medium): the scoring command could not start in the image, which has no YAML reader; its questions are JSON now, and it was run inside the image. The lows were wording in the quoted manuals: sections that did not name their feature, a number beside a setting the board can change, quotes cut inside brackets, and a restart page that has no "tonight". Four small points went to the catch-up list (#640).

## Not this release's

- **SEC-002 (low):** bandit reported two lines of a test that came with 0.179.6; fixed there.

## Not reviewed

A real restart with someone signed in, and the help assistant's answers with the real Gemini key: both need a person on the test portal.

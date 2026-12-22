# Security review: release 0.157.0 (`v0.153.0...claude/project-thread-zatf5n`)

Release 0.157.0 is the first part of the fixes from the CodeRabbit review of the whole code base: sign-in, recovery, suspensions, meetings, documents, payments and payouts.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to `v0.153.0..HEAD` and the paths it calls. The stand-in review (two passes, then a round on each set of fixes) ran beside it; its record is `regression/reviews/stand-in/claude-project-thread-zatf5n.json`.

**Counts (first round, all reviewers):** high 0, medium 2, low 11, info 3. bandit is clean; pip-audit reports one Pillow advisory with no fixed version, in ImageMath, which the portal never calls. Four of the 52 claims are worded for the older two-person rules or page list (no new hole; issue #446).

## Fixed in this release

- **EXP-001 (medium):** an Office part over 20 MB was skipped by the check for outside links, so a padded file passed. Such a file is now refused.
- **BUG-001 (medium):** a director marked "Not present" left the quorum while their vote still counted. Voting on one's own device makes a member present again, "Not present" is refused once they voted in the open vote, and (**SIR-540**, medium, second round) the chair cannot record a phone vote for someone marked not present until they mark them present by phone again.
- **BUG-002 / SIR-520, SIR-545 (low):** turning off the authenticator app takes the same lock as removing a passkey, and a second click does nothing.
- **SIR-521, SIR-544 (low):** the shorter-recovery page offers Approve whenever the service allows it, and the email says who confirmed.
- **BUG-003 / SIR-523 (low):** "(610)555-1234" style numbers are caught in the president's letter.
- **SIR-524, SIR-525, SIR-532 / SIR-542 (low):** a buyer's own notice is in their home documents; a former owner's open topics no longer use up the home's limit.
- **SIR-526 (low):** only a written consent adopted by the meeting's day shows in its record.
- **SIR-550 (medium, third round):** the draft minutes and "Who's here" leave out a member marked "Not present", as the quorum does; **SIR-551 (low)**: such a member is not offered as present by phone when they vote on their own device.
- **SIR-531, SIR-552 (low):** "Not present" takes the locks in the same order as a vote.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #446: **SEC-001 (low)**, **SEC-002, SEC-004 (info)**, the rest of **BUG-003 (low)**, **SIR-543, SIR-560 (low)**.
- The fresh check for the second approver of a charge-back moves to the next part of these fixes (100-file limit).

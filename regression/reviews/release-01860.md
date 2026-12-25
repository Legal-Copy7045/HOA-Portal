# Security review: release 0.186.0 (`v0.185.0..claude/project-thread-uu74yi`)

Release 0.186.0 lets the portal mail the monthly paper statements by itself, ask vendors for a missing W-9 or a new insurance certificate, and accept a certificate that is clear in every point. Every part ships switched off.

The first review ran on 2026-12-25 on the change against the prepared 0.185.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 on 2026-12-24. A design pass and a line-level logic pass ran before them. The record is `regression/reviews/stand-in/claude-project-thread-uu74yi.json`.

**Counts:** critical 0, high 0, medium 1, the rest low or info. 14 of the 15 claims this change can affect held; the last (CLM-015, own matters) holds since the fix of SEC-001.

## Fixed in this release

- **EXP-001 (medium):** a home whose account came over from the previous books as with the attorney was not held back from the automatic statements.
- **SEC-001, EXP-003 (low):** a certificate was accepted by itself also when a board member behind the automation had a declared interest in the vendor.
- **SEC-002, EXP-002, BUG-001 (low):** after somebody lowered a limit, PostGrid's invoice named them instead of who set the automation up, who could then approve it.
- **BUG-002 (low):** while outgoing mail was on hold, nobody was reminded of a certificate running out.
- **BUG-003 (low):** a vendor whose form the board sent back was emailed as if it had not answered.
- **EXP-004, SEC-003 (info):** the standard privacy policy names insurance certificates among what Gemini reads.
- **SIR-001 to SIR-003 and SIR-501 to SIR-508 (low):** requests somebody canceled late, days without cover, the key a certificate is sent with, early renewals, reminder wording, a shorter link life, letters PostGrid may still mail after a stop, wording of held statements, and deposits early in a quarter.

## Folded in afterwards

- **Programs started with their own environment** (PR 691): two passes on 2026-12-25 at 96d44035, seven lows, six fixed. Left for the owner's OK, because it changes the CI process: the new guard (`core/tests/test_child_env.py`) isn't in the list a fix push reruns (`regression/tools/release_rerun.py`); every full run has it.
- **A restore whose safety backup can't go off-site** (PR 727): read in the review round on the final build.

## Not reviewed

No real statement batch (MAN-1625), vendor email (MAN-1626) or certificate (MAN-1627) was tried.

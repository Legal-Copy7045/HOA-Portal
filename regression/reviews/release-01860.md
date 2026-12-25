# Security review: release 0.186.0 (`v0.185.0..claude/project-thread-uu74yi`)

Release 0.186.0 lets the portal mail the monthly paper statements by itself, ask vendors for a missing W-9 or a new insurance certificate, and accept a certificate that is clear in every point. Every part ships switched off.

The first review ran on 2026-12-25 on the change against the prepared 0.185.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 on 2026-12-24. A design pass and a line-level logic pass ran before them. The record is `regression/reviews/stand-in/claude-project-thread-uu74yi.json`.

A second round, by four fresh reviewers (bugs, claims, exposure and a line-level logic pass), ran the same day on the code as rebuilt on the final 0.185.0, with the two changes folded in. It was scoped to the change as well.

**Second round:** critical 0, high 0, medium 0, low 10 (one fault found by three reviewers), info 1. 18 of the 20 claims checked held; the two others are SEC-011 (fixed) and SEC-012 (narrowed).

**First round:** critical 0, high 0, medium 1, the rest low or info. 14 of the 15 claims this change can affect held; the last (CLM-015, own matters) holds since the fix of SEC-001.

## Fixed in this release

- **EXP-001 (medium):** a home whose account came over from the previous books as with the attorney was not held back from the automatic statements.
- **SEC-001, EXP-003 (low):** a certificate was accepted by itself also when a board member behind the automation had a declared interest in the vendor.
- **SEC-002, EXP-002, BUG-001 (low):** after somebody lowered a limit, PostGrid's invoice named them instead of who set the automation up, who could then approve it.
- **BUG-002 (low):** while outgoing mail was on hold, nobody was reminded of a certificate running out.
- **BUG-003 (low):** a vendor whose form the board sent back was emailed as if it had not answered.
- **EXP-004, SEC-003 (info):** the standard privacy policy names insurance certificates among what Gemini reads.
- **SIR-001 to SIR-003 and SIR-501 to SIR-508 (low):** requests somebody canceled late, days without cover, the key a certificate is sent with, early renewals, reminder wording, a shorter link life, letters PostGrid may still mail after a stop, wording of held statements, and deposits early in a quarter.

- **Second round (low or info):**
  - BUG-011, EXP-012, SIR-522 and SIR-523: a nightly backup taken while the release before still runs skipped the off-site copy, and a copy the portal couldn't record was called failed.
  - BUG-012: a settled special assessment hid another charge from the balance check.
  - BUG-014: Paper mail asked people to print a batch that was already on its way.
  - EXP-011: a board member who changed a vendor's email could approve the answer to the portal's own request alone.
  - SEC-011: statements still went out after somebody behind the automation was named in PostGrid's disclosure.
  - SEC-012: a certificate file whose text shows a W-9 went to the reading service.
  - SIR-521: the start guard passed a function that takes its caller's environment.

- **Third and fourth look, at the fixes of the second round (medium 2, the rest low or info):**
  - SIR-531: after a live send finished, Paper mail asked people to print the batch again.
  - SIR-532: on a two-person board, two members who both changed a vendor's details blocked each other.
  - SIR-533: somebody who changed a vendor's details was told they had added it.
  - SIR-534 and SIR-541: a certificate could be accepted by itself after somebody changed the vendor's name, address or email.
  - SIR-535: a certificate file the portal couldn't read to its end was still sent to be read.
  - SIR-536: a charge that was reversed again held a statement back.
  - SIR-537: the start guard passed a lambda that takes its caller's environment.
- **After the first CI run:** Paper mail read this period's batch twice (query budget); an automatic send stops when PostGrid was given a test key before it went (CodeRabbit), and SIR-561 (low), the wrong reason shown when the key was removed.

## Left for the catch-up releases (#735)

- **BUG-013 (low):** a deposit that fits more than three homes holds back only the first three statements.
- **SEC-012 (low), the rest:** a scanned W-9 sent in place of a certificate has no text to tell it by.

## Folded in afterwards

- **Programs started with their own environment** (PR 691): two passes on 2026-12-25 at 96d44035, seven lows, six fixed. Left for the owner's OK, because it changes the CI process: the new guard (`core/tests/test_child_env.py`) isn't in the list a fix push reruns (`regression/tools/release_rerun.py`); every full run has it.
- **A restore whose safety backup can't go off-site** (PR 727): read in the second round.

## Not reviewed

No real statement batch (MAN-1625), vendor email (MAN-1626) or certificate (MAN-1627) was tried.

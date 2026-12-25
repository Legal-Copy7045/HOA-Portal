# Release review: 0.181.0 (documents by email)

The review ran on 2026-12-24. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.180.0. Before it, two reviewers made the stand-in design and line-level passes on the same change, and the feature had its own two-pass review while it was built. The record is `regression/reviews/stand-in/claude-project-thread-b92lt0.json`.

**Counts of the release review:** critical 0, high 0, medium 2, low 4, each point counted once (three were found by two or three reviewers). None of the 53 claims was found broken: 14 were read in depth, 21 spot-checked and 18, whose code this release does not change, were not read again. Three promises of the release itself did not hold and are listed below. pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **EXP-001, SEC-001 (medium):** an email whose file was filed as a contract, a certificate or a quote is closed to the member whose own private matter the paper is, as one filed in the library is.
- **EXP-002, BUG-001 (medium):** a file that was sent to the AI service and refused counts toward the limits for a sender, a domain and a day.
- **BUG-002 (low):** an answer that can't be read, or a file that is too large, is not asked for again; only a service that could not be reached or was busy is.
- **BUG-003, EXP-004, SEC-002 (low):** an email with a ballot's reference or code is never read by itself, and a late safety scan is followed by a second look for them.
- **EXP-003 (low):** any other email with the same file, and a copy the member had opened, are closed with the paper.
- **SEC-003 (low):** the release notes and the decision say that an insurance page or a bank statement a person opens may still be read during the 14 days in which the board confirms the key.

## Left for later (#616)

- **SEC-002, what is left of it (low):** a photographed ballot whose code can't be read, sent with no reference in its words, looks like any other file.
- Four low points of the stand-in review: SIR-005, SIR-502, SIR-508 and SIR-512.
- Four low points of the second stand-in round, which looked at the fixes above and found nothing medium or higher: SIR-007, SIR-008, SIR-514 and SIR-518. Five others were fixed; SIR-009 and SIR-520 are the intended behavior.
- Seven low points of the third round, on the version rebuilt on main (nothing medium or higher): SIR-601 to SIR-604, SIR-702, SIR-705 and SIR-706. Four others (SIR-605, SIR-701, SIR-703, SIR-704) were fixed.

## Not this release's

- bandit reports two lines of a test that came with 0.179.6; that release fixes them.

## Not reviewed

A real mailbox and the real Gemini key: both need a person on the test portal (MAN-1560).
- The outside review (CodeRabbit): three major points fixed. The scheduled reading would have stopped at its first email, because the worker never loaded the names of its audit events; a bill whose file is a paper of someone's own private matter is closed to them; a ballot known only by its printed words is held back like one with a code, also when a person asks for the reading. Four minor points are fixed as well, the other four are in #616.

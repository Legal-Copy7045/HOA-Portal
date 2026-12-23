# Security review: release 0.172.2 (`d14be4ee..claude/project-thread-3trrm8`)

Release 0.172.2 sends one home's statement by mail without a covering page, makes a vendor added without the vendor form wait for the board (D-VENDOR-APPROVAL), and corrects what the reviews of 0.171.3 to 0.172.1 left (#538 #540 #542 #543 #545 #547 #551, and three points of #548).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.172.1; the codebase before it was audited the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-3trrm8.json`. Each part also had its own review when it was built.

**Counts (first round):** critical 0, high 0, medium 1, low 9, info 1 (the same fault reported up to four times). All 53 claims held; those the change does not touch rest on the same day's earlier audits. bandit is clean; pip-audit reports nothing beyond the recorded exception.

**Limits:** no statement was mailed with a real PostGrid key.

## Fixed in this release

- **SIR-501, EXP-001 (medium):** leave for something else in a cited passage no longer lets the board's guidance waive a rule.
- **SIR-502, BUG-001, SEC-001 (low):** more ways of saying "no approval is needed" are recognized.
- **SIR-505 (low):** the first letter shown by itself has the covering letter when the printed ones will.

## Second round (the corrections, the last points of #548 and the vendor approval change)

Two more fresh reviewers: critical 0, high 0, medium 2 (each found by both), the rest low.

- **SIR-501 again (medium):** a shared size or place no longer makes leave for something else count; what was asked about must be in the permitting passage.
- **SIR-601, SIR-702 (medium, new in the correction):** a passage saying approval may not be waived is never taken for leave.
- **SIR-603, SIR-704 (low):** once the rule's days have passed, Approve asks whoever added the vendor for the sign-in check instead of refusing.
- **SIR-605, SIR-705, SIR-706 (low):** My items lists a vendor withdrawn from review, and one its adder may approve alone.
- **SIR-606, SIR-707 (low):** a tax or account number is also refused when a vendor's details are changed.
- **SIR-502, SIR-703 (low):** more ways of saying yes are recognized, and one or many is the same thing.

## Third round (the corrections of the second)

One fresh reviewer: critical 0, high 0, medium 4, low 5, info 1. All fixed, with tests.

- **SIR-501, SIR-702, SIR-801, SIR-802 (medium):** other wordings a passage could use without giving leave. A governing passage is now read narrowly: only plain words that no approval is needed count, with no "not", condition or penalty beside them, and they must cover everything the question and the answer are about. A word too many means no answer.
- **SIR-706, SIR-808, SIR-810:** My items lists a vendor to finish only when there is something to finish, and says when an approval would be given alone.

## Fourth round (the corrections of the third)

One fresh reviewer: critical 0, high 0, medium 2, low 2.

- **SIR-901, SIR-902, SIR-903 (medium, low):** a permission that speaks of an approval, or one for the Declarant only, is not leave for an owner, and "allowed" never backs "no approval is needed".

## Left for a catch-up (#553)

- **SIR-504, BUG-002 (low, older):** a former co-owner whose statement email failed gets no letter when the other's was already made.
- **BUG-003 (low):** a mailed statement for a past period can be refused for an almost empty last page; the board then mails it by hand.
- **SIR-503 (low):** an exact answer can be saved beside live guidance through another wording, an edit or an import.
- **SEC-002 (info, older):** the owner's first name in comments and documents.
- **SIR-708, SIR-709 (low):** two pages could say better what to do about a vendor waiting for approval.
- **SIR-904 (low):** a vendor whose later form was canceled is not listed on My items.

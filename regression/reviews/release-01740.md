# Security review: release 0.174.0 (`734a5b44..claude/project-thread-nf14lp`)

Release 0.174.0 records a decision only on what the page showed, keeps recorded endings when two records of one person are merged, leaves off-site safety backups alone, tries a server task's result email again, and holds corrections to forms, the masked copy and the test-first rule. It also takes two points left by the 0.173.0 review (#558).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.173.0; the codebase before it was audited the same day. The stand-in review ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-nf14lp.json`.

**Counts:** critical 0, high 0, medium 4 different ones (two in the change and one that came with 0.173, all fixed; one older, left), the rest low or information. All 21 claims the change touches held. bandit is clean and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SIR-001, SIR-504, BUG-001 (medium):** undoing a merge after the duplicate's recorded ending keeps that day, not the day of the undo.
- **SIR-003, SIR-501, SEC-002, EXP-003 (medium):** names typed in lower case in a vendor's form are replaced in the masked copy, and the last four digits of its tax number too (SIR-601, SIR-703).
- **SIR-002, SIR-503 (low):** a second press of Confirm never brings a recorded sale's draft back.
- **SIR-502, SIR-702 (low):** a refused Confirm shows "Tell the previous owners" and the closing agent's copy as they were ticked.
- **SIR-506, BUG-002 (low):** a conversation number is never used twice, so an open Send form can't send another conversation.
- **SIR-508, SIR-509 (low):** the clean-up and the schedule page know every safety backup's mark, however old.
- **EXP-002 (low):** the test server's report is read up to 4 KB only.
- **SEC-003 (low):** the notes say that the bucket's own deletion rule still applies to safety backups.
- **SIR-801, SIR-901 (medium, came with 0.173):** a rule that says "six (6 ft.) if approved" keeps its condition when the assistant's answer is checked against it.

## Left for a catch-up (#560)

- **EXP-001 (medium, older):** with the bucket set up on Keys and connections, the clean-up never removes old off-site copies. The fix deletes files, so the owner is told first.
- **SIR-004 (low):** an off-site removal that stops half way is never finished.
- **SEC-001, BUG-003, EXP-004 (low):** Records retention names documents a member may not open in its due, waiting and disposed lists.
- **SIR-505 (low):** merging people whose kept record has a seat, role or contact only from a later day drops the duplicate's present one.
- **SIR-507 (low):** Keep and Hide also close reports made after the page opened.
- **SIR-902 (low):** suspending a board member's login also takes them out of the count of who else can approve a vendor.
- **SIR-802 (low):** letters with approved paper minutes wait for the person who published them, not for any board member who may send letters.
- **SIR-704 (information):** an off-site safety backup older than the newest 60 is kept but not listed.
- **EXP-005 (information):** releasing a legal hold on a document one may not open stays allowed (D-SWEEP-COMMUNITY point 5).

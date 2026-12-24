# Security review: release 0.175.1 (`8d9d58f5..claude/project-thread-nw7z4x`)

Release 0.175.1 adds a certified PDF of approved minutes, signed by the Secretary and checked on the Verify page.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.175.0; the codebase before it was audited the same day. The stand-in review ran before them in two passes; the record is `regression/reviews/stand-in/claude-project-thread-nw7z4x.json`.

**Counts:** critical 0, high 0, medium 4 different ones from the stand-in review (all fixed), the rest low or info. The claims the change touches held, except the one below. bandit is clean, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SIR-001, SIR-501 (medium):** an attendance line that says more than the table stays in the copy word for word.
- **SIR-002 (medium):** the signer can complete a board that the register holds only in part.
- **SIR-004, SIR-502 (medium):** long names and offices wrap and are never cut.
- **SIR-503 (medium):** a vote typed in later gives the day of its meeting everywhere on the copy and on Verify.
- **BUG-001 (low):** an office that differs from the one in the approved minutes is refused.
- **BUG-002, SEC-001 (low):** the President signs while the Secretary's login is switched off, so a second person can always do it.
- **BUG-003 (low):** names or offices that changed after the page opened are shown again before signing.
- **EXP-001 (low):** layers switched off in an uploaded PDF stay off in the copy.
- **EXP-002, SEC-002 (low):** Verify says that a copy was replaced, without the new copy's code.
- **EXP-003 (low):** Verify says when a vote at the meeting is disputed.
- **EXP-004 (info):** the signing page shows how the board approved the minutes, as the copy prints it.

## Left for a catch-up (#566)

- **BUG-004 (low):** an attendance line typed by the chair that names someone as an exception ("everyone except") is read as naming them present, so the copy is refused.
- **BUG-005 (low):** a PDF with a password or over 500 pages is refused only after the signer presses Sign.

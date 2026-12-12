# Security review: release 0.103.0

Release 0.103.0 is the settings workbook import (D-RULESBOOK), vote thresholds per type of vote (G-02), the 9 + 3 itemized accounting (G-03), the Treasurer's disbursement register (G-11), Board's call settings and the setup wizard fixes A1-A3, B1, B2, B6 (PR 155), with the 0.102.0 review's BUG-001. The review ran on 2026-12-12 with three independent read-only reviewers (bugs, claims, exposure) from `run.py brief` (full audit: a new minor version), scoped to the diff from 0.102.0 (`ba8704f..HEAD`) and the risky paths it touches.

**Counts (merged):** high 0, medium 2, low 4, info 2. 49 of 52 claims held (CLM-015 and CLM-017 by SEC-001, fixed; CLM-014 by SEC-003, queued). bandit and pip-audit are clean.

## Fixed in this release

- **BUG-001 / SEC-002 / EXP-001 (medium):** a vote type's basis (`vote.<type>_basis`, all homes or ballots cast) was not a guarded control, so one board member could switch a Declaration amendment from 75% of all homes to 75% of the ballots cast at once. The six basis rules are now guarded choice rules (`core/rule_guard.py`, `CHOICE`): all homes to ballots cast is a loosening and waits like lowering the percent; the workbook preview lists it under waiting. Guard: every rule in the Voting thresholds group must be guarded (`core/tests/test_rule_guard.py`).
- **BUG-002 / SEC-001 / EXP-002 (medium):** an officer signing the disbursement register as acting Treasurer could sign a month that paid their own reimbursement (D65). The refusal now holds in every capacity.
- **BUG-003 (low):** the itemized accounting could be published to owners before its nine actual months were over; publishing now waits until after the cutoff (the board can read it before).
- **BUG-004 (low):** a workbook upload erased the notes of every setting it changed (the download leaves Notes empty); a blank Notes cell now keeps the recorded notes.
- **EXP-004 (info):** a sheet declaring a million rows was walked to its end; reading stops after 200 empty rows in a row.

## Queued for the next release (docs/claude/roadmap.md)

- **EXP-003 (low):** a workbook preview token can be replayed for an hour and does not leave out rows someone else changed since the preview (each overwrite is audited). Carry the preview-time values in the signed payload and make the token single-use.
- **SEC-003 (low):** while a Treasurer holds office only the Treasurer signs the register; the narrowing is in `operations/register.py`, not the board matrix, so coverage warnings do not see it.
- **BUG-005 (info, owner decision):** the type of vote is the creator's choice, so a formal matter created as a General vote passes on the general rule.

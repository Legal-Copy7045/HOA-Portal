# Security review: release 0.160.0 (`e29f90a5..claude/project-thread-y89lgv`)

Release 0.160.0 adds the PDF record of an adopted board decision and its check on Verify, a clearer change of the sign-in phone and text alert number, and test runs that no longer reach each other's database.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.159.0 and the paths it calls; the claims reviewer re-checked the 15 claims the change could affect, not all 52. The stand-in review's logic pass ran beside them, with a second round on the fixes; its record is `regression/reviews/stand-in/claude-project-thread-y89lgv.json`.

**Counts (first round, the three reviewers):** high 0, medium 0, low 12, info 3. bandit and gitleaks are clean; pip-audit reports nothing beyond the recorded Pillow exception. 14 claims held; CLM-001's wording now lists what Verify shows for a board vote record.

## Fixed in this release

- **BUG-001 / SEC-002 / EXP-004 / SIR-505 (low):** a phone vote disputed after the record was made is never named on the public page, which says to ask the board; the board gets a warning beside the download.
- **BUG-003 / SIR-504 (low):** a record of votes entered after the meeting gives both dates.
- **BUG-004, BUG-005, SIR-501, SIR-502 (low):** the change of a sign-in phone says which check comes first and keeps the new number through every step.
- **BUG-006 (low):** a board or staff login is never sent to a recovery it cannot use.
- **EXP-003 (low):** the hourly limit on text codes is counted under a lock, released before the text is sent.
- **SIR-503, SIR-506, SEC-001, EXP-005 (low, info):** no closed Verify page named; stopping texts ends a waiting code; claim, security reference and PC runner guide up to date.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #466: **BUG-002** (a guided meeting's count and its cited rule can disagree; the owner decides), **SEC-003** (signed copies of private documents on public Verify), **EXP-001, EXP-002** (test template caches and the PC runner), **BUG-007, SIR-507**.

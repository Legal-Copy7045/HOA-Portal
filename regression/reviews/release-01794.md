# Security review: release 0.179.4 (`8d26cdfa..claude/project-thread-0ds9f0`)

Release 0.179.4 is catch-up part 36: the last open points of the CodeRabbit sweep in the server scripts, operations and online payments.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.3; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The part had its own two rounds while it was built (`regression/reviews/stand-in/part36.json`). The record is `regression/reviews/stand-in/claude-project-thread-0ds9f0.json`.

**Counts:** critical 0, high 0, medium 0, low 17, info 3. All 23 claims this change can affect held. bandit is clean, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SIR-509:** two scripts can no longer each make a new secret for the same missing key.
- **SEC-001:** earlier Django keys are never readable by another account, not for a moment.
- **EXP-001:** the temporary database of a test copy is deleted, or said to be left, before a stopped task is killed.
- **EXP-002, SIR-507:** a Cloudflare rollback keeps a new route before a wildcard.
- **EXP-003:** a file can't be added to a charge-back that is already approved.
- **SIR-510:** reversing a charge-back that moved to the buyer asks for the charge-back permission.
- **BUG-001, BUG-002, BUG-004, SIR-505, SIR-508:** a test copy of an exact size, the version shown after a restart, money typed again after its correction, and an automatic install canceled at the last moment.

## Left for the catch-up releases (#592)

BUG-003 and SIR-502, BUG-005, EXP-004, SIR-501, SIR-503, SIR-504, SIR-506: all low or info.

## The fresh round on the rebuilt commit

The release was rebuilt on 0.179.3's final code and two new reviewers read the whole change again (commit `9e3f6798`): critical 0, high 0, medium 0, low 7. Fixed: a settings file that can't be written stops the script again (SIR-001, SIR-511); the two email scripts keep the running version (SIR-512); an expired answer never replaces a bank payment under way (SIR-515); the release notes say when the missed-month email goes again (SIR-513). Left for #592: a reminder that first comes due between two tries (SIR-002, SIR-514), and `host-updates.sh` in SIR-512.

A second look at those fixes (commit `b90294f7`) found one low, fixed: a portal that says "dev" claims no version (SIR-516).

Six points from CodeRabbit's review of 0.179.3 were then added (bank imports, a lock, the backup key's audit rule) and reviewed on their own: medium and above 0, low 2, info 1, all left for #592 (SIR-517, SIR-518, SIR-519).

## Not reviewed

The server scripts and the Cloudflare tool ran only against stand-ins, not on a real server or zone.

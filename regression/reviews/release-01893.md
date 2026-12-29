# Review of 0.189.3 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of the checks and budget figures (PR 731), emails and letters (PR 733), recovery part 2 and the Form 1120-H part, on 0.189.2's branch. A last reviewer read the fixes.

**Counts, with the read of the fixes:** critical 0, high 0, medium 5 (four are the same one), low 9, info 3. Two of 26 claims didn't hold: CLM-017 (matching a bank line, SEC-001) and CLM-003 (one history read the guard test doesn't see, SEC-003). bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **BUG-001, SEC-002, EXP-001, SIR-601 (medium):** a statement, official notice or other private email kept by the message hold could go to someone else who has the address now. Only an owner notice is judged for everyone it was emailed to; other personal mail only for the person it was kept under.
- **SIR-501 (medium):** with a loan from the reserve outstanding, the November sweep left other reserve money in operating.
- **SIR-502, SIR-503 (low):** the reversal of a voided vendor check was still offered for matching, and voided checks or checks cleared by hand stayed on the stale checks warning.
- **SIR-504 (low):** Mark cleared accepted a bank line that already has a category or a match.
- **SIR-507 (low), SIR-508 (info):** names on a letter mailed by hand after the service mailed none; the first retry of a failed paper copy.
- **SIR-702 (low):** an update with a migration skipped its backup when only the web site was down, though the backup no longer needs it. It also goes on after a failed backup only when the web site was down beforehand (SIR-801).

## Left for the catch-up releases (#751)

BUG-002, SEC-001, SEC-003, EXP-002, SIR-505, SIR-506, SIR-602, SIR-701, SIR-703 (all low or info).

## Not tried

A real mail service, a real off-site bucket, and a power cut on the combined release (tried on recovery part 2 alone).

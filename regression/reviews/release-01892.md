# Review of 0.189.2 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of the import, home-sale, scheduled-job and restore fixes (PR 737) on 0.189.1's branch. A first round ran on a trial copy: 0 critical, 0 high, 28 medium and low points (SIR-001 to SIR-009, SIR-501 to SIR-519). They were fixed, except two left for later. The second round read the release with those fixes, and a last reviewer read the fixes of the second round.

**Counts, second round and the last read:** critical 0, high 0, medium 16, low 22, info 2 (many found by more than one reviewer). One of 29 claims didn't hold (CLM-019, what each owner reads of a notice after a sale); it holds with the fixes here. bandit and pip-audit found nothing.

## Fixed in this release

- **BUG-001, SEC-001, EXP-001, SIR-601 (medium):** the new owner read the former owner's steps, notes and photo names on a notice's history page.
- **BUG-002, EXP-002, SIR-603, SIR-702 (medium):** after a sale entered late, the new owner saw the seller's notice before the board sent one, or after the board withdrew it.
- **BUG-003, SEC-003, SIR-604, SIR-703 (medium):** couples written with "&" and companies written "L.L.C." were taken for one person on a shared email.
- **SIR-602 (medium):** an ownership ended with an earlier date was not seen as a sale, so a request could still be approved by the deadline.
- **BUG-006, SIR-605 (medium):** a record already closed as upheld could never leave the resale certificate.
- **EXP-005 (medium):** a failed off-site copy blocked every release that changes the database.
- **BUG-004, SIR-701 (medium):** three guard tests would have failed.
- The low points about the restore hold (texts, payment plans, messages, telling the board after three hours without an answer), the rain watch, volunteer turns, board photos and the approval message.

## Last rounds, on the release joined with 0.189.0 and 0.189.1

Two more fresh reads: 0 critical, 0 high, 0 medium, 6 low, 5 info. Fixed: a month posted while a restore holds the jobs now gets its statements afterwards; every email that lifts the hold warns about letters and statements already sent; the server notes and manuals say what is really held. Left: SIR-801, SIR-803, SIR-804, SIR-805, and points 12 to 22 of #746.

After CodeRabbit's review (25 comments, all answered) the fixes were read once more: 0 critical, 0 high, 0 medium, 3 low, 5 info. Fixed from both: the check after a restore counts only recorded payments, never lists one the portal still records itself, asks whenever a key works and takes an entry on the right home only; names in every alphabet match; the backup before an update is taken also when only the worker is down; automatic posting switched on after the run waits for the next month; the stages strip shows each owner their own steps.

## Left for the catch-up releases (#746)

SIR-505, BUG-005, SEC-002, SEC-004, EXP-003, SIR-608, SIR-612 (all low or info).

## Not tried

The list of missing payments after a restore with a real payment key.

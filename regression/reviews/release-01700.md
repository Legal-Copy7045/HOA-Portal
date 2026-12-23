# Security review: release 0.170.0 (`v0.169.0..claude/project-thread-dp3lcn`)

Release 0.170.0 brings catch-up part 7: corrections to the books, budgets, the forecast, former owners' statements and investments, with the log cleaner, the backup lock check and the walk report that earlier releases left out for size, and the guard that keeps phone and account numbers out of AI letter drafts.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.169.0 as prepared then. The stand-in review's logic pass ran beside them, and a later round covered the fixes; the record is `regression/reviews/stand-in/claude-project-thread-dp3lcn.json`. Part 7 also had its own two-pass review when it was built, and one more after its merge.

**Counts (first round):** critical 0, high 0, medium 2, low 12, info 1, two of them the same finding from two reviewers. bandit is clean, and pip-audit with the dated exception already on record. All 23 claims checked held.

## Fixed in this release

- **SIR-502 (medium):** an Accounting setup page opened before the books' start was recorded could save the older, empty start over it.
- **SIR-501 (medium):** 54 check IDs of this release were already in use by earlier ones; they were given new numbers.
- **BUG-001, BUG-003:** budget actuals left out a charge reversed after the books started, and capital contributions charged before.
- **BUG-002, SIR-507:** the president's letter said the reserve began the year at $0.00 when the books started inside the year.
- **SIR-504, SIR-505, SIR-506, SIR-508:** a former owner's letter recorded on two statement runs, a reminder counted for a refused address, an unchanged collection stage taken for a correction, and a negative budget line reported as unbalanced.
- **EXP-002, EXP-003:** the update log showed text joined to a quoted secret value, and the number guard missed a line break, plural words and long dashes.

## Queued for catch-up (#520)

- **SIR-503 (low):** a failed statement email is not put on paper when a co-owner's letter was already made that month.
- **EXP-001 (low):** on a store other than Cloudflare R2, a key policy that refuses deletes can be taken for a lock.

**SEC-001 (info)** is accepted: a setting name of more than 60 capitals, which the portal does not have.

## Second round

Critical 0, high 0, medium 1 (found by both reviewers), low 3, info 1, all fixed. Most were first fixes that did not go far enough.

- **SIR-601, SIR-651 (medium):** a refused Accounting setup page, saved a second time, still wrote over the books' start.
- **SIR-602, SIR-653:** the update log showed text joined to a value in ordinary quotes.
- **SIR-652:** the account number guard read years and months on separate lines as an account number.
- **SIR-654, SIR-655:** the letter's reserve figures beside imported months, and a reserve that held nothing when the books started.

## Third round

Critical 0, high 0, medium 0, low 7, info 1. Fixed: **SIR-753** (the refusal on the Accounting setup page now points to Setup) and the blank line of **SIR-701, SIR-752**. The rest is in #520: a number broken over two lines, two rarer forms of quoted values in the update log (**SIR-702, SIR-754, SIR-755**), and the reserve of a year before the books started (**SIR-703, SIR-751**).

## Fourth round

On the fixes of the third round and the merge of 0.169.0. Critical 0, high 0, medium 0, low 1 (found by both reviewers): **SIR-801, SIR-851**, an account number on the line below a long label passes the number guard; in #520.

## Fifth round

On the forecast fix that followed CodeRabbit's review of this pull request. Critical 0, high 0, medium 0, low 1: **SIR-951**, a payment dated ahead is counted in the month its invoice is due. It is in #527, with CodeRabbit's minor findings.

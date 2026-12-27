# Security review: release 0.211.0 (`8da8f3dea...claude/project-thread-8pnlt4`)

What the practice year on 0.205.0 found (D-PRACTICE-YEAR-2, #808): the yearly limit offered for a regular vendor, statements after a restore, the email about payment differences, look-alike mailing invoices, settling a mailing charge, no W-9 asked of a mail service, and a warning said once a year. No migration, permission, sign-in rule, address or dependency changed. No new approval.

Rounds on 2026-12-27, scoped to this release's own changes. Two independent read-only reviewers (design and line by line) read the first version; the fixes were read again, and so was the version joined with 0.208.0 to 0.210.0, by a fresh reader: three points for information, the third about this record.

**Counts:** critical 0, high 0, medium 2 (one fault, found by both reviewers), low 14, info 3.

## Fixed in 0.211.0

- **SIR-001, SIR-501 (medium):** a month posted ahead by hand and lost in a restore still sent its statements twice. The month after the restore's now waits for a person too.
- The low ones: words of the waiting statements, no false alarm about the job that waits, a failed run after Run it again is a fault again, every invoice the portal makes for its mailings counts as its own, two open invoices of one amount wait for a person, the pace of several bills in a month.

## Left, on #808

- **SIR-002, SIR-507 (low):** a payment recorded again on the wrong home passes the daily comparison; the list after a restore still names it.
- **SIR-508 (low):** a new difference whose email was not delivered is emailed again on Monday. My items and System status show it meanwhile.
- **SIR-003 (low):** a month posted ahead by hand, a restore, and automatic posting turned on in between.
- **SIR-005, SIR-006 (info):** the Vendors list still shows what is missing for a mail service that is asked for nothing; on a test portal, statements run by hand after a restore send nothing and don't say so.

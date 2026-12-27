# Security review: release 0.211.0 (`30549bc99...claude/project-thread-8pnlt4`)

What the practice year on 0.205.0 found (D-PRACTICE-YEAR-2, #808): the yearly limit offered for a regular vendor, statements after a restore, the email about payment differences, look-alike mailing invoices, settling a mailing charge, no W-9 asked of a mail service, and a warning said once a year. No migration, permission, sign-in rule, address or dependency changed. No new approval.

Rounds on 2026-12-27, scoped to this release's own changes. Two independent read-only reviewers (design and line by line) read the first version; the fixes were read again, and so was the version joined with 0.208.0 to 0.210.0, by a fresh reader: three points for information, the third about this record.

**Counts:** critical 0, high 0, medium 3, low 20, info 3. Two of the mediums are one fault, found by both reviewers.

## Fixed in 0.211.0

- **SIR-001, SIR-501 (medium):** a month posted ahead by hand and lost in a restore still sent its statements twice. The month after the restore's now waits for a person too.
- The low ones: words of the waiting statements, no false alarm about the job that waits, a failed run after Run it again is a fault again, every invoice the portal makes for its mailings counts as its own, two open invoices of one amount wait for a person, the pace of several bills in a month.

- **SIR-601 (medium, outside review):** a bank charge that several invoices come to could be settled on a single one. Now it settles by itself only when one approved, recent invoice is the only consecutive set that fits.
- **SIR-602 to SIR-605 (low, outside review):** the waiting item names its month, Dealt with stops a run that was pressed before, a difference beyond the first 200 is emailed, and the manual says where Meetings is.

An independent reader read the final code (`a47c7516b`): one low point, SIR-701.

## Left, on #808

- **SIR-002, SIR-507 (low):** a payment recorded again on the wrong home passes the daily comparison; the list after a restore still names it.
- **SIR-508 (low):** a new difference whose email was not delivered is emailed again on Monday. My items and System status show it meanwhile.
- **SIR-003 (low):** a month posted ahead by hand, a restore, and automatic posting turned on in between.
- **SIR-005 (info):** the Vendors list still shows what is missing for a mail service that is asked for nothing.
- **SIR-606 (low):** a vendor that staff name like a mail service is asked for no W-9 either; its payments keep their approvals.
- **SIR-701 (low):** a charge for invoices that do not follow each other can be settled on a single one of its amount.

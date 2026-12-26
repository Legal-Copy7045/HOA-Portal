# Review of 0.189.5 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of the go-live fixes (PR 726) and the easier owner pages (PR 732), on 0.189.4's branch. Six more rounds read the fixes and the join with 0.189.4.

**Counts, all rounds:** critical 0, high 0, medium 8, low 29, info 2, one not real. All 33 claims checked held. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **BUG-001, BUG-002 (medium):** in the owner import, a co-owner or another home listed first with the same email was recorded as the only board member, or someone already in the portal was recorded a second time. The email now stays with the person who has it, and the check stops when it can't tell which row is the importer's.
- **BUG-003 (medium):** the import could put a home on a record merged into another.
- **SIR-501, BUG-004 (medium):** choosing the file's phone for one home failed the whole import when the same owner got another home.
- **SIR-502 (medium):** clearing the first charge date left the automatic posting it had switched on.
- **SIR-601, SIR-701 (medium, found in the fixes):** a first charge date saved after the 1st of its own month posted too early, or not at all.
- **SIR-1301 (medium, found in the fixes):** a son with almost his father's name was recorded as his father on a second home.
- **EXP-001, SEC-001 (low):** someone without a login wasn't told when the import added a phone or mailing address.
- The other low points: BUG-005 to BUG-009, SIR-503 to SIR-505, SIR-507, SIR-509, SIR-602 to SIR-606, SIR-702, SIR-703, BUG-101 (an owner of two homes whose email on record differs from the file's), SIR-1101 (the same when their email waits for another board member), SIR-1102 and SIR-1201 (one point: "Invite everyone" counted an owner it didn't invite) and SIR-1202 (buyers held by closed sign-ups come back on My items) and SIR-1302 (not after they were invited).

## Left for the catch-up releases (#755)

SIR-801 (a letter two owners share, when one is then invited by email), SIR-506 (a turn swap's deadline) and SIR-508 (a configuration import doesn't say that automatic posting came on), SIR-1203 (the ARC report's older wording), all low; SEC-101 (info, the wording of two claims).

## Tried on made-up data

An import of 44 homes and 46 owner rows: two homes with one email, a couple with the importer's email and the partner first, an owner of two homes already in the portal, two people with different middle initials and one email. Every ownership, phone and mailing address was on the right record.

## Not tried

The real owner list, and a real print-and-mail service.

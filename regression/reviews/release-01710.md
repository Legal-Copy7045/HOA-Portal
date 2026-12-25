# Security review: release 0.171.0 (`9b4c760d..claude/project-thread-on6y3e`)

Release 0.171.0 brings Microsoft Clarity recordings to the account set-up pages with page titles and personal links kept out of them, a preview of an announcement's mailed letter before it is published, and a list of sent email with subjects and shortened recipients on Sends and deliveries.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.169.0 as prepared; the codebase before it was audited for that release the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-on6y3e.json`. Each part of the release also had its own two-pass review when it was built.

**Counts (first round):** critical 0, high 0, medium 4 (three faults; two reported twice), low 4, info 1. bandit is clean; pip-audit reports nothing beyond the recorded exception; gitleaks is clean.

**Limits:** what the recordings send was checked with Microsoft's published recording code on saved pages, not in a live Clarity project.

**Later rounds (the fixes, stand-in review, 2026-12-23):** round two found that the fix of BUG-001 withheld a notice from everyone once the home was sold (1 medium) and that combined and collection letters skipped the recusal check (low); both are fixed. Round three found one low and one info, left for the catch-up.

## Fixed in this release

- **BUG-001, EXP-002, SEC-001 (medium):** a document emailed or mailed from its page named no record, so a recused board member saw its subject and recipient on the new list. It now names its record, and the list checks it.
- **BUG-002, EXP-001 (medium):** the auditor could learn from a subject who wrote an unsigned vendor review. The auditor sees no subject of an email that names no record.
- **EXP-004 (low):** tapping a link to another site sent its whole address, such as a private meeting link, to Microsoft. Only the site's name is sent.
- **BUG-003 (low):** the recovery alert named no audience, so board members it was meant for could not see its subject.
- **SIR-501 and SIR-502 (low), SIR-503 (info):** the filter no longer pins later searches to a week; the note that a project went to the committee no longer counts as a request to acknowledge; replies to a cast vote's email are recognized.
- **SEC-002 (info):** the decision record says exactly what a member left out of a board notification still sees.

## Not a fault

- **EXP-003 (medium):** email and phone links in the page were reported to reach Microsoft unless tapped. The recording code sends no link address from a masked part of a page, and no personal link is in an unmasked one.

## Left for a catch-up (#523)

- **SIR-903 (info):** letters asking for an email address rebuild the owner sign-up table once per row.
- **SIR-904 (low):** a combined mailing with one letter about a viewer's own matter hides every home's row of that mailing from them.
- **SIR-905 (info, older):** the own-matter refusal before a prepared mailing is sent finds nothing after a sale.

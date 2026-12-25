# Security review: release 0.188.0 (`v0.187.0..claude/project-thread-c2h566`)

Release 0.188.0 pays an approved expense claim as a credit on the claimant's homeowner account when they ask for it, puts several items on one reimbursement request, lets the approver change a claim's expense line, and leaves nobody able to approve, credit or pay their own claim, the only board member included.

The feature had three review rounds while it was built (`stand-in/claude-project-thread-4f32zh.json`). The first release review ran on 2026-12-24 on the change against the prepared 0.186.0: two independent read-only reviewers side by side, a security pass and a line-level logic pass. The record is `stand-in/claude-project-thread-c2h566.json`.

**Counts:** critical 0, high 0, medium 2, low 7 (one point found by both). All are fixed in this release.

## Fixed in this release

- **SIR-501 (medium):** with approving claims given to one office, somebody who could decide a request could not decline an item of it: the page answered "not allowed" and what was filled in was lost.
- **SIR-502 (medium):** the form didn't say how much the receipts of all items together may be.
- **SIR-001, SIR-504 (low):** a co-owner of the credited home could sign the disbursement register that lists the credit.
- **SIR-503 (low):** the unusual-activity check read one request's credit as a credit split into parts, and its invoices as a split bill.
- **SIR-505 (low):** a credit went through under the words for an only owner after somebody joined the account. The claimant is asked again.
- **SIR-506 (low):** lists showed a partly declined request at the amount asked for.
- **SIR-507 (low):** a decision on a claim didn't open to the whole board after the waiting days.
- **SIR-508 (low):** with Expense reimbursements off, the home's ledger pointed to a page that wasn't there.

## Not reviewed

No real check, transfer or bank line paid a request (MAN-1645, MAN-1646).

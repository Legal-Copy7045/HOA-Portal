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

## Second round, on the release as rebuilt on 0.187.0 (2026-12-25)

Three security reviewers (bugs, claims, exposure) and the line-level logic pass read the rebuilt release; a fifth reviewer read the fixes.

**Counts:** critical 0, high 0, medium 0, low 8, info 2. 52 of the 53 claims held; CLM-018 (former owners are read-only) holds since the fix of SEC-001. The claims reviewer checked 21 of the claims only in part, and says so in its notes.

- **EXP-001 (low), fixed:** a bank transfer could be recorded while a printed check for the same claim could still be cashed. It is refused until the check is recorded and voided, as for a credit.
- **SEC-001 (low), fixed:** a former owner's read-only login could withdraw its own waiting claim.
- **SIR-510 (low), fixed:** a board member who credited a claim because the chosen office let it wait could not undo it, and the page didn't say who may.
- **SIR-511 (low), fixed:** whether the claimant agreed to a shared account was read from the words, which a masked copy replaces. It is a field of its own now.
- **SIR-509, SIR-512 (low), fixed:** the unusual-activity check named items that had two approvals as just under the limit, and a credit as a vendor payment.
- **BUG-001 (low), fixed:** the annual letter counted a claim paid back as a credit, and a credit taken back, among the credits given to owners.
- **EXP-002 (low), left for the owner's decision (#742):** a co-owner on the board may approve and pay the other owner's claim. Older than this release.
- **BUG-002, EXP-003 (info), left for the catch-up releases (#742).**
- **The fixes, read by a fifth reviewer:** FIX-002 (low), fixed: undoing one's own credit is only for a credit made after the chosen office let it wait. FIX-003 (info), its words fixed. FIX-001 (low) and FIX-004 (info), left for the catch-up releases (#742): the claimant of a check that was recorded only to void it reads "paid" by email, and a credit moved by a sale recorded late can count in two annual letters.
- **0.187.0's last changes, read with this release's code by a sixth reviewer:** SIR-701 (low), left for the catch-up releases (#742): a packet the portal builds by itself can attach an outdated text of minutes that were sent twice and then corrected. No one-person path reaches a person's own claim.

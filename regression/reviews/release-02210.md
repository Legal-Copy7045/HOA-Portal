# Security review: release 0.221.0 (`main...claude/project-thread-moyq2e`)

What the review of the whole portal found, second part (D-FULL-REVIEW-1228-2): a recorded sale moved or called off (D-SALE-MOVED), a sign-in email changed by its owner or, for an owner who lost the mailbox, by one board member (D-SIGNIN-EMAIL, the owner's choice of 2026-12-28), elections when the whole board stands and when the meeting moves (D-ALL-STAND, D-ELECTION-MOVES), an invoice payment undone and the rest of an invoice closed (D-PAYMENT-UNDO, D-BILL-LESS), the reserve paying operating back (D-RESERVE-REPAID), and the daily mail check under the hold (D-CANARY-HOLD). Migrations operations 0055 (one nullable column, one choice) and ledger 0096 (choices only). Two new pages, both behind sign-in and in the page list; no dependency changed. No new approval.

Each part was built in its own thread and read there by two or three independent reviewers (29 findings, 0 critical or high, all fixed but two named limits). After the join, three fresh read-only reviewers (bugs, security claims, new code and deployment) read the whole release on 2026-12-28 (UTC).

**Counts after the join:** critical 0, high 0, medium 1, low 8, info 6. The medium one and one info are fixed; the others are on the leftovers issue.

## Fixed

- **BUG-001 (medium):** when a sale was called off or moved later, a payment the buyers had made themselves for dues moved to the sellers' account with the charge. Payments on the buyers' account now stay there, as the decision says.
- **EXP-004 (info):** an unusual digit in an election form's field gave an error page instead of "not found".

## Left, on the leftovers issue (#830)

- **SEC-001, EXP-001 (low):** after the 7 days, the board member who changed an owner's sign-in email can start emailed recovery for it alone. This is the limit of the trade-off the owner approved; proposed there: hold until the owner has signed in.
- **EXP-002 (low):** a buyer of a sale called off stays a former owner of the home for the sale's day and can read what was filed that day. An ownership that ends the day it began is also how a home sold twice in one day is kept, so the two must be told apart first.
- **EXP-003 (low):** the tries for the emailed code are counted in the session only.
- **SEC-002 (low):** account and contact dates of a changed sale are written without a history row; the audit event has both days.
- **BUG-002, BUG-003, BUG-004 (low):** the buyers' open requests after a sale is called off; the buyers' automatic payments when a started sale moves later; a repaid row when the matched bill is undone.
- **SEC-003, SEC-004, SEC-005, BUG-005 (info):** nobody told when the box is unticked; who was left out when the whole board stands; "owners only" in the decision; the wording of two invoice messages.

Who can open or post each new page (also directly, as another owner, the manager or a former owner), the fresh checks, the code and notices of the email change, the escaping of typed text, logs and audit, both migrations and the nightly repayment's bounds were read closely and found sound. Of the 53 security claims, 11 were checked closely and 42 carried from the audits of 0.219.0 and 0.220.0 the same day: code this release doesn't change. Gitleaks and the linter's security rules: clean; bandit and pip-audit run in the ci stage.

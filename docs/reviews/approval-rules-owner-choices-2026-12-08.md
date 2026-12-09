# Approval rules: the owner's starting choices (2026-12-08, 11:00 ET)

The owner's answers on the private "Approval rules review" page, given in chat to the 0.86.0 coordinator. Numbering follows docs/reviews/two-person-inventory-2026-12-08.md. These are the starting values only: "This is just to start - the portal needs to be able to adjust this within the application." Every row stays adjustable on the Approval rules page (loosening guarded like lowering the security level; tightening by one person). The one fixed rule is own matters (D65), with D177 for a board of one. "(changed)" marks an answer the owner changed from the page's first proposal.

| # | Action | Starting rule |
|---|---|---|
| 1 | Assisted MFA reset (lost every factor) | One board member |
| 2 | Shorten an account recovery's wait | One board member |
| 3 | Confirm a passkey or app added from a phone-code session (privileged roles only) | One board member who did not start it (changed) |
| 4 | Emergency suspension of a board or staff login | Keep as today |
| 5 | Lift a board or staff suspension | Keep as today |
| 6 | Remove a login for good | One board member + 7-day notice |
| 7 | Grant the sysadmin role | Keep as today |
| 8 | Seat a board member outside an election | Keep as today |
| 9 | Merge a person record that has a login or history (and undo it) | One board member |
| 10 | Owner or account change request (deed or contacts) | Keep as today |
| 11 | Change the board permissions matrix | Keep as today (changed) |
| 12 | SimpleFIN or other bank-connection key change (set or clear) | One board member (changed) |
| 13 | Change Stripe keys already in use | One board member (changed) |
| 14 | Move a pinned payment account or bank login | One board member (changed) |
| 15 | Email (SMTP2Go/SMTP), AI (Gemini key and model), e-sign seal, paper-mail services (PostGrid, DocuPost, Click2Mail), SMS, Twilio Verify, off-site backup, R2 file store, Livepatch token, test-box keys, inbox (after its first connection) | One board member (changed) |
| 16 | Server-secret tasks: rotate Django secret, DB passwords, KEK; replace the tunnel token; bring back an old secret key; make or restore a recovery kit; send a masked copy to test; detach Ubuntu Pro; remove local copies of files | One board member (changed) |
| 17 | Keep fewer backups than the defaults (7/4/12) | One board member + 7-day notice |
| 18 | Lower the security level | One board member + 7-day notice |
| 19 | Lengthen the confirm window past the level's preset | One board member |
| 20 | Loosen a control threshold (approval limits, check signatures, ARC votes, anomaly settings...) | Keep as today |
| 21 | Dispose of records past retention | Keep as today |
| 22 | Dispose of a vendor W-9 or document past retention | Keep as today |
| 23 | Approve a vendor invoice | Keep as today |
| 24 | Approve a contract | Keep as today |
| 25 | Approve a work-order estimate | Keep as today |
| 26 | Approve a disbursement (owner refund or surplus distribution) | Keep as today |
| 27 | Write, void or clear a disbursement check | Keep as today |
| 28 | Approve an expense reimbursement | Keep as today |
| 29 | Approve a capital project | One board member who did not start it |
| 30 | Approve a capital-project change order | One board member who did not start it |
| 31 | Accept an insurance settlement | One board member who did not start it |
| 32 | Two signatures on a check | Keep as today |
| 33 | Board review of a large autopay charge | Keep as today |
| 34 | Close an explained Stripe difference | Keep as today |
| 35 | Activate a vendor (onboarding) | Keep as today |
| 36 | Reopen a closed month | One board member + 24 h notice |
| 37 | Month-end close: explain a money difference | Keep as today |
| 38 | Change the official reporting basis (next fiscal year only) | One board member + 7-day notice |
| 39 | Start the books where the historic import ends | One board member |
| 40 | Opening-balance correction (after the lock) | One board member + 24 h notice |
| 41 | Adjusting journal entry, and its reversal | Keep as today |
| 42 | Charge an association cost to an owner (charge-back) | Keep as today |
| 43 | Loan between funds | One board member + 24 h notice |
| 44 | Buy an investment | Keep as today |
| 45 | Write off bad debt | Keep as today |
| 46 | Manager's charge reversal or credit | Keep as today |
| 47 | Payment plan | Keep as today |
| 48 | Capital-contribution exemption on a sale | Keep as today |
| 49 | Petty cash count | Keep as today |
| 50 | Approve an owner communication (meeting, budget, special assessment notice, announcement; email and paper together) | Keep as today |
| 51 | Purge stored original emails | Keep as today |
| 52 | Turn off Anonymous mode on a thread | Keep as today |
| 53 | Save an emailed address for a person (legacy proposals only) | One board member |
| 54 | Committee sender-name proposal | Keep as today |
| 55 | Close an owner's agenda topic with a reply | One board member |
| 56 | Annual Board Letter interim approval | Keep as today |
| 57 | Settle a disputed phone vote | Keep as today |

Consequences for 0.87.0: CLAUDE.md's Security bullet (D93, D135, D148 two-person key rules) and docs/claude/security.md change to "per the Approval rules page, starting values here"; every "one board member" row still needs a fresh second factor and is audited and shown to the board; own matters stay refused (D65).

## Addendum (owner 2026-12-09, D193)

Beyond the 57 numbered rows above: **Reset someone's two-step sign-in after you changed their email or contact details** (`accounts.mfa_reset_contact`), starting at **one board member** at every security level, High included ("Put it in the rules matrix. Start with accepting the risk."), with the window "Counts a change made in the last (days)" at 7. The board can tighten it to a different board member, or lengthen the window, on Approval rules.

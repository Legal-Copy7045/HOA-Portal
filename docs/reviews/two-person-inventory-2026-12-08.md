# Two-person rules: complete inventory (origin/main, read 2026-12-08)

Sources: `core/security_level.py` (presets, `ALWAYS_TWO`), `core/setup_mode.py` (`may_act_alone`, `record_alone`), `core/delayed.py`, `core/board_matrix.py` (`LOCKED`, `SHARED_SECOND`), `core/policy.py`, and every caller of `setup_mode.may_act_alone` / `delayed.propose`, plus a broad grep. Paths are on `origin/main`; line numbers are main's.

Key to columns
- **Level**: does the rule change with the security level (High / Medium / Low)?
- **Floor**: listed in `ALWAYS_TWO` (code, never relaxed by the level).
- **Setup mode**: D112. "Alone" means one board member with a fresh second factor completes it, recorded as `SoloApproval` / "approved alone". "No" means the code has no setup-mode path, so it still needs two people.
- "Fresh" means a fresh passkey or authenticator check, enforced in the service (D168).
- Own-matter refusals (D65, `core/conflicts.py`) apply almost everywhere and are not repeated in each row.

Common mechanisms
- `core/delayed.py:312-339` `agree()`: the proposer can never agree (line 322) unless they are alone in setup mode. Kinds with `agree_needs_fresh` also need a fresh check from the agreeing member. Any board member may cancel until the action takes effect.
- `core/board_matrix.py:83-129` (D170): second-person permissions are locked open (`LOCKED`). Shared first and second approvals (`SHARED_SECOND`) let the second approval come from any board member, so narrowing the matrix never leaves a two-person step with nobody to approve it.

## Accounts and sign-in

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Assisted MFA reset (lost every factor) | Board member A starts it and records how identity was checked. A different board member B approves. Both fresh. B is never the person being reset. A one-time code is then handed over out of band. | No | Yes | Alone (A may approve their own) | D5, D111 | One insider (or a social engineer) taking over someone's login by enrolling their own device | `accounts/mfa_reset.py:76-82, 110-131` |
| Shorten an account recovery's wait | Board member A proposes, with how they checked ID. A different board member B approves or declines. Both fresh. Neither may act on their own account or household. The wait is cut to 1-24 h, never to zero. | No | Yes ("board-accelerated recovery") | **No setup-mode path** (still needs two) | D58, D104 | Someone who controls the owner's mailbox skipping the 48 h+ wait in which the real owner can cancel | `accounts/recovery_shorten.py:181-191, 267-290` |
| Confirm a passkey or app added from a phone-code session (privileged roles only) | The person adds it. It waits 24 h, then a second board member confirms it (fresh, never the person, own-matter recusal) before it lifts the elevation guard. | No | No | **No setup-mode path** | D164 addendum, BUG-001 | A SIM swap turned into a strong factor that unlocks board or staff powers | `accounts/new_methods.py:289-307`; locked open in `core/board_matrix.py:93` |
| Emergency suspension of a board or staff login | One board member or the sysadmin suspends at once (fresh). It lifts by itself after 24 h unless a second board member confirms it (fresh; not the suspender or the suspended person). Refused if it would leave no other board member able to confirm or lift it. | No | Yes | Alone (the suspender confirms) | D-SUSPEND | One person locking out a board member or staff indefinitely | `accounts/suspension.py:81, 517-554, 593-612` |
| Lift a board or staff suspension | Any board member (fresh). At **High**, never the one who suspended or confirmed it. A carried-over suspension with an unknown suspender needs two lifters at High. | **High only** | No | Alone | D-SUSPEND, BUG-004 | The suspender quietly reversing their own emergency action | `accounts/suspension.py:664-702, 705-725` |
| Remove a login for good | Board member A proposes, with a reason. A different board member B approves. Both fresh. Lapses after 7 days. Refused if fewer than two board approvers would be left. | No | Yes | Alone | D-SUSPEND | One board member permanently cutting someone out | `accounts/suspension.py:782-791, 830-864` |

## People and roles

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Grant the sysadmin role | Board member A nominates (fresh). A different board member B approves (fresh). Neither may be the nominee. 7-day expiry, board emailed. Revoking takes one board member. | No | Yes | Alone | D4, D111 | One board member giving someone (or themselves) server and key powers | `community/services.py:2162-2216` |
| Seat a board member outside an election | Board member A proposes (fresh). A different board member B approves (fresh). Never a self-grant. Exempt: the first two seats ever (start-up), and an election certified while fewer than two seats are active. Always on outside the POC; on the POC an environment flag can turn it off. | No | Yes | Alone | D21, D66, D111 | One board member creating a second board login or packing the board | `community/services.py:1695-1698, 3249-3264, 3325-3358`; `core/settings/production.py:95-102` |
| Merge a person record that has a login or history (and undo it) | Board member A proposes. A different board member B approves. Both fresh. A record with no login and no history merges at once by one board member. | No | Yes | Alone | D-MERGE | Hijacking a person's identity, homes or roles by merging records | `community/merges.py:944-981` |
| Owner or account change request (deed or contacts) | Requested by an owner or a board member. Decided by a board member other than the requester, and never the person being added or removed. | No | No | **No setup-mode path** | D41, D65 | A board member changing their own home's ownership or contacts | `community/services.py:3084-3115` |
| Change the board permissions matrix | Board member A proposes (fresh). A different board member B agrees (fresh). Takes effect at once. Saving is refused if any action would be left to fewer than two board members with MFA. | No | No | Alone | D170 | One officer narrowing powers to lock others out | `core/board_matrix.py:490-520` + `core/delayed.py:322-328` |

## Keys, server and data

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| SimpleFIN or other bank-connection key change (set or clear) | The sysadmin saves it. A board member other than the requester approves within 48 h. | No | Yes | Alone (no 72 h for a pin move, see below) | D93, D148 | A changed bank login silently redirecting the bank feed | `core/credentials.py:2071-2123, 2433-2480` |
| Change Stripe keys already in use | The sysadmin saves it. One other board member confirms within 48 h, ticking "confirmed in person", with a fresh check. The first keys and switching live payments on are one sysadmin's, the board told. | No | Yes | Alone. Also alone outside setup mode if no other board member has MFA (`sole`). | D135 | Payments redirected to another Stripe account | `core/credentials.py:1815-1836, 2101-2102, 2428-2488` |
| Move a pinned payment account or bank login | The sysadmin requests it. **Two** board members (not the requester) approve within 7 days, and it takes effect no sooner than 72 h after the request. | No | Yes | Approvals waived, **72 h wait kept** | D93, D135, D148 | Moving the association's money destination to another account | `core/credentials.py:69-71, 1257-1276, 2095-2100` |
| Email (SMTP2Go/SMTP), AI (Gemini key and model), e-sign seal, paper-mail services (PostGrid, DocuPost, Click2Mail), SMS, Twilio Verify, off-site backup, R2 file store, Livepatch token, test-box keys, inbox (after its first connection) | The sysadmin saves it. **High**: a board member other than the requester approves within 48 h. **Medium/Low**: takes effect after a 24 h notice that any board member may refuse. Exempt: while no other board member has MFA (`needs_board`), and the inbox's first connection (one sysadmin, passing test, fresh). | **Yes** | No | Alone | D93, D111, D171 | A key swap that sends the association's mail or data through someone else's account | `core/credentials.py:2071-2123`; `core/security_level.py:272` |
| Server-secret tasks: rotate Django secret, DB passwords, KEK; replace the tunnel token; bring back an old secret key; make or restore a recovery kit; send a masked copy to test; detach Ubuntu Pro; **remove local copies of files** | The sysadmin requests it (fresh, typed confirmation). A board member who did not ask approves within 48 h (fresh). Alone if no other board member has MFA. | No | No | Alone | D136 (D93 rule) | One sysadmin making irreversible or secret-exposing server changes | `core/guarded_tasks.py:33-246` (`approval=`); `core/browser_ops.py:174-210, 314-360` |
| Keep fewer backups than the defaults (7/4/12) | The sysadmin saves it (fresh). A different board member agrees (fresh). Then a 48 h notice that any board member may cancel. Hard floor 7/4/3, also enforced on the host. | No | Yes | Alone, at once | D118 | Quiet deletion of the history needed to recover from tampering | `core/backup_schedule.py:51, 203-251, 298-306` |
| Lower the security level | Board member A proposes (fresh). A different board member B agrees (fresh). Then a 7-day notice that any board member may cancel. Raising it is one person, at once. | (it *is* the level) | Yes | Alone, at once | D111 | One person switching off the other controls | `core/security_level.py:325-380` + `core/delayed.py:322-328` |
| Lengthen the confirm window past the level's preset | Same as lowering: fresh checks, a second board member, then a 7-day notice. | No | No (same path) | Alone | D168 addendum | Weakening the fresh-check defence | `core/security_level.py:414-440` |
| Loosen a control threshold (approval limits, check signatures, ARC votes, anomaly settings...) | Board member proposes (fresh). **High**: a second board member agrees (fresh), then it applies at once. **Medium/Low**: a 24 h notice that any board member may cancel. Tightening is one person. | **Yes** | No | Alone | D111, D168 addendum | Raising a limit to slip one payment past the two-person rule | `core/rule_guard.py:37-60, 247-277` |
| Dispose of records past retention | Board member A proposes (fresh). **High**: a different board member B confirms (fresh). **Medium/Low**: takes effect after a 7-day notice (any board member may cancel), or sooner if another board member confirms. Never under a legal hold. | **Yes** | No | Alone | D72, D109, D111 | Destroying records someone may need as evidence | `documents/retention.py:449-491`; `core/security_level.py:261` |
| Dispose of a vendor W-9 or document past retention | Same as records: High two; Medium/Low one plus a 7-day notice. Both steps fresh. | **Yes** | No | Alone | D79, D111 | Destroying tax evidence | `operations/vendor_onboarding.py:1840-1865, 1917-1941` |

## Money: payments and disbursements

Thresholds (presets; the board may record its own value):

| Rule | High | Medium | Low |
|---|---|---|---|
| `invoice.dual_approval_cents` (also contracts) | $500 | $2,500 | $5,000 |
| `disbursement.second_approval_cents` (also operating investments) | $500 | $1,000 | $2,500 |
| `reimbursement.second_approval_cents` | $500 | $1,000 | $2,500 |
| `capital.` / `insurance.second_approval_cents` | $5,000 | $10,000 | $25,000 |
| `payments.autopay_review_cents` | $500 | $1,000 | $2,500 |
| `checks.two_signatures_cents` | no preset; empty by default | | |

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Approve a vendor invoice | Entered by a board member or the manager. Approved by board members who did not enter it: one below the threshold, two different ones at or above it. Pre-approved under an active contract within its cap. | **Yes** (threshold) | No | Alone | D150, D170 | One person entering and paying a fake or inflated bill | `operations/services.py:283-290, 375-378, 727-765` |
| Approve a contract | Same rule on the contract's cap: two different board members, neither the entrant, at or above the threshold. | **Yes** | No | Alone | review SEC-002 | A contract that then pre-approves every invoice under it | `operations/services.py:1374-1393, 1443-1470` |
| Approve a work-order estimate | One board member who did not enter it. Never one named in the vendor's conflict disclosure. | No | No | Alone | D150 | Authorizing work one entered oneself | `operations/spending.py:277-320` |
| Approve a disbursement (owner refund or surplus distribution) | Proposed by a board member or the manager. A different board member approves; two at or above the threshold. A surplus approved by a recipient needs two. Nobody approves a refund to an account they are or were on. | **Yes** | Yes (when it benefits a board member's home, via D66) | Alone | D52, D66, D67 | Paying money out to oneself or a friend | `ledger/disbursements.py:380-386, 466-497, 508, 845-883` |
| Write, void or clear a disbursement check | Nobody handles a check paying an account they are or were on. A check paying a board member's account is handled by another board member, never the manager. | No | Yes (D66) | No (own matter) | D66 | Self-dealing on payouts | `ledger/disbursements.py:287-307` |
| Approve an expense reimbursement | A board member other than the claimant (and the submitter), never the manager. Two at or above the threshold. The claimant never approves or pays their own claim, even in setup mode. A board member's claim is paid by another board member. | **Yes** | Yes (board member's own) | Alone (the submitter, never the claimant) | D66, D77 | Paying oneself for fake or inflated expenses | `operations/reimbursements.py:68-70, 276-335, 355-358` |
| Approve a capital project | Two different board members at or above the threshold, otherwise one. The proposer is **not** excluded. | **Yes** | No | Alone | D83 | A large commitment of reserve money by one person | `operations/capital_projects.py:115-117, 377-412` |
| Approve a capital-project change order | A board member other than the proposer; two at or above the threshold. | **Yes** | No | Alone | D83 | Growing a budget one approved oneself | `operations/capital_projects.py:520-547` |
| Accept an insurance settlement | Two different board members at or above the threshold, otherwise one. No proposer exclusion. | **Yes** | No | Alone | D85 | Accepting a low or collusive settlement alone | `operations/insurance_claims.py:344-347, 378-410` |
| Two signatures on a check | When the rule is set, a check at or above it is recorded as issued only with two different current signers from the bank signers register. Nobody signs a check that pays them. | Rule (no preset; loosening is guarded) | No | n/a | 0.55.0 | One signer writing large checks | `ledger/signers.py:346-379` |
| Board review of a large autopay charge | The owner sets up autopay. A charge above the threshold is held until a board member approves it. Never someone who pays for that home. | **Yes** | No | n/a | D47 | A wrong or excessive automatic charge to an owner's bank | `payments/autopay_review.py:1-23, 219-231`; `payments/autopay.py:908` |
| Close an explained Stripe difference | A board member or the manager proposes. A different board member confirms; the manager never does. | No | Yes | Alone (auto-confirmed at proposal) | D-STRIPE-CLOSE | Hiding a missing or diverted payment | `payments/differences.py:411, 458-473` |
| Activate a vendor (onboarding) | **High**: two board members. **Medium/Low**: one board member. Never the one who sent the onboarding link, and never anyone named in the conflict disclosure. | **Yes** | No | Alone | D79, D111 | A fake vendor set up and paid by one person | `operations/vendor_onboarding.py:1358-1446`; `core/security_level.py:250` |

## Books

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Reopen a closed month | Board member A asks. A different board member B decides. | No | Yes | Alone | D70, D111 | Rewriting closed books | `ledger/books/periods.py:273-302` |
| Month-end close: explain a money difference | **High**: a board member's money note needs a different board member's agreement. **Medium/Low**: the closer's own note is enough. A manager's note always needs a board member's agreement. | **Yes** | No | Alone | D70, D111 | Explaining away missing money alone | `ledger/books/close.py:219-249, 267-290`; `core/security_level.py:267` |
| Change the official reporting basis (next fiscal year only) | Board member A proposes. A different board member B agrees. | No | Yes | Alone (at proposal) | D138 | Switching basis to flatter the statements | `ledger/books/basis.py:161-205, 212-223` |
| Start the books where the historic import ends | Board member A asks. A different board member B confirms. **No fresh check in code**, though the `policy.py` comment says there is one. | No | Yes | Alone | owner 2026-11-29, D123 | Bypassing the opening-balance lock | `ledger/books/start_history.py:424-437` |
| Opening-balance correction (after the lock) | A board member records it. A different board member agrees. | No | No | **No setup-mode path** | D123 | Changing opening balances alone | `ledger/books/opening.py:244-248` |
| Adjusting journal entry, and its reversal | Entered by a board member or the manager. A different board member approves; never the entrant or the manager. | No | Yes | Alone (auto-approved at entry) | 0.54.0 | Posting arbitrary entries alone | `ledger/books/adjustments.py:316, 463-467` |
| Charge an association cost to an owner (charge-back) | Board member A proposes under a cited rule. A different board member B approves. Never on one's own home. | No | Yes | Alone (at proposal) | 0.54.0 | One board member billing an owner they dislike | `ledger/chargebacks.py:125, 223-229` |
| Loan between funds | Board member A proposes under a resolution. A different board member B approves. | No | Yes | Alone (at proposal) | 0.55.0 | Draining the reserve into operating alone | `ledger/interfund.py:286, 350-358` |
| Buy an investment | **Reserve money**: always a board member other than the recorder. **Operating money**: the same at or above the disbursement threshold; below it, the recorder's entry stands. | Operating: **Yes**; Reserve: No | Yes (reserve) | Alone | D111, 0.54.0 | Moving reserve money alone | `ledger/investments.py:180-188, 562-592` |
| Write off bad debt | Proposed by a board member or the manager. A board member other than the proposer approves. Never on one's own home or account. | No | No | Alone | 0.55.0 | Forgiving a friend's debt | `ledger/writeoffs.py:492-519` |
| Manager's charge reversal or credit | The manager proposes. A board member approves. Board members still reverse or credit **alone** (not a floor). The manager reverses alone a same-day own entry. | No | No | Alone | D146 + addendum B | The manager forgiving charges | `ledger/charge_reversals.py:1-36, 262-289` |
| Payment plan | Prepared by a board member or the manager. A board member other than the preparer approves. | No | No | Alone | D76 | Lenient terms for oneself or a friend | `ledger/payment_plans.py:334-352` |
| Capital-contribution exemption on a sale | A board member other than the one who recorded the transfer decides. Never a party to the sale. | No | No | Alone | 0.55.0 | Waiving a fee for a friend's sale | `ledger/capital_contribution.py:345-370` |
| Petty cash count | Someone other than the custodian counts the box. | No | No | No | 0.55.0 | The custodian hiding a shortfall | `ledger/petty_cash.py:344-353` |

## Records and documents

Records disposal and W-9 disposal are listed under Keys, server and data. Other notes:
- Releasing a legal hold takes one board member (`documents/retention.py:387-400`).
- The Annual Board Letter is under Governance admin.

## Communications

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Approve an owner communication (meeting notice, budget notice, special assessment notice, announcement; email and paper together) | Drafted by a board member or the manager. **High**: two board members, never the drafter. **Medium/Low**: one board member, never the drafter. Routine monthly statements need none. | **Yes** | No | Alone | owner 2026-12-07, D111 | A legally binding notice going out with one person's wording | `comms/owner_comms.py:471-545`; `core/security_level.py:254` |
| Purge stored original emails | A board member (fresh). **High**: a second board member agrees (fresh); lapses after 7 days. | **Yes** | No | Alone | D111, 0.70.0 | Destroying inbound evidence alone | `comms/inbox_receive.py:803-838, 919-926` |
| Turn off Anonymous mode on a thread | One board member at Medium/Low. **High**: a second board member agrees; lapses after 7 days. Turning it on is one person. | **Yes** | No | Alone | D-MULTI-REPLY | Unmasking homeowners alone | `comms/thread_anonymity.py:123-157` |
| Save an emailed address for a person (legacy proposals only) | Proposals made before 0.71.0 still need a second board member (fresh). The current path is one board member or the manager with a fresh check. | No | No | Alone | D-INBOX-ADDRESS | Linking an attacker's address to a person | `comms/inbox_ui.py:465-499, 1372-1375` |

## Vendors and operations

Vendor activation, invoices, contracts, work-order estimates, capital projects and insurance are in the money section above.

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Committee sender-name proposal | A committee member proposes. A board member who is not the proposer decides. | No | No | No | 0.72.0 | Self-approved impersonating sender names | `governance/committee_settings.py:266-273` |

## Governance admin

| Action | Who does it today | Level? | Floor? | Setup mode | Decision | Protects against | Enforced at |
|---|---|---|---|---|---|---|---|
| Close an owner's agenda topic with a reply | Board member A proposes the reply. A second board member B agrees before the owner gets it. | No | No | **No setup-mode path** | D124 | One board member brushing off an owner | `governance/agenda.py:752-761` |
| Annual Board Letter interim approval | A board member sends it for approval. A board member other than the sender approves; the approval is bound to the text's hash. The signer then signs with a fresh check. | No | No | **No setup-mode path** | D128 | One person publishing the board's letter | `governance/presidents_letter.py:610-628` |
| Settle a disputed phone vote | A board member other than the disputing member records how it was settled. | No | No | No | D-LIVE | The disputer settling their own dispute | `governance/live_meeting.py:890-903` |

## Group decisions (not authentication)

- **ARC request decision**: takes effect when `arc.approvals_required` committee members (default 2, minimum 1; lowering it is guarded) record the same outcome. Nobody counts on their own request. `arc/services.py:1557-1562`, `community/rules.py:313-321`.
- **ARC appeal**: `arc.appeal_approvals_required` board members (default 2) who took no part in the original decision and are not recused. Otherwise it goes to a meeting. `community/rules.py:325-333`, `arc/services.py:1642`.
- **Board decision without a meeting** ("Send for board approval"): rule `board.action_without_meeting`, unanimous unless the Bylaws allow a majority (`governance/agenda.py`, D124).
- **Owners' votes**: special assessment vote (Declaration 8.6, above `special_assessment.vote_required_cents`), elections, quorum and turnout. These are owner governance, excluded here.
- **Election certification and steps**: a candidate is recused and another board member acts (`governance/elections.py:71-78`). This is an own-matter rule, not a two-person rule.

## Inconsistencies noticed

1. **Recovery shortening has no setup-mode path.** `ALWAYS_TWO` says "in initial setup mode one board member ... completes them", but `accounts/recovery_shorten.py` never calls `setup_mode`. The same is true of new-method confirmation, opening-balance corrections, agenda replies, the Board Letter and account change requests. In a one-board-member setup these simply cannot be completed. Other paths at the same strictness (MFA reset, sysadmin, seats) do allow one person alone.
2. **Stripe and SimpleFIN are handled differently with no second board member.** A Stripe key change completes alone outside setup mode when no other board member has MFA (`core/credentials.py:1821-1829`, the `sole` path). A SimpleFIN change in the same situation waits forever. Both are listed together as always-two floors.
3. **The approval rule for keys covers more services than documented.** The level preset and CLAUDE.md speak of "email, AI and seal". In code, every non-pinned `approval=True` service follows that rule: PostGrid, DocuPost, Click2Mail, SMS, Twilio Verify, off-site backup, R2, Livepatch and the test box. The test-box comment ("a board member who did not make the change approves it", `credentials.py:674`) is only true at High.
4. **Start-history comment and code disagree.** The comment in `core/policy.py:468-471` says "each with a fresh second factor", but `ledger/books/start_history.py` has no fresh check and the D168 fresh registry does not list it. Other always-two floors in the books (reopen, basis, interfund, charge-back, journal, investments) have no fresh check either. Account-side floors (MFA reset, sysadmin, seats, merges, removal) do.
5. **Charge reversals and credits are not a floor.** The manager's reversal is two-person, but a board member reverses or credits any owner charge alone. Meanwhile write-offs, charge-backs and payment plans are always two. Forgiving debt by reversal is the looser path.
6. **Capital projects and insurance settlements do not exclude the proposer.** Below the threshold, the board member who created the project can approve it alone. Invoices, contracts, disbursements and reimbursements all exclude the entrant or proposer.
7. **Restoring from a backup is one sysadmin.** It can roll back the audit log and keys (D98, EXP-004 still open). Rotating a secret or removing local file copies needs a board approver.
8. **Wizard skip text is wrong.** `community/setup.py:681` says skipping leaves "Reimbursements need no second approval". In fact the security-level preset still applies ($1,000 at Medium, via `community/rules.py:2043-2049`).
9. **Releasing a legal hold is one board member** (`documents/retention.py:387`). Disposal behind it needs two people or a notice.
10. **Vendor activation at Medium/Low is still two people in practice.** The link sender is always excluded, but the level table reads "1 board" without saying so.
11. **Fresh checks are uneven.** Delayed kinds without `agree_needs_fresh` (records disposal, W-9 disposal, thread anonymity) rely on the service's own check. Retention and W-9 do check; thread anonymity's agreement has no fresh check.

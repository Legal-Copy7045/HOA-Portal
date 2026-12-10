# Finance: the association's money

For the treasurer, the board and the manager. Finance pages are in Board Mode → **Finance**. The **Finance overview** comes first: one card per finance component with its status, its own waiting count and a link, grouped Money in / Money out / Books / Planning / Year end and tax, with the fund balances on top (D89). Pages without their own menu entry open from it.

**How much money we have** (0.55, D147). Every page that states the association's money (the Finance overview, the owners' Budget and money page, Finance insights, the reserve plan, the reserve minimum, the dashboard, Accounting, meeting packets, resale certificates and the cash-flow forecast) shows the same figure and names where it comes from in small text under it: **From the books, end of October 2026 (closed)** once a month is closed, **From the books, <date> (no month closed yet)** before that, and **Typed, before the books started** while the books have not started (the opening cash typed on Accounting and the reserve balance typed on the reserve plan). Percent funded appears twice and says which: **today** (today's reserve against the adopted plan's target) and **at adoption** (the plan's own figure when the board adopted it).

**Meeting packets and resale certificates** (0.55). Both variants of the meeting packet end with the last closed month's financial statements (balance sheet, income and expenses against the budget; totals only). The resale certificate states the reserve from the books, the capital expenditures from approved capital projects and the reserve plan for this and the next two fiscal years, attaches the balance sheet, the income statement and this fiscal year's adopted budget, and covers every item of 68 Pa.C.S. § 5407 (government code notices and leaseholds are typed on Letters and certificates; blank means "None"). Confirm it with counsel before relying on it.

**The resale certificate** (0.89.0). The certificate answers every item of 68 Pa.C.S. § 5407(a), 1 to 17 in the statute's order, then lists the **accompanying documents** (the Declaration other than the plats and plans, the Bylaws and the Rules and Regulations, each "as amended through" its newest date), any **special assessments** for the home in full as additional information, and a **notice to the purchaser**. It is printed at the normal body size over as many pages as it needs, with "Page x of n" in the footer; each item and the signature lines are kept together on one page. It shows the date the certificate was requested. Item 2 states the surplus fund credits (§ 5313) the board allocated to the home and that are not yet used, or "None"; any other credit on the account appears on the account statement as "Account credit (not a surplus fund credit)". Item 4 has a line for each of the three fiscal years. Item 10 lists alterations and improvements (open notices for unapproved changes or structures); other open notices appear as additional information. The community-wide answers (voting, termination, master association, time-share estates, the declarant's merger right, governmental violations and hazardous conditions on the common areas, and the officers' Bylaws authority and the management agreement's date) are governing rules with a citation, on the setup wizard's **Records, resale and board offices** step; nothing is filled in for you. On each request, answer **Item 11 for this home**. Until everything is answered, a policy is in force under **Renewals** (or the board has recorded that the Association maintains no insurance for the benefit of owners), a reserve figure is known and the three documents are listed (as PDFs) under **Governing documents** with their **amended through** date and **recording reference** (set on each document's page in the library), the request page lists what is missing and **Issue** is refused. The attachments are the portal's own documents with the letterhead: **A** the selling owners' account statement as of the certificate's date (the same statement an owner downloads), **B** the last closed month's balance sheet and income and expense statement, or the cash position by fund when no month is closed (so titled), **C** the operating budget when one is adopted, **D** the insurance in force and **E** the three documents' own pages. The certificate and its attachments name the association by its legal name; other letters head the page with the first line of the letterhead (the settings page says so when they differ). Item 5 says where the reserve figure comes from in plain words, for example "per the books as of Dec 9, 2026; no month has been closed yet". Counsel confirms the wording against the official text before the association relies on it.

**Whose account, and what it shows** (0.89.0 review). A request is tied to the selling owners' account when it is made: every figure and the account statement come from that account, even if the sale is recorded before the certificate is issued; once the home has changed hands, Issue is refused and the new owner asks for their own certificate. The attached account statement is the owner statement in its **resale-certificate mode**: the open charges and the balance as of the certificate's date, without the account number or the payment history. Items 1, 3, 5, 8 and 12 (restraints, other fees, designated reserves, judgments and suits, leaseholds) are typed on Letters and certificates and need an answer: type "None" when there is nothing to state. Item 2 states the common expense and special assessments currently due; any other amount due (a fee, a fine, interest) is listed beside it as additional information. A governing document or amendment that has not passed the virus scan is never attached (the draft marks it, and Issue is refused); amendments are listed and attached after the three base documents in date order.

**Issuing signs the certificate** (0.89.0, D192). Whoever issues it signs it: the signature block names you, your office or role ("Treasurer, ..." or "Community manager, ...") and your authority (your office and the date you were elected under the Bylaws provision you recorded, or the management agreement's date). There is no separate signing step. With a document seal set up (Keys and connections) the file is sealed, and anyone can check a copy under **Verify a signed document**; without one it is issued unsealed, and a line for an ink signature is printed instead. The seller never issues the certificate for their own home.

**Bank balance tiles** (0.53.0). Under the fund balances, one read-only tile per bank account in the books (name and last four digits, its fund):

- the bank's newest balance, with where it came from ("In the bank: ..." from the SimpleFIN feed or the closing balance of the newest imported statement) and its date; without one, "No balance from the bank yet" with **Connect the bank feed** or **Import a statement**;
- **In the books today**: the books' balance of that account;
- when the two differ on the bank figure's date, **Differs from the books by $X: reconcile** (it opens the reconciliation); when they agree apart from money in transit, "Agrees with the books, with $X in transit";
- a total tile, **In the bank, all accounts**, split by fund, saying how many accounts have no bank balance yet.

Who can do what, in general:

- **Board, manager and auditor** read the finance pages (`finance.view`).
- **The manager** enters, prepares, codes and proposes. The manager never approves.
- **The board** approves, decides, closes and reverses.
- **Owners** see only their own account and the association's totals.

Rules that apply everywhere: money is integer cents; financial records are append-only (a correction is a reversing entry); nobody takes a step on a payment to an account they are or were ever on the deed of, and a check to a board member's account is handled only by another board member, never the manager (D65, D66); two-person amounts follow the security level (D111).

## Accounting setup

**Where:** Finance → **Accounting** → Setup (the opening date and the accounts owner charges post to; also linked from the wizard's Books and close step as "Accounts for owner charges"). Board and manager (`accounting.manage`).

1. **Opening date**: the books start the next day. Locked once a month is closed or an account has a bank line.
2. **Accounts for owner charges**: which chart accounts each type of owner charge posts to. A new install posts other owner charges to **4910 Other owner charges**, apart from the books' 4900 Other income category; a setup saved before keeps 4900. Every save stores each choice by name, so a later change of the standard never moves it.

## Chart of accounts

- **Chart of accounts**: Finance → Accounting → **Chart of accounts** (`budget.manage`, board). Every account the books post to; mark which expense accounts invoices and budget lines can use. The same list the budget uses (D115).
- **Bank categories and rules**: Finance overview → Bank categories and rules. The categories bank lines are coded to (each with **Edit**: name, chart account, type, fund, whether it is income from owners as members for Form 1120-H, and **In use**; board, `books.setup`), and the board's **coding rules** (for example "INTEREST" → Interest income, "SERVICE CHARGE" → Bank fees, "TRANSFER TO SAVINGS" → Transfer between the association's accounts). Rules run after every import or sync and before each close; after `books.rule_suggest_after` (3) lines coded the same way by hand, the portal suggests a rule. The manager codes; the board makes rules.

## Bank accounts and funds

**Where:** Finance overview → **Bank accounts and funds** (board, `books.setup`). Feature: Books and month-end close (on).

For every bank account: its **fund** (operating or reserve), its chart account and its **opening balance** on the books' start date, with the statement as evidence. Check the **primary operating account**: it holds unmatched deposits, payouts, vendor payments and checks.

Opening balances are locked once the account has a bank line or a month is closed. Afterwards only an **opening correction**: a journal entry in an open month against 3000, with a reason, agreed by a different board member (D123).

## Bank feeds and statement imports

**Where:** Finance overview → **Bank feed**. Feature: Bank feed (off by default).

- **Bank connections** (after the sysadmin added a connection with its key and a board member approved it, [sysadmin-setup.md](sysadmin-setup.md#54-add-a-bank-connection-d123-d146)): several at once, for example two SimpleFIN Bridge logins and a Stripe financial account. **Bank connections** (board, asks for your sign-in again) → for each connection, Read the account list → link each account by name and last four digits to an association bank account. Each association account has one source: one connection's account, or statement files only. Syncs once overnight; **Sync now** (board or manager) reads that account's connection; SimpleFIN allows at most 4 requests a day per connection; each covers at most 90 days. **Stop feed** (board) turns the account back into a statement-file account.
- **Stripe financial account** (a connection of that type): read only, the portal never moves money with it. Its accounts are listed with their balance, the last four digits of the account number and Stripe's deposit-insurance eligibility as a note; posted transactions arrive as bank lines (money in positive), each once by Stripe's own id; pending ones wait until Stripe posts them. Put a linked account in the books with its fund on Bank accounts and funds; matching, reconciliation, the bank tiles and the month close work as for any bank account.
- **Import a statement** (board or manager): CSV, Excel (.xlsx), OFX, QFX, or a PDF (sent to Gemini to read, the page says so). Choose the account and period. A CSV or Excel file asks once which column is which (remembered). Nothing is stored until you check the preview: lines per month with totals, duplicates unchecked, warnings to confirm (outside the period, overlap, the same month twice, dates that read two ways). A PDF must add up (opening + lines = closing) or you record the missing lines. Lines in a closed month are refused. The file is kept as evidence.
- **Reverse this import** (board, with a reason; the manager can only request it, which holds the month close): voids the lines, undoes matches and reverses coding as new records. Refused in a closed month, when a matched item is on a recorded reconciliation, or when a line cleared an owner check.
- **Matching**: suggestions per bank line; owner deposits only when the line carries the deposit's reference or a check number, never on the amount alone. Board or manager confirm. A money-in line naming an owner's surname or street suggests that account; a board member confirms.
- **Find the difference** (Month and year close): bank lines and book items side by side, with suggestions.
- **Reconcile a bank statement** (Accounting): one place per bank account, the same check the month close makes. With one bank account it opens that account's **Find the difference** page for the statement's month; with several it lists each account with the books' figure, the bank's and the difference, and a **Reconcile this account** link. Before the books start it says so and links to starting them (the opening balance and its date). Statements recorded on the old page before 0.55 stay listed under Accounting → Bank reconciliations, unchanged.

## Invoices and approvals

**Where:** Finance → **Invoices**. Stages: Entered → Waiting for approval → Approved → Paid.

1. Board or manager enter the invoice (vendor, amount, category, fund; the form hints "Reserve fund" when a reserve category or the vendor's usual fund suggests it). For a prepaid cost, set the months it covers (1 to 60) while it is a draft or waiting. The fund and period are fixed as soon as a board member records an approval: to change them, reject the invoice and enter it again.
2. **Attach the invoice file** (PDF or photo) and **Submit** for approval. Approve stays closed until a file is attached and has passed the malware scan.
3. **Approve** (board only, never the person with a conflict or who entered it as their own claim). At or above `invoice.dual_approval_cents` (Medium preset $2,500) two board members approve. Contracts can pre-approve invoices. **Before you approve** shows:
   - **In the budget**: the budget line the invoice's category is coded to, its budget for the year, spent so far (approved invoices, paid or not), this invoice and what is left after it;
   - **Contract**: the contract's total (not to exceed), spent so far and the share after this invoice (warnings at 80% and 100%);
   - **Work order estimate**: the approved estimate and what is invoiced on the work order with this one.
   Over budget, over the contract's total, or more than `workorder.estimate_over_percent` (10%) over the estimate, you can still approve, but you must say why in the note. These invoices are approved from their own page, not in "Decisions waiting for you".
4. On approval the invoice is an expense owed to the vendor (accounts payable in its fund, D138).
5. **Record the payment** (board or manager) or print a check (Checks feature).
6. **Void** an approved, unpaid invoice: one board member with a note, never their own matter; the board is emailed.

Invoices of a vendor that is not approved or inactive (vendor onboarding) cannot be approved or paid.

### Contracts and their totals

**Where:** Property and vendors → **Contracts**. Enter the most per invoice and, optionally, the **contract total, not to exceed** for the whole term; both are fixed once the board approves the contract. The list and the contract page show spent against the total (approved invoices, paid or not), with a warning at 80% and at 100%. An invoice that would take the contract past its total is not pre-approved: it goes to the board with a warning and needs a note. When a recurring contract's invoice has not arrived within its month, quarter or year plus `contract.missing_invoice_grace_days` (15: a monthly contract after 45 days), the board and manager get a My item ("No invoice from … in 45 days").

### Work orders, quotes and estimates (no purchase orders)

**Where:** Property and vendors → **Work orders** → a work order → **Estimate**. The manager or a board member records the vendor's quote: the amount and the quote file. A board member other than the one who entered it approves the estimate (never the manager, never a board member named in the vendor's conflict disclosure). A revised quote is a new estimate that needs its own approval. The association does **not** use purchase orders: the work order with its approved estimate is the authorization to spend. When the vendor's invoice comes in for the work order, its page compares it with the estimate and flags it when it is more than `workorder.estimate_over_percent` (10%) over; the invoice is still approved as usual.

## Checks

**Where:** Finance overview → **Checks** (feature Checks, on). Print checks for approved invoices and reimbursements on the association's pre-printed check stock, keep the check register, void (board) and mark cleared. Check numbers are unique across all association checks. **Check printing** (Disbursements → Check printing): print the alignment page at 100%, adjust each field in hundredths of an inch, print one real check on a voided blank first. The portal never stores the bank's account or routing numbers.

**Two signatures** (0.55.0): when the board sets the rule `checks.two_signatures_cents` (Community settings → Books and close, with its citation), each check at or above it prints "TWO SIGNATURES REQUIRED" and the list says "Two signatures required". Recording such checks as issued asks **Signed by** and **Second signer**: two different people from **Bank signers**. Below the amount, naming who signed is optional. Nobody signs a check that pays them. The register shows who signed each check.

## Bank signers and duties (0.55.0)

**Bank signers** (Finance overview → Keeping the books; board records, manager and auditor read): for each bank account, who the bank lets sign. After an election or a resignation, ask the bank to change the signers, then **Record a change**: added or removed, the person (board members only), the date the bank made it and the board resolution. Nothing is edited; the **History** keeps every change. A signer who has left the board appears on My items ("Update the bank") until the removal is recorded.

**Duties and controls** (board and auditor, read-only): who can **enter**, **approve**, **sign** and **reconcile**, and how often each person did each in the last year. Pairs better kept apart are flagged; red means one person actually did both sides (for example the treasurer approved invoices and also reconciled the bank): consider giving one side to another board member. The page also lists the controls the portal enforces.

## Disbursements (D52, D67)

**Where:** Finance overview → **Disbursements**. Feature on by default. Money paid back to owners.

1. **Propose** (board or manager): a **surplus distribution** (total, year, the board resolution, homes to pay by check; **Show the split** first) or an **owner refund** of an account's credit (usually a former owner's; My items shows "Refund $X to the former owner of <address>"; refunds never exceed the credit).
2. **Approve**: a board member other than the proposer; two at or above `disbursement.second_approval_cents` (Medium $1,000); a surplus approved by an owner who receives part needs two; refund recipients never approve. Statement credits post on approval.
3. **Write the checks**: download the check register (CSV or PDF) or **Print on check stock**, then **Mark as issued** with the first check number and date. A refund posts on the account then. A refund to a **former owner** also tells them (0.89.0): an email if they chose email for notices, with the amount and the check's number and date. Everyone else learns from the check itself: its memo and stub read "Refund of your account credit, <home>", with no account or bank number.
4. **Mark cleared** when the bank shows it, or **Void** (board) to put the credit back.

A seller's credit is also offered from the home's page after a sale ("Seller has $X credit — Refund it", 0.55.0), which opens the owner refund for that account.

The detail page always says "Your next step" or "What happens next". Uncashed checks over 90 days become a My item; Pennsylvania's unclaimed property rules apply (the treasurer confirms with counsel).

## Payments and automatic payments

- **Recording payments by hand**: Finance → Owner accounts → **Record payments** (board or manager). Payments apply to specific charges (open-item accounting, D32-payments): oldest first unless `ledger.assessments_before_fees` is on; an owner may direct a payment.
- **Online payments** (feature, needs Stripe, [sysadmin-setup.md](sysadmin-setup.md#53-stripe-online-payments-and-automatic-payments)): owners pay by bank account (no fee), debit card (no fee) or credit card (surcharge at most 3%) from My account → **Make a payment**. An owner may pay what is due, or ahead up to a year of assessments less any credit already on the account and any bank payment still processing; the extra is credit for future charges. **Finance overview → Online payments**: recent payments, bank payments processing, failures, payouts and the last reconciliation.
- **Bank (ACH) payments while they clear** (0.53.0): the portal checks processing bank payments every 15 minutes. Owners see each one on My account ("Bank payment of $X processing, started <date>") and the payment form warns before they pay twice. The payer is emailed once if a bank payment fails before it clears ("Your bank payment didn't go through") and once if a cleared one is returned ("Your bank payment was returned"); automatic payments keep their own emails. A payment still processing after 14 days becomes a board My item.
- **What owners read** (0.53.0): statements, My account and receipts say "Online payment (credit card)", "(debit card)" or "(bank account)" and number receipts "OP-00012"; the board's pages keep the Stripe reference, so you can look a payment up in the Stripe Dashboard. My items shows payments that did not match, returned bank payments, refunds made in Stripe (record them on the home's account with **Record on the account**), disputes and surcharges to refund. Refunds are made in the Stripe Dashboard: the portal's key cannot refund.
- **Automatic payments** (feature, needs Online payments; D46, D47): owners choose monthly or once a year, by bank or card. On the due day the open assessment is charged (never late fees or special assessment installments; My account marks each upcoming charge paid or not paid by autopay). A charge above `payments.autopay_review_cents` (Medium $1,000, surcharge included) waits: a board member (never one who pays for that home) **Approve**s or **Decline**s with a reason within 14 days. A sale cancels autopay.
<<<<<<< HEAD
- **Monthly statement email**: on by default for owners and authorized and view-only contacts, once per account and month, with the PDF. Owners uncheck it on My profile.
- **Paper statements** (0.55; always on since 0.88.0, owner 2026-12-08): owners on the deed who have not chosen email for notices, statements and letters (they chose mail, never answered, or never sign in) get their statement by mail; only those who chose email get the statement email (one choice per person since 0.86.0, D183; nobody gets both). The Setup guide → Statements and notices sets only how often: **monthly** (the default) or **quarterly**; there is no "off" (a site that had it off now mails monthly). By default only homes with a balance owed get one; **Mail statements to every paper home** (same step) sends one to every home whose owners get paper. Sending the batch through the print-and-mail service is always a board member's click. Since 0.83.0 the batch is prepared by itself with the monthly statement run (after that month's charge is posted; former owners who still owe and get paper are mailed theirs in the same run), once per period, and waits on Paper mail like an approved owner notice: My items says "Mail the paper letters for the paper statements …" with reminders from day 3 (**Prepare the statements** on **Paper mail** → Paper statements stays for a batch the run did not make). On the mailing, print **Cover list and statements (PDF)** (keep the cover list), then envelopes or labels (statements do not fit a window), mail them and **Mark as mailed**. Each home's account page lists the batches that included it.
=======
- **Monthly statement email**: goes once per account and month, with the PDF, to owners and authorized and view-only contacts who chose email for **Notices, statements and letters** on My profile (one choice since 0.86.0, D183; there is no separate statement email box). Until someone answers, the statement email still reaches a login. Household members and view-only contacts make the same choice; it decides only whether they get the statement email, and My account always has the statement.
- **Paper statements** (0.55): owners who chose mail for notices, statements and letters, and owners who never sign in, get their statement by mail; everyone else gets the statement email (one choice per person since 0.86.0, D183; nobody gets both). Until the association mails statements, someone who chose mail keeps getting the statement email. Switch paper statements on in the Setup guide → Statements and notices: **monthly** or **quarterly**. By default only homes with a balance owed get one; **Mail statements to every paper home** (same step) sends one to every home whose owners get paper. Sending the batch through the print-and-mail service is always a board member's click. Since 0.83.0 the batch is prepared by itself with the monthly statement run (after that month's charge is posted; former owners who still owe and get paper are mailed theirs in the same run), once per period, and waits on Paper mail like an approved owner notice: My items says "Mail the paper letters for the paper statements …" with reminders from day 3 (**Prepare the statements** on **Paper mail** → Paper statements stays for a batch the run did not make). On the mailing, print **Cover list and statements (PDF)** (keep the cover list), then envelopes or labels (statements do not fit a window), mail them and **Mark as mailed**. Each home's account page lists the batches that included it. Statements are compact (smaller margins and type, never below readable sizes, tables on one grid, long descriptions wrapped), so most fit on fewer pages; paper mail prints on both sides by default (**Print on both sides** on Paper mail settings, switchable for one mailing).
>>>>>>> origin/claude/integ-0870
- **Statement for a period** (0.55): on a home's account, **Statement for…** gives a PDF for a calendar year, the fiscal year or any dates, for any of the home's accounts (today's or a former owner's), with a summary of charges, payments, credits and reversals.
- **Yearly summary** (0.91.0): on a home's account, **Yearly summary for** a year (last year by default) shows the whole year for the home, each owner's account marked with its owners and the dates it was bought or sold: balances at the start and end of each owner's time, what was billed, paid, credited and refunded, other charges with their citations, payment plans, architectural requests and decisions, violations opened or closed, and the home's documents; **Download PDF** prints it on the letterhead. Board, manager and auditor can read it (the auditor only reads). **Send to the current owners…** opens Send statement with the summary: it goes to the current owners only, their part of the year, the way each chose to get statements, and shows who gets it before anything goes. Never for your own home.
- Books: online payments go to Stripe clearing, the surcharge to surcharge income, Stripe's fees to processing fees, each payout from clearing to the bank.

## Owner accounts and the monthly charge

**Where:** Finance → **Owner accounts**. One account per ownership period of a home (D18, D33): a sale starts a new account; the seller's becomes dormant. **Move to account** (board, with a reason) moves a payment or credit to another account of the home by reversal and copy. Monthly charges post on the 1st, by a button or automatically (`dues.auto_post`), each month at the amount in effect for that month (the posting list shows each month's amount); late fees from the late list or automatically (`late_fee.auto_apply`). The board waives a late fee with a reason, never on their own home.

**The monthly amount follows the budget (D149).** Adopting a budget schedules its monthly charge per home from the budget's first month, citing the adoption resolution (a budget adopted late starts next month); the draft's budget page says what adoption will schedule, and the adopted-budget notice tells owners the amount and the month. A restatement that changes what owners must pay schedules the new amount from its effective month. On **Community settings → The monthly charge** the board sees **In effect now** and each **Scheduled** change ("$X a month from January 2027 (Budget FY2027, resolution 2026-12)"); **Cancel this change** (with a reason, one board member) stops it before its month starts, and the amount before it stays. Typing a new amount there still works: it **Starts** next month, or this month if chosen (this month when no amount is set yet). Owners' **Upcoming charges** show each month at its own amount, plus special assessment installments and payment plan installments due in those months.

## Collections

**Where:** Finance → **Collections** (board and manager). A collection case: Opened → First reminder → Second reminder → (Referred to counsel, board only) → Closed. Letters only from the case (**Collection letter**; reprints from the notice), with paper copies. Courtesy reminder emails on `collections.courtesy_reminder_day`. Feature **Liens and legal collection** (off, board only): attorney referral, demand letters, liens, lawsuits, costs (charged to the owner only with `legal.costs_chargeable` cited, never one's own home), money recovered and the lien release (a My item when paid).

**Collection policy timeline** (0.55.0): the board records its adopted policy on the setup wizard's **Collections** step, each with its citation: days past due for a reminder email, the first notice, the second notice, the final notice (intent to lien) and a referral to counsel, and the smallest past-due amount it acts on. The Collections table then lists every home past due with its **Case** status and **Next step** with the date; a letter never comes before the notice period after the one before. When a step is due it is on My items (letters and reminders: board and manager; referral: the board). **Prepare the letter** is one click: it opens the case if there is none, logs the notice, moves the case on and prepares the Paper mail copy to print; a copy is also emailed, with the notice attached, to the owners who chose official notices by email (the mailed letter stays the official notice; the case lists how many were emailed); **Send reminder** emails the owners with a login (once a month; the courtesy email day still sends it automatically where set). Referral stays the board's decision on the case page; it keeps a **referral packet** (cover page with the policy and the notices sent, the statement, the whole ledger) with the case's legal files, and the board can download it from the case. A payment plan in good standing pauses the timeline. Nothing is sent or charged without a click; collection costs only through the legal panel with `legal.costs_chargeable`.

**Check returned by the bank** (0.55.0): on a home's account, a check or bank payment's **Actions → Check returned by the bank** (board or manager, never one's own home) reverses the payment (its charges open again), charges the returned-check fee of the rule `collections.returned_check_fee_cents` with its citation (no rule, no fee; a fee without a citation is refused), emails the owners on the account what happened, the amount now due and how to pay, and then offers the bank's returned-item line (same amount, the check number, within 5 days) to match when bank lines are on.

**Mailing cost of collection notices** (D155): only if the board records, with its citation, that the Declaration or the collection policy allows it (Community settings → Collection policy → *The cost of mailing collection notices can be charged to the owner*). Then a notice sent through PostGrid puts its mailing cost on the owner's account as part of the Send click, and for a notice the board mailed itself **Charge postage paid** on the case's letter list does the same with the postage you enter. It shows on the owner's account as a collection cost ("Collection cost: mailing of …"). Once per notice, never on your own home; a correction is a reversal, made by a board member.

**PostGrid's monthly bill**: PostGrid does not report each letter's price, so its invoices are estimates. Once a month, Paper mail → Print and mail service → **Enter PostGrid's monthly bill**: the month's estimates are shown; enter the bill total (and attach the bill if you like). A higher bill enters the difference as one more PostGrid invoice for approval; a lower bill prepares an adjusting journal entry for the difference (accounts payable and the postage expense both come down), which waits for a second board member to approve it under Accounting → Journal entries; pay PostGrid's bill amount. One entry per month; "Correct this entry" lets you enter it again. Owners' collection charges are not changed.

**Payment plans** (feature on): prepared from the collection case by board or manager for the current account's open charges; approved by another board member; the owner agrees on My account; tracked installment by installment (missed after `payment_plan.grace_days`, defaulted after `payment_plan.default_days`); no late fees while kept.

**Interest on overdue balances** (feature off; D80): only with a rate cited from the Declaration; simple interest monthly; posted and reversed by the board.

## Budgets

**Where:** Finance overview → **Budgets**. One tile per fiscal year: current and next year, past years folded, **Start next year's budget** into an empty slot (D78, D115).

1. **Draft** (board or manager): **Add a line**: choose the **Type** (income or expense) first, then one **Category** from that type's list only (if the page cannot narrow the list, both lists show under their own headings). Enter the amount as **Year, spread evenly** or **each month** (seasonal amounts, for example snow removal in winter; the remainder of an even spread goes in the last month). **Edit lines (by year or month by month)** changes a draft line the same way. The reserve contribution is its own line. The budget pages, the budget report and the owners' page all say **Type**.
2. **Start next year's budget**: from this year's budget or actuals, an increase, the adopted reserve plan's contribution, and the monthly charge per home rounded up by `budget.assessment_rounding_cents`. **Compare with last year**.
3. **Balance to Zero**: a surplus becomes the reserve contribution; a shortfall is raised by the assessment or a special assessment line. Only a balanced budget is adopted.
4. **Send for board approval** (Board agenda; by default decided at a meeting owners may attend). The draft is frozen while with the board. Adoption keeps the figures as version 1.
   **Increase cap** (0.55.0): if the Declaration caps the yearly increase of the monthly charge (Community settings → Budget preparation, `assessment.max_increase_bp`, with its citation), the budget page says whether the new monthly amount per home is within it. Above it the budget cannot be sent or adopted until the owners approve the increase: hold a formal owners' vote whose question names the new monthly amount (for example "Raise the monthly assessment to $200.00"), and once it has closed choose it under **Increase above the cap** → **Link the vote**. Changing the figures afterwards needs the vote linked again.
5. **Notice** to owners and **Prepare paper notices**.
6. Changes after adoption only by **Restate budget (board resolution)**: a board resolution (chosen from the list or typed as a reference), an effective date and a reason; a new amount for the year for any line, and **Add a line** rows for lines the adopted budget did not have (Type, Category, name, amount; blank rows are ignored; **Add another line** adds rows). Earlier months keep their amounts; changes and new lines are spread over the months from the effective date; the budget must still balance; the versions comparison marks added lines "New line".

**Seasonal lines.** When you type a line month by month, the form shows how much of the year's amount is **left to place** as you type; **Spread the rest over the empty months** fills the blank months evenly. Through the year, Finance insights → "Budget through the year" compares each category's **spent so far** with the **budget so far** (the months phased as entered) and the year's budget.

**Historic budgets** (0.53.0). Every fiscal year with imported budget rows and no portal budget gets a read-only **Historic budget FY<year>** tile under **Historic budgets** on Budgets ("From imported history, unaudited"): income, operating expenses, transfer to the reserve and what was left over. **Open** shows the same grid as a portal budget, planned from the imported budget rows and actual from the imported lines, each mapped to the chart on Historic data. It cannot be edited, adopted or versioned. A year that also has a portal budget shows the portal one, with a link to the historic view.

Owners see the adopted budget at **Budget and money** (Homeowner Mode → Documents): for each operating line the **Budget for the year**, the **Actual so far** and how it compares, with totals, and a **Year** selector for past years.

## Reserves

**Where:** Finance overview → **Reserve plan** (feature Reserve plan, on; `reserves.manage`, one board member, D111 does not apply).

- **Components**: what will need replacing, cost, life and years left (which age from the year stated). The plan computes the contribution that keeps the fund above zero.
- **Archive** a component: it leaves every figure and new adoptions, and can be **restored**. **Remove** only a component never in an adopted plan and with no linked capital project.
- **Record as adopted**: an append-only snapshot, cited on the budget page.
- **Reserve minimum** (D115): a board resolution; the reserve's balance comes from the books' reserve fund.
- **Year-end reserve review** (three board resolutions on the agenda): the coming year's minimum; the sweep of operating cash above `finance.operating_cash_floor_cents` to the reserve; and an owner credit of the reserve above the minimum plus `reserve.excess_margin_pct` (10%), only when no planned spending would take it below the minimum.

- **Import a reserve study** (0.55): Reserve plan → Import a reserve study. Download the CSV template, copy the study's component list into it (name, category, quantity, replacement cost, useful life, years left or year last replaced, notes) and upload it with the study's name. The preview lists the components to add, those whose figures change (matched by name, old → new), those unchanged and the plan's components the study does not list (left alone: archive them by hand if the study dropped them). The manager may upload and preview; a board member applies it (each change is a normal component change with its history) or discards it. Only the parsed list is kept, never the file. Adopt the plan afterwards as usual.

Owners see the reserve summary on Budget and money.

## Loans between funds (0.55)

**Where:** Finance → Accounting → **Loans between funds** (board, manager and auditor read; board proposes and approves).

- A board member proposes a loan: lent by (usually the reserve) and to (usually operating), the amount, what it is for, the board resolution, the first repayment date and the number of equal monthly repayments.
- A **different board member approves** it (by default, Settings → Approval rules; alone in initial setup mode with a fresh check). The proposer may withdraw it; a refusal needs a reason. Nothing is edited or deleted.
- Make the transfer at the bank, import or sync both accounts, then on the loan choose **the line in each account** (the advance: out of the reserve account, into operating). Both lines are coded to the loan: 1950 Loans to other funds in the reserve, 2950 Loans from other funds in operating, so neither fund balance changes and the balance sheet shows what is owed. Repayments are the reverse transfer, recorded the same way. Undoing either coding on the close takes that transfer out of the loan.
- The financial statements (page, PDF and CSV) say "The reserve fund is owed $X by the operating fund (loan L1, resolution; next repayment ...)". Each repayment is a My item 14 days before it is due and while overdue.

## Petty cash (0.55, feature Petty cash, off)

**Where:** Finance → Accounting → **Petty cash**.

- A board member sets it up: the custodian (a board member or the manager) and the float (at most $2,000). Cash the float by a check and code its bank line to the **Petty cash** category (1060).
- The custodian (or a board member) records each receipt: date, amount, who was paid, what for and the expense account. It is in the books at once (expense against 1060 Petty cash). A wrong receipt is reversed with a reason.
- A board member records the **replenishment** check for the receipts since the last one; code its bank line to Petty cash when it clears.
- Each month someone **other than the custodian** counts the box against what it should hold; a difference needs a note. My items remind the board to count and to replenish once receipts pass half the float.

## Payment slips (0.55)

**Where:** Finance → Accounting → **Payment slips** (board and manager: one home or every home in one PDF); owners: My account → **Payment slips for paying by check**.

- Twelve slips for the year (this year or next): account number, home, due date, the amount due that month (the monthly assessment and any special assessment installment) and where to mail the check. Print a new set if the dues change. Slips print six to a sheet.

## Month and year close (D70, D71)

**Where:** Finance overview → **Month and year close**. Board closes; board and manager code and explain.

**By itself**: daily, new lines are coded by rules and unambiguous matches confirmed; from `books.close_day` (3rd) the portal checks last month and closes it when every check passes (`books.auto_close`). Once twelve months are closed, the year closes, tax filings are put on Recurring deadlines and the year-end package is built.

**When My items says "<Month> books: N exceptions"**: a bank line not matched or coded; a missing month-end balance (import the OFX or type it); off by $X (find the cause or explain it; at High a different board member agrees); no late fee (post or waive); a payment waiting to be deposited; a payout not matched; a transfer with one side; a fund below zero. Warnings (stale checks, reserve contribution short) never block.

**Closed months are locked**: corrections post in the open month with a reference to the original date. **Reopening** needs a board member's request and a different board member's approval; only the latest closed month, while its year is open.

## Statements, reporting basis and year end

- **Financial statements** (feature on): balance sheet by fund, income and expenses against budget, reserve activity, aging, annual accounting; PDF and CSV, each stating its basis.
- **Reporting basis** (D138): **accrual is the official basis**; modified cash is a labeled supplementary view. Finance overview → Reporting basis: a change only for the next fiscal year, proposed and agreed by two board members with fresh checks (by default; Settings → Approval rules).
- **Year-end package** (board and auditor): statements, journal, reconciliations and more, with a signed manifest (`BOOKS_PACKAGE_KEY` on the server).
- **Audit export** (D105, board and auditor): any fiscal year or dates up to three years, built in the background, every download audited.
- **Tax worksheet** (board and auditor): Form 1120-H with the 60% and 90% tests, the 1099 IRIS CSV and recipient copies (no TINs ever stored). Nothing is filed by the portal.
- **Form 1120 or Form 1120-H?** (0.55, on the tax worksheet, PDF and CSV): the year's federal tax estimated three ways, each with its assumptions: Form 1120-H (the worksheet), Form 1120 with the Rev. Rul. 70-604 election (only non-member income at 21%, no $100 deduction, IRC § 277) and Form 1120 without it (the member surplus taxed too). Insurance claim proceeds are left out of gross income and shown apart. Estimates only: **ask your accountant**.
- **Reports** (Finance → Reports; board, auditor, manager): each with CSV and **PDF report**.

## Historic data and "start the books where the history ends"

**Where:** Finance overview → **Historic data** (feature on; D129, D139). The association's figures from before the portal, kept apart from the books and marked unaudited.

1. Download the template; fill it as [docs/historic-import-format.md](../historic-import-format.md) says (version 2: the basis, optional reconciling items; credits as negative amounts on their own category; no personal data).
2. **Upload** the .zip (board or manager): type, size and malware checks.
3. **Preview**: new, skipped, changed and pending rows; credits and reversals listed; months where books and bank differ.
4. **Map categories** (board): each source code to a chart account, remembered.
5. **Import** (board). Re-importing adds only new rows; a changed row is a correction the board accepts or rejects. The board may **note** a remaining difference (for example rounding) without changing a figure.

**Start the books where the history ends** (Finance overview, or the wizard's Bring in history step; owner decision 2026-11-29): sets the books' start to the last historic month's last day and each account's opening balance from that month's per-fund closing (split adjustable; funds must add up). One board member asks, a **different** board member confirms, each with a fresh check (by default; Settings → Approval rules; alone only in setup mode). Refused once a month is closed, an opening correction exists, or posted money would fall before the new start.

## Finance insights (D130)

- **Finance insights** (board, manager, auditor): seasonal budget tracking, collections, the reserve path, year over year, cost per home, cash runway; the historic layer before go-live joined to the live books, each month labeled by its basis. One-off income accounts can be flagged (board).
- **Year selector** (0.53.0): a **Year** drop-down and **Show** offers every year with figures (the current year by default). A past year shows its months, the full year against its budget and the balances at its end, marked unaudited where it comes from the history.
- The **operating result** shows its working (income, expenses, to and from the reserve); the board's figures link to the imported lines (**Imported lines, FY<year>**) or to the statements; income and spending tables are grouped by fund with subtotals, the Operating group matching the operating tile.
- **Where our money stands** (owners, a part of Budget and money): association totals only, in charts and plain words, with the same year selector. Fund cash is the books' figure, before and after the first month close alike.

## Anomaly checks (D106)

**Where:** Finance overview → **Anomaly checks** (feature on). A daily check with plain rules: duplicate invoices, payments soon after a payee change, unusual amounts, large owner credits, bank balances without lines, funds below zero, reversal clusters, check number gaps. The manager and auditor see; the manager may run them; **only the board decides** each finding (dismiss with a reason, or open a task), never about one's own action or home. Thresholds on the wizard's Anomaly checks step.

## Other finance features

| Feature (switch) | Where | Rules |
|---|---|---|
| Special assessments (on) | Finance overview → Special assessments | Levied by the board under a resolution; above `special_assessment.vote_required_cents` only after an owners' vote that met quorum and the required share; equal shares by default; installments post on their due dates. **Send the owner notice** emails owners who accepted email notice and prepares the paper copy for everyone else on **Paper mail** at the same time (linked from the assessment's page). Since 0.83.0 **Draft the owner notice** drafts it; a board member other than the drafter approves it (Owner notices); then the emails and the letters (the same words) go out together, with reminders until the letters are marked mailed. Owners see the installments due in the next 90 days in Upcoming charges on My account, and on the assessment's own card a line such as "3 of 10 payments made · due monthly on the 7th" with the full schedule folded (0.88.0); autopay never pays them. |
| Expense reimbursements (on) | Finance overview, a committee's page, My items | Board and committee members claim with the receipt; approved by board members other than the claimant (two at the preset); paid only from the claim. The claimant is emailed when it is approved, declined and paid; paid by check, the email gives the check's number (0.89.0). |
| Vendor onboarding (off) | Property and vendors → Vendors → Vendor onboarding | Board or manager invite; the vendor fills a form (W-9, insurance, licenses, conflicts); approval by two board members at High, one at Medium (never the inviter or a conflicted person); documents encrypted. W-9s open only for board members. Once active, the vendor is emailed "Vendor form approved" at the address its link went to (0.89.0), and whoever sent the link is told too. |
| Cash-flow forecast (off) | Finance overview → Cash-flow forecast | 12 months with what-ifs (never saved). |
| Capital projects (off) | Property and vendors → Capital projects | Approvals and change orders two at `capital.second_approval_cents`; owners see a summary. |
| Insurance claims (off) | Property and vendors → Insurance claims | Board and manager record; board accepts settlements (two at the preset). **Payment received into the bank** (0.55): choose the bank deposit and the fund that pays the repair; the deposit is coded to 4850 Insurance claim proceeds (income, shown beside the repair's expense) and linked to the claim, which marks a received row not linked to a deposit, or whose coding was undone. |
| Owners' finance summary (off) | Community → Budget and money | Owners see operating vs reserve and budget vs actual only. |
| Resale certificates (on) | Finance overview → Resale certificates | Fee and deadline from the rules; manager prepares and issues (the board when no manager serves); each new request is in My items with its deadline and emailed to them. |
| Capital contribution on a sale | Homes and owners → the home → Transfer this home | Rules `resale.capital_contribution_*` (wizard: Resale); charged to the buyer's account or collected at closing, posted to 4600 Capital contributions in the reserve fund by default; an exemption needs a second board member. |
| Letters and certificates | Settings → Letters and certificates (board) | Collection letter and resale certificate wording, where to send checks; the **Welcome letter** (placeholders, earlier versions, Preview as PDF) that every printed invitation starts with and that an owner's emailed invitation is, with a Create your Account button where {signup} goes; and the **Welcome letter for household members** (no dues). |

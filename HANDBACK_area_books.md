# Handback: persona suite, books area (B084)

Branch `claude/b084-area-books`, from `claude/b083-persona-suite` (4f12db9), with the rebased
`claude/b083-persona-suite` (0522820, output capture) merged in. The merge took that branch's
version of every file it changed. In `matrix.py` and `catalogue_map.yaml` both sides are kept.

## What was walked

The scenarios are in `regression/scenarios/test_area_books.py`: 60 tests, which parametrize to 250 scenarios. They are mapped to 19 new `FUNCTIONS` in `matrix.py`. The 13 catalogue files below have been removed from `baseline_b083`, which now holds 73.

| Catalogue file | Function(s) | What the scenarios assert |
|---|---|---|
| books.yaml | `books.pages`, `books.close` | 26 books and finance pages, checked as every login with MFA: who opens them follows the policy (board, manager, auditor, sysadmin), and everyone else gets 403 or 404. Visitors are sent to sign in. A closed month refuses a payment, and a reopen needs a second board member (audited). The manager codes bank lines but cannot make rules; owners, the auditor and the sysadmin cannot code lines. |
| accrual_basis.yaml | `books.basis`, `books.accrual` | A basis change is accepted for next year only and needs a different board member; it shows on that member's My items and is audited. Approving an invoice accrues it. Voiding is a reversing accrual row, never an edit; it emails every board member the number, the amount and the note. The manager and the board member who entered the invoice cannot void it (own matter, audited). Owners get 404 on the invoice. |
| chart_of_accounts_054.yaml | `books.chart` | The board adds an account through the page (audited) and a duplicate number is refused. The manager and auditor can read but their POST gets 403. The general ledger CSV and its header are checked, and the download is audited; everyone else is refused. |
| config_books_066.yaml | `books.config_export` | A board export carries the bank accounts with only the six allowed keys. A sysadmin export has no books section, and the audit says so. The board is emailed. The export needs a fresh second factor; manager, auditor and owners are refused. An import is refused while the books are in use (audited). |
| journal_chargebacks_054.yaml | `books.journal`, `books.chargeback` | A journal entry is entered by the board or manager and approved by another board member. The approval shows on My items, never for the person who entered it. The audit carries no memo text. Entries are refused in a closed month and when unbalanced. A correction is a reversing entry, never an edit. A charge-back posts $125.00 (12,500 cents) once a second board member approves. Both joint owners and the authorized contact are emailed (the view-only contact is not), with the citation, the amount and the billing link. A board member's own home is refused (audited). The charge-back shows on that home's My account only, and owners get 404 on its board page. |
| writeoffs_payables_055.yaml | `books.writeoff`, `books.payables` | A write-off is proposed by the manager or the board and approved by another board member. The balance goes to 0 (the amount is exact to the cent) and the collection case closes (audited). Own home is refused. The payables page and the vendor statement CSV (audited) are open to board, manager and auditor only. |
| reserves.yaml | `finance.reserves` | The board saves a component and the settings, then adopts. Projection figures are integer cents. The snapshot is append-only and carries no notes. Everyone off the board is refused. Owners see the adopted component without the board's note, and the board page refuses them. The CSV is audited. |
| investments_054.yaml | `finance.investments` | A reserve purchase waits for a second board member and posts nothing until then. It appears on the other member's My items, and the recorder cannot approve it. The audit carries no institution or digits. A five-digit "last four" is refused. Everyone off the board is refused. |
| financial_controls_055.yaml | `finance.controls` | Bank signers are added only by the board, only with a resolution, and only for someone with a board seat (audited). Duties and controls open for the board and auditor only. The assessment increase cap is checked in cents. |
| finance_options.yaml | `finance.options` | All four option pages return 404 while off; once on, they open for staff only. Overdue interest is posted by the board, in integer cents, once per month (a second post adds nothing), and never on the poster's own home (audit `skipped_own`, D65). A capital project at the threshold needs two different board members, and the manager cannot approve. |
| finance_049.yaml | `finance.audit_export`, `finance.anomalies`, `finance.budgets` | An audit export by the board or auditor is built, downloaded, and starts with PK; its manifest signature verifies, and each step is audited. Manager, sysadmin and owners are refused. An anomaly finding about a board member's own credit cannot be decided by that member (audited) and is decided by another. The manager and auditor read findings but cannot decide them. The manager drafts and balances a budget, but only the board adopts it. |
| streamline-finance.yaml | `finance.streamline` | "Open collection case" opens one case, even when posted twice, and goes to it (audited once). The auditor, sysadmin and owners are refused. The reprinted notice is a PDF and is audited. Record checks is a quick action for the board and manager only. |
| query_budget_054.yaml | `finance.query_budget` | For 8 personas, pages grow by no more than 2 queries when 8 more homes are added. Features, rules and the security level are read once per page. |

## Bugs

None found. Everything the scenarios walk behaves as the catalogue and the policy say. There are no xfails and no product code changes. One point that is behavior, not a bug: overdue interest charged at last month's end lands on every home whose payment arrived this month. In the persona world, that is everyone.

## Not walked, and why (left for a follow-up)

These are inside the 13 files but not walked by persona yet. Their unit tests cover them, and none needs a different role answer than the scenarios above already prove.

- **books.yaml**
  - Start the books from history: needs a historic import package.
  - The year-end package and its tampering checks.
  - Tax worksheet arithmetic and IRIS downloads.
  - The automatic close's exception list and difference notes.
- **accrual_basis.yaml**
  - Prepaid spread.
  - The accrual balance sheet's reconciling lines.
  - The fund hint.
- **chart_of_accounts_054.yaml:** merge, retire, and budget from a historic budget.
- **config_books_066.yaml:** an import into a blank install, which needs a second database.
- **finance_049.yaml**
  - Budget restatement and comparing versions.
  - Reserve minimum and surplus credits.
  - The anomaly email summary.
- **finance_options.yaml**
  - Liens and legal costs.
  - Insurance claim offers.
  - Cash-flow CSV and PDF exports.
  - The owners' finance summary.
- **financial_controls_055.yaml**
  - Two-signature check PDFs.
  - Linking an owners' vote to lift the cap.
  - Off-board signer My items.
- **investments_054.yaml:** interest, redemption, rollover and maturity reminders.
- **writeoffs_payables_055.yaml:** recovery of written-off charges.
- **streamline-finance.yaml**
  - The Pay shortcut: needs the Stripe fake from `payments/tests`.
  - ARC "Save and continue".

## Notes

- `BASELINE_MAX` in `test_catalogue_guard.py` is left as the merged branch has it (86). Several area builders lower the baseline at once, so the number is best set once at integration; the guard's other checks already hold this branch to the 13 removals.
- Proposed check IDs: `HANDBACK_area_books_ids.yaml`, numbered after SCN-1071. They are provisional and should be reconciled once at merge.
- Not edited: VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, `regression/manual.yaml` and RUNS.md.

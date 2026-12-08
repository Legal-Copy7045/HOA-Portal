# Handback: persona suite, books area (B084)

The branch is `claude/b084-area-books-v2`, built on `claude/b083-persona-suite` at 0522820 (0.83.0, with output capture), as the coordinator asked. The force-push of `claude/b084-area-books` was refused, so that branch still holds the earlier merge-based version.

- **Scenarios:** `regression/scenarios/test_area_books.py` holds 83 tests, which expand to 760 scenarios: 682 walked and 78 not-applicable cells that skip with their reason.
- **Functions:** 19 new `FUNCTIONS` in `matrix.py`, each with `who = ALL`.
- **Baseline:** the 13 catalogue files are removed from `baseline_b083`, which now holds 73. `BASELINE_MAX` stays 86; set it once when the areas are integrated.

## Areas and what is asserted

Every function decides every persona in `DECISIONS`: allowed, refused, or not applicable with a written reason. `test_every_persona_is_decided_for_every_function` guards this. The not-applicable cells are recorded as skips, so the coverage report shows them. They are the four personas with no login (three paper or household records and the vendor), plus `anonymous` and `unenrolled` for the query budget.

- **Allowed cases** walk the pages as the signed-in persona: password plus authenticator code, or a fresh factor where one is required. They assert the record and its exact fields, money in integer cents, the state change, the audit row (event, actor, and metadata with no personal data), and every email (recipients by persona, subject, amount, citation and link), PDF, CSV or zip the step produces.
- **Refused cases** assert the exact response. A signed-in persona gets 403. A visitor is sent to sign in. A login without a second factor is sent to enrollment, to its expiry page, or back to sign in. Each also asserts that nothing happened: no row, ledger line, email or audit of the step. Own-matter refusals assert the `policy.own_matter_refused` audit with its actor and action.
- **Direct service calls** are used only for setup (as SYSTEM, the way the register, the worker or the monthly task would), to build an export as the worker does, or where no page exists (the vendor-check PDF text, the cap check). Each one says so in a comment.

| Catalogue file | Function(s) |
|---|---|
| books.yaml | `books.pages`, `books.close` |
| accrual_basis.yaml | `books.basis`, `books.accrual` |
| chart_of_accounts_054.yaml | `books.chart` |
| config_books_066.yaml | `books.config_export` |
| journal_chargebacks_054.yaml | `books.journal`, `books.chargeback` |
| writeoffs_payables_055.yaml | `books.writeoff`, `books.payables` |
| reserves.yaml | `finance.reserves` |
| investments_054.yaml | `finance.investments` |
| financial_controls_055.yaml | `finance.controls` (also `books.pages`) |
| finance_options.yaml | `finance.options` |
| finance_049.yaml | `finance.audit_export`, `finance.anomalies`, `finance.budgets` |
| streamline-finance.yaml | `finance.streamline` |
| query_budget_054.yaml | `finance.query_budget` |

## Variants (owner, 2026-12-08)

The settings that change behavior are walked state by state, using a local `VARIANTS` table and a `variant()` decorator. `test_every_declared_variant_state_has_a_scenario` guards that each state has a scenario. This moves to the suite's variants mechanism once that lands.

- **Period, open or closed.**
  - A check dated in a closed month is refused and posts nothing; the same check in an open month posts.
  - A journal entry is refused in a closed month.
  - Reopening a closed month needs a second board member.
- **Security level, High, Medium or Low.** These are always-two floors, so each is walked at all three levels with the same outcome:
  - month reopen
  - basis change
  - journal entries
- **Setup mode, off or on.**
  - Off: a second board member is required.
  - On: one board member with a fresh factor completes alone, recorded as a `SoloApproval`. This applies to:
    - the basis change
    - journal entries
    - charge-backs
    - a reserve-fund investment
  - In setup mode a journal entry the manager enters still waits for a board member.
- **Official basis and statement basis.**
  - The statements label the official basis "(official)" and the other "Supplementary". This holds both when accrual is official and when a closed year kept modified cash.
  - An approved, unpaid invoice is an expense on the accrual basis only.
- **Write-off lien:** none or kept.
- **Investment fund:**
  - Reserve money always waits for a second board member.
  - Operating money below `disbursement.second_approval_cents` posts at once.
  - Operating money at or above it waits.
- **Rules:**
  - With `checks.two_signatures_cents` set, the check PDF prints "TWO SIGNATURES REQUIRED"; with it unset, it does not.
  - `assessment.max_increase_bp` set versus unset.
  - `capital.second_approval_cents`: below it one board member approves; at or above it, two different members.
- **Features on and off:**
  - `overdue_interest`, `cashflow_forecast`, `capital_projects` and `insurance_claims`: 404 for everyone while off, and open for staff when on.
  - `reserves`: every reserve page is 404 while off.
  - `anomaly_checks`: while off, nothing is found and the pages are 404.

These combinations do not apply, so they are not walked:
- Security level for the reserve plan: one board member at every level by rule.
- Setup mode for refusals: off-board personas are refused either way.

## Repeatability

- Dates are built from `timezone.localdate()` when the test runs. Nothing reads the clock at import, the network is not used, and nothing depends on test order.
- The file ran in full twice:
  - `-n 3`
  - `-n 4 --dist worksteal --now 2026-12-01T15:00Z` (the first of a month)
- Both runs pass: 682 passed and 78 skipped, the skips being the not-applicable cells.
- Scenarios run alone by node ID pass: the journal entry at Low as the manager, the director's interest post, and the variant guard.
- The whole persona suite passes with this branch: 1752 passed and 78 skipped (`-n 3`).

## Mutation check: tests that can fail

I broke each rule temporarily, confirmed that a scenario went red, and then restored the code; `git status` was clean afterwards.

1. **The manager may approve journal entries** (`core/policy.py`, `books.journal_approve` plus MANAGER). `test_the_manager_never_approves_a_journal_entry` went red: the entry went from waiting to approved.
2. **The manager may manage the reserve plan** (`reserves.manage` plus MANAGER). `test_changing_the_reserve_plan_is_refused_to_everyone_else_and_nothing_is_saved[manager]` went red: 302 instead of 403.
3. **The charge-back notice is not sent** (`ledger/chargebacks._email_owners` returns early). `test_a_charge_back_is_posted_once_another_board_member_approves_and_the_home_is_told[president]` went red: no recipients.
4. **The own-home rule for write-offs is removed** (`ledger/writeoffs._refuse_own`).
   - The first break, removing only the first call, was absorbed by a second own-account check; that is defense in depth, not a gap.
   - Breaking the shared refusal showed the scenario was passing for the wrong reason: it sent already-paid charges. It was rewritten to send only the unpaid fine and to assert the audited refusal.
   - It then went red for the right reason: 302 instead of 400.

## Bugs found

None. Two findings that look surprising are correct behavior:

- **Interest is skipped on two homes for the director.** The director owns two homes, their own and the one they joined as a joint owner today. Every home where the poster is on the deed is left alone. The scenario now counts the skips from the month's candidates.
- **Posting interest charges every home.** The posting day is the 1st and the payments arrived after it, so every home was past due on that day.

## Not walked, and why (left for a follow-up)

These are not shallow tests. Their unit tests cover them, and none changes which role may act:

- **books.yaml**
  - Start the books from history (needs a historic import package).
  - Year-end package and its tampering checks.
  - Tax worksheet arithmetic and IRIS downloads.
  - The automatic close's exception list and difference notes.
- **accrual_basis.yaml**
  - Prepaid spread.
  - The accrual balance sheet's reconciling lines.
  - The fund hint.
- **chart_of_accounts_054.yaml:** merge and retire, and a budget made from a historic budget.
- **config_books_066.yaml:** import into a blank install (needs a second, blank database).
- **finance_049.yaml**
  - Budget restatement and version comparison.
  - Reserve minimum and surplus credits.
  - The anomaly board email.
- **finance_options.yaml**
  - Liens and legal costs.
  - Insurance claim offers.
  - Cash-flow exports.
  - The owners' finance summary.
- **financial_controls_055.yaml**
  - Issuing checks with two signers.
  - Linking an owners' vote to lift the cap.
  - Off-board signer My items.
- **investments_054.yaml:** interest, redemption, rollover and maturity reminders.
- **writeoffs_payables_055.yaml:** recovery.
- **streamline-finance.yaml**
  - The Pay shortcut (needs the Stripe fake).
  - ARC "Save and continue" (the ARC area's walk).

## Files

- Proposed check IDs: `HANDBACK_area_books_ids.yaml`, numbered SCN-1072 to SCN-1831. They are provisional and should be reconciled once at merge.
- Not edited: VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, `regression/manual.yaml` and RUNS.md.

# Handback: persona suite, books area (B084)

The branch is `claude/b084-area-books-v3`. It is rebased onto `claude/b083-persona-suite` at bb3d2a0, the version with the suite's `DECISIONS`, the variants mechanism, the quality bar and `mutate.py`.

- The force-push of the older branches was refused, so `claude/b084-area-books` (9fb14ab) and `-v2` (3a2badc) are stale. Use `-v3`.
- Scenarios are in `regression/scenarios/test_area_books.py`: 85 tests, which parametrize to 715 scenarios.
- There are 19 functions. `matrix.py` holds their `FUNCTIONS`, `DECISIONS` (with mutation `targets`), `VARIANTS`, `MODULES` and `NOT_VARIANTS` entries.
- 13 catalogue files are removed from `baseline_b083`. `BASELINE_MAX` stays as the base has it; set it once at integration.

## Areas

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

## Who is decided how

Each function walks every login and the visitor, except query budgets, which cover only logins with a second factor.

- **Allowed:** the roles the policy allows.
- **Refused:** everyone else.
- **Not applicable** (the `na` reason): the personas with no login (sole_no_login, paper_no_login, household_no_login) and the vendor.

What the scenarios assert:

- **Allowed steps** go through the pages as the signed-in persona. They assert the record and its exact fields, money in integer cents, the state change, the audit row (event, actor, and metadata with no personal data), and the emails, PDF, CSV and zip outputs.
- **Refused steps** assert the exact response. A signed-in persona gets 403, or the page's own refusal where a decision page answers on the page. A visitor is sent to sign in. A login without a second factor is sent to enrollment, to the expired-setup page, or back to sign in. Each also asserts that nothing changed, with `effects.nothing_changed()` and database reads.
- **Own-matter refusals** (D65) assert the audited refusal with its actor and action.
- **Direct service calls** are used only for setup (as SYSTEM, the way the worker, the register or the monthly task would), for the worker's audit-export build, or where no page exists. Each one says so in a comment.

## Settings variants (`matrix.VARIANTS`, walked with `variants.cases`)

- **Security level, High, Medium and Low.** Each of these is an always-two floor, so the second board member is required at every level:
  - month reopen
  - basis change
  - journal entries
- **Setup mode, off or on.** With it on, one board member with a fresh factor completes alone, recorded as a `SoloApproval`; with it off, the step waits. This applies to:
  - month reopen
  - basis change
  - journal entries
  - charge-backs
  - approving a reserve-fund investment
  - capital project approval at the threshold

  In setup mode, a journal entry the manager enters still waits for a board member.
- **Rules.** These use the default value or a stricter one. Loosening an approval threshold goes to a waiting proposal for a second board member, so it is not a test setup.
  - `disbursement.second_approval_cents`, $500 or $250: a $300 operating investment posts at once, or waits.
  - `capital.second_approval_cents`, $5,000 or $1,000: a $3,000 project needs one or two board members.
  - `checks.two_signatures_cents`, unset or $250: the check PDF does or does not say "TWO SIGNATURES REQUIRED".
  - `assessment.max_increase_bp`, unset or 10%.
- **Features.** Each is walked off and on:
  - `overdue_interest`, `cashflow_forecast`, `capital_projects` and `insurance_claims`: 404 while off, open for staff when on.
  - `reserves`: the pages and the component post answer only while on.
  - `anomaly_checks`: the large credit is found only while on.

Data states that are not settings are walked as scenarios of their own:
- a month open or closed (for checks and journal entries)
- the official basis (accrual, or modified cash kept by a closed year)
- the accrual versus cash expense
- a write-off lien kept or not
- a reserve versus operating investment

`NOT_VARIANTS` gives a reason for every other setting read in `MODULES`. These are:
- the interest calculation's parameters (set by the scenario's fixture and checked in its arithmetic)
- the anomaly rules' thresholds
- the investment maturity reminder window
- whether special assessments earn interest
- the anomaly summary email

## Mutation check

`python3 -m regression.scenarios.mutate --function <each of the 19> --no-side-effects`: **58 mutants, 58 killed, 0 survived, 0 equivalent; score 100%.**

- The default grants went to the ARC reviewer. The finance pages refuse the reviewer before the rule under test is reached, so those mutants would have proved nothing.
- `DECISIONS.targets` therefore names the persona who actually reaches each step. Grants go to the manager, or to the auditor for `books.journal_enter`, `writeoff.propose` and `collections.manage`. Revokes come from the treasurer, or from the manager for its own steps.
- New scenarios cover the manager trying to decide a month reopen, a basis change, a charge-back and an investment purchase.
- `books.pages` and `books.payables` keep the default targets, and those mutants are killed too.

Earlier, by hand, on the pre-rebase version, four product breaks each turned a scenario red. One of them, the write-off own-home rule, showed a scenario passing for the wrong reason (it posted paid charges). It was fixed to send only the unpaid fine and to assert the audited refusal.

## Repeatability

- Dates are built from `timezone.localdate()` when the test runs. Before the rebase, the file passed with the clock pinned to the first of a month (`--now`) and on 3 and 4 workers.
- The whole persona suite was run twice with `SCENARIO_SHUFFLE=84 -n 3`: 1970 to 1971 passed.
  - **This area:** one scenario, the query growth for `sole_owner`, failed once and passed on the rerun. A one-off cache refill between the two measurements counted as growth. It now takes the fewest queries of three warm loads, so a real read per home still fails it. That scenario passes.
  - **Another area:** 5 failures in `test_people_governance_more.py` reproduce with that seed on every run. They raise `PermissionDenied: records_request.submit` for owners and `violation.manage` for the manager, so the personas' roles look stale. A likely cause, not verified: `core.policy` caches a login's roles on the user object, keyed by a generation counter that a savepoint rollback never resets. The world's user objects live for the whole module, so a role change rolled back in one test can leave stale roles for a later one. This was reported to the coordinator; that file and the shared conftest were not changed.

## Bugs found

None. Two findings looked surprising but are correct behavior:

- **The director is skipped twice when posting interest.** The director owns two homes, so both are left alone. The scenario counts the skips from the month's candidates.
- **The posting is dated the 1st, so most homes are past due on that day.** The world's payments came in after the 1st.

## Not walked, and why (left for a follow-up)

These are covered by their unit tests, and none changes which role may act:

- **books.yaml**
  - Start the books from history (needs a historic import package).
  - Year-end package and tampering checks.
  - Tax worksheet and IRIS downloads.
  - The automatic close's exception list.
- **accrual_basis.yaml**
  - Prepaid spread.
  - Reconciling lines.
  - The fund hint.
- **chart_of_accounts_054.yaml:** merge and retire, and a budget made from a historic budget.
- **config_books_066.yaml:** import into a blank install (needs a second, blank database).
- **finance_049.yaml**
  - Restatement and version comparison.
  - Reserve minimum.
  - The anomaly email.
- **finance_options.yaml**
  - Liens and legal costs.
  - Insurance offers.
  - Cash-flow exports.
  - The owners' summary.
- **financial_controls_055.yaml**
  - Issuing checks with two signers.
  - Linking an owners' vote to the cap.
- **investments_054.yaml:** interest, redemption, rollover and reminders.
- **writeoffs_payables_055.yaml:** recovery.
- **streamline-finance.yaml**
  - The Pay shortcut (needs the Stripe fake).
  - ARC "Save and continue".

## Files

- Proposed check IDs: `HANDBACK_area_books_ids.yaml`, numbered SCN-1253 to SCN-1967 (after the base's SCN-1252). They are provisional and should be reconciled once at merge.
- Not edited: VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, `regression/manual.yaml` and RUNS.md.

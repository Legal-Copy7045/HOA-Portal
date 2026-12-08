# Handback: B084 area, bank and payments

**Branch:** `claude/b084-area-bank-payments-v2`. The force-push of the rebased
`claude/b084-area-bank-payments` was refused, so this is the coordinator's `-v2` fallback; the
old branch is stale.

**Based on:** `claude/b083-persona-suite` at bb3d2a0, i.e. 0.83.0 plus DECISIONS, the quality lint,
variants and the mutation check.

## What was walked

- **Scenario file:** `regression/scenarios/test_area_bank_payments.py`, 813 scenarios (812 pass,
  1 strict xfail).
- **Decision table:** `regression/scenarios/decisions_bank_payments.py`. Every persona is decided
  for each of the 31 new functions:
  - `allowed`;
  - `403` or `404`: the exact code, read from the views and confirmed by a probe of every persona
    on every page in the area;
  - `hidden`: the persona's own page opens but shows nothing of the matter;
  - `n/a`, with a reason.
- **Matrix wiring:** `matrix.py` takes each function's `who` and its `DECISIONS` entry (refused,
  n/a reason, permissions) from that table, so tests, matrix and mutation plan share one source.
- **Baseline:** all 14 area files are mapped and removed from `baseline_b083`.

| Catalogue file | Functions |
|---|---|
| dues_schedule_055 | dues.schedule_typed, .schedule_cancel, .schedule_budget, .upcoming_installments |
| capital_contribution_055 | capital_contribution.charge, .exemption, .seller_credit |
| finance_overview | finance.overview |
| bank_position_053 | finance.bank_tiles, finance.bank_connection_variants |
| one_money_055 | finance.one_money, finance.one_money_owners |
| finance_quickfix_055 | finance.quickfix_owner_words, _home_account, _deposits, _tax_card |
| bankfeeds | bank_feed.pages, .statement_import, .reversal, .matching, .simplefin |
| bank_connections_055 | bank_feed.connections |
| auto_match_checks_062 | bank_feed.auto_match_checks |
| bank_payments_owner_053 | payments.bank_processing, payments.delivery_variants |
| pay_panel_077 | payments.pay_panel, payments.saved_bank, payments.how_to_pay_variants |
| processing_costs_b076 | payments.processing_costs, payments.cost_cards, payments.how_to_pay_variants |
| saved_bank_076 | payments.saved_bank |
| stripe_difference_close_070 | payments.stripe_differences |

### Real pages

Every step goes through the page a person uses, signed in with password and authenticator code.
Some examples:

- typing and canceling the monthly amount;
- taking a budget to an open board meeting, then recording the board's votes on the agenda item
  (`board.open_meeting_items` keeps budgets off written consent, and a scenario proves it);
- recording a sale (Record a transfer) and deciding an exemption;
- the OFX upload, preview and commit;
- asking for and making an import reversal;
- matching on the bank feed;
- SimpleFIN refresh, link and sync, with the background job run as the worker would;
- adding and removing a connection on Keys and connections;
- coding bank lines on the month close;
- Pay online with Stripe faked, saving a bank, paying from it, removing it;
- proposing and confirming a Stripe difference;
- sending a statement;
- the owner asking for a resale certificate, then the manager opening its PDF.

Services are called directly only to set the scene, or where no page exists (the daily books
auto-match, the 15-minute and daily Stripe checks). Each such call says so in a comment.

### Outcomes asserted

- Records and states.
- Ledger lines in integer cents.
- Audit rows, with the event name, the actor, and no personal data. Descriptions, reasons, account
  numbers and the SimpleFIN key are checked absent from the audit log.
- Emails, by fact (recipients by persona, amounts, links, status words), never by tone:
  - the failed and the returned bank payment;
  - the saved bank;
  - the board told of a new connection;
  - the statement email, including the PDF attachment.
- PDFs: the resale certificate (the labeled reserve and items 1-13), and payment slips present or
  absent.

### Refusals

Each refusal asserts the exact status, and `nothing_happens` asserts no row, email or audit entry.
The exceptions are named:

- the own-matter refusal (`policy.own_matter_refused`, D65);
- the sysadmin's own access log (`sysadmin.request`).

### Variants

- **On the shared mechanism:** `matrix.VARIANTS["payments.how_to_pay_variants"]` covers checks
  accepted (yes/no/auto) × online payments (on/off), autopay (on/off), the credit card surcharge
  (0/300) and Show HOA costs (on/off). These are walked with `variants.cases`. MODULES is
  `payments/services.py` and `payments/costs.py`; the variants guard is green.
- **Local helper:** two settings aren't a rule, a feature or the notice choice, so they're
  declared in `LOCAL_VARIANTS` with their own guard:
  - the statement's delivery (email, or paper for an owner without a login);
  - the bank connection (feed, statement files only, none).
- **Not applicable, by design:** autopay, the surcharge and HOA costs with online payments off.
  These only exist while online payments are usable, so those groups fix online payments on.

### Repeatability

- No fixed dates: a budget starts next month, statements are last month's, transfers are 20 days
  ago.
- No network: Stripe and the SimpleFIN Bridge are the unit tests' fakes.
- Fictional data only.
- Results:
  - the whole file under `-n 3`: green;
  - the whole file in **reversed order, single process**: 812 passed, 1 xfailed;
  - single scenarios run alone: green.
  - the **whole persona suite** with `SCENARIO_SHUFFLE=8424 -n 3`: 2,058 passed and 1 xfailed
    (mine). There were 7 failures in other areas' files, none in mine:
    - Five in `test_people_governance_more.py` pass when run alone, so they are order-dependent
      under the shuffle: the records request 404s and the booking.
    - Two in `test_owner_comms_083.py`
      (`test_unmailed_letters_remind_on_day_3_then_every_3_days_at_most_3[president|manager]`,
      `assert [0, 1] == [0, 0]`) fail alone and on the untouched base bb3d2a0 too. They are
      pre-existing, likely tied to today's date (2026-12-08).

    All seven are for those files' owners.

## Bugs

- **Fixed:** none.
- **Strict xfail:** `test_a_transfer_recorded_by_the_system_records_the_contribution`. A transfer
  recorded by `SYSTEM` (demo seeding, the persona world) with a capital contribution rule set
  raises `ValueError`, because `CapitalContribution.recorded_by` is a non-null user.
  `record_on_transfer` already maps `SYSTEM` to `None` for its ledger lines and its audit row. The
  fix needs a migration (nullable `recorded_by`) or a rule that only people record sales, so I
  left it for the owner.

  The original brief said to use `xfail(strict=True)`. The persona suite's README now prefers a
  failing `found_bug` scenario in `test_found_bugs_<area>.py`; I kept the brief's form, and the
  integrator can move it.

## Behavior confirmed, not bugs (written into the scenarios)

- **Budgets need a meeting.** A budget can't go to written consent; it is decided at a meeting
  owners may attend (PA rule default `budget,special_assessment`).
- **Auditor and the seller's credit.** The auditor sees the capital contribution on the sold home
  but no "Seller has $X credit / Refund it" line (no `disbursement.propose`).
- **Manager and the tax card.** The manager's Finance overview has no tax card (`tax.view` is the
  board's and the auditor's).
- **Statement email vs. paper notices.** An owner who chose paper for official notices but has a
  login still gets the statement email. Statement delivery is its own choice
  (`community.services.statement_by_post`); paper goes to owners without a login, or to those who
  tick paper.

## Mutation check

`python3 -m regression.scenarios.mutate --no-side-effects --functions <the 28 functions with
permissions>` ran 64 mutants (a grant and a revoke per permission). The 3 variant functions name
no permission.

**First run: 76.6%** (49 killed, 15 survived). The survivors were of two kinds:

- **Gate before the permission.** Thirteen mutants granted a permission to `arc_reviewer`, the
  default choice, on pages that refuse that persona at an earlier gate (`bank_feed.view`,
  `books.view`, `capital_contribution.view`, `budget.draft`) before the permission under test is
  read. `TARGETS` in `decisions_bank_payments.py` now grants to a refused persona who passes the
  gate (the auditor or the manager). It also revokes from the persona who actually takes the step,
  e.g. the manager for `bank_feed.request_reversal`, and the auditor for `lot_ledger`, which also
  accepts `ledger.manage`.
- **Weak scenarios, now fixed:**
  - The My account wording scenario passed on a 403 page. It now asserts the page opens on the
    persona's own homes.
  - The SimpleFIN refusal never tried to sync. It now posts Sync on a linked account and checks
    nothing is queued.
- **Equivalent by design (2):** `grant:tax.view:arc_reviewer` and `revoke:tax.view:president`.
  The Finance overview picks its cards by the reader's role groups, not through `policy._check`,
  so a one-person mutant never reaches the tax card. The group rule itself is checked by the
  manager's "no tax card" scenario.

**Rerun of the 11 affected functions:** 28 mutants, 26 killed, 2 equivalent, 0 survived.

**Overall for the area:** 64 mutants, 62 killed, 2 equivalent; score 100%.

## Not walked, and why

- **Month close "Post all late fees"** (finance_quickfix_055): it needs the books' month-close
  fixture. Who sees the button is a unit test.
- **Statement import internals:** PDF statements read by Gemini, CSV/Excel column mapping,
  date-format ambiguity, closed-month refusal. These are parser and preview logic behind the
  walked import permission, and covered by unit tests.
- **Bank connection internals:** the Stripe financial-account provider, the SimpleFIN migration,
  and per-connection key entry under the two-person and pin rules. These belong to Keys and
  connections' own two-person flow and are unit and manual checks.
- **Setup-mode "approved alone" and the test-data reset auto-close:** the persona world is not in
  initial setup mode. Unit tests cover these.
- **Budget restatements, the provider-history strip, and phone layout and CSS:** no persona
  difference, or layout only.

## For the integrator

- Proposed IDs: `HANDBACK_area_bank_payments_ids.yaml`, SCN-1253 to SCN-2065, numbered after the
  suite's highest (SCN-1252). Other area builders number from the same point, so renumber on merge.
- `BASELINE_MAX` is untouched; lower it once every area has merged.

# Handback: B082 special assessment fixes

Branch `claude/b082-assessment-fixes` from `main` (v0.80.0). VERSION, CHANGELOG.md,
CLAUDE.md, regression/ids, regression/manual.yaml and regression/RUNS.md are not touched.

## 1. "It sent the emails but never queued up the mailing"

**Root cause.** `ledger.special_assessments.send_notice` emailed owners who consented to
electronic notice and only *counted* the others (`SpecialAssessmentNotice.paper`); nothing
ever created a `comms.Mailing`. The page and the worker's message then told the board that
"N home(s) need a paper copy (Paper mail)", but Paper mail had nothing for it, and the
assessment page has no "Prepare paper notice" button (unlike meetings and budgets).

**Fix.** `send_notice` now, in one transaction under an advisory lock
(`core.locks.lock(SpecialAssessmentNotice, sa.pk)`):
- refuses a second notice (as before, now race-safe);
- prepares one mailing through the new hook `comms.services.prepare_notice_mailing`
  (every owner `paper_mail_groups` says gets paper: no consent, or no address; one letter per
  home and address; `MailingAudience.PAPER`), wording from the new
  `special_assessments.paper_text` (the email without its signature line and site-name
  prefix; a purpose too long for one letter is shortened with a pointer to the portal);
- records the notice with the new `SpecialAssessmentNotice.mailing_id` (migration
  `ledger/0066_special_assessment_notice_mailing`, nullable id; None when nobody gets paper).

The mailing is an open mailing, so it shows on Paper mail and the board/manager My items
like any other. The assessment page links "the paper copy on Paper mail" (board/manager
with `mail.print` only). The worker run (`ledger.special_assessment_notice`) stores the
mailing id with "recorded", so a resumed run never prepares a second one; its message now
says the paper copy is waiting on Paper mail. Wording on the button's confirm and on the
board My item updated. It is *not* sent through a print-and-mail service automatically
(the president's letter path does the same): the board prints or sends it from Paper mail.

Also fixed while there: the worker's notice emails were not marked as official notices,
so a hard bounce did not ask for a paper copy (D74). `deliver_notice` now sends inside
`mail_kind(NOTICE)`. The direct (non-worker) path still uses `notify.send_now`, which sends
after commit, outside any `mail_kind` block; the page always uses the worker, so only
programmatic callers (the simulation pack) are affected.

**Other notices checked** (`owner_notice_recipients` / notice senders):
- Meeting notice (`governance.services.send_notice`) and budget notice
  (`ledger.services.send_budget_notice`): same shape (emails sent, paper counted), but each
  has a deliberate manual "Prepare paper notice(s)" step on its page (D55; the worker message
  points to it; for meetings a My item appears once prepared and not marked mailed).
  **Not changed**: auto-preparing would duplicate that step and change a designed flow.
  Owner decision suggested: should these also prepare the mailing automatically, or at least
  put "Prepare the paper notice for <meeting/budget>" on My items until one exists?
- President's letter (`governance.presidents_letter`), daily summary paper batch, address
  change letter, previous owners' notice, collection letters: already create a mailing. OK.

## 2. "The special assessment doesn't show in the account..."

**Root cause.** `ledger.services.upcoming_charges(installments=True)` listed special
assessment installments only up to the end of the third month of dues listed (finance
review P8), so an assessment due later did not appear in "Upcoming charges"; the credit
projection never reached it; the dashboard's next-payment line read dues only; and nothing
said whether autopay pays a row. The charges themselves are posted correctly
(`post_due` on each due date): **no missing charge found**, nothing about charging changed.

**Fix (display only).**
- `upcoming_charges(installments=True)`: every installment not posted yet, however far
  ahead (`_upcoming_specials`); dues stay three months listed, but the dues of later months
  up to the last installment are followed unlisted so the credit is drawn down in date order
  over everything that will post ("covered by credit" on a far installment is what the
  open-item allocation will do). Payment plan installments keep the old horizon
  (`_upcoming_plan_installments`). Default callers (statements, letters, opening
  statements) are unchanged: no installments.
- `UpcomingCharge.autopay` (None / True / False), set by the new
  `payments.autopay.mark_upcoming` (with `paying(lot_id)`: feature on and autopay ON, not
  paused). Per finance.md D46/D47 autopay charges only the month's assessment, so dues read
  "paid by autopay" and special assessment / plan installments "not paid by autopay"
  ("autopay pays only the monthly charge, so pay this yourself"). Nothing marked while
  autopay is off or paused (the autopay status line already says so).
- Dashboard (`core.dashboard_zones.next_payment`): the next payment is everything due on the
  first date ahead (dues and/or an installment, plan installments excluded), summed, covered
  only when the credit covers every part; the line names the installment and says
  "Autopay pays it." / "Autopay pays $X of it (the monthly charge), not the special
  assessment, so pay that part yourself." / "Autopay doesn't pay special assessments, so
  pay it yourself."
- Changed earlier behavior: `test_upcoming_charges_include_special_and_plan_installments`
  asserted the June installment was *not* listed; it now asserts it is (owner's request).

## Manual and help (coordinator addition, 2026-12-07)

- `docs/manual/owners.md`: Upcoming charges (every installment, credit order, paid / not paid by autopay, dashboard next payment).
- `docs/manual/finance.md`: special assessments row (notice prepares the paper copy; owners see installments; autopay never pays them); automatic payments line.
- `docs/manual/board.md`: Paper mail, where mailings come from (the special assessment notice).
- In-portal help `community/help.py` (How it works, ways to pay): special assessment installments are never paid automatically; Upcoming charges marks which are.

## Persona scenarios for the 0.83.0 persona suite

1. **Board member levies and notices** (board, desktop): Finance overview → Special assessments → New: title, purpose, $40,000 total, two installments (one 5 months ahead), resolution reference → Levy → Send the owner notice. Expect: progress panel finishes "Notice emailed to N address(es). A paper copy for M owner(s) is waiting on Paper mail…"; the assessment page links the mailing; Paper mail shows one open mailing (letters only for homes without email consent); My items shows the open mailing. Side effects: one `SpecialAssessmentNotice` with `mailing_id`; audit `special_assessment.notice_sent` and `mailing.created` (counts only); emails marked as official notices.
2. **Double press / restart** (board): press Send twice, or let the worker fail part way and press again. Expect: one notice, one mailing, no address emailed twice.
3. **Everyone on email** (board): all owners consented. Expect: notice sent, no mailing, the page says 0 need paper and shows no Paper mail link.
4. **Manager** (manager): opens the assessment page (no Send button), opens Paper mail and prints / marks the prepared mailing mailed. Expect: allowed; cannot send the notice (403/404).
5. **Paper owner** (owner without email consent): receives nothing by email; after the board mails the letter, the home's mailing shows mailed. Owner cannot open the Paper mail mailing (404).
6. **Owner with credit, no autopay** (owner, phone): $86.00 credit; installment due before next month's charge. Expect: My account → Upcoming charges lists the installment first "covered by credit", then the monthly charge not covered, then the later installment; dashboard "$86.00 credit … Your next payment is $50.00 on <date> (Pond dredging – installment 1 of 2). Your credit covers it." No autopay marks.
7. **Owner with monthly autopay** (owner, desktop and phone): Expect: monthly rows "paid by autopay", installment rows "not paid by autopay … pay this yourself"; when an installment falls on the dues day the dashboard says "Autopay pays $X of it (the monthly charge), not the special assessment, so pay that part yourself." Side effect: none; the next autopay charge amount is unchanged.
8. **Owner with paused autopay**: no per-row marks; the autopay line says Paused.
9. **Owner B** (another home): sees only their own installments (a custom-share assessment on home A only never appears for B); B's URL tampering on A's statement/slip pages stays 404.
10. **Buyer after a sale** (new owner): installments posted on the seller's account read "Before your ownership"; future installments appear in the buyer's Upcoming charges.
11. **Help page** (owner, feature owner_help on): How it works → paying says special assessment installments are never paid automatically.

## Files

- `ledger/special_assessments.py` (send_notice, paper_text, deliver_notice, docs, My item text)
- `ledger/models_finance_gaps.py`, `ledger/migrations/0066_special_assessment_notice_mailing.py`
- `ledger/background_kinds.py` (mailing id in the run, message)
- `ledger/finance_gaps_views.py`, `templates/ledger/special_assessment_detail.html`
- `comms/services.py` (`prepare_notice_mailing`)
- `ledger/services.py` (`upcoming_charges`, `_upcoming_specials`, `_upcoming_plan_installments`, `UpcomingCharge.autopay`)
- `payments/autopay.py` (`paying`, `mark_upcoming`)
- `ledger/views.py`, `templates/ledger/my_account.html`
- `core/dashboard_zones.py` (`NextPayment`, `next_payment`, line wording)
- `docs/claude/finance.md`, `docs/claude/comms.md`, `docs/manual/{owners,finance,board}.md`, `community/help.py`
- Tests: `ledger/tests/test_assessment_fixes_082.py`, `payments/tests/test_assessment_autopay_082.py`, `ledger/tests/test_dues_schedule.py` (one assertion)
- `regression/catalogue/assessment_fixes_082.yaml`

## New test node ids

- `ledger/tests/test_assessment_fixes_082.py::test_notice_queues_the_paper_mailing_once`
- `ledger/tests/test_assessment_fixes_082.py::test_nobody_on_paper_means_no_mailing`
- `ledger/tests/test_assessment_fixes_082.py::test_the_worker_run_queues_one_mailing_even_when_it_resumes`
- `ledger/tests/test_assessment_fixes_082.py::test_audit_unchanged_and_without_personal_data`
- `ledger/tests/test_assessment_fixes_082.py::test_only_the_board_sends_and_owners_never_reach_the_mailing`
- `ledger/tests/test_assessment_fixes_082.py::test_installments_beyond_three_months_are_in_the_schedule`
- `ledger/tests/test_assessment_fixes_082.py::test_credit_is_drawn_down_over_installments_in_date_order`
- `ledger/tests/test_assessment_fixes_082.py::test_dashboard_next_payment_adds_an_installment_due_with_the_dues`
- `ledger/tests/test_assessment_fixes_082.py::test_owner_b_never_sees_owner_a_schedule`
- `ledger/tests/test_assessment_fixes_082.py::test_showing_the_schedule_posts_nothing`
- `payments/tests/test_assessment_autopay_082.py::test_autopay_state_on_each_upcoming_charge`
- `payments/tests/test_assessment_autopay_082.py::test_dashboard_next_payment_says_what_autopay_pays`
- `payments/tests/test_assessment_autopay_082.py::test_marking_changes_nothing_autopay_charges`

## Catalogue entry (regression/catalogue/assessment_fixes_082.yaml)

1. "Sending a special assessment's owner notice prepares its paper copy on Paper mail (one
   mailing for every owner who gets notices on paper, linked from the assessment's page,
   waiting on My items), once per assessment in the same transaction as the notice record,
   also when the worker run resumes; nobody on paper means no mailing; audit carries counts
   only (B082)"
2. "My account's upcoming charges list every special assessment installment not posted yet,
   however far ahead, with due date and amount; the credit is drawn down in date order over
   the dues (also unlisted months) and installments; the dashboard's next payment counts an
   installment due on or before the next monthly charge; owner B never sees owner A's
   schedule; showing it posts and audits nothing (B082)"
3. "With autopay on, each upcoming charge says whether autopay pays it ... what autopay
   charges is unchanged (B082)"

`since: "0.82.0"` is a guess at the release; adjust when the release number is set.
New check IDs for `regression/ids/` are left to the release (not edited here).

## Suggested manual check (for regression/manual.yaml)

On portal-dev, with one test owner on email consent and one without: levy a special
assessment with two installments, one more than four months ahead; press Send the owner
notice. Check (a) Paper mail lists one new open mailing with a letter for the paper owner's
home only, and the assessment page links to it; (b) the paper owner's letter prints
correctly in a #10 window envelope (wording, installment list, no "-- " signature line);
(c) as an owner with autopay on and a credit, My account's Upcoming charges show both
installments with "not paid by autopay" and the dues "paid by autopay", the credit badge on
the right rows, and the dashboard's next-payment line reads sensibly on a phone.

## Uncertainties

- Meeting and budget notices left as designed (manual prepare step); owner decision above.
- A 60-installment assessment lists up to 60 rows in Upcoming charges (the owner asked for
  the installments to appear; a "show more" could follow if it is too long).
- The commit trailer: the task named session `..._017GZi7sFS46mkN4qAXzcg9x`; the session's
  own attribution says `..._017GZi7tD9QdTXU3YzWJygA3`, which is what the commit uses.
- The non-worker `send_notice` path emails via `send_now` (after commit) without the
  official-notice mark; only the worker path (used by the page) is marked.

## Checks run (local Postgres 16)

- `ruff check . && ruff format --check .`: clean.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest -n 4` over the new tests, `core/tests/` (incl. `test_url_matrix.py`, `test_us_english.py`, `test_query_budget.py`), `comms/tests/test_papermail.py`, `ledger/tests/test_ledger.py`, `community/tests/test_accounts.py`, `community/tests/test_terms.py`, `payments/tests/test_autopay.py`, `payments/tests/test_my_account_layout.py`: 6202 passed, 6 skipped (shellcheck not installed), 3 failed, then fixed and rerun green:
  - owner dashboard 73 queries over its budget of 72: the dashboard's next payment no longer fetches payment plan installments (`upcoming_charges(plans=False)`); now within budget, budget unchanged;
  - my own "posts nothing" test counted the dashboard-visit audit row; it now checks that no money, assessment, mail or autopay audit action is written;
  - `core/tests/test_template_db.py` failed only against a reused template built before migration 0066; it passes on a fresh template.
- Also green: `ledger/tests/test_finance_gaps.py`, `ledger/tests/test_sa_notice_background.py`, `ledger/tests/test_dues_schedule.py`.
- Not run locally: the whole suite (CI, `ci-result`).

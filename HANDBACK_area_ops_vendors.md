# Handback: persona suite, area ops/vendors (B084)

Branch **`claude/b084-area-ops-vendors-v2`**, rebased onto `claude/b083-persona-suite` at
02b8eb3 (0.83.0, with the matrix decisions, the quality lint, the mutation check and the settings
variants). Only this area's files are on top, plus one product fix.

The first branch, `claude/b084-area-ops-vendors`, merged the pre-rebase base and is superseded.

## In numbers

- **New files**
  - `regression/scenarios/test_area_ops_vendors.py`: 783 scenarios, 21 functions.
  - `regression/scenarios/test_found_bugs_ops_vendors.py`: 2 found-bug scenarios (strict
    expected failures).
- **Matrix:** 21 `FUNCTIONS`, each walked for all 33 personas. Each has a `DECISIONS` entry with
  refused personas, permissions and mutation targets. There are `VARIANTS`, `MODULES` and
  `NOT_VARIANTS` entries for the five functions that read settings.
- **Mutation check:** 100%. 42 killed, 1 equivalent with its reason, 0 survived, of 43 mutants.
- **Runs**
  - My files with the guards, under seeds `SCENARIO_SHUFFLE=17` and `90210`: green.
  - The whole persona suite under seed 8421: 2029 passed and 2 xfailed. Four failed:
    - two of mine, now fixed;
    - two in `test_people_governance_more.py`, which pass alone (see "Base flakiness" below).
- **Checks:** ruff is clean. The quality lint, the catalogue guard and the variants guard pass.

## How the bar is met

- **Every persona decided.**
  - `OUTCOMES` in the test file gives every persona an outcome for every function:
    - `allowed`
    - `refused 403` (no permission)
    - `refused 404` (out of scope)
    - `refused away` (no signed-in session: sent to sign in or to finish enrolling)
    - `refused hidden` (the page opens without that part)
    - `n/a: <reason>`
  - `matrix.DECISIONS` is generated from it.
  - `test_every_persona_is_decided_for_every_function` checks that the two agree and that each
    `who` is all 33.
- **Exact refusal, and nothing happened.**
  - The codes come from a probe of every persona on every page.
  - Each refusal also asserts no record, email, task or audit row, using `effects` or a
    database read.
  - The own-matter refusal (D65) is asserted with its audit row and actor.
- **Outcomes, not only codes.**
  - Records and their fields, with money in integer cents.
  - State changes.
  - The audit row: event, actor, and no typed words, addresses or digits.
  - Emails by recipient persona and their facts: WO number, amount, status word, link. No
    tone wording.
  - PDF content: the WO number, the request, the amount "not to exceed", the quote reference,
    and no owner name.
- **Real pages.**
  - Personas act through the views, signed in with a second factor.
  - Services are used only for set-up, the worker's jobs and the board's outgoing mail.
    Each such call is commented.
- **Variants.**
  - `variants.cases` walks: the switches for work orders, vendor onboarding, vendor reviews,
    help and texts; online payments with autopay; the notice consent rule; the 1099 threshold;
    the security level (W-9 approvals: 2 at High, 1 otherwise); and setup mode (the recorder
    approves alone, D112).
  - The mode (Board/Homeowner) and the digest frequency are a person's own choices, not
    portal settings, so they are walked with a local `@walks` helper and its own guard.
  - Settings read on these paths that are not variants have a reason in `NOT_VARIANTS`.

## Mutation check

- **Default run:** 43 mutants, 86%. All six survivors were real gaps, now fixed or
  explained:
  - **The W-9 view and incident management grants** went to the ARC reviewer, who is
    refused earlier by another permission. They are now targeted at the real boundary: the
    manager gains `vendor.w9_view`, the auditor gains `incident.manage`. Both are killed.
  - **"What happened" revokes:** the scenario now asserts the money and request rows by
    role. `finance.view`, `request.manage` and `lot.view_all` revokes are killed.
- **The one equivalent:** `revoke:arc.view_all:president`. The page opens on any of four
  permissions, and the persona world has no submitted ARC request, so there is no ARC row to
  lose. ARC rows are covered in `core/tests/test_board_activity.py`.
- **Hand checks:** an earlier hand-made run also killed the own-matter mutant (refusal removed
  from `send_to_vendor`) and the `system.run_task` grant to the board.

## Bug fixed

- **Problem:** with Work orders switched off, Send Work Order, its PDF preview and the work
  order's files still answered, and the send still emailed the vendor.
- **Fix:** `core/features.py` now gates `work_order_send`, `work_order_pdf` and
  `work_order_file`. This only tightens access.
- **Tests:** a unit test in `operations/tests/test_work_order_send.py` and the
  `feature:work_orders` variant. The feature, work-order and URL matrix tests pass (1374).

## Bug found, not fixed (owner's call)

- **What:** the board cannot save a governing rule that holds codes. Two are affected:
  - `tax.1099_misc_categories`, e.g. `5100`;
  - `tax.nonqualifying_accounts`, even its own default `6400 6900`.
- **Probably also:** the office duty texts (`office.*_duties`) go through the same check
  (from the code, not walked).
- **Cause:** `community.rules.validate_value` applies the charge-name check ("one or two plain
  words, letters only", `community/terms.py:VALID`) to every free-text rule without choices.
- **Why not fixed here:** the fix loosens what the board may enter for governing rules.
- **Recorded as:** two `found_bug` scenarios, strict expected failures, in
  `test_found_bugs_ops_vendors.py`. The 1099-MISC variant waits for the fix (`NOT_VARIANTS`
  says so).

## Base flakiness (for the persona-suite builder)

These two failed in the shuffled whole-suite run (seed 8421) and pass alone:

- `test_people_governance_more.py::test_owners_and_tenants_request_a_booking_and_a_board_member_confirms[sole_owner-sole_owner]`
- `test_people_governance_more.py::test_the_board_and_manager_report_and_notice_a_violation[manager]`

They are not in this area's files, and I didn't touch them.

## Observations (not changed)

- An owner of two homes is offered only their first home in My profile's "Same as my home's
  address".
- The Board emails (digest) choice is offered to staff as well as the board (`has_board_work`);
  the catalogue says "per board member".
- A former owner gets 404 on their sold home's history.
- The persona world has no online payments, so the arrears owner's money step leads to How to
  pay.

## Not walked, and why

- **The committee member's reviews-first dashboard:** needs a submitted ARC request, so it is
  left to the ARC area. The ARC reviewer's two modes are walked.
- **Review photos, merging businesses, review reports:** board pages with no persona
  difference beyond the decide scenarios.
- **Server-script parts** (compose files, the restore and update scripts, the watcher, the
  board-effort walkthrough): tooling with no persona.

## IDs

`HANDBACK_area_ops_vendors_ids.yaml` proposes 785 IDs, SCN-1253 to SCN-2037, numbered after the
base's SCN-1252. The integrator renumbers them across areas.

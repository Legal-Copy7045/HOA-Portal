# Handback: persona suite, area ops/vendors (B084)

Branch **`claude/b084-area-ops-vendors-v2`**, built on `claude/b083-persona-suite` at 0522820
(0.83.0 with output capture) with only this area's files on top. The first branch,
`claude/b084-area-ops-vendors`, merged the pre-rebase base and is superseded; it was not
force-pushed.

New file `regression/scenarios/test_area_ops_vendors.py`: **773 scenarios** for **21 functions**,
written to the owner's quality bar of 2026-12-08.

## How the file meets the bar

- **Every persona decided.** `DECISIONS` gives each of the 33 personas, for each function:
  - `allowed`
  - `refused 403` (no permission) or `refused 404` (out of scope)
  - `refused away` (no signed-in session: sent to sign in or to finish enrolling)
  - `refused hidden` (the page opens without that part)
  - `n/a: <reason>`
  
  The allowed and refused scenarios are parametrized from it.
  `test_every_persona_is_decided_for_every_function` checks it is complete and that each
  `matrix.py` entry expects all 33 personas.
- **Exact refusals, and nothing happened.** The codes come from a probe of every persona on
  every page. Each refusal asserts the exact answer, plus no record, email, task or audit row.
  The own-matter refusal (D65) is asserted with its audit row and actor.
- **Real outcomes.** Allowed cases assert the outcome:
  - records and their fields, with money in integer cents
  - state changes
  - the audit row: event name, actor, no typed words, addresses or digits
  - emails by persona and recipient, with their facts (WO number, amount, status word, link)
  - PDFs by their content (WO number, request, amount "not to exceed", quote reference, no owner name)
- **Real pages.** Each persona signs in with a second factor and acts through the views:
  - write and decide reviews
  - record and approve W-9s
  - enter and approve quotes
  - send work orders
  - declare, work and close incidents
  - restart and restore
  - switch features on the Features page
  - choose the digest in My profile
  
  Services are called only for set-up or where no page exists (the worker's jobs, the board's
  outgoing mail, the rules service). Each such call says so in a comment.
- **Variants.** `VARIANTS` lists the settings that change a function; `@variant` marks each
  scenario that walks a state, and `test_every_variant_state_is_walked` checks that every
  declared state has one:
  - feature switches on and off: `work_orders`, `vendor_onboarding`, `vendor_reviews`, `owner_help`
  - Board vs Homeowner Mode
  - digest frequency: Immediately, daily, weekly
  - 1099 threshold: the default ($2,000.00: one cent under is not listed) and lowered
  
  This is a local stand-in; it moves to the suite-wide variants mechanism when that lands.
- **Repeatable.**
  - Dates are relative to the world's day: the 1099 year is last year and the package is this
    year. The restore point is a listed name, not a date the test depends on.
  - No network.
  - Passes under `-n 4`, under `-n 3` in reversed order (a local plugin that reverses collection
    order), and alone. Alone, `test_after_a_board_member_approves_the_quote_the_authorized_work_order_is_sent[treasurer]`
    passed; the other three (digest weekly, reviews off for the manager, 1099 refused to the
    vendor) are being run alone at handback; results go to the coordinator.

## Mutation checks (rules broken on purpose, then restored)

| Rule broken | Scenario that went red |
|---|---|
| `vendor.w9_view` given to the manager (`core/policy.py`) | `test_everyone_else_is_refused_the_w9_and_its_number[manager]` |
| `vendor_review.moderate` given to the manager | `test_everyone_else_is_refused_deciding_a_review[manager]` |
| `system.run_task` given to the board | `test_everyone_else_is_refused_restarting_or_restoring[president]` |
| Own-matter refusal removed from `send_to_vendor` (`operations/work_order_send.py`) | `test_a_board_member_is_refused_sending_their_own_homes_work_order[president]` |
| The feature gate below, before the fix | `test_with_work_orders_switched_off_no_work_order_page_answers` |

All four went red together in one targeted run, and the code was restored with `git checkout`.

## Functions and catalogue files

| Function | Catalogue files |
|---|---|
| `ops.work_order_send` | work_order_send, workorders_060 |
| `vendors.w9_record`, `vendors.w9_view`, `vendors.1099_list` | vendor_tax_forms |
| `vendors.reviews_write`, `vendors.reviews_read`, `vendors.reviews_decide` | vendor_reviews |
| `ops.background_runs` | background_work |
| `ops.server_tasks` | ops_043, ops_045 |
| `ops.provider_tests`, `ops.incidents`, `ops.home_history`, `ops.vendor_history` | ops_050 |
| `dashboards.modes`, `dashboards.homeowner_home`, `dashboards.activity` | dashboards_069, dashboard_hub_057, dashboard_plain, owner_home_todos_0642 |
| `dashboards.board_digest` | dashboard_digest_effort_049 |
| `help.getting_started`, `help.board_text`, `help.ask_board` | owner_help |
| `people.profile_home_address` | ops_0650 |

All 15 files are removed from `baseline_b083`; the catalogue guard passes. `BASELINE_MAX`
stays at the base's 86 so that parallel area branches merge cleanly.

## Bug found and fixed

- **Problem:** with the Work orders feature switched off, Send Work Order (`work_order_send`),
  its PDF preview (`work_order_pdf`) and the work order's files (`work_order_file`) still
  answered, and the send still emailed the vendor. They were missing from the feature's page
  list. The rule is that a switched-off feature's pages answer 404 for everyone.
- **Fix:** the three names are added to the `work_orders` feature in `core/features.py`. It
  only tightens access; no rule changes.
- **Tests:** a unit test in `operations/tests/test_work_order_send.py`, plus the persona variant.
- `core/tests/test_features.py`, both work-order test files and `core/tests/test_url_matrix.py`
  pass (1374 tests).

No xfails.

## Observations (not changed)

- An owner of two homes is offered only their first home as "Same as my home's address"
  (`community/profile_views.py:_home_address`).
- The Board emails (digest) choice is offered to the manager, the auditor, ARC reviewers and
  the sysadmin as well as the board (`has_board_work`). The catalogue line says "per board
  member"; the scenarios follow the code.
- A former owner gets 404 on their sold home's history. The history doc speaks of an owner's
  "own era"; today's behavior is recorded, with no rule change.
- The persona world has no online payments, so the arrears owner's money step leads to How to
  pay; no persona walks Pay now.

## Not walked, and why

- **The committee member's reviews-first dashboard:** it needs an ARC request submitted through
  the ARC workflow, so it is left to the ARC area. The ARC reviewer's two modes are walked.
- **Review photos, merging businesses, reports:** they are board pages with no persona
  difference beyond the decide scenarios. Unit tests cover them.
- **Server-script parts** (compose files, the restore and update scripts, the watcher, the
  board-effort walkthrough): tooling with no persona.

## IDs

`HANDBACK_area_ops_vendors_ids.yaml`: 773 proposed IDs, SCN-1072 to SCN-1844, numbered after
the base's SCN-1071. The integrator renumbers them across areas.

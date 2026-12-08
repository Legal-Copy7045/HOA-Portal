# Handback: B084 area "people and setup"

The work is on branch **`claude/b084-area-people-setup-v2`**. It is rebased onto `claude/b083-persona-suite` at da980c4, which already includes 0.83.0, the quality guard and the mutation tool.

The coordinator asked for a force-push to `claude/b084-area-people-setup`, but the force-push was blocked. Following the fallback in the brief, the rebased work went to `-v2`. The old branch still holds an early, unrebased draft: ignore or delete it.

## What was walked

All scenarios are in `regression/scenarios/test_area_people_setup.py`:
- 17 new functions in `matrix.FUNCTIONS`, each with its entry in `matrix.DECISIONS`.
- 13 catalogue files removed from `baseline_b083`; it now has 73 entries.
- `register_import.yaml` was already mapped. I added `register.conflicts` to cover what was still missing there.

| Catalogue file | Function(s) |
|---|---|
| address_045 | `home_picker.suggest` |
| fresh_checks_059 | `fresh_check.sensitive` |
| home_town_line_0641 | `community.town_line` |
| person_merge_064 | `person.merge` |
| recovery_shorten_048 | `recovery.shorten` |
| register_import | `register.conflicts` |
| rollout_055 | `rollout.invite` |
| settings_048 | `settings.zone_logo_records` |
| settings_060 | `settings.page` |
| setup_wizard | `setup.wizard` |
| setup_parts_069 | `setup.progress` |
| wizard_order_064 | `setup.order` |
| view_as_person_055 | `preview.view_as_person` |
| welcome_offices_preview_056 | `welcome.letter`, `welcome.own_letter`, `offices.duties`, `offices.read`, plus parts of `rollout.invite` and `preview.view_as_person` |

## How it meets the quality bar

1. **Outcomes.** Allowed scenarios assert:
   - the records and their fields (money in cents, dates, types, who proposed or decided);
   - state transitions;
   - the audit row: the event, the actor, and that no personal data appears in its metadata;
   - emails: recipients by persona, plus facts only (subject keywords, link targets, no number or address leaked). Tone wording is not asserted, ahead of the 0.85.0 wording pass;
   - PDFs: the welcome letter and printed invitation (content order, the code), and the after-sale `welcome-letter.pdf` carrying the home's address.
2. **Refusals.** The probe of every persona on every entry point showed what to expect:
   - a signed-in persona without the permission always gets **403**; no 404 occurs on these board pages;
   - anonymous visitors go to sign-in;
   - the unenrolled login's first page closes its setup window ("setup expired") and later pages go to sign-in.

   Each refusal scenario asserts that exact answer, then that nothing happened: no record, no email, no state change, and no success audit row. Own-matter refusals (D65) also assert the audited `policy.own_matter_refused` row.
3. **Every persona is decided.** The `who` of every function is every login plus the anonymous visitor. The refused list is in `matrix.DECISIONS`; the n/a reason covers the four personas without a login of their own. For `setup.progress` and `setup.order`, n/a means "the Setup guide is the board's; refusals are walked in `setup.wizard`". The refusal scenarios are parametrized from `DECISIONS`, so a change there changes the walk.
4. **Repeatable.** Dates are relative to today, or fixed on the 10th of next month. Fresh and stale second-factor checks come from the persona's own session, whose entry is aged or dated now; they are never switched off. Nothing depends on another scenario's data. Shuffled and single-test runs are listed under Runs.
5. **Real entry points.** The scenarios use the pages: home picker, violations, neighbors, resale, person role, office and ownership forms, the reset pages, contact removal, My profile, the town line, merge confirm, decide and undo, recovery propose and decide, register upload, check and run, the ledger's monthly posting, rollout send, letters, mailed and remind, the invite code, community and rule saves, branding, Setup guide steps (Features, People and access), View as and Preview as owner, letters settings and preview, and Who can do what.

   Services are called only to set up a scenario: a person or home record, a phone on someone's record, a recovery the owner started, the security level, setup mode on, and a rule value whose page is walked elsewhere. Two steps have no page and also use services: the invitation email (the worker's job) and the weekly board nudge (a scheduled job). Each such call carries a comment saying why.
6. **Tests can fail.**
   - **Mutation check** (`python3 -m regression.scenarios.mutate --function <key> --no-side-effects`) on all 17 functions: **33 mutants, 32 killed, 1 equivalent, 0 survived.** Each kill names the scenario that caught it.
     - On the first run, the ARC reviewer granted `portal.preview_as_owner` alone survived. The refusal scenario now also tries the home's Preview as owner, and that mutant is killed.
     - `grant:person.manage:arc_reviewer` is recorded as equivalent: both preview routes need `portal.preview_as_owner` first.
     - Targets name the persona who actually acts: the secretary starts the sign-in reset and the treasurer approves the shorter wait.
   - **Hand-made rule breaks** for the functions without permission mutants and for side effects: see the next section.
7. **Readable.** Test names give the persona, the action and the outcome. There is one behavior per scenario, and shared setup lives in helpers and fixtures.
8. **Variants**, a local stand-in until the suite's `variants` mechanism lands. `VARIANTS` and `@covers` record which scenario walks which setting state, and a guard requires every declared state to be walked:
   - setup mode on and off: merge, recovery shortening, setup progress;
   - security level High, Medium and Low: the fresh-check window, a merge with history, recovery shortening, a waiting loosening's Agree;
   - Setup guide step states: to do, completed, skipped, switched off;
   - phone sign-in codes on and off (D164);
   - first-month proration on and off (D175);
   - welcome after a sale on and off;
   - test system on and off for View as a person.

## Hand-made rule breaks (each made, a scenario went red, then restored)

Each break was made in the product code, the scenarios named here were run, and the code was restored. All five were caught:

| Break | Caught by |
|---|---|
| Home picker: a former owner gets suggestions (`community/home_picker.py`) | `test_no_current_community_role_gets_no_homes[former_owner]` |
| Self-grants allowed (`_refuse_self_grant` does nothing) | `test_a_fresh_board_member_still_cannot_grant_themselves_a_role_office_or_home[president, director]` |
| Setup mode never ends by itself (`setup_mode.check_complete`) | `test_finishing_the_last_work_step_ends_initial_setup_mode[on]` |
| Recovery shortening tells no board member (`recovery_shorten._notify`) | `test_the_president_proposes_a_shorter_wait_and_the_owner_and_board_are_told` |
| Office duties refused as one or two words (the B084 fix reverted) | `test_a_board_member_records_an_offices_duties_in_the_setup_guide[president, treasurer, secretary, director]` |

## Product bugs found and fixed (small, with tests)

1. **No board could record an office's duties (D158).** `community.rules.validate_value` applied the one-or-two-word check meant for `charge.term` to every free-text rule. That refused the board offices' duties ("a sentence or two, with the article") and `tax.nonqualifying_accounts` (account numbers), on the Setup guide, Community settings and configuration import.
   - Fix: only `TERM_RULES` (`charge.term`) keeps the word check. Other free-text rules take one line of plain text of up to 200 characters, the column's length. `community/docread.py` says the same.
   - Tests: `community/tests/test_rule_text_values.py`, plus the scenario `test_a_board_member_records_an_offices_duties_in_the_setup_guide`. Reverting the fix turns that scenario red (see above).
2. **Who can do what linked "Record the offices' duties" to the wrong Setup guide step.** It pointed to Meetings and voting, but the duties have been on "Records, resale and board offices" since 0.69.0.
   - Fixed in `templates/core/role_map.html`.
   - `core/tests/test_office_duties.py` updated.
   - `docs/manual/board.md` updated.

Neither fix touches a security, legal or governance rule, and no page was removed.

## Expected-to-fail scenarios

None.

## Noted, not changed

- **View as a person and the manager.** The catalogue says the board and the manager start it. The person page's start needs `person.manage`, which is board-only, so the manager gets 403 there. The manager does start it from a home's Preview as owner. The scenario walks it that way and asserts the person page's 403. The catalogue wording could say "the manager, from a home".
- **Proration off (D175).** With "Prorate a new home's first month" off, a first owner from the 10th owes nothing that month and the whole charge from the next. The scenario asserts this as documented.
- **`BASELINE_MAX`** in `test_catalogue_guard.py` is left at 86 (73 entries now). Lowering it would conflict with the other area builders; the coordinator can lower it after merging.

## Not walked

These are covered by unit tests and are not role-specific:
- logo SVG sanitising;
- the register's zip-bomb and macro refusals;
- IMb routing digits;
- the `import_register` command.

## Runs

- `pytest regression/scenarios/test_area_people_setup.py regression/scenarios/test_catalogue_guard.py -n 8`: 525 passed (518 scenarios and the guard; the last change, the Preview as owner refusal, was also re-checked by the mutation run)
- With `SCENARIO_SHUFFLE=<seed>`: seed 8413, `-n 6`: 525 passed
- Single scenarios run alone: 7 chosen across sections (a step state, recovery approval, proration on, setup mode ending, phone codes off, the unenrolled refusal, the variants guard): all passed one at a time
- `test_scenario_quality.py`: no problems in this file. The guard's other failures are in other builders' files, not this one.
- Changed areas' unit tests (setup wizard, order, values, guard, documents, the new rule-text tests, PA law, settings page, terms, config transfer, setup parts, office duties, role map): 303 passed.
- `regression/run.py --stage ci`: clean apart from a lint finding in my file, since fixed; `ruff check . && ruff format --check .` is clean.

## Proposed IDs

`HANDBACK_area_people_setup_ids.yaml`, numbered after the highest issued IDs. The coordinator renumbers them if they collide with another builder's.

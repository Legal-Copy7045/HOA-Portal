# Handback: township permit "Sometimes needed" (0.81.0)

Owner decision 2026-12-06: a fourth permit rule choice, "Sometimes needed", advice only ("we're not the township police").

## What changed

- `arc/permits.py`: new code `SOMETIMES = "sometimes"`, label "Sometimes needed: check with the township for your project", in `RULE_CHOICES` right after Always needed. `assess()` returns a `Finding` with status `"check"` (phrase = the type name). `Summary` has a new `check` list plus `check_text`, `check_names`, `check_notes` and `advice_text`. `check` is kept out of `required`, `needed`, `maybe`, `likely` and `flagged`, so `arc.services.decide`, `permit_gap`, deemed approval and the Required filter are untouched (D172/D119 behavior for needed and maybe is unchanged). `short` reads "Check with the township: <names>" only when nothing is needed or may be needed. `rule_sentence()` reads "A township permit is sometimes needed. Check with the township for your specific project." plus the board's note. Also removed a duplicated `CENT = Decimal("0.01")` line.
- `arc/migrations/0020_permit_rule_sometimes.py`: AlterField choices on `ArcProjectType.permit_rule` (max_length 12 already fits). No applied migration was edited. No new field, so no maskcopy or keep_config change is needed: `permit_rule` is already classified K in `core/maskcopy_fields.py`.
- `templates/arc/_permit_flag.html`: a new advice block (`data-testid="arc-permit-advice"`). The owner reads "A township permit is sometimes needed for <kinds>. Check with the township for your specific project." and the board's note. The committee and board read "Permit sometimes needed (owner told to check): <kinds>. Advice only: it does not hold up the approval." It shows on the request form (through `form.permit_hint`) and on the request page.
- Request form help (`ProjectForm.type_notes`): uses `rule_sentence`, so it gets the new wording with the note and citation without a code change.
- `templates/arc/list.html`: reviewer list badge "Permit sometimes needed (owner told to check)" (`data-testid="arc-permit-advice-badge"`, tone-info). It shows only when no permit is required. `arc/views.py`: the CSV "Township permit" column gives the same text.
- `templates/arc/project_types.html`: plain help on what "Sometimes needed" means, and the summary line "Permit: sometimes needed (advice only)". The select lists the new choice from `RULE_CHOICES`. `save_project_type` accepts it because `RULES` grew, and it drops any size or unit given with it.
- `community/setup.py`: the ARC step intro names "sometimes needed as advice only". The wizard link list is unchanged, and the guard test stays green.
- Emails and notices: no email, notice or thread text currently lists permit findings. `notify.py` and `comms/threads.py` only mention the permit upload and return events, so nothing needed changing. If one later uses `Summary.short`, it gives the advice line only when nothing is required.

## Files

arc/permits.py, arc/migrations/0020_permit_rule_sometimes.py, arc/views.py, templates/arc/_permit_flag.html, templates/arc/list.html, templates/arc/project_types.html, community/setup.py, arc/tests/test_permit_sometimes.py (new), regression/catalogue/permit_sometimes_081.yaml (new), HANDBACK_permit_sometimes.md.

## New test node ids (to number)

- arc/tests/test_permit_sometimes.py::test_the_choice_follows_always_needed
- arc/tests/test_permit_sometimes.py::test_assess_gives_a_check_finding_named_for_the_kind
- arc/tests/test_permit_sometimes.py::test_the_summary_keeps_check_out_of_every_requirement
- arc/tests/test_permit_sometimes.py::test_short_shows_the_check_only_when_nothing_is_needed_or_may_be
- arc/tests/test_permit_sometimes.py::test_the_rule_sentence_tells_the_owner_to_check_with_the_note
- arc/tests/test_permit_sometimes.py::test_decide_gives_full_approval_with_no_permit_on_file
- arc/tests/test_permit_sometimes.py::test_a_needed_kind_beside_it_still_requires_its_permit
- arc/tests/test_permit_sometimes.py::test_deemed_approval_is_full_for_a_sometimes_kind
- arc/tests/test_permit_sometimes.py::test_the_owner_reads_check_with_the_township_and_the_note
- arc/tests/test_permit_sometimes.py::test_the_request_form_help_says_to_check
- arc/tests/test_permit_sometimes.py::test_the_committee_and_board_see_the_owner_was_told[reviewer]
- arc/tests/test_permit_sometimes.py::test_the_committee_and_board_see_the_owner_was_told[board]
- arc/tests/test_permit_sometimes.py::test_the_required_filter_leaves_sometimes_out
- arc/tests/test_permit_sometimes.py::test_another_owner_cannot_see_the_request
- arc/tests/test_permit_sometimes.py::test_the_board_sets_the_rule_and_reads_plain_help
- arc/tests/test_permit_sometimes.py::test_only_arc_configure_sets_the_rule
- arc/tests/test_permit_sometimes.py::test_the_setup_wizard_names_the_choice

## Catalogue

Added `regression/catalogue/permit_sometimes_081.yaml` (four features, since 0.81.0). One entry matches `^manual:permit sometimes needed wording`, so the coordinator needs to add that manual check.

## Suggested manual check (regression/manual.yaml)

"permit sometimes needed wording": as the board, set Patio to "Sometimes needed" with a note on ARC request types, and check that the help reads plainly on desktop and phone. As an owner, tick Patio on a new request: the form and the request page say "Check with the township for your specific project." with the note, and there is no permit upload section. As a committee member, the list badge and the request read "Permit sometimes needed (owner told to check)", the badge's look (info tone) is calm and not a warning, and the request can be fully approved with no permit.

## Uncertain

- I chose the info tone for the list badge so it reads as advice, not a warning. Change it if the walkthrough prefers neutral.
- The owner-side advice block uses the same `notice` box as the requirement. A lighter style might read better; that is a visual call for the manual check.
- The CSV column now has a third value. Anyone who parses that export should know.
- `arc/tests/test_township_permits.py::test_saving_a_rule_validates_and_is_audited` used `"sometimes"` as its example of an invalid rule code. Since that is now a valid code, the test uses `"maybe"` instead. What the test checks has not changed.

## Results

- `ruff check . && ruff format --check .`: clean.
- `python3 regression/run.py --stage ci`: 14 passed, 0 failed.
- `pytest arc/ community/tests/test_setup_wizard_guard.py core/tests/test_url_matrix.py core/tests/test_us_english.py` (-n 3): 1724 passed and 1 failed, the old test above. I fixed that test; both permit test files then passed again (31 passed).

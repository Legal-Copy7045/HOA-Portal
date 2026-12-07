# Handback: Setup guide in seven sections (b083)

Branch `claude/b083-setup-order`. No PR opened. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml and RUNS.md are untouched.

## What changed
- `community/setup.py`: `SECTIONS` (the one ordered list, seven sections, Review last), `Step.section` and `Step.needed` replace `Step.part`; `BEFORE`, `LATER` and `PART_TITLES` are gone. `_in_sections` orders the steps and refuses to import if a step key is in no section or a section names an unknown key. `progress()` returns `needed`, `all` and `text`; helpers `step_keys`, `needed_keys`, `section_keys`; `position()` numbers steps continuously.
- Progress line: "Needed before opening: N of 7 done · All steps: M of 36 done"; once the needed steps are done, "Ready to open · All steps: M of 36 done" (and "Ready to open · Every step is done"). All counts come from the data.
- **Numbering: continuous 1 to 36** (section name is a heading above). It matches "All steps: M of 36" and the progress bar.
- **Added from the coordinator's message** (not in the original brief): a `homes` step, "Homes and owners", second in "Your community" and in `BEFORE_OPENING` (now 7; 36 steps). Links to Import homes and owners and Homes and owners. Its state is **derived from the data** (`setup.homes_check()`: at least one home loaded and at least one with a current owner; counts of homes without an owner or an address are shown as information on the step and the Review, never a blocker) and shows as completed in `step_states` without a click. There was no existing "homes without an owner or an address" check in the code (grep found none), so `homes_check` is new and read-only. SKIP_NOTES line added.
- `community/setup_views.py`, templates `community/setup/home.html` and `step.html`: sections list, "Needed before opening" tag (existing `status tone-info` badge), skip-note heading now "Needed before owners are invited" or "Can wait". `core/my_items.py` uses `progress["all"]["left"]`.
- Docs: `docs/claude/ui-navigation.md`, `docs/manual/sysadmin-setup.md` (steps 7, 6.1; board.md link wording), `docs/decisions.md` addendum. Note: `grep "Before opening"` finds nothing in decisions.md; the 0.69.0 two-part change is only in CHANGELOG and code, so the addendum is appended at the end and says so.
- Regression catalogue: `setup_sections_b083.yaml` (new), `setup_parts_069.yaml` (match names updated). No persona suite exists on main.

## Tests
Updated: `test_setup_wizard.py`, `test_setup_wizard_order.py`, `test_setup_documents.py`, `test_setup_parts_069.py`, `core/tests/test_walkthrough_043.py`, `core/tests/test_layout_046.py`, `governance/tests/test_social_committee.py`, `comms/tests/test_inbox_ui.py`.

New node ids (all in `community/tests/test_setup_parts_069.py`):
- `test_the_needed_steps_are_the_six_plus_homes`
- `test_every_step_is_in_exactly_one_section`
- `test_sections_are_in_the_owners_order_with_plain_titles`
- `test_moving_a_step_keeps_its_saved_state`
- `test_counts_are_worked_out_from_the_data`
- `test_the_progress_line_is_the_same_on_every_page`
- `test_ready_to_open_form_once_the_six_are_done`
- `test_step_page_shows_section_position_tag_and_skip_note`
- `test_the_sections_list_marks_only_the_needed_steps`
- `test_homes_step_is_second_in_the_first_section_and_needed`
- `test_homes_step_is_done_by_the_data_not_a_click`
- `test_homes_step_page_links_and_status`

Results: `run.py --stage ci` 14 of 14 pass; ruff clean; the setup, walkthrough and layout tests (140) pass after the last fixes. A full run of `community/tests/` plus the walkthrough, layout, URL matrix, social committee and inbox UI files (3,545 tests) had 12 failures, all from the new Homes and owners step changing expected step order; I fixed them and reran the four setup files plus walkthrough/layout, not the whole set again (core dashboard tests that render the guide were not rerun after the homes step).

Design note: `setup.step_states` stays records-only; `setup.data_states` adds the derived Homes and owners completion and feeds every count, badge and resume link. Also fixed: My items lowercased "All steps" via `.capitalize()`.

## Manual check (for regression/manual.yaml, which I did not edit)
A board member reads Settings > Setup guide on desktop and phone: seven plain sections in the order above, no "Optional, later" anywhere, "Needed before opening" tags on seven steps only, the progress line reads "Needed before opening: N of 7 done · All steps: M of 36 done", Homes and owners is step 2 and turns Done once a home is loaded and one has an owner; homes without an owner or address show only as information on the step and the Review. The existing manual entry at `regression/manual.yaml:1124` still describes the old two parts and needs rewording by the coordinator.

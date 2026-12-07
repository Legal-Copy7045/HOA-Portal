# Handback: b084 Import home neighbors (branch `claude/b084-neighbors`, from `claude/b083-register-emails`)

Owner decision 2026-12-07: a "Home Neighbors" upload for 0.84.0. Decision entry **D176** in docs/decisions.md. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched. No PR opened.

## What it does

- Home neighbors (`arc_neighbors`) gets an **Import home neighbors** button; the Setup guide's Architectural review step gets the same link and a sentence. Board only, the page's own permission `arc.configure`.
- The register import's pattern: upload (2 MB limit before buffering, type by content, macro workbooks refused, workbook checked before opening, malware scan gate with Check again), a private stored file (`NeighborImport`, `neighbor-imports/<random>`), dry-run check page, Import, done page; delete the file, or the nightly `register_import_files` task removes it after `REGISTER_IMPORT_FILE_DAYS` (one setting for both, so no new wizard setting). Templates: CSV and .xlsx with an Instructions sheet and two EXAMPLE rows (refused if left in).
- Columns `lot,left_neighbor,right_neighbor,also_affected`; lot numbers ("Lot 5" and "#5" read too); also_affected split on commas, semicolons or spaces; blank = no neighbor; per home, not symmetric; homes not in the file untouched.
- Problems per row and column: unknown lot (any column), own neighbor, same left and right, repeated in also_affected, also_affected equal to left/right, a lot with two rows ("rows 2 and 4"), not a number, missing lot. Headline: homes to set, neighbors to add, unchanged (plus conflicts on N homes).
- Comparison per home and side: same → unchanged; nothing recorded → filled in automatically; recorded differently (a blank in the file included) → conflict showing both homes (address and lot), radio "Keep the portal's (recommended: it is the up-to-date record)" (checked) / "Use the file's", the register's wording. On a home with any conflict, every differing side is a conflict (no automatic fill there), so the default is always valid; a mix of choices listing one home twice (file swapped the sides) is refused with a message, nothing written.
- Fingerprint covers the exact changes (counts plus a hash), so a file or portal that changed since the check is checked again.
- Writes through `arc.signoffs.set_neighbors` per changed home as the board member pressing Import, in one transaction (its `require` and its `arc.neighbors_set` audit per home), then `arc.neighbors_imported` with counts only.
- Open requests: `SignoffRequest`s are copied and locked when a request starts; the import never touches them. The check page names homes whose neighbors would change that have a request in `OPEN_STATES` ("Those requests keep the neighbors they were sent to ... The new neighbors apply to requests started after the import"); the preview marks them too.
- "Download the current neighbors" (CSV/.xlsx): every home one row, four columns, formula-safe, in memory, `private, no-store`, audited with the row count; unedited re-upload shows "Nothing to change" and no Import button.

## Files

- `arc/neighbor_import.py` (new): read (via the register reader), `check`, `Conflict`, `Check`, `final_sides`, `write`, upload/rescan/load/run_import/remove_file/purge_old_files, export and templates.
- `arc/neighbor_views.py` (new), `arc/urls.py` (8 routes under `board/arc-neighbors/`: `arc_neighbor_import`, `_template`, `_export`, `_import_detail`, `_import_run`, `_import_rescan`, `_import_remove`, `_import_file`).
- `arc/models.py` + `arc/migrations/0021_neighbor_import.py`: `NeighborImport` (never deleted), `NeighborImportScan` (append-only, DB trigger).
- Templates: `templates/arc/neighbor_import.html`, `neighbor_import_check.html`, `neighbor_import_done.html`; `templates/arc/neighbors.html` (Import button).
- `community/register_import.py`: `read`/`read_csv`/`read_xlsx`/`_check_archive` take optional `header_check` and `what` (defaults unchanged, register behaviour identical).
- `community/tasks.py` (`register_import_files` also purges neighbor files), `core/job_health.py` (task label), `documents/management/commands/rescan_files.py` (kept neighbor files rescanned).
- `audit/actions.py`: `arc.neighbors_imported`, `arc.neighbors_exported`, `arc.neighbors_file_uploaded`, `arc.neighbors_upload_blocked`, `arc.neighbors_file_rescanned`, `arc.neighbors_file_downloaded`, `arc.neighbors_file_removed`.
- `core/keep_config.py`, `core/maskcopy_fields.py`: the two new models.
- `community/setup.py`: arc step link "Import home neighbors" and description sentence.
- `core/tests/test_url_matrix.py`: the 8 routes classified (board, `fmt=xlsx`, `pk=1`).
- Docs: `docs/decisions.md` D176, `docs/claude/governance.md` (line after ARC neighbor acknowledgements), `docs/claude/operations.md` (load neighbors line; timing table row), `docs/manual/arc.md` (step 2), `docs/manual/board.md` (People, seats and roles bullet), `regression/catalogue/arc_neighbor_import_084.yaml`.

## Tests

- New: `arc/tests/test_neighbor_import.py` (32 functions, 48 cases):
  - `test_templates_have_the_four_columns_and_instructions`
  - `test_the_template_uploaded_as_it_is_is_refused_for_its_example_rows`
  - `test_homes_with_no_neighbors_are_set_and_the_headline_counts`
  - `test_a_side_with_none_recorded_is_filled_in`
  - `test_also_affected_takes_commas_semicolons_and_spaces`
  - `test_homes_not_in_the_file_keep_their_neighbors`
  - `test_each_problem_is_listed_by_row_and_column[...]` (13 cases)
  - `test_a_lot_with_two_rows_is_a_problem`
  - `test_a_file_with_problems_cannot_be_imported`
  - `test_a_missing_column_is_refused`
  - `test_a_conflict_shows_both_values_and_keeps_the_portals_by_default`
  - `test_use_the_files_changes_that_side_only`
  - `test_a_blank_side_in_the_file_is_a_conflict_with_a_recorded_one`
  - `test_choices_that_would_list_a_home_twice_are_refused`
  - `test_the_portal_changing_after_the_check_asks_for_a_new_check`
  - `test_a_file_is_imported_once`
  - `test_the_current_neighbors_download_round_trips_to_nothing_to_change`
  - `test_the_excel_download_round_trips_too`
  - `test_open_requests_keep_their_locked_neighbors`
  - `test_no_open_request_note_when_none_is_open`
  - `test_only_the_board_may_import_export_or_see_the_file[_manager|_sysadmin|_owner|_arc_reviewer|_tenant]`
  - `test_the_services_refuse_anyone_but_the_board`
  - `test_another_board_members_upload_is_imported_as_the_one_pressing_import`
  - `test_anonymous_visitors_go_to_sign_in`
  - `test_an_infected_file_is_refused_and_audited`
  - `test_a_file_waiting_for_the_scanner_cannot_be_checked`
  - `test_macro_workbooks_and_other_types_are_refused`
  - `test_a_file_over_the_limit_is_refused`
  - `test_the_stored_file_is_private_and_can_be_deleted`
  - `test_old_files_are_removed_by_the_nightly_task`
  - `test_audit_holds_counts_only`
  - `test_home_neighbors_page_and_the_setup_guide_link_to_the_import`
- URL matrix: new parametrized cases `[arc_neighbor_import]`, `[arc_neighbor_template]`, `[arc_neighbor_export]`, `[arc_neighbor_import_detail]`, `[arc_neighbor_import_run]`, `[arc_neighbor_import_rescan]`, `[arc_neighbor_import_remove]`, `[arc_neighbor_import_file]`.
- Runs: see RESULTS below.

## Manual check (person only; not added to regression/manual.yaml as instructed)

"Import home neighbors from a phone and a laptop": as a board member, Settings → Home neighbors → Import home neighbors; download the Excel template and check the Instructions sheet opens in Excel; fill in a few homes with an `also_affected` cell like `10, 11` (confirm Excel keeps it as text, not 1011); upload; read the check page and the conflicts table on a phone (radios usable, nothing cut off); import; Download the current neighbors and upload it unedited: "Nothing to change".

## Questions for the coordinator / owner

1. **Own home.** Neither the Home neighbors page nor `set_neighbors` treats a board member's own home as their own matter, so the import doesn't either (a board member can set their own home's neighbors, which decides who acknowledges their future requests). Should both refuse that (D65 style: "Your home: another board member decides")?
2. Recusal on open requests reads the recorded neighbors live (`arc.services.is_recused`), so after an import a new neighbor's owners are also recused from an open request (only adds; the locked acknowledgement list does not change). Recorded in D176; no change made.

## RESULTS

- `python3 regression/run.py --stage ci`: pass 14, fail 0.
- `pytest -n 4 arc/tests/ community/tests/ core/tests/test_url_matrix.py core/tests/test_query_budget.py`: 3934 passed, 2 failed. Both failures (`community/tests/test_setup_wizard_order.py::test_the_monthly_charge_step_is_the_charge_only`, `community/tests/test_pa_law.py::test_every_setting_has_guidance_and_every_group_a_note`) are about `dues.prorate_first_month`, the D175 setting already on the base branch; this branch does not touch `community/rules.py` or those steps. Both need fixing on b083 before 0.83.0 (put the setting on its step and give it guidance).
- `core/tests/test_maskcopy.py test_keep_config.py test_record_chain.py test_monitoring_d74.py audit/tests` and the `rescan_files` tests: 118 passed.

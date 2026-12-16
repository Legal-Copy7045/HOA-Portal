# Security review: release 0.114.0 (`v0.112.0..claude/project-thread-q2ds25`)

Release 0.114.0 (owner 2026-12-15): page reworks (D-PICKER, D-REWORK) and Upload a statement on Reconcile, with statement import no longer behind the Bank feed switch. Three independent read-only reviewers (bugs; security claims; exposure) on the release diff. bandit: 0 issues; pip-audit (ci stage): no known vulnerabilities; all 52 claims held.

**Counts:** high 0, medium 0, low 3, info 7.

## Fixed in 0.114.0

- **BUG-001 (low):** a fact the records cannot give had no box. It keeps its note with an **Enter it** box; saved empty, the note stays; a typed value replaces it. Test `test_a_fact_the_records_cannot_give_can_still_be_typed`.
- **BUG-002 (low):** an upload from Find the difference came back to the Reconcile list when there are two or more accounts. The form carries the account and month (checked id and YYYY-MM only) and commit and errors return to Find the difference. Tests `test_an_upload_from_find_the_difference_goes_back_there`, `test_a_forged_return_stays_on_the_portal`, `test_the_workbench_form_carries_its_way_back`.
- **BUG-005 (info):** discarding an upload made beside a reconciliation goes back there and forgets the return entry. Test `test_discarding_an_upload_from_reconcile_goes_back_there`.
- **BUG-003, BUG-006 (info):** the picker's Backspace removal fires change and refreshes the open list; a formnovalidate button skips its required check.
- **BUG-004 (info):** the picker's dead `htmx:load` listener removed (HTMX is not loaded, D48).
- **SEC-001 (info):** feature index and docs/claude/finance.md say statement import is not behind `bank_feeds`.

## Accepted

- **EXP-001 (low):** with Bank feed off, a PDF statement uploaded on Reconcile is read by Gemini whenever a Gemini key is set. Same roles as before (board, manager), a deliberate upload, and the form says so; recorded in D-REWORK and the feature's description.
- **EXP-002 (info):** auditors can open import reviews and evidence files with Bank feed off (bank_feed.view unchanged; files streamed after the check).
- **EXP-003 (info):** no open redirect, XSS or CSP problem found.

Findings JSON: regression/out/findings/ (bugs.json, claims.json, exposure.json).

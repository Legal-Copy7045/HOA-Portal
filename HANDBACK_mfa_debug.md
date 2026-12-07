# Handback: sign-in methods on People, and Server > Error reports (owner requests 2026-12-07)

Branch `claude/b082-mfa-debug` from `main` at 0.80.0. VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, `regression/manual.yaml` and `regression/RUNS.md` are untouched (for the coordinator). Suggested release: MINOR (0.81.0).

## 1. Sign-in methods on the People list

- **People list** (`people`): a new **Sign-in methods** column for whoever may run the access review (`access_review.record`, which is the board). It shows "Passkey" or "N passkeys", "Authenticator app" or "N authenticator apps", "Text message" (D164 phone codes, homeowner opt-in), "None yet" for a login with nothing enrolled, and "No login" for a person without a login. It is read for the page's 25 people only, in two queries.
- **Download sign-in methods (CSV)** (`people_signin_methods`, `board/people/sign-in-methods.csv`), linked from the Access review card on People. Columns: Name, Roles, Sign-in methods, Passkeys, Authenticator apps, Text message, Login (Active / Switched off), Last sign-in (date, or "Never"). Text cells go through `core.lists.safe_cell` so they can't start a spreadsheet formula. Each download is audited as `people.signin_methods_exported`, with the row count only.
- **Permission.** I reused `access_review.record` (board only), as the brief asked. No new permission. The sysadmin and the manager are refused, because sysadmins never get owner data.
- **What is never shown:** phone numbers, credential ids, authenticator data or secrets. Only method types and counts.
- **Scoping.** People come from `Person.objects.for_user(viewer)`, and phone codes from `PhoneSignIn.objects.for_user(viewer)`. allauth's `Authenticator` is filtered to those people's login ids.
- **Code:** `accounts/signin_methods.py` (new), `community/views.py` (`people`), `templates/community/people.html`, `accounts/urls.py`, `core/navigation.py` (SUBPAGES), `audit/actions.py`.

## 2. Server > Error reports

Built on the existing D45 server-error signatures, not a duplicate of them.

- **New model `core.IssueRecord`** (migration `core/0037_error_reports`). One row per kind of logged problem per hour, with a count. Fields: kind (job / mail / error / warning), level, source (logger or task name), event, exception class, innermost code location, a short traceback, safe codes, release, first and last seen.
- **`ErrorSignature.frames`** (same migration): a short traceback for server errors. At most 8 lines of "file:line in function", innermost last. Never source lines, variables or the message.
- **`core.issue_log.IssueLogHandler`** is on the root logger at WARNING (`LOGGING` in `core/settings/base.py`).
  - It keeps events from the portal's own apps' loggers only. Library loggers, `django.request` and `django.server` are skipped.
  - Procrastinate's `job_error` keeps the task name, the action code and the exception class. It never keeps the message, because that carries the job's arguments.
  - Log extras are kept only for the named codes in `SAFE_EXTRAS` (exc_type, code, kind, status, ...) and only for code-shaped values.
  - Every string goes through `core.log_clean.clean_line` when stored, and again when shown or exported.
  - Rate cap: 300 records a minute per process.
  - It never raises and never recurses.
  - Inside a transaction, or inside the worker's event loop, it writes from a short-lived thread with its own connection. This means it never shares or hides the caller's transaction, and never touches the async ORM.
  - `ISSUE_LOG_CAPTURE` is a code constant: True in base settings, False in the test settings. It is deliberately not an environment variable, so it adds no setup-wizard setting.
- **Page `error_reports`** (`ops/error-reports/`, Server menu entry "Error reports" after Incidents; permission `system.view_status`, sysadmins only). It shows the last 7 days in four grouped sections, each with counts:
  - server errors, with their traceback;
  - warnings, failed sends and failed jobs;
  - failed server tasks (`HostTask` with state failed; the summary is cleaned);
  - failed background jobs (from Procrastinate's table, task names only).
- **Export for support** (`error_reports_export`, POST): JSON or text, times in UTC. Audited as `system.error_report_exported` with the format (`kind`) and the number of groups only. No fresh check, as the brief says.
- **Daily purge** `core.tasks.purge_issue_records` (03:29 community time, `schedule.local`, maintenance queue, named in `core/job_health.py` WORDS).
  - It deletes `IssueRecord` rows older than 7 days.
  - It empties `frames` on older `ErrorSignature` rows. The signatures themselves stay 30 days for System status (D45, unchanged).
- **Test-box copy:** `core.IssueRecord` and `ErrorSignature.frames` are classified KEEP in `core/maskcopy_fields.py`, since they hold codes and code locations only. `IssueRecord` is in `_RESET` in `core/keep_config.py`.
- **Also changed:** page search keywords (`core/page_search.py`), URL matrix, a query budget for `("sysadmin", "error_reports")`, and docs (`docs/claude/operations.md`, `docs/claude/security.md`).
- **Tests whose exact Server menu lists changed** (now with "Error reports"): `core/tests/test_server_tasks_reach.py`, `test_nav_streamline.py`, `test_admin_menu_078.py`.

## New tests (node ids)

`accounts/tests/test_signin_methods.py`:
- `::test_methods_are_types_and_counts`
- `::test_board_sees_the_column_without_numbers_or_ids`
- `::test_csv_lists_methods_and_last_sign_in_without_secrets`
- `::test_csv_download_is_audited_by_count_only`
- `::test_csv_cells_cannot_start_a_formula`
- `::test_others_get_neither_the_column_nor_the_csv[owner|manager|sysadmin]`
- `::test_anonymous_is_sent_to_sign_in`

`core/tests/test_error_reports.py`:
- `::test_owner_and_board_are_refused[error_reports|error_reports_export]`
- `::test_anonymous_is_sent_to_sign_in`
- `::test_sysadmin_sees_the_page_and_the_menu_entry`
- `::test_export_is_a_get_free_post`
- `::test_a_logged_warning_keeps_codes_but_no_personal_data`
- `::test_an_exception_keeps_class_and_frames_only`
- `::test_a_failed_job_keeps_the_task_name_not_its_arguments`
- `::test_libraries_requests_and_info_are_not_kept`
- `::test_capture_is_off_when_switched_off`
- `::test_the_handler_never_raises`
- `::test_a_server_error_keeps_a_short_traceback_without_the_message`
- `::test_the_same_problem_is_counted_once_per_hour_and_grouped_across_hours`
- `::test_purge_removes_entries_older_than_seven_days`
- `::test_the_purge_runs_daily_and_job_health_names_it`
- `::test_failed_tasks_and_jobs_are_listed`
- `::test_export_is_audited_and_carries_no_personal_data[json|text]`
- `::test_the_page_shows_groups_without_personal_data`

URL matrix: `error_reports`, `error_reports_export` and `people_signin_methods` are classified; the sysadmin and ARC role access lists are extended.

## Catalogue

`regression/catalogue/mfa_debug_082.yaml` has two features, matching `unit:accounts/tests/test_signin_methods.py::test_` and `unit:core/tests/test_error_reports.py::test_`. I did not add new IDs to `regression/ids/`; that is for the coordinator.

## Suggested manual checks (for `regression/manual.yaml`)

1. As a board member, on People on a phone: the Sign-in methods column stacks readably. Download the CSV and open it in a spreadsheet: names, roles and methods are readable, and there is no phone number.
2. As the sysadmin on the POC VM: Server > Error reports loads. Stop the mail relay (or use a wrong SMTP key on the test box), send a test email, and check that an "Email and mail" group appears. Export JSON and text, and confirm that neither file holds an address, IP or name.
3. On the POC VM, fail a background job on purpose (for example, a paused job on the test box). It appears under "Failed background jobs", and (with its exception class) under the logged problems.
4. After 8 days, confirm older entries are gone (Background jobs on System status shows no failure of `purge_issue_records`).

## Manual and in-portal help (coordinator addition)

- `docs/manual/board.md` (People, seats and roles): the Sign-in methods column and the CSV.
- `docs/manual/security.md`: the Access review section mentions the methods and the CSV; the Sysadmins section lists Incidents and Error reports.
- `docs/manual/operations.md`: a new "Error reports (0.81.0)" section covering what is listed, the export, the privacy and the 7-day purge.
- `docs/manual/sysadmin-setup.md`: new §9.3 "Error reports for the maintainer". Repair is renumbered to §9.4, and the cross-references are updated.
- `docs/manual/feature-index.md`: rows for both features, and the Repair anchor fixed.
- In-portal help: the Help topics (`community/help.py`) are homeowner "How it works" pages, and none covers People or the Server pages. So the help for these features is each page's own subtitle and card text: the People card says what the CSV holds, and Error reports says what the file holds and that it is safe to send. I did not add a Help topic.

## Persona scenarios for the 0.83.0 suite

1. **Board member, People (desktop and phone).** Open Association → People. Expect a "Sign-in methods" column: "Passkey" or "N passkeys", "Authenticator app", "Text message" for a phone-code homeowner, "None yet" for a login with nothing set up, and "No login" for a person not signed up. No phone number appears anywhere on the page. On a phone the column stacks with its label.
2. **Board member, CSV.** On the People Access review card, choose "Download sign-in methods (CSV)". Expect a file `sign-in-methods-<date>.csv` with the columns Name, Roles, Sign-in methods, Passkeys, Authenticator apps, Text message, Login, Last sign-in. Every person with a login appears once; people without a login are absent. A name starting with "=" is prefixed with a quote. Side effect: one audit event `people.signin_methods_exported` with `rows` only.
3. **Homeowner, refused.** Open `/board/people/sign-in-methods.csv` directly. Expect 403, and no audit event of that kind.
4. **Manager, refused.** Expect the same 403 for the CSV. People itself is refused, as before.
5. **Sysadmin, refused for the CSV.** Expect 403 (sysadmins never get owner data). The Server menu has no People entry.
6. **Anonymous visitor.** Expect the CSV, Error reports and the export to redirect to sign-in.
7. **Sysadmin, Error reports.** Open Server → Error reports (the menu entry after Incidents). Expect four sections with counts: server errors, warnings/failed sends/failed jobs, failed server tasks, failed background jobs. On a clean demo, each says "No … in the last 7 days".
8. **Sysadmin, after a failure.** Cause one on the test box (for example, a wrong SMTP key, then send a test email). Expect an "Email and mail" group "email.send_failed" with its code and a count. Repeating it raises the count, with no new group.
9. **Sysadmin, export.** Choose Download (JSON), then Download as text. Expect `error-report-<stamp>.json` / `.txt` with `kind: error_report`, `window_days: 7`, and the four sections. No email address, IP, phone number, name or key in either file. Side effect: one audit event `system.error_report_exported` per download, with `kind` (json/text) and `groups`.
10. **Board member and homeowner, refused.** Expect 403 for Error reports and for the export POST, nothing exported, and no audit event of that kind.
11. **Sysadmin, page search.** Search "errors" or "debug" and expect Error reports to be found. A board member searching the same does not find it.
12. **Nightly purge (time-shifted).** An entry older than 7 days is gone from the page and the export after `purge_issue_records` runs. System status still counts server errors for its 30 days. Background jobs show no failure of `purge_issue_records`.

## Uncertainties and decisions for the owner

- **D164 amended.** D164 says "the board sees only how many people use phone codes". The owner's request (each person's methods, SMS included) changes that line. I implemented the request and noted the amendment in `docs/claude/security.md` and in the module docstring. `docs/decisions.md` needs a short D-entry or addendum, which the coordinator should record. It is only method types: no numbers.
- **Permission choice.** `access_review.record` is board only, so sysadmins can't download the sign-in methods CSV. That is consistent with "sysadmins never get owner data".
- **Retention.** Server error signatures keep their 30 days (D45, used by System status and alerts). Only their new traceback, and the new `IssueRecord` store, follow the 7-day window. The page and export show 7 days only.
- **Failed background jobs** appear twice when a log line was caught: once in the logged problems (with the exception class) and once in the job-table section (the count from Procrastinate). This is deliberate, so a job whose log line was missed still shows. The page's section titles say which is which.
- **Logged problems** depend on the existing rule that log calls carry event names, not personal data. `clean_line` removes emails, IPs, keys and tokens, but it cannot recognize a plain person's name inside a log message from our own code. Library loggers are excluded for exactly that reason.

## Security trade-offs

- Logged problems are written to the database, so a warning storm costs database writes. This is capped at 300 a minute per process; the rest of that minute is dropped from the report, though not from the JSON stdout log.
- The handler starts a short-lived thread for writes inside a transaction or the worker's event loop, and joins it for at most 2 seconds. Warnings are rare, so the cost is small.
- The export is a sysadmin download with no fresh second-factor check (as the brief says). It holds no personal data, and every export is audited.

## Checks run locally

- `ruff check .` and `ruff format --check .` pass.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest core/ accounts/ community/ audit/`: 8775 passed, 3 failed, 1 error, 6 skipped. All four were environment problems, not the change:
  - Postgres ran out of shared memory at the default `max_locks_per_transaction`.
  - `test_template_db` was stale under `--reuse-db`.
- With `max_locks_per_transaction = 512` (as CI sets it) and a fresh test database, those modules pass in full: `test_template_db.py`, `test_empty_database.py`, `test_addresses.py` and `test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data`, 606 passed.
- The named targets all pass: `test_url_matrix.py`, `test_us_english.py`, `test_query_budget.py`, the setup wizard guard, test-copy masking and the access review tests.

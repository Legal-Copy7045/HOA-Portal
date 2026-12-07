# Handback: sign-in methods on People, and Server > Error reports (owner requests 2026-12-07)

Branch `claude/b082-mfa-debug` from `main` at 0.80.0. VERSION, CHANGELOG.md, CLAUDE.md, `regression/ids/*`, `regression/manual.yaml` and `regression/RUNS.md` are untouched (for the coordinator). Release: 0.82.0 (coordinator, 2026-12-07; the owner confirmed the per-person sign-in methods list, which amends D164).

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

## 3. Encourage stronger sign-in (owner request 2026-12-07, relayed by the coordinator)

"Build a feature that can be turned on/off for those using SMS to encourage them to use more secure options (authenticator / passkeys)."

- **The switch.** Optional feature `stronger_signin`, "Encourage stronger sign-in" (`core/features.py`).
  - Off by default, matching phone codes themselves, which are off by default. It only matters once the board has switched codes by phone on.
  - It is on the setup wizard's People and access step (`community/setup.py`), beside phone codes, and on the Features page.
  - Who may switch it: one board member (`features.manage`), like every ordinary feature, audited as `feature.switched`.
  - It is deliberately not one of the `SECURITY_FEATURES`, so no fresh check and no board email. It never weakens anything; it only asks people to do more.
- **For the homeowner (`accounts/stronger_signin.py`).**
  - Who sees it: a login with a phone-code sign-in and no passkey or authenticator app, homeowner-side only (`reminders.may_dismiss`). Board members and staff never see it.
  - The dashboard after sign-in shows a note, "Make your sign-in safer". It explains in plain words why a passkey or app is safer and offers two buttons:
    - **Add a passkey or authenticator app**, to Sign-in and security (`mfa_index#add-method`);
    - **Not now (hide for 30 days)**.
  - The 30-day hide reuses `ReminderDismissal` (key `stronger_signin`, a new `reminders.LAPSE` rule). The notice returns after 30 days, and hiding it again refreshes the date. Each hide is audited as `mfa.reminder_dismissed`.
  - My items shows "Add a passkey or authenticator app" while it applies (homeowners see it on the dashboard). It is never dismissable.
  - It never blocks anything. Both the note and the entry are worked out on each page, so they disappear as soon as a passkey or app exists; a new one that is still in its 24-hour hold counts. Phone codes stay as a backup.
- **People (the board).** The Access review card shows "N people sign in with text-message codes only". While the nudge is on, it adds "M have added a passkey or authenticator app since <date>": people with phone codes whose first passkey or app was created after the feature was last switched on.
  - Counts only, scoped to the viewer.
  - Read only while phone codes or the nudge are on, so the People query budget is unchanged when both are off.
- **Reminder email: skipped.** There is no existing per-person reminder-email pattern that fits cheaply (with notice preferences and a 90-day cycle). Doing it right needs a scheduled job and a sent-at record. The dashboard note and My items cover it.
- **Files.** New: `accounts/stronger_signin.py`, `accounts/tests/test_stronger_signin.py`. Changed:
  - `accounts/reminders.py` (the lapse), `accounts/reminder_views.py` (its message);
  - `core/features.py`, `core/views.py` (home), `core/my_items.py`;
  - `community/setup.py`, `community/views.py` (People);
  - `templates/home.html`, `templates/community/people.html`, `templates/mfa/index.html` (an `#add-method` anchor);
  - `core/tests/test_features.py` (the off-by-default set).
- **No new URLs, so no URL-matrix change.** It reuses `mfa_reminder_dismiss`, whose existing classification covers it.
- **New tests** in `accounts/tests/test_stronger_signin.py`:
  - `::test_off_by_default_and_shows_nothing`
  - `::test_on_shows_the_notice_and_my_item_to_phone_only_homeowners`
  - `::test_board_and_staff_never_see_it_even_with_a_phone_row`
  - `::test_dismiss_hides_the_notice_for_30_days_then_it_returns`
  - `::test_the_backup_reminder_still_never_lapses`
  - `::test_adding_a_passkey_or_app_clears_it_at_once_and_keeps_the_phone[webauthn|totp]`
  - `::test_only_the_board_may_switch_it_and_it_is_audited`
  - `::test_people_shows_counts_of_phone_only_and_moved`
  - `::test_the_switch_is_on_the_people_and_access_setup_step`
- **Catalogue:** a third feature in `regression/catalogue/mfa_debug_082.yaml`.

## Manual and in-portal help (coordinator addition)

- `docs/manual/board.md` (People, seats and roles): the Sign-in methods column and the CSV.
- `docs/manual/security.md`: the Access review section mentions the methods and the CSV; the Sysadmins section lists Incidents and Error reports.
- `docs/manual/operations.md`: a new "Error reports (0.82.0)" section covering what is listed, the export, the privacy and the 7-day purge.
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

### Persona scenarios: Encourage stronger sign-in

13. **Board member, switch it on.** In Settings → Features (or the People and access step), switch "Encourage stronger sign-in" on. Expect it switched with no fresh check. Side effect: an audit event `feature.switched` (feature `stronger_signin`, enabled true).
14. **Homeowner, refused.** POST to the Features page. Expect 403 and nothing changed. The manager and sysadmin are refused too (`features.manage` is board only).
15. **Homeowner on text codes only, nudge on, phone codes on.** Sign in. The dashboard shows "Make your sign-in safer" with the reason in plain words and two buttons. My items (on the dashboard) shows "Add a passkey or authenticator app". No phone number appears. Desktop and phone.
16. **The same homeowner chooses Not now.** The note is gone, with the message "Hidden for 30 days. My items keeps a reminder." The My items entry stays. Side effect: an audit event `mfa.reminder_dismissed` with key `stronger_signin`. Time-shifted 30 days, the note is back.
17. **The same homeowner adds a passkey** (or an authenticator app) from the button. Straight after, the note and the My items entry are gone, and their text codes are still listed on Sign-in and security. A new passkey still in its 24-hour hold (BUG-001) already counts here.
18. **Homeowner with an app (with or without text codes), and every board member and staff login.** They never see the note or the entry.
19. **Nudge off.** Nobody sees the note or the entry.
20. **Board member, People.** With phone codes on, the Access review card says "N people sign in with text-message codes only". With the nudge on, it adds "since <date>: M people have added a passkey or authenticator app". Counts only.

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
- After "Encourage stronger sign-in" was added: `ruff` clean and `regression/run.py --stage ci` 14/0. `pytest core/ accounts/ community/ audit/` gave 8788 passed, 1 failed, 6 skipped. The one failure, `test_template_db.py::test_this_workers_copy_has_the_triggers_and_the_grants`, comes only from reusing a stale test database (`--reuse-db`); it passed with a fresh one (`--create-db`) above.

# Hand-back: update_log (0.80.0 part)

Branch: `claude/b080-update-log` (last commit: see `git log -1` on the branch; filled in the final message).

## What I built

### A. Server tasks → Show the last update log
- New server task kind `update_log` ("Show the last update log"), migration `core/migrations/0036_update_log_task.py` (choices only).
- Agent side: `infra/poc/host-tasks.sh` case entry runs a fixed read-only command, `python3 -I infra/poc/update_log.py <the agent's update log>` (path fixed in the agent, `HOA_UPDATE_LOG` only for tests; nothing from the database). New flag `TASK_FULL_OUTPUT=1` stores the whole cleaned run (up to 200 lines × 300 characters) instead of the usual last 40 lines × 200.
- `infra/poc/update_log.py` (standard library only) reads the last 200 lines, keeps the latest run from the last `=== ... update requested` line, and cleans each line before it leaves the server: ANSI codes and non-printable characters removed, 300 characters a line, email addresses, URLs with credentials, `Bearer`/`Basic` values, values after names containing key/token/password/secret/credential/auth/passphrase, the rest of a line after "password"/"secret", 32+ hex runs and 24+ base64 runs that mix letters and digits replaced by `[hidden]` (paths and commit ids stay readable).
- Portal: page `ops/tasks/update-log/` (`server_update_log`). Read: `system.view_tasks` (board and sysadmins — the same rule that already shows every task's output in the Server tasks history; not widened). Fetch (POST): `system.run_task` (sysadmins), through `host_tasks.request_task` (one task at a time, refused while demo-switched, audited `system.task_requested` with `{"kind": "update_log"}`; finish audited `system.task_finished` with kind and state only, never the text). Text shown in a `<pre>` with a Copy button (`data-copy`, new small handler in `static/js/app.js`, no inline script). Text is cleaned again by the portal and cleared after 7 days (`core.tasks.expire_update_logs`, hourly; the page also hides an expired text at once). The page says "the update log", never a path or command (D117).
- Listed under Server tasks → Checks and tests with "Start…" to its page; its history row links "Open the update log" instead of repeating the text.
- System status: a failed install shows "Show the last update log" after the message (for `system.view_tasks`).
- Added to `core/navigation.py` (marks Server tasks), `core/job_health.py` words, `core/tests/test_url_matrix.py`, docs in `docs/claude/deployment.md`. No setup-guide guard requires server tasks, so it is not in the Setup guide (it is not a setting or set-up script).

### B. The 4-second failure explains itself (and the bug behind it is fixed)
Paths by which `update-portal.sh` could end 0 or 3 within seconds without rebuilding while web still ran the old commit:
1. **"Only documentation changed" shortcut (the bug)**: `! g diff --name-only OLD NEW | grep -qvE "$DOCS_ONLY_RE"` under `set -o pipefail`. `grep -q` exits at the first code file; when git is still writing (a long list: v0.77.0→v0.78.0 is 140 files, 4.7 KB, more than one stdio buffer), git dies of SIGPIPE, the pipeline's status is 141, and `!` turns it into "documentation only". The same pattern was inside `lib.sh` `running_is_current` (the ancestor-with-docs-only case), so both checks of the shortcut could misfire and the script exited 0 after moving the checkout. A failing `git diff` also read as "documentation only". Measured here: 0/300 misfires on 4 CPUs for this list, 32/300 pinned to one CPU, 137/300 for a 37 KB list on 4 CPUs. **Fixed**: `lib.sh` `docs_only_between` reads the whole list first (here-string, no pipe), and a failing git means "not documentation only" (rebuild).
2. **"Checkout newer than the release"** (exit 0, never rebuilt): a genuine bug when an earlier `--ref main` deploy stopped before its rebuild (web older than the release). **Fixed**: left alone only when web runs the checkout (now exit 4, `newer-than-release`); otherwise the update finishes that deploy (rebuild and restart at the checkout, never moved backwards).
3. **"Already at ... Nothing to do"**: already rebuilt when web is older (task #91); prints `REASON: already-current`. Only wrong through the same race in `running_is_current`, fixed by 1.
4. **Agent vs update COMPOSE / running_commit**: identical definitions (both `docker compose --project-directory ... -f docker-compose.yml -f docker-compose.tunnel.yml`, same `running_commit`); no difference found. The agent now also allows 30 s (`UPDATE_CONFIRM_SECONDS`) for web to answer before it records "still running".
5. **APP_VERSION**: not baked into the image; `start-portal.sh` exports it and compose passes it as runtime environment, so a recreated web always reports the checkout's commit. Not a path.
6. Exit 3 (`not-running-new`) needs the 180 s wait; it cannot happen in 4 seconds.

Every outcome now prints one `REASON: <word>` line and a distinct code: 0 installed/already-current/docs-only, 3 not-running-new, 4 newer-than-release, 5 github-unreachable, 6 local-edits, 7 diverged, 8 no-release, 9 checkout-broken (2 bad option, anything else a failed step). The agent reads only this run's reason (from the log's size before the run) and records `lib.sh` `update_reason_message`: plain words, no script, path or command; a reason counts only with its own code. The old fallback "See /var/log/hoa-portal-update.log on the VM" and the timeline's "see /var/log/... on the server" (both named a path on a page) are replaced by "Not installed: the update stopped before it finished. Server tasks -> Show the last update log has the details." and "Update failed. <message>".

### Which path produced the owner's 4-second result
The documentation-only shortcut misfiring through the SIGPIPE race (path 1). Confidence: about 75 %. Why: the message named v0.78.0 (f6d9490c) as wanted, so HEAD had been moved to the tag (rules out path 2, which never moves HEAD); 4 seconds rules out any rebuild and exit 3 (180 s wait); a still-running v0.77.0 with "Already at" (path 3) would itself have rebuilt unless `running_is_current` misfired the same way; and the agent's own later `running_is_current` disagreed with update-portal.sh's, which a deterministic cause cannot explain but a race can (the VM is a busy 2-CPU box running Docker, ClamAV and Postgres, where the race is far likelier than on an idle 4-CPU box). What would confirm it: the update log for that run says "Only documentation changed; the running portal is unaffected." — the new task shows exactly that. Installing again should now rebuild.

## Owner choices I made (most conservative)
- The update log text is readable by the board as well as sysadmins, because Server tasks already shows every task's output to the board (`system.view_tasks`); only sysadmins can fetch it.
- The log text is cleared after 7 days (other task output has no expiry today; a log is more sensitive). The task row, state and one-line summary stay as history.
- A checkout newer than the release that web is not running is rebuilt at the checkout (finishing the earlier deliberate `--ref` deploy) rather than moved back to the release (the code never resets a checkout).
- A checkout newer than the release that web is running now records the install as failed ("Not installed: ... a test version newer than this release ...") instead of "succeeded", because the release was not installed.
- The link on System status is offered after any failed install, not only the "still running" one.

## regression/ids/unit.yaml (new node ids, numbers to be assigned)
  - "core/tests/test_update_log_task.py::test_a_sysadmin_fetches_it_and_the_audit_names_only_the_kind"
  - "core/tests/test_update_log_task.py::test_finishing_is_audited_by_kind_never_with_the_text"
  - "core/tests/test_update_log_task.py::test_the_board_reads_it_but_cannot_fetch_it"
  - "core/tests/test_update_log_task.py::test_others_cannot_read_or_fetch_it[owner]"
  - "core/tests/test_update_log_task.py::test_others_cannot_read_or_fetch_it[arc]"
  - "core/tests/test_update_log_task.py::test_others_cannot_read_or_fetch_it[auditor]"
  - "core/tests/test_update_log_task.py::test_anonymous_is_sent_to_sign_in"
  - "core/tests/test_update_log_task.py::test_the_page_shows_the_text_in_a_pre_with_a_copy_button"
  - "core/tests/test_update_log_task.py::test_the_text_expires"
  - "core/tests/test_update_log_task.py::test_other_tasks_output_is_not_expired"
  - "core/tests/test_update_log_task.py::test_the_expiry_job_is_scheduled_and_named"
  - "core/tests/test_update_log_task.py::test_history_links_to_the_page_instead_of_repeating_the_text"
  - "core/tests/test_update_log_task.py::test_the_plain_start_button_is_not_how_it_starts_but_still_works"
  - "core/tests/test_update_log_task.py::test_system_status_offers_the_log_after_a_failed_install"
  - "core/tests/test_update_log_task.py::test_no_link_when_the_last_update_succeeded"
  - "core/tests/test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data[server_update_log]"
  - "core/tests/test_url_matrix.py::test_anonymous_visitors_are_sent_to_sign_in[server_update_log]"
  - "core/tests/test_update_log_task.py::test_only_the_latest_run_is_kept"
  - "core/tests/test_update_log_task.py::test_without_a_run_marker_the_last_lines_are_kept"
  - "core/tests/test_update_log_task.py::test_at_most_200_lines_of_300_characters"
  - "core/tests/test_update_log_task.py::test_secrets_and_personal_data_never_leave_the_server"
  - "core/tests/test_update_log_task.py::test_only_printable_ascii"
  - "core/tests/test_update_log_task.py::test_a_missing_or_empty_log_says_so"
  - "core/tests/test_update_log_task.py::test_the_cleaner_takes_no_input_but_the_path"
  - "core/tests/test_update_log_task.py::test_the_case_entry_is_a_fixed_read_only_command"
  - "core/tests/test_update_log_task.py::test_the_agent_stores_the_cleaned_log_whole"
  - "core/tests/test_update_reasons.py::test_a_long_code_change_is_never_documentation_only"
  - "core/tests/test_update_reasons.py::test_documentation_only_still_recognised"
  - "core/tests/test_update_reasons.py::test_a_failing_git_is_not_documentation_only"
  - "core/tests/test_update_reasons.py::test_no_pipe_into_grep_q_decides_a_rebuild"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[9-checkout-broken]"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[6-local-edits]"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[5-github-unreachable]"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[8-no-release]"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[4-newer-than-release]"
  - "core/tests/test_update_reasons.py::test_each_early_stop_has_its_code_and_reason[7-diverged]"
  - "core/tests/test_update_reasons.py::test_every_finished_path_prints_a_reason"
  - "core/tests/test_update_reasons.py::test_stop_prints_the_reason_and_exits_with_its_code"
  - "core/tests/test_update_reasons.py::test_a_checkout_newer_than_the_release_and_running_is_left_alone"
  - "core/tests/test_update_reasons.py::test_a_checkout_newer_than_the_release_but_not_running_is_rebuilt"
  - "core/tests/test_update_reasons.py::test_force_rebuilds_a_checkout_newer_than_the_release"
  - "core/tests/test_update_reasons.py::test_a_diverged_checkout_stops_with_its_reason"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[0-docs-only-found nothing to rebuild]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[0-already-current-found nothing to rebuild]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[3-not-running-new-built and started but did not answer in time]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[4-newer-than-release-a test version newer than this release]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[5-github-unreachable-could not reach GitHub]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[6-local-edits-has local changes]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[7-diverged-has changes this release does not have]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[8-no-release-no release to install]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[9-checkout-broken-not on a branch]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[1--stopped before it finished]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[1-local-edits-stopped before it finished]"
  - "core/tests/test_update_reasons.py::test_each_outcome_reads_in_plain_words[137-installed-stopped before it finished]"
  - "core/tests/test_update_reasons.py::test_still_running_messages_name_both_versions"
  - "core/tests/test_update_reasons.py::test_the_agent_reads_this_runs_reason"
  - "core/tests/test_update_reasons.py::test_an_old_reason_in_the_log_is_not_this_runs"
  - "core/tests/test_update_reasons.py::test_the_owners_four_second_case_now_says_what_happened"
  - "core/tests/test_update_reasons.py::test_a_verified_install_still_succeeds"
  - "core/tests/test_update_reasons.py::test_no_message_or_timeline_names_the_log_file"

## regression/manual.yaml entries
```yaml
- key: update log after a failed install
  check: "On the POC VM (portal-dev), after an install that ends Not installed, System status shows Show the last update log; a sysadmin fetches it, the page shows only the latest update run in a box, Copy puts the text on the clipboard, no email address, key, password or file path appears, and the board can read it but has no Fetch button (MAN-610)."
  steps: "Sysadmin: System status > the failed install's Show the last update log > Fetch the update log; refresh after a minute; Copy and paste into a text editor. Board login: Server tasks > history > Open the update log."
  last: "not done yet"
- key: reinstall v0.78.0 after the fix
  check: "On the POC VM still running v0.77.0, Install the newest release: the update rebuilds and System status says Running v0.80.0 (or newer); the update log shows the build and ends with REASON: installed (MAN-611)."
  steps: "Sysadmin: System status > Install now > review > install; wait for the result; Server tasks > Show the last update log > Fetch."
  last: "not done yet"
- key: update log text expires
  check: "An update log fetched more than 7 days ago shows as cleared on its page, and Fetch it again brings the latest run (MAN-612)."
  steps: "On the test box, fetch the log; 8 days later (or after moving the server clock on a throwaway copy) open Server tasks > Show the last update log."
  last: "not done yet"
```

## CHANGELOG lines (owner-facing)
- New: Server tasks → Show the last update log. When an install says "Not installed", a sysadmin can fetch what the server wrote during the latest update and read it (or copy it) in the portal; email addresses, keys and passwords are hidden before it leaves the server, and the text is cleared after 7 days. System status links to it after a failed install. The board can read it too.
- Fixed: an install could stop after a few seconds with "Not installed: ... still running" because the update wrongly decided only documentation had changed and skipped the rebuild. It now always rebuilds when program files changed.
- Fixed: an update on a server running a test version newer than the release no longer stops without restarting when that test version had not finished starting.
- Changed: when an install does not happen, System status now says why in plain words (for example the server could not reach GitHub, or the server's copy has local changes) instead of one general message.

## Tests run and results
- `python3 regression/run.py --stage ci`: pass 14, fail 0.
- `ruff check .`: one error, E501 in `community/tests/test_config_transfer.py:32`, already on main and not in this part; `ruff format --check .`: clean. `bash -n` on every changed shell script: clean (shellcheck not installed here).
- New and changed tests (`test_update_log_task.py`, `test_update_reasons.py`, `test_update_agent_result.py`, `test_update_running_version.py`, `test_host_tasks_agent.py`): all pass.
- Every test file mentioning server tasks, the host tasks agent, the update agent, portal-agent.sh, update-portal.sh, host-tasks.sh, lib.sh, job_health, navigation, HostTask, server_tasks, system_status or app.js (108 files), plus `test_url_matrix.py`, `test_us_english.py` and `test_setup_wizard_guard.py`, 4 workers: **6073 passed, 6 skipped, 0 failed** (28.5 minutes).

## Left undone
- Nothing was run against the real server; MAN-610..612 need a person on portal-dev.
- Other `| grep -q` under `pipefail` in `restart-portal.sh`, `egress-firewall.sh`, `harden-host.sh`, `server-secrets.sh`: a misfire there only causes an extra recreate, re-apply or retry, so they were left as they are.
- Migration `0036_update_log_task` may need renumbering if another part also adds a core migration.

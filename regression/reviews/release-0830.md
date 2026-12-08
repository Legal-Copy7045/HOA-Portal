# 0.83.0 security review

Diff-scoped review, 2026-12-07 (fresh reviewer, read-only, no product code changed), of `origin/main...origin/claude/integ-083` (head d4088907, 282 files): the owner-communication layer (one approval by a board member other than the writer, email and paper from one record, paper reminders, monthly paper statements, mailed announcements with a PDF, the one-owner-by-email rule D174, the Annual Board Letter rename); the pre-launch mail hold (D173); the register import (email fill-in, per-field conflict choices, Download the current register, homes without owners, joint-owner rows) and the person page's "Email on record"; ownerless homes (D175: no dues, not counted for quorum, first-owner proration); setup guide sections, the Household member label rename, the ClamAV reload health check and the installer progress lines.

Tools: `bandit -q -ll` over the 160 changed non-test Python files: no issues. `pip-audit -r requirements/base.txt`: no known vulnerabilities. Tests run to confirm behaviour: `comms/tests/test_mailhold.py`, `comms/tests/test_owner_comms_083.py`, `community/tests/test_register_emails.py`, `community/tests/test_register_export.py`: 145 passed.

No high findings. 1 medium, 3 low, 4 info.

## Findings

### R-1 (medium): the register import fills in a missing email without the fresh check the person page requires

- Where: `community/register_import.py:1087` (`write`, `for fill in result.emails`) calling `community/services.py:2120` (`fill_email_from_register`); the view's fresh check (`community/register_views.py`, `register_import_run`) asks only when a "Use the file's" choice is posted.
- Scenario: the 0.83.0 "Email on record" box (`set_email_by_board`) requires a fresh passkey or app check even for an owner with no email yet, because "the email decides where an invitation goes" (its own docstring, coordinator 2026-12-07), and invitations need no further check (`accounts.services.create_invitation` sends to the email on the record). The import's fill-in writes the same field for a matched owner with no email and no login with only a board session: a hijacked or unattended board session (no fresh factor) uploads a register giving owner X the attacker's address, imports it, then sends X an invitation and signs up as X, seeing X's account and acting for X's home. The rest of the import runs as before (new owners were always recorded with the file's email), so this is a gap between two paths to one field, not a new class of risk.
- Suggested fix: treat a non-empty `result.emails` like a `FRESH_FIELDS` choice: in `register_import_run` ask `fresh_mfa` when `result.emails` is non-empty (or make `needs_fresh` include it), and in `write` refuse the fill-in for an actor other than SYSTEM without `fresh_mfa.is_fresh(request)` (the service-level check `set_email_by_board` already has). Add a test that an import with a fill-in and no fresh check writes nothing and asks for the check.

### R-2 (low): the email fill-in skips the household-member refusal

- Where: `community/register_import.py:957` (`own(number)` is the lot-level own-matter check) versus `set_email_by_board`, which also refuses `conflicts.shares_a_home(actor, person)`.
- Scenario: owner P is matched on lot 12 (not the importer's) but also co-owns lot 30 with the importing board member. `own(12)` is False, so P's missing email is filled by the importer, while the person page would refuse the same change ("another board member records their email", D65). "Use the file's" for email goes through `set_email_by_board` and is refused, so only the fill-in path is affected.
- Suggested fix: in `_compare`, route a candidate whose person `shares_a_home` with the actor to `own_emails` (left for another board member, audited by `refuse_own_stages`), as for the importer's own homes.

### R-3 (low): an election's `homes_not_counted` (and `eligible_lots`) are not frozen by a database trigger

- Where: `governance/migrations/0034_homes_not_counted.py` adds `homes_not_counted` to `governance_vote_freeze` for votes only; `governance/elections.py:627` sets it on `Election` when voting opens.
- Scenario: for votes the quorum snapshot is enforced in Postgres; for elections, `eligible_lots` and the new `homes_not_counted` stay changeable after voting opens (only the application leaves them alone). A later code path or a hand-run update could recompute the election's quorum denominator after ballots are cast, which the append-only and snapshot rules forbid. Pre-existing for `eligible_lots`; the new column copies the gap.
- Suggested fix: a migration adding a `BEFORE UPDATE` trigger on `governance_election` that refuses changes to `eligible_lots` and `homes_not_counted` once `state` is not `nominations`/draft, with a test like the vote freeze's.

### R-4 (low): the ClamAV health check can request a reload every 5 minutes indefinitely

- Where: `docker/clamav/clamd-check.sh:42-46`.
- Scenario: if the loaded daily version never catches up with the file on disk (a reload that fails, a corrupt `daily.cld` header with a higher number, a disk version clamd rejects), each 5-minute check sends `RELOAD` again and still reports healthy. With in-place reloads (D26) scanning pauses during each reload, so uploads can stall repeatedly with no alert. `nc` is used without its own timeout (the compose `timeout: 10s` bounds it). No injection: the only inputs are the signature header and `stat`, both validated as digits.
- Suggested fix: remember the version a reload was requested for (a file under `/tmp` in the container) and, if the same mismatch is still there on the next check, stop requesting and exit 1 so the container shows unhealthy and the portal's health page reports it; use `nc -w 5` where the image's `nc` supports it.

### R-5 (info): opening mail to the community is one board member with no fresh check outside setup mode

- Where: `comms/mailhold.py:510` (`switch_off`), `comms/mailhold_views.py:42`.
- Scenario: as decided (D173, D168), a single board session opens mail to the community; the effect cannot be undone for messages sent afterwards (held ones are never sent). It is audited and the board is emailed. Noted only because it is the one irreversible switch in this release without a fresh check; no change unless the owner wants one.

### R-6 (info): the two mail-hold exceptions and the phone-confirmation text can reach a number the board or sysadmin types

- Where: `core/credential_checks.py:1155-1166` (Keys and connections text test uses `TwilioProvider()` directly, by design outside the hold), `comms/sms.py:280` (`for_login`: a board login confirming a phone number is judged by the login, so the code goes to whatever number is entered).
- Scenario: a sysadmin (fresh check) or a board member can send one fixed text (a test line or a sign-in code) to any number while the hold is on. Fixed wording, no personal data, audited; it matches the intent (the number is not on file yet). The inbox connection-test exception is narrow (token, single To at the reply domain, fixed text, no cc/bcc/attachments) and checked before tagging.

### R-7 (info): `phase_run` leaves the backgrounded command running if the installer is interrupted

- Where: `infra/poc/lib.sh` (`phase_run`, `"$@" &`).
- Scenario: Ctrl-C during "Building the portal image" or "Starting the portal" ends the script but the `docker compose build/up` child continues. Harmless (idempotent commands, no secrets in the progress lines, no temp files), but a re-run can overlap it. Suggested: `trap 'kill "$pid" 2>/dev/null' INT TERM` inside `phase_run`.

### R-8 (info): the export's formula guard does not round-trip a value with leading spaces before `=`

- Where: `community/register_import.py:201` (`_unquote`) versus `core/lists.py:19` (`safe_cell`).
- Scenario: `safe_cell("  =x")` gives `'  =x`; `_unquote` only strips a quote directly followed by a formula character, so re-importing an unedited export stores the leading quote. Not exploitable (the export stays formula-safe both ways); a data-quality nit for odd names.

## Checked and fine

- Mail hold: hooks at the lowest layer of each channel: `RedirectingBackend._send_and_record` (every backend, per message and per recipient; held copies get a "Held (pre-launch)" `OutgoingEmail` with keyed hashes only), `sms.provider()` wrapper checked at each send, push at both `queue_for_users` and the worker's `deliver`, Twilio Verify `start` (fails closed when no login is in context), and every paper path (`create_letter` of PostGrid, Click2Mail and DocuPost plus `print_mail` checks; DocuPost always treated as live). No other sender found (`smtplib` in Keys only signs in; push test only validates keys). `setting_on()` fails closed; `request_cache` never caches across requests or in the worker. `HeldMessage` holds channel, kind and area only; logs carry counts. Banner only for privileged groups; owners see nothing. Open is board-only (`mail_hold.open` + explicit board check, never a non-board sysadmin), select_for_update on the row, audited by setting name.
- Owner communications: board-only approve (`owner_comms.approve`); writer can never approve outside D112 setup mode; own matter via `matter_lot_ids` (special assessments on some homes) and `conflicts.refuse` audited before the transaction; approval, withdrawal and cancel are new rows; release happens once under `locks.lock` with a `release_of` guard; emails resumable by person and keyed by communication; the manager can draft and cancel only their own draft. `owner_comms.approve` is not in `board_matrix.SHARED_SECOND`, so the pre-lock `second` flag cannot widen anything. All pages behind `owner_comms.view` plus a scoped queryset (404 out of scope); all state changes POST-only with CSRF.
- Mailed announcements: nothing published before approval; the PDF view uses `Announcement.objects.for_user` and 404s for announcements without a communication; the PDF has no recipient. PDF text goes through `pdf.plain` into the hand-written PDF writer (no HTML rendering); letters and emails are plain text.
- Register: the export is board-only (`ownership.manage`), built in memory, `Cache-Control: no-store`, sandboxed CSP, audited by row count, formula-safe in CSV and XLSX; the import holds `select_for_update` on the record with an `imported_at` guard and a fingerprint, so a double press or a changed register is refused; "Use the file's" goes through each field's own service (fresh check for email, phone and mailing; deed rules for ownership type; owners never changed by import); `set_email_by_board` refuses signed-up people, one's own record and household, addresses in use, needs a fresh check and revokes open emailed invitations; audit carries ids, flags and counts only.
- Ownerless homes: proration in integer cents, half-up rounding with `calendar.monthrange` (leap years correct), the 1st is a whole month, zero or negative results post nothing, the unique (lot, period) constraint stops a double charge, sales are never prorated, nothing before `charges_began` and never back-charged. The vote freeze trigger now also fixes `homes_not_counted`.
- Shell: `clamd-check.sh` has no injection (no external input, digits validated) and runs as the image's user; `lib.sh` progress lines print fixed words and service names only. No page, email or help text in the diff names a script or OS command (D117).
- No personal data in new log lines or audit metadata; no secrets or real data in fixtures.

## Resolution (coordinator, 2026-12-07)

- R-1 fixed in 0.83.0: filling in emails from the register needs a fresh passkey or app check (view and service).
- R-2 fixed: an importer's household's email fill-ins are left for another board member.
- R-3 fixed: governance migration 0036 freezes an election's eligible homes once nominations close.
- R-4 fixed: the scanner health check fails after three reloads that never take.
- R-5, R-6: accepted as designed (owner decisions D173 and the Keys text test).
- R-7 fixed: the installer's step runner stops its child on Ctrl-C.
- R-8 fixed: the spreadsheet formula guard round-trips exactly.

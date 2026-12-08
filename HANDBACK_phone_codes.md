# b085: sign-in codes by phone for anyone without an elevated role

Branch `claude/b085-phone-codes-eligibility` (from origin/main). Owner decisions 2026-12-08, recorded as a D164 addendum in `docs/decisions.md`.

## What changed

1. **Eligibility** (`accounts/phone_signin.py`): `eligible()` is now "not elevated". `core.policy.ELEVATED` (= `PRIVILEGED_GROUPS`: board, manager, ARC reviewer, auditor, sysadmin) is defined once in the policy. `phone_signin.elevated()` adds offices and the `is_staff` / `is_superuser` flags, now or ended within 30 days (`ELEVATED_LOOKBACK`). A login with no home or role is eligible. A login with no Person record and no staff flags is eligible too (it has no roles to check). The elevation guard (`core/elevation.py`, `core.policy._compute_roles`) is unchanged. Tests cover a no-home phone-code login that is later given a board seat, the manager role or the sysadmin role.
2. **Board "why not" note**: `phone_signin.board_reasons_for(people)` costs three queries in total, however many people there are. `community_reasons()` and `BOARD_REASONS` give the wording. The four reasons are: the feature is off, Twilio Verify is not connected, an elevated role now or within 30 days, and the mail hold.
   - **Person page:** the Login card lists every reason that applies, but only while the person has no passkey or app.
   - **Invitations:** the reasons that apply to everyone are shown once, in a "Why owners aren't offered sign-in codes by phone" panel. An elevated owner who isn't signed up gets the reason on their row.
   - The note never shows a number and never names a script or command.
3. **Mail hold** (D173): `phone_signin.held_until_golive()` uses `mailhold.active()` and `user_allowed()` and counts nothing. `enrol_refusal()` returns `golive`, with the wording "Codes by text or phone call: available after go-live."
   - The setup step and Sign-in and security show that line as plain text, not a link.
   - The setup page shows the same words, and enrolment refuses without sending.
   - With the hold off, or anywhere other than production, it sends as usual.
4. **Docs:**
   - `docs/claude/security.md` D164 line.
   - `docs/manual/security.md`, `owners.md` and `board.md`.
   - The feature description (`core/features.py`, renamed "Sign-in codes by phone (not for the board or staff)").
   - The People and access setup step wording (`community/setup.py`).
   - The `not_eligible` wording.

## Added by the coordinator (2026-12-08): the test phone on Testers

The owner said "yes, add it to the Testers page in 85". The catch-all test phone, until now only `TEST_SMS_NUMBER` in the server's `.env`, can be set on **Server tasks → Testers**.

- **Who can set it:** sysadmin only (`testers.manage`), with no fresh check (D168).
- **Where it applies:** the page is still 404 on the live portal. `comms/testphone.py`'s `number()` returns "" there whatever is stored, so `twilio_verify.target` and `comms.sms` keep sending to real numbers. This is tested.
- **What is stored and shown:** the number is checked to E.164. The page and System status show only "set (ends 1234)". The audit log records `testers.test_phone_set` / `testers.test_phone_cleared` with `{"setting": "test_phone"}` and never the number.
- **Which number wins:** the portal's value. `TEST_SMS_NUMBER` stays as the fallback. The page says which one is in effect ("saved here" or "from the server's settings") without showing the server's number. **Remove it** goes back to the fallback.
- **Kept per server:** stored in `comms.TestPhone`, one row per `core.environment.current()` (migration `comms.0045`).
  - A refresh of the test box keeps it: it rides in `core.testcopy_credentials`'s sealed blob, and `testcopy.credentials_kept` now records a boolean `test_phone`.
  - A backup of the same server brings its own row back.
  - A database copied from another environment never applies its row.
  - The masker drops the table (`DROPPED`, `DROP_ORDER`), and the demo reseed keeps it (`keep_config`, group `testers`).
  - Limit: restoring production's backup onto the test box would lose the test box's value. That is not one of the flows today.
- **Where it is used:** everywhere `TEST_SMS_NUMBER` was read: `twilio_verify.target`, `core.environment.sms_target` (which feeds `comms/sms.py`), `comms/testmail.py`'s text fallback, and `core.environment.summary()` (key `test_phone` replaces `sms_number`).
- **Where it shows:** System status's Environment card reads "Test phone: set (ends 1234)", and the setup wizard's server step mentions it.
  - The text-messages line no longer names `TEST_SMS_NUMBER`.
  - `test_setup_wizard_guard` was extended for it.
- **URL matrix:** no new URL. The new actions post to the existing `testers` page, which the matrix already lists.
- **Docs:** `docs/claude/deployment.md` (test box section), `docs/manual/sysadmin-setup.md` (8.9, 8.10), `docs/disaster-recovery.md`, `.env.example`, and a D163 addendum in `docs/decisions.md`.
- **Tests:** `comms/tests/test_testphone.py` (21). Two tests in `core/tests/test_environment.py` got the `django_db` mark, because the test phone is now read from the database.

## Approval rules page (D181)

Enrolling phone codes is not an approval step. It is a person's own sign-in method, not an elevated action, and no second person is involved. Nothing new needs to go on the Approval rules page (D181, 0.86.0).

## Tests

- New: `accounts/tests/test_phone_eligibility.py`, 30 tests, all passing. It covers:
  - the no-home login is offered codes and can enrol;
  - every elevated role is refused, and each one ended within 30 days too;
  - the elevation guard still holds a role given later;
  - the board note shows each reason and never the number;
  - the note is board-only;
  - the mail hold shows "available after go-live" and enrolment sends nothing;
  - with the hold off, it sends;
  - the audit carries no number or code.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest accounts core comms community audit` (final code, test phone included): 10419 passed, 6 skipped, 0 failed.
- URL matrix: no new pages, so it is unchanged.

## For the coordinator

- Proposed IDs, manual checks and a catalogue file are in `HANDBACK_phone_codes_ids.yaml`.
- The existing catalogue `regression/catalogue/phone_signin_057.yaml` still says "only for homeowner-side logins" in its first feature. Its tests still hold, but the wording could be updated.
- `CLAUDE.md` (Security rule, D164 exception) still says "homeowner-side logins may opt in". "Never board or staff" is still true. I was told not to edit CLAUDE.md, so I left it. A suggested replacement is "logins without an elevated role may opt in".
- Not changed, already true before this branch: the elevation guard covers role groups and offices. It does not cover the Django `is_staff` flag, which only matters if `ADMIN_ENABLED`. An `is_staff` login can't enrol phone codes. A phone-code login given `is_staff` later is not held back from the admin site.
- `ruff check .` reports one E501 in `community/tests/test_config_transfer.py:32`. It is on origin/main as well, I didn't touch it, and the ci stage passes.
- Owner help: no How it works topic covers sign-in, so the owner-facing wording is in the Sign-in and security page, the `not_eligible` message and `docs/manual/owners.md`.

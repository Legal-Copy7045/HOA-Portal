# Handback: pre-launch mail hold (D173)

Branch `claude/b083-mail-hold`, from `main` at 0.81.1. No PR opened. VERSION,
CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml and RUNS.md
are untouched.

## What it does

On the **production stage of the live portal** only (`DEPLOYMENT_STAGE=production`,
`ENVIRONMENT=production`, not a test system), a database setting `comms.MailHold`
(on after a fresh install and on upgrade, migration `comms/0040_mail_hold.py`)
holds every message to anyone but logins holding a current board seat and
sysadmins. Board and sysadmin mail, sign-in mail, invitations and recovery to
them go out normally. Everything else (email, texts, push, phone sign-in codes)
is held, counted by channel, kind and area (`comms.HeldMessage`, no personal
data) and never sent. Live paper mail is refused. Checked per recipient. A held
email's delivery record reads "Held (pre-launch)". `EMAIL_REDIRECT_ALL_TO` stays
refused on production.

**POC / test box / local:** a no-op (`mailhold.applies()` is false). D163 test
mail and D132 govern there. The setting row exists everywhere (one migration
for all stages), and the settings page opens everywhere with a line saying the
hold does nothing on that system. That keeps the page visible in walkthroughs
on the POC. The banner, System status box and Review card show only where it
applies.

## Files

New:
- `comms/mailhold.py`: state, who may receive, the per-channel hooks, counting, banner, status, switch on/off.
- `comms/mailhold_views.py`, `templates/comms/mail_hold.html`, `templates/comms/mail_hold_open.html`: pages `mail_hold` (`/board/mail-hold/`) and `mail_hold_open` (confirm page).
- `templates/partials/mail_hold_banner.html`.
- `comms/migrations/0040_mail_hold.py`: models `MailHold`, `HeldMessage`, and a row created **on**.
- `comms/tests/test_mailhold.py`, `regression/catalogue/mail_hold_173.yaml`.

Changed:
- Hooks:
  - email: `core/email.py` (`_send_and_record` calls `mailhold.hold_emails`; `_send` calls `mailhold.mark_inbox_tests` before tagging)
  - texts: `comms/sms.py` (`provider()` wraps with `mailhold.wrap_sms` on the production stage; `start_verification` judged by its login)
  - push: `comms/push.py` (`queue_for_users`, `deliver`)
  - phone sign-in codes: `accounts/twilio_verify.py` (`TwilioVerify.start`), with the words for code `held` in `accounts/phone_signin.py`
  - paper: `comms/postgrid.py`, `comms/click2mail.py`, `comms/docupost.py` (`create_letter` calls `refuse_paper`; failure words `mail_held`); `comms/print_mail.py` (`service_ready`, `check_send`, `_send_postgrid`, `_send_click2mail`, `_send_docupost`)
- Delivery status: `comms/delivery.py` (`HELD`, "Held (pre-launch)", `summary_for` counts `held`); `templates/governance/meeting/_workspace.html` shows the held count.
- `comms/models.py`: the two models, placed above the D-MULTI-REPLY import at the end.
- Permissions and records:
  - `core/policy.py`: `mail_hold.view` (board and staff), `mail_hold.open` (board), `mail_hold.close` (board and sysadmin)
  - `core/role_map.py`: labels
  - `audit/actions.py`: `comms.mail_hold_changed`, with setting, on, held and setup_mode
  - `community/tasks.py`: board notices `mail_hold_off` and `mail_hold_on`, both urgent
- Visibility:
  - `core/context_processors.py` and `core/settings/base.py`: the `mail_hold` banner processor
  - `templates/base.html`
  - `core/views.py` and `templates/core/system_status.html`: the System status box
  - `core/navigation.py`: a Settings hub tile under "Letters and mail", board and sysadmin only
  - `community/setup.py`: **one link line** on the notices step
  - `community/setup_views.py`: `_review` gets `mail_hold=_mail_hold()` and a small helper
  - `templates/community/setup/review.html`: the Review card
  - `templates/community/setup/home.html`: one line on the Settings setup card, from the banner context
- Registries: `core/keep_config.py` (RESET), `core/maskcopy_fields.py` (HeldMessage fields kept: counts only).
- Tests: `core/tests/test_url_matrix.py` (two PROTECTED entries), `community/tests/test_setup_wizard_guard.py` (one test), `accounts/tests/test_phone_signin.py` (one production-stage test now switches the hold off first, as on a live portal after opening).
- Docs:
  - `docs/claude/comms.md`: new bullet after D163
  - `docs/claude/deployment.md`: new bullet after the production settings
  - `docs/decisions.md`: D173
  - `docs/manual/sysadmin-setup.md`: new section 4.3, notes in 6 and 6.2, and the go-live checklist line "a board member switches off the mail hold" right after the `EMAIL_REDIRECT_ALL_TO` line
  - `docs/manual/board.md`: Communications bullet and an Invitations note

## New test node ids

`comms/tests/test_mailhold.py::`
- test_the_migration_creates_the_hold_on
- test_a_missing_row_comes_back_on
- test_off_the_production_stage_the_hold_does_nothing
- test_the_test_box_is_not_held_either
- test_board_and_sysadmin_mail_goes_out
- test_an_owner_message_is_held_counted_and_recorded_as_held
- test_a_message_to_the_board_and_an_owner_goes_to_the_board_only
- test_the_manager_is_held_too
- test_sign_in_mail_to_a_board_member_goes_out
- test_a_message_marked_as_the_inbox_test_without_the_check_is_held
- test_a_tester_row_lets_nothing_through_on_production
- test_a_board_members_register_address_counts
- test_a_former_board_member_is_held
- test_held_mail_is_never_sent_later
- test_after_opening_owners_get_mail
- test_logs_and_counts_carry_no_personal_data
- test_push_reaches_the_board_and_sysadmins_only
- test_push_deliver_holds_at_the_worker
- test_texts_reach_board_numbers_only
- test_a_board_members_own_code_goes_to_a_number_not_on_file
- test_a_phone_sign_in_code_for_an_owner_is_held
- test_live_paper_mail_is_refused_and_test_mode_is_not
- test_docupost_is_refused_while_held
- test_a_board_member_opens_mail_audited_and_the_board_told
- test_only_a_board_member_opens_mail[sysadmin|manager|owner]
- test_a_sysadmin_on_the_board_may_open_mail
- test_a_board_member_or_a_sysadmin_switches_it_back_on[board|sysadmin]
- test_the_manager_and_owners_cannot_switch_it_back_on[manager|owner]
- test_the_count_starts_again_when_switched_back_on
- test_in_setup_mode_opening_mail_needs_a_fresh_check
- test_the_board_opens_mail_through_the_confirm_page
- test_the_confirm_page_refuses_everyone_but_the_board[sysadmin|manager|owner]
- test_the_settings_page_by_role
- test_a_sysadmin_switches_it_back_on_from_the_page
- test_the_banner_by_role[board-True|sysadmin-True|manager-True|owner-False]
- test_no_banner_once_mail_is_open_or_off_production
- test_system_status_shows_the_hold
- test_the_setup_guide_shows_the_hold
- test_every_email_backend_ends_in_the_hold (transport coverage)
- test_texts_push_codes_and_paper_each_call_the_hold (transport coverage)
- test_no_sender_outside_the_hooked_modules (transport coverage: an AST scan for sending primitives outside the hooked modules)

Also `community/tests/test_setup_wizard_guard.py::test_the_mail_hold_is_on_the_notices_step`,
and the URL matrix's parametrized cases for `mail_hold` and `mail_hold_open`.

## Test results (local Postgres 16)

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `comms/tests/test_mailhold.py`: 50 passed (after the Testers correction).
- `comms/tests/`: 1237 passed (run before the Testers correction; the hold tests re-ran after it).
- `community/tests/`: 2066 passed + 3 permission-matrix rows fixed (`test_authorization.py` now lists `mail_hold.*`), then `test_authorization.py` + `test_setup_wizard_guard.py`: 100 passed.
- `core/tests/test_url_matrix.py` + `core/tests/test_query_budget.py`: 1314 passed (no budget change needed: off the production stage the banner adds no query; on it, two per staff page).
- Other production-stage tests (payments, setup mode, demo, environment, keys, DR, offsite, view-as-person, bank connections): 404 passed; `accounts/tests/test_phone_signin.py`, `comms/tests/test_testmail*.py`: passed.
- `core/tests/test_keep_config.py`, `test_maskcopy.py`, `test_fresh_registry.py`, `test_append_only_coverage.py`, `test_role_map.py`: passed.

## Manual check (for regression/manual.yaml, coordinator to add with a new ID)

On a production-stage box (`DEPLOYMENT_STAGE=production`, real mail relay, before go-live):
1. Sign in as a board member: the banner "Pre-launch mail hold is on: ... 0 messages held." shows and links to Settings → Pre-launch mail hold. Sign in as an owner (or preview as owner): no banner.
2. Invite a second board member (People → board seat, then invite): the invitation arrives.
3. Send something to an owner (for example invite an owner from Invitations, or publish a notice): nothing arrives; the banner count goes up by one per owner; the record's delivery shows "Held (pre-launch)".
4. With a live PostGrid key saved, try to send a paper mailing: it is refused with the mail-hold words.
5. As a sysadmin who is not on the board: the page says only a board member can open mail; the confirm page answers 403.
6. As a board member: Open mail to the community → the confirm page's three points → confirm. The board gets a "Mail to the community opened" email; the banner disappears. Send something to an owner again: it arrives. The held message from step 3 never arrives.
7. Optional: as the sysadmin, switch the hold back on; the board is emailed and the count starts at 0.

## Where this touches the other branches

- **claude/b082-paper-approval** (one approval, several delivery methods): my paper hooks are at the transport layer, in each service's `create_letter` (postgrid, click2mail, docupost). b082 can add methods above that without touching them. Its likely textual overlaps are `comms/print_mail.py`: the hold lines in `service_ready` (plus the new `_live` helper below it), `check_send` (just after `cfg.configured`), and right after the `cfg.configured` check in `_send_postgrid`, `_send_click2mail` and `_send_docupost`. Each insertion is a 4 to 5 line block; keep it on any new or renamed send function. A new delivery method that emails or texts goes through `core.email`'s backend and `sms.provider()`, so it is held automatically. `test_no_sender_outside_the_hooked_modules` fails if it adds a new raw sending primitive. Both branches probably add a `comms` migration numbered 0040: renumber one at merge, then run `makemigrations --check`.
- **claude/b083-setup-order**: `community/setup.py` has one tuple added to the notices step's `links`. `community/setup_views.py` has `mail_hold=_mail_hold()` in `_review`'s context and a 9-line `_mail_hold()` helper after `_review`. The templates `review.html` and `home.html` each have one inserted block. If the notices step is renamed or moved, keep the link on whichever step holds notices; `test_the_mail_hold_is_on_the_notices_step` names the step key `notices`.

## Open questions for the owner or coordinator

1. **Resolved (coordinator, owner's words "Testers shouldn't exist in Prod though")**: Testers play no part; the banner reads "Pre-launch mail hold is on: only the board and sysadmins receive messages. N messages held."; `test_a_tester_row_lets_nothing_through_on_production` checks a Tester row on production lets nothing through. The Testers page is unchanged (404 off test systems).
2. **Manager, ARC reviewers and auditors are held** unless they also hold a board seat or are sysadmins (the owner said board and sysadmins). They do see the banner. Confirm.
3. **Vendors and other outside addresses** (vendor onboarding links, work orders) are held like owners. Fine before go-live?
4. **Paper mail the board prints itself** is not stopped (the portal never posts it). Only the print-and-mail services are refused.
5. **Two exceptions** pass the hold. One is Keys and connections' text test to the number the sysadmin types. The other is the Association inbox's connection test to the association's own address, which is needed so D171's first connection can pass during setup (found while testing: `comms/tests/test_testmail_inbox.py::test_off_a_test_system_the_connection_test_is_unchanged` failed without it). Both are documented in D173.
6. **Domain records count held mail as "not sent".** A held message returns 0 from the backend, like D163's dropped mail. Callers that keep their own "emailed" bookkeeping (for example statement sends that ignore the count) may still record an email as sent in their own records. The delivery record (`OutgoingEmail`) is honest. Worth a follow-up review of callers before go-live? Before go-live there is normally nothing to send.
7. **Decision number**: I took D173, the next free number on `main`. If another branch also took D173, renumber at merge.
8. **Catalogue `since`** is written as "0.82.0". Adjust to the release that ships it.

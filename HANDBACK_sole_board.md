# Handback: b084 sole board member (D177)

Branch `claude/b084-sole-board` from origin/main (0.83.0). No VERSION, CHANGELOG, CLAUDE.md, regression/ids or manual.yaml edits.

## What it does
- `core/sole_board.py`: the rule holds while exactly one person has an active board seat (live; `request_cache` for one page read only), not for a member who ended another person's seat in the last 90 days (audit `seat.ended` with another `person_id`; resignations don't count). `may_act_alone(actor, request)` = the rule applies + fresh second factor (`fresh_mfa.is_fresh`, registry entries added).
- Two-person rules / always-two floors / Keys and connections confirmations / delayed waits: `setup_mode.may_act_alone` asks `sole_board.may_act_alone` first, so every existing two-person call site works unchanged; `setup_mode.record_alone` records `basis=sole_board` outside setup mode (audit `sole_board.approved_alone`).
- Own matters: `conflicts.own_matter` / `refuse` / `refuse_any` / `shares_a_home` read False for the sole member with a fresh check (`conflicts.is_own` keeps the plain fact). On a form sent, the first use per matter per request is recorded. The request comes from the new `core.sole_board.CurrentRequestMiddleware` (or `refuse(request=...)`). Refusals without the check say "You are the only board member... confirm it's you".
- Register import: the importer's own home (file lists them) is filled with a fresh check; own stages/emails/household go through `own_matter`/`shares_a_home`.
- Self-grants (`community.services._refuse_self_grant`): an ownership, account contact or office allowed and recorded (`self_grant.*`); a board seat and a role still refused.
- Records: `core.SoloApproval` gains `basis`, `area`, `lot_number` (migration `core/0038_sole_board`); new append-only `core.SoleBoardAcknowledgement` (trigger in the migration). Pages say "approved alone (sole board member)" via `{% alone_words obj %}` / `setup_mode.alone_words`. The setup-mode page lists only setup-mode records.
- End and handover: recording a second seat audits `sole_board.ended` (`record_board_seat`); other board members get My items "Done alone by the sole board member" -> page `sole_board` (Settings, `settings/sole-board/`, `sole_board.view`/`.acknowledge`, board only): date, area, action, lot number; "I have read the list" acknowledges (audit `sole_board.acknowledged`).
- Banner on every page for the sole member (`partials/sole_board_banner.html`). Security step of the setup wizard explains it (guard test added). D177 in `docs/decisions.md`; `docs/claude/authorization.md`; `docs/manual/board.md`.
- Unchanged: setup mode's real-money refusals, manager never decides, D58, D98, owner votes, MFA, audit, append-only.

## Proposed CLAUDE.md wording (keeps it under 8 KB: 8180 bytes)
In **Authorization**, replace
"and, in initial setup mode, one board member with a fresh second factor completes them (`core/setup_mode.py`, D112; never own matters)"
with
"and one board member with a fresh second factor completes them in setup mode (D112, not own matters) or as sole board member (D177)".

## Known limits / follow-ups
- Some pages decide two-person wording with `setup_mode.on()` directly (e.g. `community/views.py:1083`, `operations/spending.py:272`, `comms/owner_comms.py:1162`, `core/credentials.py:2055` text); the services accept the sole member, but those pages' hints/buttons may still say a second member is needed. Worth a sweep.
- An own-matter step recorded in a POST that later fails in a separate transaction leaves a record naming the attempted step.

IDs and manual checks: `HANDBACK_sole_board_ids.yaml`.

## For the Approval rules page (D181)
The rule is one function: `core.sole_board.may_act_alone(actor, request=None)` (beside `core.setup_mode.may_act_alone`, which calls it first), recording through `core.sole_board.record(actor, request, action, obj, area=...)`. Call sites touched:
- `core/setup_mode.py`: `may_act_alone` (asks `sole_board.may_act_alone` first: every existing two-person/delayed/Keys site reaches it), `record_alone` (basis `sole_board`), `refusal`, `alone_words`, `solo_history` (setup-mode rows only).
- `core/conflicts.py`: `own_matter` (via `sole_board.own_matter_override`), new `is_own`, `shares_a_home`, `refuse` (and so `refuse_any`), `note_for`.
- `community/services.py`: `_refuse_self_grant` (ownership, account contact, office), `record_board_seat` (`sole_board.seat_recorded`).
- `community/register_import.py`: `check` and `_compare` (`sole_alone` for homes listing the importer).
- `core/my_items.py` (handover item), `core/security_views.py` (`sole_board_page`), `core/context_processors.py` (banner), `core/settings/base.py` (`CurrentRequestMiddleware`), `core/fresh_mfa.py` (registry), `core/policy.py` / `core/role_map.py` (`sole_board.view`, `.acknowledge`), `audit/actions.py`.
- Wording only: `core/templatetags/portal.py` (`alone_words`), `ledger/books/views_journal.py`, `payments/views.py`, and four templates showing "approved alone".

## Test results (this branch)
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest core community ledger governance arc` (-n 4): first full run 33 failed / 11555 passed. All 33 were fixed and the files re-run green:
  - expected behaviour changes: tests with a single board member and a fresh check that expected own-matter or two-person refusals now seat a second board member (security_level, setup_mode, backup_schedule, register_emails, register_export, settings_page_060);
  - registries: `core/keep_config.py` and `core/maskcopy_fields.py` classify the new model and fields; the phone-table rule (`stack-sm`, `data-label`); no D-number on a page (`_security_step.html`);
  - query budget: owners pay nothing (cheapest checks first, the fresh check before any query); board pages +2 when the reader is the sole board member (banner), board home +5 measured, three of them untraced (follow-up).
- Re-run end to end after the fixes: `pytest core community ledger governance arc` -n 4: 11588 passed, 6 skipped, 0 failed.

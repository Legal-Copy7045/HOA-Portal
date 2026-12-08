# Handback: Make this the production site, and opening mail with held messages reviewed (D178)

Branch `claude/b084-production-switch` from `origin/main` (0.83.0). Owner request
2026-12-08, recorded as **D178** in `docs/decisions.md` (it changes D173's "held
items are never sent later"). Not edited: VERSION, CHANGELOG.md, CLAUDE.md,
regression/ids/*, regression/manual.yaml, RUNS.md. Proposed IDs and person-only
checks: `HANDBACK_production_switch_ids.yaml`.

## Part 1: Server tasks → Make this the production site

- New guarded host task kind `make_production` (`core/guarded_tasks.py`, new
  `poc_only` flag also on `host_tasks.TaskSpec`), its own page
  `ops/tasks/make-production/` (`make_production`, `core/browser_ops_views.py`,
  `templates/core/make_production.html`), service `core/make_production.py`.
- Sysadmin only (`system.run_task`), fresh passkey/authenticator check (D168
  registry and `role_map.FRESH_MFA_ACTIONS` updated), PRODUCTION typed, no
  board approval; offered only while `DEPLOYMENT_STAGE=poc` and not the test
  box (404 elsewhere; filtered from Server tasks; `offered_problem` refuses).
- Checks with plain fixes: demo people (named "(demo)" or example.* addresses)
  refuse; a busy server or silent agent refuse; Stripe test keys warn; Testers,
  a short HSTS, admin/debug and an email redirect are listed as changes.
- The mail hold goes on (`mailhold.ensure_on`, audited, board told) in the
  same transaction as the task row, so the agent never sees it with the hold off.
- Agent: `host-tasks.sh` case `make_production` → fixed
  `infra/poc/make-production.sh` (no arguments, `TASK_IDLE=1`). It refuses a
  non-POC or test-box `.env` (exit 3), `env_backup`s, `env_update`s only
  `DEPLOYMENT_STAGE=production`, `SEED_DEMO_ALLOWED=false`,
  `EMAIL_REDIRECT_ALL_TO=`, `BOARD_SEAT_SECOND_APPROVAL=true`,
  `ADMIN_ENABLED=false`, `DJANGO_DEBUG=false`, removes a
  `SECURE_HSTS_SECONDS` under a year, recreates web and worker
  (`up -d --no-deps --force-recreate --wait`, then `cloudflared_edge_only`,
  `egress_firewall_refresh`), and on failure `env_restore_keys` exactly those
  keys and recreates again (exit 1).
- After: `record_finished` → `make_production.after_switch` (only when the
  recreated web reads production): Testers cleared, audit
  `system.production_switched` (settings by name, count). `task_mail` adds the
  board and the next step; the task page shows "Next: open mail to the
  community". Board emailed before (request) and after (result). Audit
  `system.production_requested`. Setup wizard server step: "Production site"
  line with the link (`setup-production`); go-live checklists (runbook,
  sysadmin manual) updated. No page names a script or command.
- Migration: `core/migrations/0038_make_production.py` (HostTask.kind choice).

## Part 2: Opening mail with the held messages reviewed

- `comms/mailhold_release.py`; models `HeldPayload` (one per `HeldMessage`,
  which is unchanged), append-only `HeldRelease` and `HeldOutcome` (triggers in
  `comms/migrations/0045_held_mail_release.py`; grants via `AppendOnlyModel`).
- Keeping: `mailhold.note_held` now returns its rows and `_keep` stores the
  payload (never fails a send): email from `message.portal_original` (set by
  `core.email.tag`), one per held recipient; text; push (`hold_push(title=)`);
  live paper via `mailhold.paper_context`, set by `print_mail.send` (mailing id
  and options; release re-queues `service_send.queue`). Content sealed with
  `credentials.seal_for_worker` (web cannot open it), summary with
  `credentials.seal_web`; no keys → not kept (never in the clear). Sign-in
  mail, number-confirmation texts and phone codes: counted, never kept.
- Review page (`mail_hold_open`, board member with a board seat, fresh check
  on open and in the service): groups by area and kind, recipient name and
  role, subject, age, warnings (over 14 days; a later similar message to the
  same person; source withdrawn/closed/gone/edited; recipient not current);
  sign-in messages listed apart; Send none / all / selected (select-all per
  group, also without JavaScript) → confirmation by count → `decide`.
- Worker job `comms.tasks.release_held_mail` (+ `resume_held_mail` every 10
  min): per item, row lock, recipient re-check (current owner/contact/board/
  role; address still theirs and not bouncing; notice and statement consent;
  text opt-in and same number; a push device; print service's own checks),
  send through the normal channel, append-only outcome, payload deleted.
  Hold switched on again → the rest skipped. Audit by counts
  (`comms.held_mail_decided`, `comms.held_mail_released`); board emailed
  ("Held messages: what was sent", counts). Progress panel on the mail hold
  page, polled (`mail_hold_release_status`).
- `mailhold.switch_off(actor, request, choice="none", selected=())` keeps its
  name and now needs a fresh check always (D173 asked only in setup mode).

## Tests

- `core/tests/test_make_production.py`, `comms/tests/test_mailhold_release.py`
  (new); `comms/tests/test_mailhold.py` updated for the review flow;
  URL matrix entries; setup wizard guard test; catalogue
  `regression/catalogue/production_switch_178.yaml` and the D173 catalogue's
  renamed matches.
- Results: see the report in the session (ci stage and pytest for comms,
  core, community).

## Approval rules (for the 0.86.0 Approval rules page, D181)

Each elevated step is one function marked `# approval-rule: <key>`:

- `system.make_production`: `core/make_production.py:request_switch`; one
  sysadmin, fresh passkey/authenticator check, PRODUCTION typed, no second
  person, board emailed before and after. (Its fresh check is enforced through
  `core.browser_ops._check_person` with the guarded spec `fresh=True,
  approval=False`, and on the page `core.browser_ops_views:make_production_page`.)
- `mail_hold.open`: `comms/mailhold_release.py:decide` (also reached via
  `comms.mailhold.switch_off`); one board member, fresh check (in
  `_check_person` via `mailhold.fresh_needed`, and on the page
  `comms.mailhold_views:mail_hold_open`), confirmation by count, no second
  person, board emailed. Switching the hold back on (`mail_hold.close`, board or
  sysadmin, no fresh check) is unchanged from D173.

## Owner-approved fix: server-secrets.sh rollback (2026-12-08)

`infra/poc/server-secrets.sh` `recreate_app` ended with lines that succeed, and
every caller runs it as `if ! recreate_app` (set -e off there), so a failed
`compose up` was hidden and the old values were never put back. It now returns
non-zero on a failed start (as `make-production.sh`). Test:
`core/tests/test_server_secrets_rollback.py` (the real script's secret-key
rotation with a fake docker; fails without the fix). Catalogue
`regression/catalogue/server_secrets_rollback_0841.yaml`; a manual check in the
ids handback.

## Notes for integration

- Migrations: `comms 0045_held_mail_release`, `core 0038_make_production`
  (renumber if another branch takes these numbers).
- Independent of D177 (sole board member rule, claude/b084-sole-board).
- Catalogue `since: "0.84.0"`: adjust to the release this lands in.
- Choices recorded in D178: per-recipient items; at-least-once sending; paper
  "sent" means queued again (DocuPost skipped: needs a fresh price); messages
  held before this release are discarded ("held before kept copies existed").

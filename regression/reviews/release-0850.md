# Security review: release 0.85.0 (`origin/main...origin/claude/integ-0841`)

Read-only review, 2026-12-08. Scope: D178 "Make this the production site" and
"Open mail with the held messages reviewed", the `server-secrets.sh` rollback fix,
the governance owner decisions (`meeting.view_executive`, ARC recusal for homes on
the acknowledgement list, the reviewer's blank paper application, audited own-matter
refusals), free-text governing rules, `core/features.py` work-order gating,
`CapitalContribution.recorded_by` nullable, the fixes for 0.84.0's lows, and the
in-memory CI database. The persona suite (`regression/scenarios`) was not reviewed
except where CI runs it. No product code changed.

**Counts:** high 0 · medium 2 · low 6 · info 9

## Findings

1. **Medium: the auditor still opens executive-session minutes filed for open board meetings.**
   `documents/models.py:82-111` (`executive_session_document_ids`), `governance/agenda.py:2294-2326`.
   The exclusion covers only meetings of kind EXECUTIVE (their `minutes_document` and their
   packets). But private business is usually taken on an open BOARD meeting, and publishing it
   files a separate "Executive session minutes: …" PDF (`MeetingPublication.private_document`)
   in the board folder (`Visibility.BOARD`). That PDF has every private item's title, topic,
   description, motion, named votes and the private notes. It isn't in the excluded list, so
   the auditor (`document.view_board`) finds it in the documents library, search and downloads.
   The same applies to documents attached to private agenda items, which the board packet of an
   open meeting bundles (`governance/packets.py:140-155` keeps them for the board variant).
   `governance/tests/test_executive_auditor.py` only covers EXECUTIVE-kind meetings.
   Scenario: the board holds a regular meeting with one private item (a collections matter) and
   publishes the minutes. The auditor opens Documents, Board, "Executive session minutes: …" and
   reads how each member voted on the named owner's matter.
   Fix: add `MeetingPublication.private_document` ids to `executive_session_document_ids()`.
   Leave out documents attached only to private agenda items, or have the board packet drop
   private items' attachments for people without `meeting.view_executive`. Add a test that
   publishes a board meeting with a private item.

2. **Medium: an applicant can recuse reviewers they choose by adding those reviewers' homes to the acknowledgement list.** *Fixed (owner 2026-12-08): only homes the committee or board add recuse (`SignoffRequest.committee_added`, arc 0023); applicant additions capped at 20.*
   `arc/services.py:85-97` (new recusal from `SignoffRequest` lots), `arc/signoffs.py:168-175`
   (`can_arrange`: the applicant), `:220-262` (`add_signoff_lot`), `:312-320` (`_withdraw_waiting`
   only withdraws pending rows), `arc/signoff_views.py:100-115`.
   Since the D87 addendum, any home on the list recuses its owners, contacts and tenants. The
   applicant may add any community home while the request is open. The own-matter check skips
   applicants, and nothing caps the count (`MAX_EXTRA` = 20 isn't applied here).
   Scenario: an owner expecting a refusal adds the homes of the two ARC reviewers and three board
   members who usually object. All five are recused from deciding, voting and seeing the request
   as staff. Once a neighbor has answered, the row can't be withdrawn, so the recusal is
   permanent. If every board member is recused, no unrecused board member is left to remove
   the rows (`is_board_side` needs one), and the request can't be decided.
   Fix (confirm with the owner, since it is their rule): recuse only for homes the committee or
   board put on the list (`locked`, `asked_as_affected`, or `created_by` not the applicant) plus
   the plan neighbors and affected lots. Alternatively, have an unrecused board member approve
   applicant-added homes before they count. In either case, cap applicant additions at `MAX_EXTRA`.

3. **Low: held messages are kept with no time limit while the hold stays on.** *Fixed (owner 2026-12-08): held messages expire after 60 days as an append-only "expired" outcome (comms 0046).*
   `comms/mailhold_release.py:133-155` (`_store`), `:222-238` (`keep_email`), `comms/models.py` (`HeldPayload`).
   Each held email is kept whole: body, HTML, and attachments up to 8 MB (statements, letters).
   Texts are kept with the number. All of it is sealed correctly (worker key for content, web key
   for the summary). It is cleared only when a board member opens mail. D173 turns the hold on
   for fresh installs and at upgrade, so a hold left on for months keeps every message, in the
   database and in every backup. That's more personal data for longer than the review needs, and
   the database grows. Fix: let the maintenance job discard payloads older than, say, 60 days as an
   append-only `HeldOutcome` "expired" (counted, audited by count). Show the oldest age on the
   mail hold page.

4. **Low: the confirmation is by count, but the decision re-reads what is waiting.**
   `comms/mailhold_views.py:89-118`, `comms/mailhold_release.py:533-568`.
   The confirm page counts what was held when the review loaded. `decide` then reads
   `_pending_qs()` again under the lock. Messages held in between are discarded unseen under
   "Send none" or "Send selected", or sent unseen under "Send all". Each is still re-checked per
   recipient, so nobody gets mail they shouldn't. But the board member confirms a number that may
   not be what happens. Fix: post the highest held id (or the count) the review showed. Make
   `decide` refuse ("more messages arrived: review again") when the set changed, or limit "all"
   to the ids shown.

5. **Low: the reviewer's "truly blank" paper application still prints the neighbors' owner names.**
   `arc/paper_views.py:134-175`, `arc/signoffs.py:867-896` (`application_form_pdf` → `owner_names`).
   The owner picker is gone for an ARC reviewer, and the service now needs `lot.view_all` to
   name an owner, which is correct. But the form still fills the left and right neighbors'
   owner names from the register. D96 treats homes and owners as public within the community, so
   this isn't a leak beyond what owners see. It does contradict "no register data" in the
   decision. Fix: pass a flag so the reviewer's form leaves neighbor names blank (addresses only),
   or record in D96 that neighbor names on the form are intended.

6. **Low (0.84.0 L4, still open): solo approvals are recorded on any form post where `own_matter()` is only evaluated.**
   `core/sole_board.py:260-276` (`own_matter_override`), reached from `core/conflicts.py:276-294`.
   This is unchanged. On a POST, the first evaluation per object records a `SoloApproval` and a
   `sole_board.approved_alone` event, even when no step is taken (the register import's check
   step, list filters, `shares_a_home`). The L5 fix makes it a little worse: `record()` now
   raises `PermissionDenied` from inside a predicate. In the moment a second seat is recorded,
   a check-only POST fails with 403 instead of reading True or False. How serious: low. No power
   is gained and no record is changed, but the next board member's acknowledgement list is
   padded with steps that never happened. That weakens the one after-the-fact control D177 relies
   on. Fix as before: make `own_matter()` pure, and record only in `conflicts.refuse` and the
   explicit `record_alone` calls.

7. **Low: the test database script isn't in the "pins" group, so a same-repository PR changing it still runs on the owner's PC.**
   `.github/changes.yaml:22`, `.github/scripts/test_database.sh`, `.github/workflows/ci.yml:56-84`.
   The Postgres image pin moved from the `services:` block, which a workflow edit would route to
   GitHub's runners (EXP-001), into an env var that the script trusts. The script also chooses the
   `docker run` flags. A PR that edits only `.github/scripts/test_database.sh` (another image, a
   bind mount) matches no pins pattern and runs on Bruce. This isn't a new capability: a
   same-repository PR's pytest code already runs on Bruce as the runner user. But it defeats the
   stated intent that changed pinned images never run there. Separately, the fixed container
   name (`hoa-ci-postgres`) and the `docker rm -f` at start mean a second `hoa-local` runner on
   the PC would delete a running job's database (reliability only). Fix: add
   `'^\.github/scripts/'` to `pins`, and suffix `PG_NAME` with `${{ github.run_id }}`.

8. **Low: free-text rules accept invisible and line-breaking Unicode.**
   `community/rules.py:2029-2036`. The check refuses only C0 controls and DEL. C1 controls
   (U+0080–U+009F, including U+0085 NEL), U+2028 and U+2029, and bidi overrides and isolates
   (U+202A–U+202E, U+2066–U+2069) pass. That breaks "one line", and a bidi override can make an
   office's duties or an exemption name display reversed or spoofed in plain-text emails and
   PDFs. No injection found: `role_map.html` and the other pages autoescape, no `|safe` or
   `mark_safe` touches rule values, tax CSVs use `safe_cell`, and `tax.nonqualifying_accounts` is
   only split into prefixes (a board-only setting). Fix: refuse characters whose
   `unicodedata.category` is `Cc`, `Cf`, `Zl` or `Zp`.

9. **Info: Make this the production site: checks that passed.**
   `core/make_production.py`, `core/browser_ops.py:92-100,149-178`, `core/browser_ops_views.py:654-696`,
   `infra/poc/make-production.sh`, `infra/poc/host-tasks.sh:154-158`.
   - Sysadmin only (`system.run_task`), on the page and in the service. The fresh check runs in
     the service (`Guarded.fresh` defaults to True) as well as on the page. Preview and
     demo-switched sessions are refused. PRODUCTION must be typed.
   - Offered only on a POC install that isn't the test box, checked on both sides: the portal
     returns 404 and refuses the request, and the script exits 3 when `.env` isn't `poc` or is
     `ENVIRONMENT=test`.
   - The mail hold goes on in the same transaction as the task row, so the agent never sees the
     task with the hold off. The board is emailed before and after.
   - Every setting change tightens something, except clearing `EMAIL_REDIRECT_ALL_TO`, which the
     hold covers. The manager and the board can't start it. No second person is needed (owner
     decision D178).
   - The agent's task is fixed: no arguments, `TASK_IDLE=1`.
   - The backup copy is mode 600 and shredded on exit. Only the seven keys change, through
     `env_update` (no line breaks). Rollback restores exactly those keys and recreates again.
     Only key names and fixed words are printed, never a value.
   - Audit `system.production_requested` / `system.production_switched` carries setting names
     and counts only.
   - `cloudflared_edge_only` always returns 0 by design (it warns), so a failure there doesn't
     roll back. A failure of `egress_firewall_refresh` does. That's acceptable.
   - Minor: `after_switch` runs once from `record_finished` after `audited_at` is set. If the
     process running it still read `poc` (not recreated), the Testers list is never cleared and
     `system.production_switched` is never written. This is harmless while the hold applies, but
     worth a test that `record_finished` runs only in the recreated web or worker.

10. **Info: Open mail with the held messages reviewed: checks that passed.**
    `comms/mailhold_release.py`, `comms/mailhold_views.py`, `comms/models.py`, `comms/migrations/0045_held_mail_release.py`.
    - Opening mail needs `mail_hold.open` and a board seat, in the view and in the service. The
      manager and a sysadmin who isn't on the board are refused. A fresh passkey or authenticator
      check is required on the page and in `decide`.
    - The sending panel (`mail_hold.view`) shows counts only.
    - Content is sealed to the worker (web can't open it). The review summary (subject or the
      first 160 characters, the address or the last four digits) is sealed under web's key.
      Without keys, nothing is kept, never in the clear. Sign-in mail and phone codes are counted,
      never kept.
    - Payloads are deleted on discard, send and skip (and in the same transaction as the outcome).
      `HeldRelease` and `HeldOutcome` are append-only (model, triggers, grants).
    - The test copy never copies `HeldPayload` (`core/maskcopy_fields.py`).
    - Audit `comms.held_mail_decided` / `comms.held_mail_released` carries counts only. The
      board email is by count.
    - Each chosen message's recipient is checked again at send time (current role, address still
      theirs, not bouncing, consent, the same SMS number, an active device). If the hold is
      switched on again, the rest are skipped. `select_for_update(skip_locked)` plus the outcome
      check stops two workers sending the same message. Paper re-queues through
      `service_send.queue`, which refuses a second send of the same mailing, so several held rows
      of one mailing can't mail it twice.
    - Functional note: mail held for people not on the register (vendors, outside addresses) can
      only be skipped (`not_on_register`). Say so on the review page.

11. **Info: the `server-secrets.sh` rollback fix is correct.**
    `infra/poc/server-secrets.sh:47-51`. `|| return 1` now carries a failed `compose up` out
    through every `if ! recreate_app` caller (secret key, fallbacks, database passwords, KEK), so
    `env_restore_keys` runs. Nothing prints a secret: only key names and fixed words, and the
    verifier goes over a pipe. `core/tests/test_server_secrets_rollback.py` exercises the real
    script with a fake docker.

12. **Info: `meeting.view_executive` for meetings of kind EXECUTIVE is complete.**
    `Meeting.objects.for_user` (pages, list, calendar, live meeting, packets, packet builder,
    papermail, dashboard), `core/activity.py:327`, `governance/resolution_summary.py:230`,
    `governance/search.py`, and the library exclusion for EXECUTIVE minutes and packets all key
    on the new permission. Private decisions get `EX-` numbers, not `Resolution` rows, so the
    resolution pages hold nothing private. The gap is finding 1.

13. **Info: ARC changes otherwise sound.**
    Staff adding a home they're part of is refused and audited (`add_signoff_lot`,
    `set_affected_lots`), and the check runs before the transaction so the audit row stays. The
    blank application's service refuses to name an owner without `lot.view_all`. An agenda
    sign by an excluded member is now audited before it's refused (`governance/agenda.py:1306-1316`).

14. **Info: `CapitalContribution.recorded_by` nullable.**
    `ledger/migrations/0068_*`, `ledger/capital_contribution.py:275,357,422`,
    `templates/ledger/capital_contribution_detail.html:13`.
    Only demo seeding (`SYSTEM`, method charge) writes a null. The two-person check
    (`alone = c.recorded_by_id == actor.pk`) reads False for null, the template shows "the
    portal", and no export dereferences it. The model comment mentions a register import, but no
    such caller exists. If a future system path records an EXEMPT contribution, one board member
    would decide it with no second person. Add a guard that refuses `method=EXEMPT` from `SYSTEM`.

15. **Info: the 0.84.0 fixes hold.**
    - L5: `sole_board.record()` re-reads the board uncached before recording and refuses. There's
      no row lock, so a tiny window remains (see finding 6 for the side effect).
    - L6: `community/merges.py` now audits `seat.ended` with `kept_by`, and the guard skips one's
      own duplicate. Merging another member's duplicate into a keeper who already has a seat counts
      against the merger for 90 days, which fails closed.
    - L9: `accounts/phone_views.py` checks `has_second_factor` before `finish_setup`.

16. **Info: work-order gating.**
    `core/features.py:185-189`. `work_order_send`, `work_order_pdf` and `work_order_file` join
    the feature's URL names and answer 404 with the feature off.
    `operations/tests/test_work_order_send.py` covers it.

17. **Info: tools and CI.**
    - Bandit 1.9.4 (project config) over the 43 changed non-test Python files: no findings at any
      severity.
    - pip-audit 2.10.1 over `requirements/base.txt` and `dev.txt` (hashes required): no known
      vulnerabilities.
    - shellcheck wasn't available here, so the two scripts were read by hand.
    - CI database: the port binds to 127.0.0.1 only (55432 / 55434). The credentials are the
      same CI-only throwaway values as before. Data lives in a tmpfs. The container is removed
      with `if: always()` (which also runs on cancel), and by name at the next start.
    - `mutation.yml` runs from `workflow_dispatch` only, with `contents: read`. Its inputs reach
      the script through the environment only and are character-checked. Refs other than main
      run on GitHub's runner. It isn't part of `ci-result`.

# Review: ARC approval wording and acknowledgment (D-ARC-ACK)

- Scope: `git diff v0.72.1...claude/b07x-arc-ack` (head 9200876), 32 files.
- Reviewer: fresh, read-only, diff-scoped (RUNS.md CI-014 style). Nothing was fixed.
- Tests: not run here (no Postgres or psycopg in this container). Findings come from reading the code.
- Date: 2026-12-04

## Summary

| # | Severity | Area | Owner decision? |
|---|----------|------|-----------------|
| H1 | High | D44: official notices emailed to owners who chose post; paper prompt suppressed | Yes (is an approval an official notice?), default fix: honour consent |
| M1 | Medium | Acknowledge POST carries no decision or wording id (stale or replayed form) | No |
| M2 | Medium | My items: N+1 per waiting approval on every owner and board page | No |
| M3 | Medium | Bounced addresses reminded forever and counted as "has email" | No |
| M4 | Medium | Reminders never end (every 3 days, unlimited) unless a board member stops them | Yes |
| L1 | Low | Board stop lost when the permit's full approval (or an appeal approval) follows | No |
| L2 | Low | Reminders continue while the owner appeals the approval's conditions | Yes (small) |
| L3 | Low | `acknowledge()` accepts closed (withdrawn or completed) requests | No |
| L4 | Low | One board member changes the legal disclaimer alone, with no notice or second member | Yes |
| L5 | Low | Emailed PDF puts reasons and conditions outside sign-in; applicant's copy loses their mailing address | Yes (confirm) |
| L6 | Low | Reminder row written before sending; a relay outage silently uses up a reminder | No |
| L7 | Low | Approval decision email now depends on the PDF rendering | No |
| N1-N4 | Nit | Stored copy and printed copy differ slightly; dead PAPER channel; doc wording | No |

## Findings

### H1. D44 consent bypass: every owner is emailed the official notice, and homes that chose post get no paper (High)
- **Where:** `arc/approval_notice.py:273-290` (`addresses`, `has_email`); `arc/notify.py:76-86`; `arc/approval_notice.py:433-471` (`send_reminder`); `arc/approval_notice.py:681-697` (paper prompt).
- **Problem:** `addresses()` reuses `arc.notify._addresses`: the login email, or else `Person.email` on file, plus consented notice copies. It never checks `ContactProfile.electronic_notice_consent`. D44 says "official notices are always emailed only to owners who agreed". Both the approval email and the reminders are sent as `mail_kind(NOTICE)`. `comms.document_send.chosen_way` and `paper_mail_groups` apply that rule elsewhere.
- **Scenario:** Co-owner B chose "No, keep sending them by post". After an approval, B gets the official notice and the PDF by email, then a reminder every 3 days. `has_email()` is True because of B's login or on-file email, so "Mail the approval letter" never appears and B never gets the paper letter they chose. An owner with no login but an email on file is told to "sign in", which they cannot do.
- **Suggested fix:** Pick targets with the D44 rule: an active login with an email and consent, plus that person's consented notice copies. Make `has_email` mean "some owner chose email", so the paper prompt appears when nobody did. Add tests for an owner who chose post, an owner with no login but an email on file, and an inactive login.
- **Owner decision:** Yes. Is the approval email an official notice? It is sent as one, so the default is to honour consent. If the owner wants it emailed to everyone, record that as an exception to D44 with counsel's note.

### M1. The acknowledgment is not tied to the decision or wording the owner read (Medium)
- **Where:** `arc/views.py:675` (`arc_approval_acknowledge`); `arc/approval_notice.py:303-355`; `templates/arc/_approval_notice.html:9-13`.
- **Problem:** The form posts only `read=on`. The service acknowledges whatever `current_approval(req)` is at POST time.
- **Scenario:** An owner opens the page showing approval A (wording v1). Before they press Acknowledge, the committee records a new approval B: an appeal approval, or the full approval after the permit, under wording v2 saved meanwhile. The POST creates an `ApprovalAcknowledgement` for B and notice v2, which the owner never saw. The record says they "read and understand" text that was never shown. A replayed POST does the same, because the CSRF token stays valid for the session.
- **Suggested fix:** Add hidden `decision_id` and `notice_id` fields. Refuse when they don't match `current_approval(req)` and its notice ("The approval changed: read it again."). Add a test.

### M2. My items runs per-request queries on every owner and board page (Medium)
- **Where:** `arc/approval_notice.py:641-712`, `474-502`, `260-270`, `382-393`; `core/my_items.py` hook.
- **Problem:** `requests_waiting()` is called without `lot_ids`, so for an owner it evaluates `waiting()` for every waiting approval in the community, about 8 queries each, then drops other homes. Board members add `has_email` twice (`board_item_due` calls it again), `stopped` twice and `paper_letter_sent`, about 20 or more queries per waiting approval. Since reminders never end on their own (M4), the list grows. The query-budget test measures only the empty case (+1).
- **Scenario:** 15 unacknowledged approvals means roughly 120 extra queries on each owner page and about 300 on each board page that draws My items.
- **Suggested fix:** Owners call `requests_waiting(lot_ids=owned)`. Compute `has_email`, `stopped` and owners once per request and pass them in. Batch the acknowledgment, stop and notice lookups. Add a budget test with 3 waiting approvals.

### M3. Bounced addresses keep getting reminders, and a home whose only email bounces is never offered paper (Medium)
- **Where:** `arc/approval_notice.py:273-290`, `433-471`.
- **Problem:** Targets and `has_email` ignore `EmailBounce` (BLOCKING_BOUNCES).
- **Scenario:** The only owner's address hard-bounces. A reminder goes to it every 3 days indefinitely, which hurts the relay's sender reputation, and each bounce feeds the bounced-official-notice follow-up. `has_email` stays True, so neither the "Mail the approval letter" prompt nor the immediate board item appears. The board learns of it only at day 30.
- **Suggested fix:** Drop addresses with a blocking bounce since their last change, and treat a home with no deliverable address as "no email" (paper prompt and immediate board item). Add a test.

### M4. Reminders are unlimited (Medium, owner decision)
- **Where:** `arc/approval_notice.py:372-379`, `505-522`; rule `arc.approval_reminder_days`.
- **Problem:** Nothing caps the count or the age. If no board member presses Stop, an owner who will not acknowledge gets an email with a PDF every 3 days for years, about 120 a year. The owner asked to "keep nudging". The trade-off in D-ARC-ACK says reminders end only by acknowledgment, closing, sale or a stop.
- **Suggested fix:** Ask the owner whether to cap them (for example, after `arc.approval_unacknowledged_days` switch to weekly, or stop after N reminders and leave the board item), or confirm unlimited explicitly.

### L1. A board stop does not carry over to the follow-on approval
- **Where:** `arc/approval_notice.py:254-257` (`stopped` is per decision), `372-393`.
- **Scenario:** The board stops reminders on "approved pending permit". The committee later confirms the permit, which records a new approval with the same wording. The earlier acknowledgment would carry over (`acknowledgement_for`), but the stop does not, so reminders start again 3 days later and the board can stop them again only after another 30 days.
- **Suggested fix:** Treat a stop on an earlier approval of the same request with the same wording as covering the new one, mirroring `acknowledgement_for`.

### L2. Reminders run during an appeal of the approval's conditions
- **Where:** `arc/approval_notice.py:72` (`CLOSED_STATES`), `260-270`.
- **Scenario:** An owner appeals the conditions (state `appeal`). The latest decision is still the approval, so they keep being asked every 3 days to acknowledge an approval they are contesting.
- **Suggested fix:** Pause while `req.state == "appeal"`, or confirm with the owner that reminders should continue.

### L3. The service accepts an acknowledgment on a closed request
- **Where:** `arc/approval_notice.py:303-323`. Only the page hides the form (`page_context`, `can_acknowledge`).
- **Scenario:** A direct POST on a withdrawn or completed request is accepted and audited.
- **Suggested fix:** Refuse closed states in `acknowledge()`, and test it.

### L4. The legal wording can be changed by one board member, with no notice (owner decision)
- **Where:** `arc/approval_notice.py:128-159`; `arc/views.py:711`.
- **Problem:** `arc.configure` alone rewrites the legal disclaimer stamped on every future approval. There is no second board member, no notice to the board, and no security-level rule. The audit records only the id. CLAUDE.md asks the owner before changing a legal or governance rule.
- **Suggested fix:** Confirm with the owner. Options are telling the board on save, a second board member at High security, or at least showing the change on the board's notices.

### L5. Privacy shift of the emailed letter (confirm)
- **Where:** `arc/notify.py:76-86`; `arc/approval_notice.py:396-404`; `arc/services.py:1850` (`private_address=False`).
- **Problem:** Before this change, reasons and conditions stayed behind sign-in (docs/emails.md). They now travel as a PDF to every co-owner's login email and consented notice copies, every 3 days. The single rendered PDF also goes to the applicant, so the applicant's copy shows the home's address, not their own mailing address. An applicant who no longer owns the home (sold between submission and decision) still gets the PDF.
- **Suggested fix:** Confirm the owner accepts this. Optionally send the applicant their own `private_address=True` copy, and skip an applicant who is no longer an owner.

### L6. A relay outage silently uses up a reminder
- **Where:** `arc/approval_notice.py:447-471`.
- **Problem:** The `ApprovalReminder` row is created before sending, and every send exception is swallowed. If the relay is down, the reminder is recorded with `emailed: 0`, nothing is retried, and the next attempt is 3 days later. `recipients` stores the number of targets, not the number actually sent.
- **Suggested fix:** Count a reminder as sent only when at least one message went (otherwise retry next day), and store the number actually sent.

### L7. The approval decision email now depends on the PDF rendering
- **Where:** `arc/notify.py:76-86`.
- **Problem:** `letter_pdf()` runs before any message is sent. A rendering error, such as bad data in conditions or an image, makes the whole job fail, including the applicant's email, until `EMAIL_RETRY` gives up.
- **Suggested fix:** On a PDF failure, log it and send the link-only email, so the decision still reaches the owners.

### Nits
- N1: `pdf.plain` turns `**` into `* *`, and the HTML page collapses single line breaks inside a paragraph, so the printed or shown text can differ slightly from the stored `DecisionNotice.text` (`arc/services.py` decision letter; `templates/arc/_approval_notice.html`). Either reject `**` in the wording or note it.
- N2: `ApprovalReminder.channel == "paper"` is never written: the paper letter is detected through `Mailing`. Either drop it or use it.
- N3: docs/claude/governance.md says "one per home and decision"; the constraint is one per decision, which is equivalent because a decision has one home. Wording only.
- N4: `_addresses` uses the login email even when the login is inactive. This predates the change but now reaches co-owners too. It is folded into H1's fix.

## Checked and found sound
- Append-only: all five tables have `append_only_trigger_operations` in 0018 and are `AppendOnlyModel`, so `db_roles.append_only_tables()` covers the runtime-role grants. No in-place updates were found.
- Who may acknowledge: `arc.submit` (OWNER) and `owns_lot` (current `owned_lot_ids`) and an active ownership row. Board, manager, reviewer, tenant and former owner are refused; another home is 404 through `_get`. Tests cover board, manager, reviewer, tenant and former owner.
- CSRF: both forms carry `{% csrf_token %}`; the views are `@require_POST` behind the standard middleware.
- Template injection: `fill()` makes one regex pass, so a legal name containing `{association}` is not expanded again. Unknown tokens are refused on save. HTML is autoescaped (`{{ p }}`, `linebreaks`); the PDF goes through `pdf.plain` and render escaping; the email is plain text and the subject uses `single_line` (Django refuses header newlines).
- Stored copy: the letter, the email and the page all print `DecisionNotice.text`, filled once at decision time inside `_record_decision`. Every decision path (decide, permit, deemed, appeal) goes through `_record_decision`.
- Other owners' data in the PDF: none. The address block is `home_mailing_address(lot)` (not `private_address`), and the letter names only the applicant and the home.
- New owners: `owners_still` intersects the owners at the decision with today's owners, so a buyer or a newly added co-owner is never emailed, and a removed co-owner stops receiving.
- D163: the reminder job is a people-facing job, paused on the test box. Mail goes through `get_connection()`, which is the `TestersOnlyBackend`, and `arc_ack` is in `ABOUT_ITEMS`, so a reminder is credited to the applicant.
- Duplicate jobs: `queueing_lock` plus the unique `(decision, number)` constraint, with IntegrityError returning 0. Cadence uses `timezone.localdate` on both sides, and the job is scheduled in local time.
- Stop reminders: `arc.configure` (board only, not the manager); `_refuse_recused` (own home and neighbors, D65) is audited. The page's `approval_staff` excludes recused users; My items skips recused users.
- Audit: the four new events carry ids and counts only (`version_id`, `decision_id`, `lot_id`, `number`, `emailed`).
- keep_config and maskcopy: `ApprovalNoticeVersion` is kept with the letter templates (same pattern as `WelcomeLetterVersion`); the four data tables are in `_RESET["arc"]`; maskcopy lists only non-personal fields.
- URL matrix, wizard link, navigation, rules (`OPERATIONAL_KEYS`, `NOT_CONTROLS`), PA-law guides and the email inventory are all updated.

## Tests to add (with the fixes)
- H1: an owner who chose post gets no email and the paper prompt appears; an owner with no login is skipped.
- M1: a stale `decision_id` is refused.
- M2: query budget with 3 waiting approvals (owner and board).
- M3: a bounced address is excluded.
- L1: a stop carries over to the permit's full approval.
- L3: an acknowledgment on a withdrawn request is refused.

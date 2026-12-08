# Handback: b086 inbox privacy (D180, D181, D182)

Branch `claude/b086-inbox-privacy`: `origin/claude/b085-one-inbox` (D179) with `origin/main` (v0.85.0) merged in first. The merge had three doc conflicts (`docs/claude/ui-navigation.md`, `docs/decisions.md`, `docs/glossary.md`), resolved by keeping both sides. `core/navigation.py` merged cleanly. `HANDBACK_one_inbox*.md` are unchanged. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md are untouched. Proposed IDs and manual checks are in `HANDBACK_inbox_privacy_ids.yaml`, using MAN-651..MAN-655 from the block MAN-651..MAN-669.

Decisions recorded: **D180**, **D181**, **D182** (`docs/decisions.md`). Roadmap: "Owner decisions 2026-12-08 for 0.86.0".

## Migrations

- `operations/migrations/0023_request_private_by_default.py`: adds `OwnerRequest.shared_with_household` (default False).
- `comms/migrations/0049_staff_replies_and_topic_moves.py`: the new hold `staff_confirm`, the new `InboxAction` kinds `staff_reply`, `staff_not_mine` and `move_topic`, and `InboxAction.topic` (FK, nullable). **Integrator:** it is named 0049 as briefed but depends on `0046_held_outcome_expired`. Re-point it past 0047 (compact PDFs) and 0048 (test phone). The file carries a note saying so.

## 1. Owner requests are private (D180)

- `OwnerRequest.scope_for_owner` returns your own requests. It also returns your account lots' requests from your own time (`owner_era_q`), but only those with `shared_with_household`. Everything on the owner side reads through this: page, thread, photos, search, My items, dashboard, activity and timelines. Out of scope is 404. The board side is unchanged (`lot.view_all`).
- The portal form (My requests → Ask the board) has a **Share with my household** tick box, off by default, with help text. The request page shows "Private to the person who asked" or "Shared with the household". Audit `request.submitted` gains `shared`.
- Email: `submit_request_for_person` and `inbox_to_question` never share. A co-owner's emailed reply to a private request finds no thread for them and is held `cannot_post`.
- Posting: `threads._owner_side_may_post` needs the raiser or a shared request. A board member who lives at the home is recused (D65), so they never post on a co-owner's private request.
- Emails ("follow"): `threads._request_followers` sends to the raiser. For a shared request it also sends to the current owners and household members who can see it, checked through scoping again. View-only contacts can read a shared request but get no email.
- **Existing requests: private to their raiser** (the migration default). The raiser is always the person who asked, on the portal or by email, so no request was "shared by design" in a way the data can show.
- Changelog line: "Owner questions are now private to the person who asked, like email: joint owners and household members see one only when its sender ticks the new Share with my household box (off by default). Questions sent by email, and every question asked before this release, are private to their sender, who can share or stop sharing any of them from the question's page. The board can choose whether board members and staff who live at a home see that home's private questions."

## 2. A staff member's emailed reply (D181)

- `comms/inbox_match.py` (`_staff_writer`, `_staff_match`, `STAFF_REPLY_KINDS`): applies when the thread email's recipient is staff on that thread today. Staff today means an active login, the item in their scope, and `post_internal`, so never on their own matter and never a former staff member.
  - If the server checked the sender, the address is in `known_addresses(person)`, and they are under 20 an hour, the reply lands as their **public** reply. It sets `internal=False` and `as_board=True`, then calls `threads._after_post`, which sends "The board has replied", starts the response clock and tells added people.
  - Otherwise it is held as `staff_confirm`, with reason code `not_checked`, `unknown_sender` or `rate_limit`.
  - An emailed message's `as_board` is now always explicit, never None.
- Confirm page `inbox_staff_reply` at `/board/inbox/my-reply/<id>/` (`comms/inbox_staff_reply.py`, `templates/comms/inbox_staff_reply.html`). Only that staff member can open it; everyone else gets 404, the auditor included.
  - It is listed in My items as "Your emailed reply waits for you to confirm".
  - Choices: **Post as my reply** or **Not from me** (the email stays in Held replies). The internal-note choice was removed after the security review.
  - Every check runs again when they confirm.
- Nobody else posts a waiting staff reply. `add_to_thread` refuses it, so bulk File under and "Confirm and add" refuse it too. The Inbox never writes in a staff member's name: another staff member's add becomes the actor's own internal note, marked "Received by email and added by staff".
- Thread emails to the board side carry `threads.STAFF_REPLY_NOTE`: "If you reply to this email, your reply is posted on the thread and seen by everyone on it, the owner included. Internal notes can only be written in the portal." Emails to owners do not carry it.
- Audit, ids and reason codes only: `inbox.staff_reply_posted`, `inbox.staff_reply_held`, `inbox.staff_reply_confirmed` (with `internal`), `inbox.staff_reply_not_mine`.
- The auditor still never sees internal notes; this is tested.
- Changelog line: "A board member's, manager's or reviewer's reply to a thread email is now posted as a reply everyone on the thread sees, but only when the mail server confirms it came from their known address. Anything else waits in their My items for them alone to confirm or disown. Thread emails to the board say so, and internal notes are written only in the portal."

## 3. Other email to a topic address (D182)

- A topic tab no longer also lists unknown senders' mail, which stays in Other email (`inbox_ui.tab_rows`).
- Each email page offers **Move to <topic>@** (`inbox_move_topic`, POST; `comms/inbox_topic_move.py`):
  - Board and manager only (`inbox.act` plus every tab in scope).
  - Once only, under an advisory lock.
  - Only to an active topic address in the stored original's To or Cc header (the first 64 KB, at most 200 addresses). Delivered-To does not count, and with no original kept the email cannot be moved.
  - It is recorded as `InboxAction` `move_topic` with the topic and audited as `inbox.moved_to_topic` (email id, topic id).
  - Nothing else changes.
- ARC reviewers never see unknown senders' mail until it is moved to an ARC topic address; after that move they see it, exactly as if it had arrived there (follow-up 3 below).
- Changelog line: "Email to a topic address from an unknown sender now stays in Other email; the board or manager can move it to that topic's tab in one click (only to an address it was sent to), and it then reaches that address's usual readers."

## New elevated actions (for the Approval Rules registry, 0.87.0)

- None needs a second person or a fresh check.
- `inbox_staff_reply` confirm and not-mine: the staff member only, their own email. It reuses `inbox.view` and the thread's own staff access, with no new policy action.
- `inbox_move_topic`: `inbox.act` plus `sees_all`, with no new policy action.

## Tests run

- New: `operations/tests/test_request_privacy_086.py`, `comms/tests/test_inbox_staff_replies_086.py`, `comms/tests/test_inbox_topic_move_086.py`. They cover:
  - cross-owner and same household, both ways
  - ownership transfer and former owners
  - view-only contacts
  - a board member at the home
  - spoofing, a missing check, four look-alikes, a display-name trick, a forwarded copy and the rate limit
  - a former staff member
  - a staff reply on their own matter and on a co-owner's private request
  - confirm, internal note and not-mine
  - nobody else posts
  - the wording in thread emails
  - who may move an email and to which addresses
  - audit carries no personal data
- Updated: `operations/tests/test_requests.py` (three tests now share explicitly), `comms/tests/test_inbox_receiving.py` (a staff email reply is public), `core/tests/test_url_matrix.py` (two new pages).
- Persona scenarios: `regression/scenarios/test_governance.py` (private and shared, per household persona), `test_area_comms_inbox.py` (staff replies per staff persona, a look-alike, and household email on private versus shared).
- Merge follow-ups: three 0.85.0 persona scenarios predated D179, which keeps the Inbox list open for the board and the manager with the feature off (email pages 404). They were updated in `test_area_comms_inbox.py`: `test_with_the_inbox_switched_off_every_inbox_page_is_404` and `test_the_president_has_the_inbox_only_while_the_feature_is_on`. The co-owner reply scenario now uses a shared request, with a new private-request counterpart.
- Results: see the coordinator message.

## Follow-ups built (owner answers 2026-12-08, relayed by the coordinator)

1. **"Make it configurable"**: rule `requests.household_staff_see_private` ("Board members and staff see their own household's private requests", Owner requests group, operational, default on = as before).
   - When off, a `lot.view_all` reader (board member, manager, auditor) who lives at the home no longer sees, on the board side, that home's private requests raised by someone else. "Lives at the home" means an owner, account contact or tenant there today.
   - The hiding is done by `OwnerRequest.scope_for_staff`, called from a new board-side hook in `ScopedQuerySet.for_user`. So every board-side read gives 404 or leaves the request out: list, page, thread, search, Inbox, CSV export, My items and counts.
   - Staff emails already skip one's own matter. The rest of the board handles it.
   - **Board of one (D177):** the setting is not applied while exactly one person holds a board seat (`core.sole_board.holds`), and the setting's help text says why.
   - Changing it: board (`community.manage_rules`) with a fresh passkey or app check (`community.services.FRESH_CHECK_RULES`). Community settings and the setup wizard send the person to the check and finish the save after it. Audited `community.rule_changed`; the board is told (`household_private_changed`). It appears on the wizard's Owner requests step and in Community settings.
2. **Share after sending**: `request_sharing` (POST `/requests/<id>/sharing/`) with `operations.services.set_request_sharing`. Only the raiser can change it, while they are an owner or household member of that home. It works for requests made from their own email too. Tenants can't share (the tick box is hidden and the service refuses), nor can former owners or anyone else. Audited `request.sharing_changed` (`shared`). Turning it off hides the request from the household again (404).
3. **Moved topic mail reaches its readers**: `_inbox_scope` gives an ARC reviewer an Other email only once it has a `move_topic` action to an ARC topic. They don't see it before the move, and they don't see it after a move to another topic. Tests cover all three cases.

**New elevated action for the 0.87.0 Approval rules registry:** changing `requests.household_staff_see_private` (board, fresh second factor, audited, board told; one person, no second approver).

Migrations: the "one place for messages" item adds operations 0024 (`waiting` relabeled "In progress", choices only).

## Security review fixes (review of 0654093)

- **M1**: no "Post as an internal note" choice; `InboundEmail.scope_for_staff` (via the new board-side hook in `ScopedQuerySet.for_user`) hides a waiting `staff_confirm` email from every `lot.view_all` reader except its staff member (the auditor included). That covers list, email page, files, search, person communication, Filed and counts. It also hides any email whose words became an internal note from readers without that thread kind's internal-read permission.
- **M2**: auto-post only from the staff member's own login address, when `people_for_address` is exactly them. Contact methods never auto-post, because there is no record of who confirmed them. Otherwise held with reason `shared_address`.
- **M3** (the setting): verified on the request list and detail, thread, Inbox, board search, lot timeline, dashboard, My items and CSV. All read through `OwnerRequest.objects.for_user`, so all hide the request; tests cover each. Staff emails already skip one's own matter. The meeting-packet count (`governance/packets.py`) is a count only.
- **L1**: `held_for` now picks the same person as `person_of` (the reply code's person first).
- **L2**: `confirm` and `not_mine` take `pg_advisory_xact_lock` and re-read the email inside it.
- **L3**: more than one From header or address is never checked (`inbox_parse.several_senders`); a staff reply is held with reason `several_senders`.
- **L4** (thread_people.py:807): no change needed. `EmailBounce.received_at` is set from the portal's clock in `bounces.record` (`now or timezone.now()`), never from the report's Date header; `sent_at` is the token's. A test proves it.

## Who asked (owner item, 2026-12-08)

- The board side (`request.manage`) sees "Asked by <name>" on the request header, in My items lines ("#N subject (name, home)", names fetched in one query), the CSV export ("Asked by" column) and staff thread emails ("Asked by <name>.").
- The message box says "Replying to <name>", adding "(their household follows it too)" when the request is shared.
- Each owner-side email of a request goes to one person and greets them by name ("Hello <name>,").
- Followers of a shared request are told "You get this because it was shared with your household." and are never given the raiser's name.
- Anonymous mode: while a request's thread is anonymous, the new places (staff emails, the page header, the reply box) show no name, as before (`operations.services.asker_name`). My items lines and the CSV are board-only lists and still name the person. Tested.
- **Not done**: the Inbox's daily email keeps its earlier owner rule (counts only, no subject or names), and the dashboard tile is a count. I did not reverse those without asking.

## One place for messages (owner item, 2026-12-08)

- The board side of an owner request no longer has the "What do you want to do?" card or a note box; messages go only in the thread (reply or internal note).
- The side card "Status" has **Mark as resolved** (renamed from "Resolved", no note), plus Close once the request is resolved. Resolving emails the owner a link to the conversation ("marked resolved"), and the owner can reopen it as before.
- A board or staff **public** reply moves a Submitted request (or a legacy "waiting" one) to In progress at once:
  - this happens in `operations.services.start_on_staff_reply`, called from `comms.threads._after_post`, so it covers replies typed on the page and emailed staff replies posted under D181;
  - it is the workflow's `start` step by that person, in the history and audited as `request.start`;
  - the response clock stops as before;
  - an internal note changes nothing, an In progress request stays In progress, and a Resolved or Closed request is never reopened by a reply.
- `ask_owner` and its "more information needed" email are gone.
- Existing "waiting" rows are not edited. They read as In progress: the state label is "In progress" (operations **0024**, choices only), the stepper's In progress stage includes them, they appear in the Inbox's Needs reply and the board's My items, and nothing is put on the owner's My items or dashboard any more.
- The demo seed now asks in the thread.
- Recused board members see Mark as resolved disabled with the own-matter note, as before.
- The manager can reply and resolve, as before.
- Tests: `operations/tests/test_request_one_thread_086.py`, plus updated request UX, request, own-matter, dashboard and Inbox tests, and a persona scenario.

## Final checks (head of this handback)

- Gate (`regression/run.py gate`) with comms/tests, operations/tests, community/tests, the core scoping, search, own-matters, dashboard, board, timeline and mode-switch tests, and the governance, comms-inbox, ops-vendors, catalogue-guard and quality scenarios, on a fresh database: lint, migrations and secrets PASS; tests 8689 passed, 2 failed.
- Both failures were fixed afterwards and pass (100 passed on rerun):
  - one of my own staff-reply tests, which now expects In progress;
  - an Anonymous-mode leak of "Asked by" into staff emails.

## Open questions for the coordinator / owner

1. D numbers D180 to D182 may clash with parallel 0.86.0 builders; please renumber at integration if so.
2. The household setting also applies to the auditor and the manager who live at the home (anyone reading the board side), which is how I read "(or staff)".

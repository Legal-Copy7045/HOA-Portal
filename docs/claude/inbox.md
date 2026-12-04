# The association inbox (0.70.0): contract between the three parts

The approved design is `docs/claude/inbox-spec.md` (owner, Dec 3). This file is the contract the three builders share: models, states, policy names, settings and the service functions each part calls. A rule here binds like one in CLAUDE.md. Part 1 (receiving) owns the foundation below; parts 2 (replies on threads) and 3 (Inbox and history) build on it without changing it; a change goes through the lead.

## Rules that hold everywhere

- An email only adds words to a conversation. No inbound email, and no Inbox action, approves, votes, withdraws, pays, signs or changes anyone's details; the manager never decides (making an ARC request from an email does not start its clock).
- Everything is behind feature `inbox` (core/features.py, default off) and the "Association inbox" card on Keys and connections. With either off, nothing is read and nothing changes for anyone.
- Logs and audit carry ids, counts and keyed hashes only (`comms.inbox.address_hash`, the same key as outgoing mail), never an address, subject or text.
- Inbox rows are scoped: `Model.objects.for_user(user)` gives the board, the manager and the auditor (`lot.view_all`) every row, an ARC reviewer the ARC topic's rows only, everyone else (owners included) nothing; out of scope is 404. Services use `.unscoped(reason)` or `system_access(reason)`.
- Thread emails keep never carrying message text (0.60.0); the portal never replies to an inbound email automatically.

## Models (comms/models.py, migrations comms 0023_inbox and 0024_inbox_reader_state; community 0039_inbox_settings)

| Model | Kind | What it holds |
|---|---|---|
| `InboundEmail` | append-only, scoped | One email read from the mailbox: `dedupe` (keyed hash of the Message-ID, unique: kept once), `message_id`, `in_reply_to`, `sender_address`, `sender_name`, `sender_hash`, `to_address`, `topic` / `topic_kind`, `subject`, `text` (plain, quotes and signature trimmed), `attachments_only`, `encrypted`, `received_at`, `imported_at`, `auth` (`checked` / `not_checked`) and `auth_detail` (e.g. `spf=pass dkim=pass dmarc=pass`), `state` at import, `hold` (why it waits), `noise` (`auto_reply` / `bounce`), `reply_code` / `outgoing` (how it matched), `subject_kind` / `subject_id` (the thread it points to), `thread_message` (when it landed on import), `after_closed`, `original` (the full RFC 822 message in the private file store), `original_size`, `mailbox_uid` |
| `InboundEmailPerson` | append-only, scoped | A person the sender address matched (co-owners sharing an address both match; `linked_by` set when linked by hand) |
| `InboundAttachment` | append-only, scoped | A file from an email: checked type and size, `scan_result` (documents `ScanResult`), `quarantined` + `quarantine_reason` (`infected`, `type`, `size`): quarantined files are never served |
| `InboundAttachmentScan` | append-only, scoped | A later scan (the scanner was down at import); newest wins |
| `InboxReplyCode` | append-only, scoped (none for owners) | `code` (12 random characters from `comms.inbox.CODE_ALPHABET`), `person`, `subject_kind`, `subject_id`; one per person per thread, never valid for anyone else |
| `InboxTopicAddress` | setting (never deleted, switched off) | `local_part` (`arc`, `finance`, `records`, `board`...), `kind` (`InboxTopicKind`: arc, finance, records, general), `label`, `arc_reviewers_see`, `active`, `last_seen_at` (health) |
| `InboxBlockedSender` | setting (never deleted, unblocked) | `value` (`someone@x` or `@x` for a domain), `value_hash`, `is_domain`, who and when blocked / unblocked |
| `InboxAction` | append-only, scoped | Who did what and when: `kind` (`InboxActionKind`), `actor`, `state` after it (blank when the state does not change), the item (`subject_kind`, `subject_id`), `person`, `thread_message`, `answers` (the proposal a decision answers), `count` / `range_from` / `range_to` / `months` (purges) |
| `InboxPollState` | one row, operations status | last attempt / success / failure, counts, the connection test's token and the topic addresses whose test did not arrive, `uid_validity` / `last_uid` (how far the reader got), `trash_through` (the last junk delete moved to Trash) |
| `ThreadMessage` (+2 columns) | append-only | `inbound_email` (the message came by email) and `added_by` (who added it from the Inbox; empty when it landed by itself) |
| `CommunityProfile` (+2 fields) | settings | `management_company_name` (blank: "The board"), `inbox_keep_originals_months` (6-84, default 24) |

States (`InboxState`): `on_thread`, `inbox`, `filed`, `junk_deleted`. The current state is the newest `InboxAction` that sets one, else the state at import: `comms.inbox.current_state(email)`, `comms.inbox.in_state(queryset, state)`.

Holds (`InboxHold`, why an email waits): `no_match`, `unknown_sender`, `not_checked`, `cannot_post` (view-only contact, tenant, former owner, no login), `vote_reply` ("Replies cannot vote or answer"), `rate_limit` (over 20 an hour from one sender), `topic` (new email to a topic address), `other` (the "Other email" tab: no topic and no known sender). Tabs: one per active topic address, plus "Other email" (`hold == other`), plus the rest ("Held replies").

Deletable ("Other email" only): an email whose `hold` is `other` and that never became part of an item. Mail on a thread, or to a topic address from a known person, is a record: filed, never deleted. A junk delete records `InboxAction(kind=delete_junk, state=junk_deleted)`, removes the stored original and attachment files and queues the move to the mailbox's Trash; the append-only row stays (hidden everywhere).

## Policy (core/policy.py)

| Action | Who |
|---|---|
| `inbox.view` | board, manager, auditor (read-only), ARC reviewer (ARC tab only, by scoping) |
| `inbox.act` | board, manager, ARC reviewer (ARC tab only): add to an item, confirm and add, new item, link to a person, file |
| `inbox.junk` | board, manager: block a sender, delete junk ("Other email" only) |
| `inbox.purge` | board, with a fresh second factor (core.fresh_mfa); at High a second board member approves (`inbox.purge_approve`); in initial setup mode one board member alone (D112) |
| `inbox.purge_approve` | board, never the proposer |
| `inbox.save_address_propose` | board, manager |
| `inbox.save_address_approve` | board, never the proposer (a saved address lets future email land on threads) |
| `inbox.configure` | board: topic addresses, the block list (unblock), management company name, keeping period |

Every Inbox action also passes `core.conflicts` where it touches an item (nobody advances their own matter with staff powers).

## Keys and connections: "Association inbox" (core/credentials.py, service `inbox`)

`INBOX_IMAP_HOST`, `INBOX_IMAP_PORT` (993, IMAP over TLS only), `INBOX_IMAP_USER`, `INBOX_IMAP_PASSWORD` (worker only), `INBOX_IMAP_FOLDER` (default `INBOX`), `INBOX_REPLY_ADDRESS` (e.g. `board@<domain>`; codes go after a `+`), `INBOX_AUTHSERV_ID` (optional: the receiving server's name in Authentication-Results; blank = the provider default: `imap.gmail.com` trusts `mx.google.com`, `outlook.office365.com` / `*.outlook.com` the Microsoft 365 rule, any other host its own domain; `inbox_parse.authserv_for`). Sysadmin, fresh second factor, tested before saving; the email-key rule applies (a second board member at High, a 24-hour notice any board member can refuse at Medium and Low; setup mode alone). Read with `credentials.get`; `comms.inbox_reader.config()`.

## Service functions (comms/inbox.py)

Part 1 (receiving) builds:

- `issue_reply_code(person, kind, subject_id) -> str`; `reply_address(person, kind, subject_id) -> str` (`board+<code>@domain`, or "" when not set up); `code_in(address)`, `code_record(code)`.
- `thread_about(kind)`: part 2 sends each thread email inside `core.email.mail_about(thread_about(kind), subject_id)` so a reply without a code still matches by message ID; `thread_of_about(about)` reads it back (also `arc_decision:<id>`).
- `board_name()`: "The board" or the management company's name.
- `known_addresses(person)`, `people_for_address(address)`.
- `current_state(email)`, `in_state(queryset, state)`.
- `add_to_thread(email, actor, *, kind=None, subject_id=None, person=None, confirmed=False, request=None) -> ThreadMessage`: the message is written as the person the email is from (their login; `person` picks one when several match) only when `comms.inbox_receive.may_write_as(email, person)`: the person is among the email's matched people, never one linked by hand, and the email is checked or its address is already known for them (0.70.0 review S2); otherwise it is the actor's internal note, starting "Received by email and added by staff". Marked by email, `added_by` the actor unless the actor is SYSTEM; refuses junk-deleted mail, a person who cannot post on that thread, and an unchecked email unless `confirmed` ("Confirm and add to the thread", part 2). Records `InboxAction(add_to_item or confirm_add, state=on_thread)` and the audit event `inbox.add_to_thread`.
- `file_email(email, actor)`, `block_sender(value, actor)`, `unblock_sender(block, actor)`, `delete_junk(email, actor)`, `purge_originals(months, actor, request=)` (returns the purge, or at High a `purge_propose` action with a `core.delayed` action `inbox_purge`: the board is told, it is in a second board member's My items, it lapses after 7 days, `delayed.expired`) and `comms.inbox_receive.approve_purge(proposal, actor, request=)` (a second board member, fresh check, through `delayed.agree`). Purges and the keeping period go by `imported_at` (the portal's clock), never the sender's Date header.
- Reading (0.70.0 review S1): an address over 254 characters (or with a label over 63) is no usable sender (held, unmatched); a message that fails to import is logged by error type only, left in the mailbox and passed (`last_uid` advances; `inbox.read` counts it as `failed`); files written for an email whose row is not kept are removed.
- Authentication results (S3): comments are removed first; a DMARC pass counts only with a `header.from` aligned with the From domain.
- `comms.inbox_receive.deletable(email)`, `original_kept(email)` (the stored original still exists), `downloadable(attachment)` and `current_scan(attachment)`: an inbound file is served only after the caller fetched its email through `InboundEmail.objects.for_user(user)` and `downloadable` is true (never when quarantined).
- Staff who reply by email (a board member, manager or reviewer answering a thread email sent to them) post an internal note: the portal cannot tell from an email whether its writer meant the owner to read it, so it never sends words to the owner side by email alone. Part 2 may refine this (e.g. a separate `mail_about` area for internal-note emails).
- Trust in Authentication-Results (fixed 0.71.0): only the topmost header, wherever it sits among `Received` lines (the receiving provider prepends its verdict above every header that came with the message; Gmail and Microsoft 365 then add Received lines of their own internal hops above it, so the 0.70.0 "above the first Received" rule found nothing), and only when its authserv-id is the provider's; when the topmost one is not trusted the email is not checked (a lower one is never used). Below a `Received` line only for a provider that stamps every message: Gmail (`mx.google.com`), Microsoft 365, or one whose connection-test email came back carrying its own header (`inbox_reader.provider_stamps`; the test email itself is read wherever the header sits); otherwise only a header above the first `Received` line counts, so a sender's forged header on a message the provider did not stamp never does (security review 0.71.0). Microsoft 365 writes no authserv-id: the topmost header must be in that form and the message must carry Exchange Online's own `X-MS-Exchange-Organization-AuthAs: Anonymous` and `X-MS-Exchange-Organization-AuthSource: <server>.outlook.com`; Exchange's header firewall removes every `X-MS-Exchange-Organization-*` header arriving with internet mail and adds these itself. `auth_detail` keeps `no result` / `result not from the mail server` / the provider's words; the email page shows the plain reason (`inbox_parse.auth_reason`). The connection test records whether its email came back checked (`InboxPollState.test_auth`) and the Association inbox health says so. Name matching (`trusted_authserv`): the exact trusted name, or a name under its parent domain (the name without its first label), never a single label and never a name shaped like a country's second-level public suffix (`co.uk`, `com.au`: two letters under at most three), so `mail.example.co.uk` trusts only `*.example.co.uk`; no Public Suffix List dependency (an owner decision, see the 0.71.0 hand-back). Hostinger (`imap.hostinger.com`) trusts `*.hostinger.com`; its real header shape is assumed, not confirmed, and the connection test's health line shows whether it works. Residual risk: a provider that adds no verdict of its own lets a sender's header with the provider's exact name (or Microsoft's form) be the topmost; every supported provider adds one to internet mail. No "Check again" for stored emails: `auth` is on the append-only email and read by matching, holds and pages; recomputing it would need a derived current value everywhere.
- The matcher and reader: `comms/inbox_match.py` (`match(parsed)`), `comms/inbox_reader.py` (`poll()`, `test_connection()`), `comms/inbox_parse.py` (plain text, trimming, attachments). Worker task `comms.tasks.poll_inbox` every 2 minutes; retention `comms.tasks.inbox_retention` daily; health check `inbox`.

Part 2 (replies on threads) builds: reply addresses on thread emails (`reply_address`, `mail_about(thread_about(kind), pk)`), "The board has replied" emails, `board_name()` everywhere owners look, the author tag for the board side, "Confirm and add to the thread" (calls `add_to_thread(..., confirmed=True)`).

Part 3 (Inbox and history) builds (stubs in comms/inbox.py until merged): the Inbox page and its tabs, `link_person`, `propose_save_address` / `decide_save_address`, `new_item_prefill` ("Make it a new item": nothing saved until Save), `communication_for(person, user)` (the person's Communication tab), the setup wizard step, the Community settings for topic addresses, block list, management company name and keeping period, the URL matrix rows and the feature's `url_names`.

## Audit events

`inbox.imported` (counts per read), `inbox.add_to_thread`, `inbox.filed`, `inbox.blocked` / `inbox.unblocked` (keyed hash and whether a domain), `inbox.junk_deleted`, `inbox.purge_proposed` / `inbox.purged` (count and date range), `inbox.retention` (count), `inbox.connection_tested`. Metadata: ids, counts, hashes, kinds; never an address, subject or text.

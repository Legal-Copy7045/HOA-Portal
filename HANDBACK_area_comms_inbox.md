# Handback: area walk, communications and the association inbox (B084)

Branch `claude/b084-area-comms-inbox`, rebased onto `origin/claude/b083-persona-suite` at 909da16
(0.83.0 with output capture, DECISIONS, the quality lint, the mutation tool and settings
variants), as the coordinator asked. Tests, the matrix and the catalogue map
only: no product code changed. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*,
regression/manual.yaml and RUNS.md are untouched.

## What was walked

New file `regression/scenarios/test_area_comms_inbox.py`; 23 functions added to `matrix.py` (with DECISIONS, and VARIANTS for six). The
15 catalogue files of this area are mapped and removed from `baseline_b083` (`BASELINE_MAX` 86 → 71).

| Function | Catalogue files | What the scenarios prove |
| --- | --- | --- |
| inbox.access | inbox_ui_070, inbox_receiving_070 | Board, manager, auditor read every tab and email; ARC reviewer arc@ only (404 elsewhere); every other login 403 on every Inbox page and no menu entry; anonymous to sign-in; feature off 404; Communication tab |
| inbox.receive_reply | inbox_receiving_070, inbox_auth_071, inbox_threads_070 | Replies read from a fake IMAP mailbox by the real reader: 16 owner personas land in their own name (records, InboxAction, audit without address, "Sent by email" / "Email checked"); board members on their own request write as owners (D65); staff replies become internal notes; not checked, another owner's code, unknown code held; tenant, view-only, former owner and people without a login held as cannot post; duplicates once, spam and other addresses skipped, nothing deleted |
| inbox.held_confirm | inbox_threads_070 | Board and manager confirm (added-by line on the board side only); everyone else 404 and it stays held; never on one's own request; reply after closing back in the board's My items until answered |
| inbox.board_voice | inbox_threads_070, emails_060 | "The board has replied to your request #N" to the requester only, item and link, never the text or writer, the owner's own board+code reply address; company name as the voice; internal notes never sent or shown; no reply address with the inbox off |
| emails.wording | emails_060 | New-request email to every board member and the manager (subject, item, home, status, what to do, link), never owners; declined topic (through the agenda page) with reason and link; private agenda consent emails by number only |
| inbox.new_item | inbox_ui_070 | Request made from an email, prefilled, saved only on Save, in the owner's name, audited without words; refusals 403 (ARC reviewer 404); never one's own household (D65); ARC request from email: no clock until a board member or reviewer marks it received complete, the manager cannot; Add to an item through the item's scoping |
| inbox.file_block_junk | inbox_ui_070, inbox_receiving_070 | File (searchable under Filed), block a domain (the reader then skips it), delete junk: board and manager only; known owners never blocked; mail on an item never deleted |
| inbox.link_save_address | inbox_ui_070, inbox_077 | Link and save an address (fresh check from the sign-in), keyed hash in audit; never onto one's own household (audited); others refused |
| inbox.settings_purge | inbox_ui_070, inbox_receiving_070 | Settings saved by the board, read by manager and auditor; purge alone at Medium, a second board member at High (never the proposer, never the manager); inbound records append-only |
| inbox.speed | inbox_speed_074 | Claim, take over with a note (holder told without text), release by the holder only, snooze and its return to the setter's My items on the date, reminders for ARC reviewers, own household refused and audited per action, filing rules and saved replies by the board, the daily email with numbers only |
| inbox.type_ahead_phishing | inbox_077 | Type-ahead within scope (board, manager), refused to others; possible-phishing warning to board, manager and auditor only, never moving the email |
| inbox.first_connection | inbox_first_d171 | Sysadmin's first connection through Keys and connections: live at once, every board member emailed, audited by name; a later change waits for a second board member at High; nobody else (403) |
| thread.several_people | thread_people_073 | Neighbor gets the notice, outside address the text alone with its own code; conversation page for the added neighbor only; D65; outside replies land "From outside"; another address held; revoked lands nowhere; Anonymous mode by the board only (manager, auditor, owner 403) and hides names on pages and in outside email |
| paper.service_send | send_progress_071 | Send queues for the worker, page follows it, once only; refusals 403 with nothing queued; one letter per paper home (PDF content checked), none for email homes; a notice about one's own home refused (D65) |
| paper.enclosures | letters_enclosures_pay_online | Delinquency notice PDF (from the mailing's page) carries the account statement, pay online first, "Paying by check?" only while checks are accepted, no Prefer-email box; the service prints it with its pages; text-only service refuses it |
| paper.partial | partial_send_0681 | Statement batch goes in part, the unreadable letter listed and printable; a notice every owner must get never in part |
| paper.statement_period | partial_send_0681 | Statement for a year by email from the account page; refusals 403/404 |
| paper.click2mail | click2mail_060 | Comparison page: board chooses (audited), manager and auditor read (403 to choose), others 404; staging send closes without invoice; only a sysadmin tests the login |
| paper.prefer_email | prefer_email_060 | The box on the first page of a paper home's letter, never on a collection notice; /email for the paper owner (one-click consent, then on the email list), an email owner, a tenant and the manager, and signed out |
| transfer.seller_notice | seller_notice_060 | Email with the settlement statement attached; post to the forwarding address with the statement as following pages and the address kept; non-US or sold-home address refused with nothing recorded; own home refused; live PostGrid First-Class; only the board (403) |
| transfer.former_owner_account | seller_notice_060 | Dormant account: monthly statement emailed once, never the buyer; paper statement to the kept address in one click; others 403 |
| mail.hold_area | mail_hold_173, inbox_threads_070, send_progress_071 | D173 where this area sends: the board's reply email to an owner held, to a board member sent; a live service send refused, test mode works |
| mail.one_owner_area | owner_comms_083 | D174 for paper statements: off, the co-owner keeps theirs; on, left out and listed as covered; a home with no email owner keeps its letter |

Every persona is decided for every function in `matrix.DECISIONS` (refused personas, the
reason the others are not applicable, the policy actions exercised), checked by
`test_catalogue_guard.py`. `test_scenario_quality.py` passes for this file: every scenario asserts an
outcome, and every refusal also asserts `effects.nothing_changed()` or the record's state.

## Settings variants

Declared in `matrix.VARIANTS`, with `MODULES` and reasoned `NOT_VARIANTS`; `test_variants_guard.py`
passes. Walked with `variants.cases`:

| Function | Setting | What changes |
| --- | --- | --- |
| inbox.access | `feature:inbox` on/off | The Inbox and its menu entry for the president (404 off) |
| inbox.board_voice | `feature:inbox` on/off | The board reply email's reply address (the owner's own code, or none) |
| paper.service_send | `feature:print_mail_service` on/off | Send through PostGrid shown and queued, or refused with nothing sent; print-it-yourself always |
| paper.prefer_email | `delivery` email/paper (the paper owner's own choice) | A letter with the Prefer-email box, or no letter |
| mail.hold_area | `mail_hold` not production/held/open (D173) | The board's reply email to an owner sent, or held (HeldMessage) |
| mail.one_owner_area | `rule:notices.one_owner_by_email_is_enough` false/true (D174) | The co-owner's paper statement kept, or left out and listed as covered |

Not variants, with the reason: delivery "both" is not a setting the portal has (the variants'
`delivery` axis is email or paper; an owner who also asked for paper statements is walked under
statements.monthly_paper); there is no Prefer-email setting (the box follows the letter's kind,
`core.pdf.PREFER_EMAIL_KINDS`, and the owner's delivery choice, both walked); the print-and-mail
provider (PostGrid, Click2Mail, DocuPost) is walked in paper.service_send, paper.click2mail and
paper.enclosures rather than as a crossed axis.

## Counts and runs

- **572 scenarios** in this file, all passing: on 4 workers (about 8 minutes, most of it building the
  persona world per worker), in the whole suite with `SCENARIO_SHUFFLE=8401`, and singly (a variant
  and a parametrized scenario run alone).
- Whole persona suite, `SCENARIO_SHUFFLE=8401 pytest regression/scenarios -n 4`: 1,820 passed,
  3 failed, all in the persona builder's files, none touching this area:
  `test_owner_comms_083.py::test_unmailed_letters_remind_on_day_3_then_every_3_days_at_most_3`
  `[president]` and `[manager]` fail even alone (`[0, 1] == [0, 0]` at line 213; looks
  date-dependent, run on 2026-12-08), and
  `test_people_governance_more.py::test_owners_and_tenants_request_a_booking_and_a_board_member_confirms`
  `[sole_owner-sole_owner]` fails only in that shuffled order (`PermissionDenied:
  reservation.request`) and passes alone: an order dependence for that file's owner.
- Repeatability: the file passes with `SCENARIO_SHUFFLE` seeds 8401 (in the whole suite), 11 and
  2026, and unshuffled. Seed 11 first caught a test flaw of mine: a 4-digit text marker ("4417")
  checked as absent from every email sometimes occurred inside a random reply code or message ID.
  Every marker is now a long word that cannot appear by chance.
- Coverage from a clean run of this file: 433 function x persona cells, all pass, none walked
  left uncovered. `ruff check . && ruff format --check .` clean; the quality, catalogue and
  variants guards pass.
- Email assertions check facts (recipients, item number, home, status word, link, reply address,
  attachment and its content) and the words the catalogue names, not tone, so the 0.85.0 wording
  pass should only touch a few subject phrases (for example "has replied to your request").

## Mutation checks (the rule broken, then restored)

Two ways, both red as intended, then restored:

1. **By hand** (product code broken for one run, restored from a backup; `git status` clean after):
   the auditor given `inbox.junk` (the refusal scenario went red), the manager given
   `thread.anonymous` (red), the reader letting not-checked mail land (6 red), own-matter refusals
   off in `core/conflicts.refuse` (red), the one-owner rule ignored in paper statements (red), the
   board's reply email also sent to the tenant (5 red).
2. **`python3 -m regression.scenarios.mutate`** for all 23 functions (`--no-side-effects`):
   **48 mutants, 47 killed, 0 survived, 1 equivalent: score 100%.** The first run killed 40 of 48:
   each survivor had been given to a persona refused by another rule first (people or request
   scoping, own matter), so `targets` now name the persona whose refusal rests on that permission
   (the auditor or the manager). The equivalent, with its reason in `DECISIONS`:
   `grant:inbox.save_address_propose:arc_reviewer` (the only login with inbox.act but not that
   permission cannot see people, so the person lookup refuses first; walked).

## Bugs

No product bug found that needed a fix or an xfail. Points for the owner, each by design in the
code and docs but worth a look:

1. **Catalogue wording, inbox_threads_070**: "a board member's own emailed reply lands under their
   name on the board side and as the board for owners". Through the real reader a staff member's
   emailed reply is an internal note (docs/claude/inbox.md, "Staff who reply by email"; owners never
   see it). The unit test calls `threads.post_from_email` directly, so it never meets that rule.
   The scenario follows inbox.md; the catalogue line may want rewording.
2. **Joint owners**: the "board has replied" email goes only to the owner who raised the request
   (`comms.threads._owner_side_emails`); the other joint owner reads it on the page but is not
   emailed. Walked as it is.
3. **Auditor and internal notes**: on a request, internal notes need `request.manage`, so the
   read-only auditor does not see them. Walked as it is.
4. **Topic addresses**: mail to arc@ or finance@ from an unknown sender is Other email, not the
   topic tab (`inbox_match.match`). Walked with known senders.
5. **Persona addresses**: the persona homes have one-line addresses, which no print-and-mail service
   can read; the service fixture adds town lines in the database only.

## Not walked, and why

- Click2Mail production (invoice C2M-<mailing>, charging a collection notice's cost by the cited
  rule, certified with return receipt), status and USPS tracking polling, a returned letter's My
  item: worker and provider behavior with no role difference beyond the board's Send, covered by
  `comms/tests/test_print_mail_click2mail.py`.
- Inbox attachments (types, size, ClamAV, quarantine), HTML and encrypted mail, auto-replies and
  bounces, the health check and the daily board alert, retention by the keeping period, Hostinger
  and Microsoft 365 header shapes: parsing and server behavior, no persona difference; unit tests.
- Saved-address proposals made before D-INBOX-ADDRESS: legacy path, unit-tested.
- Other emails named in emails_060 (reservations, vendor reviews, signatures, renewals,
  compliance, financial checks, vendor onboarding, security notices) and the parts of
  letters_enclosures_pay_online about the welcome letter, payment slips and statement emails: they
  belong to the areas that send them (finance, governance, operations).
- Former owners' delinquency notices on the collection policy's schedule: the statement step is
  walked; the notice steps share the page and permission.
- The prefer-email box's fonts and QR code encoding: layout, unit-tested.

## Files

- `regression/scenarios/test_area_comms_inbox.py` (new), `regression/scenarios/matrix.py`
  (23 functions), `regression/scenarios/catalogue_map.yaml` (15 files out of the baseline),
  `regression/scenarios/test_catalogue_guard.py` (`BASELINE_MAX` 71).
- `HANDBACK_area_comms_inbox_ids.yaml`: proposed IDs, a provisional block from SCN-4001 for the
  integrator to renumber.

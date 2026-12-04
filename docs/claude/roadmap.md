# Roadmap and working method

Start here when picking up the project in a new conversation: what is queued, the owner's decisions not yet built, and how releases are run. Update it when a release merges or the owner decides something.

## How releases are run (owner 2026-12-04: "as efficient as possible")

- The coordinating conversation only plans, writes builder briefs and talks with the owner. Few, large steps; no status polling (subscribe to the PR; one safety check-in).
- Builders: one cloud session per part, on its own `claude/b0NN-<part>` branch, never opening a PR or touching VERSION/CHANGELOG/CLAUDE.md. Model by work (owner 2026-12-03): Haiku lookups; Sonnet wording, layout, phone, menus; Opus security, money, permissions, votes, mail.
- Integration: one fresh Sonnet session per release merges the branches from `origin/main`, resolves conflicts, issues manual IDs (`regression/ids/manual.yaml`, bump "highest issued"), VERSION and CHANGELOG, runs ruff, `run.py --stage ci` and changed-area tests with `--reuse-db`. Never the full suite: CI on Bruce runs it.
- Opus only for one diff-scoped security review per release (record it in `regression/RUNS.md`, CI-014) and the merge decision. Squash-merge when `ci-result` is green; the tag follows.
- Times for the owner in Eastern Time, plain US English.

### Fewer failed runs (owner 2026-12-04)

- Manual IDs: each builder's brief gives it its own block of `MAN-` numbers; builders never pick their own.
- Old tests: builders also run every existing test that mentions a page, template, wording or list they changed (grep the strings), not only their new tests. The integrator runs the whole suite once (`-n 4`) before the PR.
- Outside input (mail, uploads, imports, webhooks): briefs carry a checklist: length and size limits on every field, one bad item never stops the rest (catch per item, still move on), nobody acts in another person's name alone, sender-controlled dates never drive retention. An Opus review runs on each risky branch as soon as it is built, not only after integration.
- Shared files (CHANGELOG, `regression/manual.yaml`, `regression/ids/`, docs lists): builders list their lines in the hand-back; only the integrator edits them.
- Put the whole scope in a builder's first brief; a follow-up that widens it may be refused.

## Release queue (as of 2026-12-04)

| Version | Content | Branches |
|---|---|---|
| 0.70.0 | Released 2026-12-04 (v0.70.0) | |
| 0.71.0 | Released 2026-12-04 (v0.71.0, PR #81) | |
| 0.71.1 | Waiting for the owner: (1) refuse saving an emailed address already known for the actor's own household onto another owner (inbox review, low); (2) optional publicsuffixlist dependency for the sender check; owner to confirm Hostinger "checked" after the connection test (MAN-375) | |
| 0.72.0 | Social committee: built from v0.70.0 (session_017GZi7uXrpcyDJwkcZYxJW1, MAN-340..359); next: Opus review, then an integrator merges it onto v0.71.0 | claude/b072-social |
| 0.73.0 | Owner 2026-12-04: wide request/item pages (two columns), chat-style messages (own right), inbox: no Link to a person when matched, Add to an item picker (Not closed by default, Show closed), multi-select File under any HOA item; File with board-made tags (defaults: Maintenance, Snow removal, Landscaping and more), created from the Inbox list; Inbox menu count chip (yellow) | claude/b073-inbox-ux (MAN-400..419) |
| 0.73.x | Owner 2026-12-04, replies to several people on a thread: all recipients portal members -> notice pointing to the portal; any recipient not a portal member -> plain email carrying the text; outside addresses get their own reply code (that address and thread only); homeowners see who said what, unless the board turns on Anonymous mode for the thread (homeowners then see "Another Homeowner"). Own builder plus Opus security review | claude/b073-multi-reply (MAN-440..449) |
| 0.74.0 | Owner 2026-12-04, inbox speed-ups (all eight chosen): one-click suggested item; board filing rules (suggest or pre-tick a tag, never file without a person); saved replies with name/home filled in; claim it ("Jane is handling this", take over with a note); group by conversation; snooze / follow-up reminders; age colors against records.response_days, oldest first; daily board digest (each member can switch off). Start when the 0.73.0 builder hands back, on its branch | claude/b074-inbox-speed (MAN-420..439) |
| later | Python 3.15; simulation packs; serialized-rollback fix; BUG-002; 1.0.0 production with live Stripe | |

## Owner decisions not yet built

### Owner 2026-12-04: association inbox first connection (0.71.0 part H)
- Approved trade-off after explanation: the first connection of the Association inbox needs no board approval and no 24 h notice: one sysadmin, fresh passkey/authenticator check, live once the connection test passes, board emailed at once (like Stripe's first keys, D135). Every later change of the inbox login or reply address keeps the email-key rule (D111). Risk accepted: whoever connects the mailbox decides where owners' replies go.
- Same part H: the Reply address field refuses a "+" (the portal adds +code itself).
- Owner 2026-12-04 (narrow exception to D163, approved): on a test system the inbox connection test's own emails (fixed text, current test token, sent only by the connection test, one recipient: the reply address +code or an active topic address at the configured domain) go out unredirected so the test can pass; every other email stays testers-only.
- Owner 2026-12-04 (second narrow D163 exception, approved; part K): on a test system the portal's own reply address (board+code@ at the configured domain) is kept as Reply-To; Cc, Bcc and any other Reply-To are still removed. Owner's mailbox provider: Hostinger (part J covers its sender-check format).
- Owner 2026-12-04 (approved trade-off; part I): saving an emailed address as a person's needs no second board member: one board member or the manager with a fresh check, never their own household; the person is emailed at their existing address; the board is told; replies from it show "Address added by <name>" for 30 days.

### Owner 2026-12-04: send PDFs + ARC paper sign-off (0.71.0; the ARC part after the inbox)
- Send by email / Send by mail on owner-addressed PDFs (statement, violation notice, collection reprint, ARC decision letter, resale certificate, payment-plan agreement, invitation letters, ARC sign-off form). Show the person's chosen way ("X's chosen way is email") but allow both. Mail asks: First-Class / Certified + First-Class / Certified with return receipt + First-Class; via chosen service, else Paper mail. Download stays (PDF icon button where tight).
- Invitation letters for owners with no email: through the service, not download only; already carry one-time code + QR.
- ARC sign-off form mailed to a neighbour: (a) a one-time code and link (or their page if they have a login) plus QR to answer online; (b) OR sign on paper, scan and email to the association's inbox address printed on the form. The form carries a short reference (e.g. ARC-<req>-<code>) in large print and asks for it in the subject; the inbox matches it (subject, body, or QR in the attachment if readable) and files the scan on the ARC request automatically as "paper sign-off received, check it" -> a reviewer confirms what was ticked before it counts (an acknowledgement is a governance record; never counted from an unread scan). Unmatched -> inbox triage. Attachment goes through the upload checks and scan.

### Owner 2026-12-04: guided meeting (live, each member votes on own device) — build on 0.69.0 meeting workspace
- Start meeting -> members check in ("I'm here") = attendance; live quorum. Chair advances item by item; all board screens follow (HTMX poll a few s). Chair may amend motion text before opening the vote.
- Open vote -> each member votes For/Against/Abstain on own device (fresh-check rule as other board actions); names shown (open-meeting record); recused member sees "You're recused" and cannot vote (core/conflicts); manager never votes. Close vote -> result for all. Chair can record for a member without a device (how="recorded", recorded_by chair); BoardVote.how distinguishes "own".
- Defaults proposed to owner (await objection): owners watching an open meeting see "Now discussing: item N" and results after each close, no buttons; a checked-in member who doesn't vote = "present, did not vote" (counts for quorum, not the result).
- Executive session as a separate board-only phase. Everything feeds the draft minutes. Fallback: single recorder stays. Opus security review (votes).
- Owner 2026-12-04 (approved trade-off, record as a decision): no re-check during a live meeting. One fresh passkey/authenticator check at "I'm here" covers that member's votes in that meeting, on that browser session only, until the chair ends the meeting or 6 h, whichever first; sign-out or a new device needs a new check-in. Mitigations: a member can change their own vote until the chair closes it; every vote is shown by name live; the audit marks votes cast under the meeting check-in. Not extended to any other action (money, keys, permissions keep their own fresh checks).
- Owner 2026-12-04: screen-share (presenter) view for Teams/Zoom. Separate window, read-only, no menus or personal data, large type, 16:9 friendly, dark/light. Shows: meeting title, agenda with current item highlighted, current item's motion, live tally by name once a vote opens, quorum (present / needed), result when closed. Private (executive) items show only "Executive session: confidential matters" unless the meeting itself is an executive session. Chair drives from their own screen; presenter view follows (poll). Board/manager only to open; shows only what owners may see in an open meeting.
- Owner 2026-12-04: member on the call but can't use the portal (driving): chair marks them "present by phone" and records the votes they say aloud (how=recorded, recorded_by chair). At their next sign-in they see "Confirm the votes the chair recorded for you" -> Confirm, or "That's not what I said" with a note. Confirmation is recorded (append-only); a dispute does not change the result: it goes to the board as a My item and must be resolved before those minutes can be approved (correct the minutes / re-vote at next meeting). Not proxy voting: never for an absent member.

### Social committee (owner 2026-12-04, later release)
- Owner 2026-12-04 (after the 0.72.0 review): a committee booking must name one of that committee's upcoming events (claude/b072-booking-event); sender names are refused only when they match the association's or board's name (names containing it are allowed); no rate limit on committee announcements; without the inbox, committee emails have no Reply-To. Accepted.
- Operates independently: creates/changes/cancels its own events (Social category), limits, guests, RSVPs; publishes its own event announcements (no board sign-off).
- "Bring list" per event: owners sign up to bring things (e.g. beer, chairs); committee members can add entries on someone's behalf from word of mouth ("Bob is bringing beer", entered by Ben, recorded as added by Ben).
- Committee bookings for events not counted against members' homes; budget line view.
- Any contract or commitment where the association spends money goes to the board (existing approval paths); committee has no spending approval.
- Sender name per committee (owner 2026-12-04): committee emails show a configurable name, e.g. "Oak Creek Social Committee <same portal address>", distinct from the board's. Same sending address (keeps SPF/DKIM/DMARC passing); only the display name changes. Set by the board on the committee's settings (committee can propose); must differ from the association/board sender name and may not contain "Board" or "Manager". Replies go to the committee's inbox thread (0.70.0 inbox), not the board's. Audited.

- Stripe differences (owner 2026-12-04, 0.70.0): "Explain and close" per difference, test and live alike; a board member proposes with a reason, a second board member confirms (security level; setup mode one person with a fresh check); the manager may propose, never confirm; no blanket dismiss. A test-database fresh start closes, in Stripe test mode only, every difference from before the reset ("Closed automatically: test data reset").

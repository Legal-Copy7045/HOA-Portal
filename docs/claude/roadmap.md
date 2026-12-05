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
| 0.72.0 | Social committee, committee bookings name an upcoming event | Released 2026-12-04 (v0.72.0) |
| 0.72.1 | Released 2026-12-04 (v0.72.1, PR #83): Portal update card, incidents first, New since, committee sender item | |
| 0.73.0 | Released 2026-12-04 (v0.73.0, PR #84): inbox UX (item layout, chat, picker, File under, tags, count chip) and replies to several people | |
| 0.74.0 | Released 2026-12-04 (v0.74.0, PR #85): a faster Inbox (one-click item, filing rules, saved replies, handling, conversations, snooze and reminders, age colors, daily email), plus the File under 405 fix and the menu name wrapping | |
| 0.75.0 | Released 2026-12-04 (v0.75.0, PR #86): committee events and sign-up sheet, calendar type chips, ARC form tiles, township permit rules and the permit requirement (D172), approval acknowledgment (D-ARC-ACK); page crawl job limit 30 minutes | |
| 0.76.1 | Released 2026-12-05 (v0.76.1, PR #88): payment cards one per row with the Cheapest first, Save this bank pre-ticked (owner), Payment status and an email say when a bank is saved; security review fixes R-1..R-5 (`regression/reviews/pay-cards-0761.md`); R-6 (pre-ticked consent) told to the owner |
| 0.76.0 | Released 2026-12-05 (v0.76.0, PR #87): pay from a saved bank, HOA costs and Cheapest badge, credit card surcharge capped at the real card cost, Hostinger "Not checked" fix, no CI or test limit under 3 hours | |
| next | Owner 2026-12-04: "File under" (Inbox list "File the selected…" and the email page's Add to an item) becomes a type-ahead: typing a home, person, title or number shows matching items as you type (HTMX, short delay; the same scoped `inbox_filing.search`, so nothing out of scope is ever listed), and it still works without JavaScript through Find items. The 405 after Find was fixed in 0.74.0 | |
| next | Phishing check, approved by the owner 2026-12-04 ("Agreed"): the inbox warns "Possible phishing" with reasons on the list and the email (look-alike domains, display-name spoofing, link text vs destination, payment/bank-change and urgency wording, risky attachments; a "Possible phishing" warning on the email and in the list; a flagged message is held from the automatic relay to outside people until a board member clicks Send on or Discard; normal mail is relayed at once). Multi-reply relay stays automatic (owner), with a board "Discard as spam or phishing" action | |
| later | Owner 2026-12-04: a site-wide dark theme (follows the phone or PC setting); until then chat bubbles stay light in dark mode | |
| next | Owner 2026-12-04: Admin section review and possible overhaul ("I keep clicking on the wrong section"): walkthrough of the Admin menu on desktop and phone, propose a clearer grouping and names to the owner before changing anything (merging or removing pages needs the owner). Also owner 2026-12-04: setting up a committee (New committee, Change settings, Appoint a member) belongs on the Board side; but running a committee (its workspace: events, discussions, tasks, surveys, documents, proposing a sender name) stays on the homeowner side, because a committee may have no board member on it | |
| later | Python 3.15; simulation packs; serialized-rollback fix; BUG-002; 1.0.0 production with live Stripe | |

## Monday 2026-12-07 list (owner 2026-12-05: "add all those to a list ... we'll tackle them after a credit refresh on Monday, after 10am EST")

Start no work on these before Monday 10:00 ET (owner is preserving credits).

1. Full documentation update, including the manuals (owner, board, manager, sysadmin help and `docs/`), brought in line with everything through 0.76.1; this file's "Owner decisions not yet built" section is stale (guided meeting, presenter view, send PDFs, Stripe "Explain and close" have shipped) and gets tidied.
2. File under type-ahead (queue row "next").
3. Phishing check in the inbox (approved; queue row "next").
4. Admin section review: walkthrough and a proposed grouping for the owner before any change (queue row "next").
5. 0.71.1 questions for the owner: household address refusal; optional publicsuffixlist; MAN-375; 0.71.0 changelog wording; MAN "highest issued" 384 vs 328.
6. Owner's manual checks in test mode: MAN-501 (pay from saved bank), MAN-531 (HOA costs and Cheapest badge, now stacked cards), remove-then-save confirmation on 0.76.1.
7. My account payment panel (owner 2026-12-05, desktop and phone):
   a. When a bank is saved, the one-time payment shows only the saved-bank card first; a "Choose other payment methods" control expands or reveals the others (new bank account, debit card, credit card).
   b. Drop the separate line "Saved bank: <bank> ••1234 (saved by you for one-time payments)": the button already names the bank. The saved-bank card itself carries the "Remove saved bank" link.
   c. Auto-pay status reads "Autopay: Monthly", "Autopay: Yearly" (green) or "Autopay: Off" (red) instead of "On" for both. The rest of the page stays as it is.
8. Dashboard button (owner 2026-12-05): "Pay now" when something is due or upcoming; when the account's credit already covers it, the button says "My account" instead.
9. Committee "Change settings" panel layout (owner 2026-12-05, screenshot of the board's committee page in a narrow side card): the form squeezes into two narrow columns, so "Kind of committee" is cut off ("Social (runs…"), the sender-name box is clipped, and its long help text runs down a skinny column. Make it one column in narrow cards (full-width fields, select shows the whole choice), shorten the help text (e.g. "Shown as the sender name; the address stays the association's. Not 'Board' or 'Manager', not the association's own name. Empty = the association."), and check every other side-card form for the same squeeze, desktop and phone.
10. Event "What to bring" sign-up sheet broken layout, board view only (owner 2026-12-05, desktop screenshot; the homeowner view is fine): the item's text ("Chairs ×10, 0 of 10 taken, 10 still needed") is squeezed to one letter per line down the left edge while the "Change" expander takes the whole row. Fix the row layout (text keeps its width and wraps normally; Change sits below or to the right), desktop and phone, and add a layout test plus a MAN check.
11. "What to bring" sheet redesign (owner 2026-12-05):
   a. A sign-up reads on one line, "Tents ×3", not "Tents" with "3" on the next line.
   b. The sheet is a table: Item | Total requested | Quantity | Person. Each sign-up is a row under its item (quantity and who); then a "remaining N" row with an "I'll bring this" button that signs up for up to the remaining amount. Owner's example: Beer cases, 10 requested: 5 David Johnson; 3 Paul Smith; remaining 2 [I'll bring this]. Phone: the same as stacked rows, no sideways scrolling.
   d. A "Print list" button for the committee (and board): a "Who's bringing what" PDF made by `core/pdf.py` like the community's other PDFs (house fonts, the community's logo and letterhead, committee sender name), as in the owner-approved mockup 2026-12-05: committee name, event, date, time and place, "WHO'S BRINGING WHAT" with the printed date; columns Item, Requested, Bringing, Who, Still needed, Arrived (tick box); a totals line; one page portrait where it fits. On screen and phone the table follows the same mockup (orange "remaining" row with "I'll bring" and a quantity choice up to what's left, "Change" on your own, green "Covered").
   c. Ask the owner before building: may every homeowner who can see the event see the other signers' names (today an owner sees only their own, "Test User (you)")? Options: names to everyone who can see the event; or names to the board and committee only, owners see "a neighbour" plus their own.
12. Event RSVP redesign (owner 2026-12-05, desktop screenshot):
   a. Going / Maybe / Not going as three options on one line (stacked on a phone), one button; tidy the duplicate "Your answer" (status chip plus the radio group) and put "Cancel my RSVP" beside the button, not above the choices.
   b. RSVP for the household: tick the other people in my household who have portal logins (e.g. a spouse) and add counts for "Other adults" and "Other kids" who are not in the portal (owner: "my kids are single digit ages, so won't be in the portal"). Counts only, no names or ages stored for people outside the portal.
   c. Totals become people counts (e.g. "Going: 7 people, 4 adults, 3 kids"), for the committee/board and on the printout; capacity, if an event has one, counts people.
   d. Owner decided 2026-12-05: household members with logins can each change both their own and the others' answers (the household's RSVP is shared; the other adult is emailed on a change; "last changed by" shown); tenants' households the same.
   e. Age ranges for people not in the portal (owner: "a 15 year old would eat like an adult, a 5 year old won't"): proposed "Adults and teens (13 and up)", "Kids 5–12", "Under 5", each a number with − / + buttons. Committee/board get a head-count table per household with those columns and a Print (PDF, community style); homeowners see only the totals line. Mockup: `docs/claude/mockups-rsvp.html` (owner approved 2026-12-05, with no food or portion subtext under the ranges: only "13 and up" under Adults and teens).
13. Later, unscheduled: dark theme; Python 3.15; simulation packs; serialized-rollback fix; BUG-002; 1.0.0 production with live Stripe.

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

- Stripe differences (owner 2026-12-04, 0.70.0): "Explain and close" per difference, test and live alike; a board member proposes with a reason, a second board member confirms (security level; setup mode one person with a fresh check); the manager may propose, never confirm; no blanket dismiss. A test-database fresh start closes, in Stripe test mode only, every difference from before the reset ("Closed automatically: test data reset").

# Board work: meetings, decisions, votes, records and communications

For board members. Most pages here are on the **Board** side of the menu (Board Mode). Owners see the published results on the Homeowner side. Rules referred to by decision number are in `docs/decisions.md`.

Menu order (0.84.0): Association, Publish and decide, Property and vendors, Finance, Settings, then Community, and, for a board member who is also a sysadmin, **Server** after Community, just above My profile. In Board Mode, which has no Community, Server follows Settings.

Three rules apply to everything on this page:

- **Own matters (D65).** Board members are homeowners first. You may read every owner's matter, your own included, but you never advance your own matter (your home, your request, your account, a payment to you) with board powers. The page says so before any button, and My items leaves your own matters out.
- **The manager never decides.** The manager prepares, enters and sends; only board members approve, decide and vote.
- **Append-only.** Decisions, votes, resolutions, signatures and minutes approvals are never edited or deleted. A correction is a new record.

## Your daily starting points

| Page | Where | What it is for |
|---|---|---|
| **Dashboard** | top of the menu | "This week": the five things that need you, with a one-line reason and an estimate; "Since you were last here"; "Coming up" (30 days); "Money in one line" (D133). |
| **My items** | top of the menu | Every piece of work waiting on you, grouped by area, with set-up warnings (for example two-person coverage) on top. |
| **Decisions waiting for you** | My items, the dashboard (shown first on a phone), the Board agenda | Every decision waiting on a board member, grouped by kind (D134). Batch kinds (written consents, board seats, sysadmin nominations, delayed changes, invoices, disbursements, reimbursements, payment plans, vendor activations, capital projects) take one fresh passkey or authenticator check for many: choose approve, object or skip per item, read the summary, confirm once; each is recorded separately. Some kinds keep their own page (sign-in resets: "Approve and show code"; key changes; shorter recovery waits; owners' topic replies). Items you are recused from show as "Recused". Board only. |
| **Board digest** | My profile → Email updates → Board emails | Immediately (default), Daily digest (07:05) or Weekly digest (Monday 07:10). Urgent and security emails are never held. |

## Board agenda and decisions (D124)

**Where:** Board Mode → Board tools → **Board agenda**. Board and manager read and prepare; board members send and decide.

**Where items come from:**

- approvals that need the board (a draft budget, reserve plan changes, contracts needing two approvals, collection cases at the final notice, year-end resolutions, budget restatements, the reserve minimum);
- board members and the manager (Add an item, also during a meeting: "added at the meeting");
- owners' topics (My home → My requests → Ask for a board meeting topic);
- the **governance calendar**: yearly topics (budget preparation and adoption, annual meeting, board terms, officer appointments, reserve review, renewals, financial review, tax filings, PA annual report) put on the agenda a set number of days ahead (wizard: Meetings, voting, records and resale).

**Schedule a meeting with its items** (board members): **Schedule a board meeting** on the Board agenda takes the meeting's title, type (board meeting or executive session), start, end, place and link to join, and a check list of the items waiting for a meeting. One click schedules the meeting (on the calendar, unless it is an executive session) and puts each checked item on its agenda exactly as **Send for board approval → At a meeting** would; if one item may not go on it (a public item or an open-meeting item on an executive session, your own matter, an item already sent) nothing is saved and the reason is shown. Check **Draft the owners' notice now** to draft the notice at once (another board member approves it on Owner notices), or draft it later from the meeting page; the message says if the meeting is already short of the notice the rules require. On a scheduled meeting's agenda page, **Add waiting items** puts several waiting items on it the same way until it starts (during the meeting, add items one at a time).

**Deciding an item.** **Send for board approval** (board only, never on your own matter). The meeting list offers only meetings that start later than now, of a kind the item may go on. If none is upcoming it says "No upcoming board meeting: the meeting must start later than now" with **Schedule one**, and a scheduled meeting it leaves out is named with why ("it has already started", "it is an executive session ..."). The choices:

- **Written consent (default).** Every serving board member signs on the item's page after a fresh passkey or authenticator check. Unanimous by default (15 Pa.C.S. § 5727); majority only where the Bylaws allow it, saved with that citation. Open for `board.consent_days` (7). An objection or a missing signature at the deadline lapses it, and it moves to the next scheduled board meeting with the reason. A reminder goes out two days before it closes. On a test system in initial setup mode only (never production), only the board members who have signed up with a passkey or app when it is sent sign it; if that is just you, your signature decides it, and the resolution says so ("in initial setup mode on a test system … n of m seated").
- **At a meeting.** Items in `board.open_meeting_items` (budget and special assessment by default) are decided only at a meeting owners may attend: written consent is not offered for them, and they are offered board meetings only, never an executive session. Once the meeting has started, **Record meeting votes**: every serving member approve, object, abstain or absent; quorum is a majority of members who may vote; adopted by a majority of those present.
- **Discuss offline**: board-only comments until a date, then consent, a meeting or (for an owner's topic) a reply proposed by one board member and agreed by a second.

A member whose own home or matter it is abstains and is named on the record. An adopted public item becomes a **Resolution**; the source area's own service then applies it (if it refuses, the item stays Adopted with the reason and **Apply again**).

**Private items (executive session).** A topic from `board.executive_session_topics`. Board-only everywhere (the board and the manager; never the auditor, owner 2026-12-08, including the executive-session minutes filed when an open meeting is published and documents attached only to private items; the auditor gets the board packet without the private items and their attachments); owners see only "Executive session" and the topic. A private decision gets a board-only number `EX-<year>-<n>`. The board may write a public outcome, which becomes a public resolution when published. Collection referrals, items about one home and owners' own-account topics are private and locked.

## Architectural requests at a meeting (owner 2026-12-01)

ARC requests are decided by two matching votes of committee members not recused (`arc.approvals_required`), appeals by two board members who took no part in the original decision (`arc.appeal_approvals_required`); see [arc.md](arc.md). When too few people may decide (the others are recused or took part), the request goes on the Board agenda as an item "ARC request #N" or "ARC appeal #N" for the next meeting. At the meeting, board members who are not recused vote on the request's page and give the minutes or resolution reference; the decision letter names those who agreed and the meeting. A board member never votes on their own request or appeal, or on a neighboring home's.

## Meetings

**Where:** Board Mode → Board tools → **Calendar** (meetings live on the Calendar, D49). Owners: Vote and meetings → Calendar. With the Calendar feature off, Community → Meetings returns.

1. **New meeting**: a place and/or an https join link (never put in emails), date and time, type. An executive session never appears on owners' calendar.
2. **Notice**: the meeting page's notice step **Draft the notice** (a board member or the manager). A board member other than the one who drafted it approves it on its page (see Owner notices below); then owners who chose email get it by email and everyone else by letter, with the same words. Delivered / bounced / pending counts show to the board. Rule: `meeting.owner_notice_days`: mail the paper letters by the date shown (the board is warned the day before).
3. **Meeting agenda**: from the Board agenda; preview with the meeting's agenda page.
4. **Meeting packet** (board or manager, **Build packet**): a board and an owner variant as PDF, filed in "Meeting packets" and "Meeting packets (board)", downloadable as a .zip. The owner packet never includes delinquency, violations or collections, and lists minutes only once approved.
5. **Minutes**: upload on the meeting page; **approve** them as a board decision (separate from attaching them). Minutes notes have a public part and a board-only part.
6. **Publish** (board; meeting held, never an executive session): preview first; a PDF lands in the owners' "Board meeting agendas and minutes" folder with its fingerprint; republishing makes a new version. Published minutes list "Actions taken without a meeting since the last meeting".

**Cancel an event** (not a meeting): open the event from the Calendar and press **Cancel this event** at the top of its page (board and manager); the Calendar's cards no longer carry the button. It stays on the calendar, crossed out, and people going are emailed. A meeting is canceled from its meeting page.

**A home's owners and their ownership types**: the home's page (Homes and owners → a home) warns when the recorded types disagree with its current owners, for example "Sole owner" beside a second current owner, or a lone "Joint owner". Check the deed; the warning changes nothing, and who belongs to a household (RSVPs, the bring list) does not depend on the type.

**Social events, asking a home to bring something** (committee members running the event): on the event's page, What to bring → **Ask a home to bring something**: choose the home and owner (homes invited to the event only; for a committee-only event, its members), an item from the sheet (up to what is still wanted) or something else, how many and a note. The owner is emailed and sees it in My items; anyone in that home accepts, changes or declines it; a decline takes it off the list and emails the committee's members. The committee sees "Asked by the committee · waiting for an answer" or "accepted" on the line; other homes see it like any other line. Audited with ids only. The board as such does not ask homes; that is the committee's.

Owners read the archive at Documents → Resolutions and policies → **Board meetings** (search over published text, year and topic filters).

## Votes, elections and surveys

**Where:** Board Mode → Publish and decide → **Votes and surveys** (create, draft, tally). Owners vote at Votes and meetings → **Votes and surveys**. Features: Votes, Elections and proxies, Surveys.

**Formal votes** (binding, D21):

- Every vote opens with an opening and a closing time; the closing time is at least `vote.min_open_days` (7) after it really opens (D61). It closes by itself at the deadline.
- Close early only if `vote.allow_early_close` is on, with a reason. **Extend** once, before the deadline, with a reason (never shorter); owners are told at once.
- Owners who have not voted get a reminder 48 hours before the deadline with a fresh personal link. Casting needs a recent re-authentication (D24).
- Turnout ("N of M homes have voted", quorum so far, who has voted by address, CSV) for the board and manager; owners see it only with `vote.show_turnout_to_owners`. No per-option tallies for anyone while voting is open.
- Quorum and passing share: `vote.quorum_percent`, `vote.pass_percent`.
- Documents (D120): attach library documents or PDFs (up to 10 MB) while it is a draft; opening freezes them, and the page always serves the pinned version.

**Secret ballots** (D56, D68): the choice is sealed in a pool separate from who voted and written shuffled later, so no one, the board and sysadmins included, can link a ballot to a home. Results show pooled ballots as a count until they are written.

**Elections**: nominations, candidates, ballots and proxies, with the same window and turnout rules. Winners of a certified owners' election may be seated without the usual second approval while fewer than two seats are active (D66).

**Surveys** (informal): one response per person; anonymous answers kept apart from "has responded"; audited CSV export. A poll is a one-question survey. **Committee surveys** (D114) are run by that committee's members for that committee only.

## Resolutions and policies

**Where:** Documents → **Resolutions and policies** in the owners' menu, Community → Resolutions and policies for others (everyone reads; board records, `resolution.record`). Adopted agenda items become resolutions automatically. Written consents proposed from here go through the Board agenda. The resolutions index and the meeting archive open from this page.

## Records requests

Owners ask to inspect association records (My requests → Ask for records). **Where:** Board Mode → Association → **Owner questions and problems** → the **Records requests** tab (board and manager; D144). Someone who may see only records requests has its own Records requests entry. Stages: Submitted → In progress → Fulfilled ("The board: acknowledge the request", then "provide the records"). Deadline: `records.response_days`. Feature: Records requests.

## Communications

- **Announcements**: Board tools → **Announcements** (board and manager publish). Owners read Vote and meetings → Announcements.
- **Urgent texts** (feature Urgent text messages, needs Twilio): from the announcement form; board only (`sms.send_urgent`). Only owners who opted in with a texted code receive them.
- **Push notifications** (feature, needs the push keys): owners turn them on per device.
- **Official notices** go by email only to owners who agreed (D44); everyone else gets paper. A bounced official notice puts "Send a paper copy to <address>" on My items.
- **FAQ** (board and manager edit) and **Help texts** (board, append-only) for owners.
- **Owner directory**: opt-in, owners, board and manager.
- **Pre-launch mail hold** (D173, the production portal only): until a board member opens mail to the community, only board members and sysadmins get email, texts and phone notifications from the portal; everything else is held and counted (an email's delivery shows "Held (pre-launch)"), and live paper letters are refused. A banner on every board and staff page says how many messages are held and links to **Settings → Pre-launch mail hold**. When the register's email addresses are checked, a board member presses **Open mail to the community** (with a fresh passkey or authenticator check), sees what is waiting to be sent (who it is for, when it was held, a warning when it is old or no longer fits) and chooses **Send none**, **Send all** or **Send selected**, then confirms (D178). If more messages are held while you review, you are asked to review again before anything changes. Mail for people who aren't on the register (vendors, outside email addresses) can only be skipped. Chosen messages go out only after each recipient is checked again; the rest are not sent; sign-in codes and links never are (they expire: invite again from People if needed). From then on owners get email, texts and paper mail. Only a board member can open it; a board member or the sysadmin can switch it back on. Every board member is emailed about each change.

## Annual Board Letter (D128)

**Where:** Finance → Finance overview → Year end and tax → **Annual Board Letter**. Board only.

1. **Facts sheet**: built without AI from aggregates only (never a name, address, email, account number or executive-session matter). The board edits and approves it.
2. **Draft**: Gemini writes from the approved sheet and a style brief (without a key, a template draft). Every number must be in the sheet; an unverified number is marked and blocks sending.
3. **Approval** by a board member other than the sender, bound to the text (on Decisions waiting for you, one at a time).
4. **Signing** by the current president (else the board's choice) with a fresh passkey or authenticator check.
5. **Publish**: a PDF in Documents → "Annual letters", a paper mailing, one email run, and 60 days on the owners' dashboard.

## Owner notices: one notice, one approval, email and paper (0.83.0)

**Where:** Board Mode → Association → Paper mail → **Owner notices** (board and manager), and My items.

Formal notices to owners are written once and approved once; then they go out by each owner's own choice: by email to owners who chose email notices, by letter to everyone else, **with exactly the same words** (the notice page shows the email and the letter side by side).

1. **Draft**: from the notice's own page: a meeting's notice step (**Draft the notice**), the budget page (**Draft the proposed budget notice**, **Draft the adopted budget and monthly charge notice**), a special assessment (**Draft the owner notice**), or Announcements with **Also mail this to paper homes** checked. The manager or a board member drafts. Nothing is sent yet. A mailed announcement reaches each home by its chosen method: homes that chose email get the full text by email with a link to the announcement (no attachment), the others a letter; the announcement's page has **Download as PDF**.
2. **Approve**: a board member **other than the one who drafted it** opens it from My items ("Approve …") and presses **Approve**. Two board members at the High security level. Nobody approves a notice about their own home (an assessment charged to only some homes). In initial setup mode one board member may approve alone after confirming with a passkey or authenticator app (recorded as approved alone). The manager drafts and prints but never approves. **Withdraw approval** (with a reason) takes back approvals before it goes out; **Cancel the notice** (with a reason) drops it, and it can be drafted again.
3. **It goes out** the moment it is approved: the emails from the background worker (progress on the notice page), and the paper letters queued as one mailing on Paper mail. **How each home gets it** shows each owner: emailed, email bounced (the same notice is then queued on paper for that home by itself), letter queued, or mailed.
4. **Mail the letters**: print and mail them, or send them through the print-and-mail service, then **Mark as mailed**. Not marked mailed 3 days after it went out: the board is emailed a reminder on day 3, then every 3 days, at most 3 times; **Mail the paper letters for …** stays on My items (overdue) until they are marked mailed or not sent. A meeting notice also warns the day before mailing would miss the notice rule.

**Joint owners, one on email.** By default every owner gets their own notice, so a co-owner who did not choose email gets a letter even when the other owner got the email. If your Declaration or Bylaws say notice to one owner counts for all, a board member can turn on **A notice emailed to one owner of a home counts for every owner of that home** (Setup guide → Statements and notices; enter that section as the citation). Then such a home gets no letter, even for an owner who lives at another address; the notice's page shows "Emailed to one owner (rule …)" for them. If that email bounces, the letter goes to all the home's owners as usual. The paper statements follow the same rule.

**Monthly statements** to homes that get paper statements and owe a balance (every paper home if **Mail statements to every paper home** is on in the Setup guide's notices step), and to former owners who still owe and chose paper, are queued the same way by the monthly statement run, without an approval (routine, from the books), once a month. Sending them through the print-and-mail service is your click each month; the same reminders apply until they are marked mailed.

Every paper letter that could have come by email carries, on its first page, a box inviting the owner to choose email notices (it saves the association postage and printing; the cost per letter shows when a print-and-mail service is chosen). It only invites: nothing changes until the owner chooses email themselves.

## Paper mail (D55)

**Where:** Board Mode → Association → **Paper mail** (board and manager). Recipients are owners on the deed who have not agreed to email notices, one letter per home, at their mailing address.

1. **Once: alignment.** Settings → **Paper mail settings** (board): single- or double-window #10 envelopes; print the test letter at actual size (100%, no "fit to page"), fold, check the window, adjust; the same for the test envelope and Avery 5160 labels.
2. **A mailing**: an approved owner notice queues its own letters (see Owner notices below; the monthly paper statements too), or Paper mail → **New mailing** (a blank letter, or a Letters and certificates wording; a meeting or budget notice only for one sent before 0.83.0 whose paper is still to prepare). Preview, then Prepare mailing; print letters, envelopes or labels.
3. **Mark as mailed** with the date (or "Not sending this"). Until then it stays on My items.
4. **Tracking barcode** (optional): the USPS Mailer ID on Paper mail settings and "Print the tracking barcode". With **USPS tracking** on (needs the USPS login, [sysadmin-setup.md](sysadmin-setup.md#58-usps-tracking)), statuses show per letter: Mailed, Processed, Sorted for delivery on <date>, Delivered, No scans after 5 days (My items: check the address, then **Address checked**), Gave up after 30 days.

PDFs are made on demand and never stored; the audit log keeps counts only.

## Signatures (D121)

**Where:** Board Mode → Association → **Signatures**. Board only. Feature: Electronic signatures (on by default).

1. **Send for signature**: a library PDF or an upload; signer lines by name (board members), office (today's holder), all board members or a committee's members. Warnings (an empty office, one person in two slots, no login) show before sending; "Send anyway" goes on. Any order or sequential; due date, message, and "share the signed copy with owners".
2. **Signing**: only the login on that slot can open the signing page. The signer agrees to the consent text (ESIGN and PA UETA), types their full name as on file, confirms with a passkey or authenticator app, and checks the fingerprint. Or declines with a reason.
3. The board replaces a signer, resends (once an hour; automatic reminders every 3 days, at most 5), cancels with a reason, or sends a changed document as a new envelope (everyone signs again).
4. **Completion**: the original pages unchanged plus a certificate of completion, each page footed with the signing ID and fingerprint, **sealed** when the document seal certificate is set ([sysadmin-setup.md](sysadmin-setup.md#511-document-seal-certificate-d121)), filed next to the original. Each signature records the capacity signed in (for example "Treasurer, <association>", D142).
5. **Verify a signed document** (anyone signed in): says whether a copy is genuine, the unsigned original, or what differs.

**Standing acknowledgments**: library PDFs every newly seated board member is sent when the seat starts, due in 30 days (for example a conflict-of-interest disclosure).

## When you are the only board member (D177)

While only one person holds a board seat, that board member can complete **every board step alone**: their own home's matters (the register import fills in their own home; they can record their own ownership, account contacts and office), approvals that normally need a second board member, and changes that would wait for another board member to object. Each step needs a fresh passkey or authenticator check first; without it the page says "You are the only board member, so you can complete this alone: confirm it's you…". A banner on every page reminds you: "You are the only board member: you can complete every board step alone; each is recorded and shown to the next board member."

Every step done alone is recorded (date, area, action and lot number) and audited, and pages say "approved alone (sole board member)". A board seat for yourself is still refused (seats come from elections and appointments), as are staff roles. Owners keep every vote, the manager still never decides, and setup mode's rule against real money still applies while setup mode is on.

The rule does not apply for 90 days to a board member who ended another board member's seat themselves (a resignation does not count). It ends by itself as soon as a second board member is seated: the new member then sees **Done alone by the sole board member** on My items, reads the list on **Settings → Sole board member** and presses **I have read the list**.

## Approval rules (D181)

**Where:** Settings → Approval rules (a sysadmin opens the same page from Server).

Every action that needs more than one person or a waiting period is listed by area, with what it guards against. For each you see today's value, whether it is the security level's preset or the board's own, "differs from Medium" (or your level), and a warning when it is looser than the preset or than the rule that applied before.

- **Who approves:** one board member (the one who started it may finish it), one board member who did not start it, or two board members. For money, a second setting applies at or above an amount.
- **Wait or notice:** hours during which any board member may cancel, or a wait before the step (moving a pinned account, a new sign-in method, the lock after a recovery).
- **Fallbacks:** in initial setup mode, as the sole board member, or "the one who started it may finish it after N days" (off unless you set it).
- **Fresh check:** whether a fresh passkey or app check is asked, and for how long it lasts.

**Making a rule stricter** takes effect at once. **Making one looser** is proposed: by default a different board member agrees (both with a fresh check), then 7 days' notice during which any board member may cancel it ("Loosen an approval rule" is itself a rule). A sysadmin may propose a looser rule; a board member must agree. **Apply a preset** sets every rule to High, Medium or Low the same way.

The one rule that cannot change: nobody approves their own matter, payment or reset (the sole board member excepted).

## People, seats and roles

**Where:** Board Mode → Association → **People** and **Homes and owners**. Board only.

**People** lists each person with their **homes** (owned, "Household member", "Contact (view only)", "Tenant", "Former owner") and a chip for every role held today: Owner in a quiet gray, board, committee and staff roles in the board purple. A **role filter** with counts (All, Other roles, Owners, Board, Committees, Managers and staff, Household members, contacts and tenants, Former owners) works together with the search. A person's page shows the same homes and roles at the top.

- **Board seats** (declarant appointed or owner elected, with dates) and **offices** (president, vice president, treasurer, secretary; offices grant nothing extra). A seat needs a second board member except the one-time start-up exemption and certified election winners (D66). A board member selling their home resigns first.
- **Roles**: ARC reviewer (records who appointed them), auditor, manager, sysadmin (two board members to grant, one to revoke, D4).
- **Email on record** (a person's page, the "Email on record" box; owner 2026-12-07): for someone who has **not signed up**, a board member adds or corrects the email their invitation goes to. It must be a valid address that nobody else in the portal has (another person, their other emails, or a login). Saving asks you to confirm it's you with your passkey or app, as changing someone's mailing address does. Changing it stops any invitation already emailed to the old address from working; send a new one. Once they have signed up the box only shows the email: it is theirs to change on their own profile, so the board can never redirect a sign-in. Your own record and a household member's are for another board member. The Invitations page's "No email on record" badge opens this box.
- **Import homes and owners** (Homes and owners): joint owners are one row each (a shared email goes to the first listed; "Lane"/"Ln" differences are fine; a repeated row is skipped); a home with no owner yet is one row with just the lot and address (the address may wait while it is built). Besides the template, **Download the current register** (Excel or CSV) gives what the portal holds now, to edit and upload again (unedited, it changes nothing). On the check page, every difference from the portal is a conflict with both values side by side, starting at **Keep the portal's (recommended)**; **Use the file's** is offered for a home's address, a not-yet-signed-up owner's email, a phone, the mailing address and an allowed ownership type, and goes through the same steps as its own page (your passkey or app for contact details). Owners are never changed by an import: a sale is a transfer on the home's page.
- **Import home neighbors** (D176; Settings → Home neighbors, or the Setup guide's Architectural review step): each home's left and right neighbors and other affected homes from the development plan, as lot numbers in a spreadsheet (template, or **Download the current neighbors** to edit and upload again). The same steps as Import homes and owners: upload, check (problems by row; homes to set, neighbors to add, unchanged; conflicts with **Keep the portal's (recommended)** or **Use the file's**), Import, done. Requests already started keep their neighbors. See [arc.md](arc.md).
- **Homes without owners** (D175, owner 2026-12-07): a home on the register with no current owner (still being built, or loaded from an address-only register) shows as "Lot 41 (no address yet)" until it has an address. It is charged nothing (no monthly charge, special assessment installment or late fee) until an owner is recorded; charges then start with the first month that begins on or after the owner's start date, and earlier months are not charged automatically (the home's page says so and links to Charge back a cost for anything owed). When it gets its **first owner** (a new build, or a home with no owner given one by import or on the person page), the month the ownership starts is charged by day ("Prorated: 11 of 30 days") while **Prorate a new home's first month** is on (default; Setup guide, The monthly charge; changing it emails the board); later months are whole, special assessments are never prorated, and a sale between owners is always whole months (the title company prorates at closing). If that first month is already past, nothing is back-charged: the home's page says what the prorated charge would have been. It does not count for quorum or turnout: meeting and vote pages say "N homes without owners are not counted". A letter is never printed for a home with no address whose owner has no mailing address. The board should confirm both rules against the Declaration and Bylaws.
- **Account contacts**: authorized, view-only or tenant, added by the board or manager.
- **Owner requests to change an account** (add a contact or owner, remove an owner, change the ownership type): approved by a board member other than the requester; deed changes need the deed date and the recorded deed (D41).
- **Ownership transfers** (a sale): on the home's page in Homes and owners. When the Declaration sets a **capital contribution** (wizard: Meetings, voting, records and resale → Resale: a fixed amount or months of the monthly charge, the fund, reserve by default, and the transfers the board may exempt), the transfer form asks how the buyer pays it: **charged to the buyer's new account**, **collected at closing** by the title company (its check number, never a bank account number) or **exempt** (the kind of transfer from the Declaration's list and a reason). An exemption charges nothing until a board member other than the one who recorded the transfer approves it on the contribution's page (My items: "Capital contribution exemption"); declining charges the buyer. Nobody decides on their own sale, as buyer or seller. The resale certificate states the contribution due. When the seller's old account is left with a credit, the home's page says "Seller has $X credit — Refund it", which opens the owner refund (Disbursements).
- **Committees** (D114): About the community → Board and committees → a committee; members are homeowners or board members.
- **Sign-in methods** (owner 2026-12-07): People has a **Sign-in methods** column showing how each person proves it is them at sign-in: **Passkey** (or "2 passkeys"), **Authenticator app**, **Text message** (a homeowner who chose phone codes, D164) or **None yet** (a login with nothing set up: follow up with them); "No login" for someone not signed up. On the Access review card, **Download sign-in methods (CSV)** gives the same for everyone with a login: name, roles, methods, how many passkeys and apps, text message yes/no, whether the login is active, and the date of the last sign-in. Only the kind of method is shown, never a phone number or a key. Each download is recorded in the audit log (how many rows, nothing else). Board only: the manager and the sysadmin do not see it. While codes by phone or **Encourage stronger sign-in** is on, the card also says how many people sign in with text-message codes only and, while the nudge is on, how many have added a passkey or authenticator app since it was switched on (counts only).
- **Encourage stronger sign-in** (owner 2026-12-07): Settings → Features (or the People and access step of the setup guide). One board member switches it on or off; it is recorded in the audit log. While on, homeowners who sign in with a text code only are asked, politely and without blocking anything, to add a passkey or authenticator app (they may hide the note for 30 days and may keep text codes as a backup). See [security.md](security.md#signing-in).

## Invitations: inviting the owners (0.55, renamed 0.69)

**Where:** Board Mode → Association → **Invitations** (or the link in the Setup guide, People and sign-in). Board only: the manager, auditor and sysadmin never see it, and an owner never sees anyone's status.

While the pre-launch mail hold is on (Communications, above), invitations to owners are held and never sent (they are sign-in messages): open mail to the community first, then invite.

- **Every home with its owners** and one status each: Not invited, Invited, Opened the invitation, Invitation expired, Email bounces, No email on record, Password set (no passkey or app yet), Signed up, Signed up with a backup sign-in set. The last action and its date are beside it (invitation queued or emailed, reminder, letter printed or mailed, opened, login created, email bounced). The headline reads "31 of 58 owners signed up"; filters narrow the list.
- **Send in batches.** Check owners, or use **Preview the next 10 (or 20) not yet invited**. The preview shows the email and who gets it; **Send** queues them. A **daily limit** (rule *Most invitation emails sent in one day*, default 40, set in the Setup guide → People and sign-in) protects the association's email reputation: the rest wait for another day, and the page says how many are left today. Invite everyone and the reminders count toward the same limit.

- **Every home with its owners** and one status each: Not invited, Invited, Opened the invitation, Invitation expired, Email bounces, No email on record (a link to the person's Email on record box), Password set (no passkey or app yet), Signed up, Signed up with a backup sign-in set. The last action and its date are beside it (invitation queued or emailed, reminder, letter printed or mailed, opened, login created, email bounced). The headline reads "31 of 58 owners signed up"; filters narrow the list.
- **Send in batches.** Check owners, or use **Preview the next 10 (or 20) not yet invited**. The preview shows the email and who gets it; **Send** queues them. A **daily limit** (rule *Most invitation emails sent in one day*, default 40, set in the Setup guide → People and access) protects the association's email reputation: the rest wait for another day, and the page says how many are left today. Invite everyone and the reminders count toward the same limit.
- **Remind those who haven't signed up** (one click): a shorter, gentler email with a new link, only to owners whose invitation is at least *invitations.reminder_days* old (default 7), who haven't signed up and whose address doesn't bounce. Their old link stops working.
- **Printed letters** (optional feature *Printed invitation letters*, off by default): for owners with no email on record or whose email bounces. **Print letters for the chosen owners** makes one PDF on the letterhead with a one-time 16-character sign-up code and a QR code; it is never stored, and printing again replaces the earlier code. The code works once, for *invitations.letter_days* (default 30). After posting them, **Record as mailed**. The owner types the code at the sign-up code page (or scans the QR), confirms an email address of their own with a 6-digit number we email them (a check of the address, never a second factor), chooses a password and adds a passkey or app.
- **My items** shows "Invitations: 12 owners haven't signed up after 14 days" (rule *invitations.board_nudge_days*), and the board gets the same line by email on Mondays (in the digest for members who chose one). Counts only, never names.

## Owner requests, violations and tasks

- **Owner requests**: Board Mode → Association → **Owner questions and problems** → the **Questions and problems** tab (board and manager; one count for both tabs, D144). Stages Submitted → In progress → Closed; first-response targets per kind (wizard: Owner requests). A request can become a work order.
- **Violations**: Association → **Violations**. Reported → Notice sent → Owner responded → Hearing → Decided (cured or upheld) → Closed. The manager records; **only the board decides** ("Mark cured" too). Rules: `violation.cure_days`, `violation.hearing_notice_days`.
- **Tasks and deadlines**: Association → **Tasks and deadlines**, with Recurring deadlines (filing and renewal reminders).
- **Resale certificates**: Finance overview → Resale certificates (board and manager): Requested → Being prepared → Issued.

### Sending paper mail through PostGrid (optional)

With **Features → Print and mail service** on and PostGrid's key on Keys and connections (a sysadmin enters it; another board member approves), a prepared mailing's page shows **Send through PostGrid**: PostGrid prints each letter, adds its own address page and USPS barcode, and mails it, usually the next business day. Choose the expense line for PostGrid's invoice (Postage and printing), check the certified return receipt for certified notices, and confirm the estimate. The mailing is then marked mailed, its letters' status shows on the page (read a few times a day), and PostGrid's invoice for the estimated cost waits for approval like any invoice; check it against PostGrid's monthly bill. With a **test key**, nothing is mailed, nothing is billed and the mailing is closed as not sent. A letter USPS returns appears on My items until you mark the address checked. Prices: Community settings → Print and mail service.

### Choosing the print-and-mail service

**Paper mail → Print and mail service** compares printing it yourself, PostGrid, DocuPost and Click2Mail: what each can do, how each kind of mailing's cost reaches the books, and the pros and cons. The board chooses; the manager and the auditor can read the page. With **DocuPost**, a mailing's page first asks for **Get DocuPost's price**: DocuPost quotes the exact price and the expected delivery, and **Send through DocuPost** sends it only at that price and only if the DocuPost balance covers it. When DocuPost has accepted every letter the mailing is marked, the cost DocuPost actually charged is entered as its invoice for approval, and a collection notice's cost goes on the owner's account where the board's rule allows. A letter DocuPost did not send, and a low DocuPost balance, show on My items. Sandbox Mode is switched in DocuPost itself: those letters are never mailed or billed. **Click2Mail** works like PostGrid: the cost is estimated from the price table (enter your Click2Mail prices there) and entered as Click2Mail's invoice for approval, to be checked against Click2Mail's statement. Its login is for Click2Mail's staging site (which mails nothing) until a sysadmin chooses production on Keys and connections and a second board member approves.

**Welcome letter and board offices** (0.56). Finance → Letters and certificates → **Welcome letter**: write the letter once with placeholders such as {owner_names}, {home}, {dues} and {portal_address}; each save keeps the earlier version, and **Preview as PDF** shows a sample. Printed invitations print it with the sign-up code box below, and for an owner of record the emailed invitation *is* the letter, with a **Create your Account** button where {signup} goes (or before the last paragraph if your wording has no {signup}); household members and tenants get the **Welcome letter for household members** (its own section on the same page, no dues or paying), and people with no home get a short invitation instead. Every invitation ends with a "Not sure this email is real?" line. The email names the owner, their home and the dues, so check the address on their record first. To email it to new owners after a sale, switch on **Email the welcome letter to a new owner who already has a login** (Notices) in Community settings (off by default). Record what the Bylaws say each office does a sentence or two with the article, under **Board offices** on the Setup guide's **Records, resale and board offices** step or in Community settings (with the citation); Who can do what shows it and links board members to that step. Offices add no powers. On a test system, **View as this person** also shows the requests that person filed.

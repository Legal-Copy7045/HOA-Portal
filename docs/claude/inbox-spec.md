<!-- Approved by the owner on 2026-12-03; exported from the design doc. Built in 0.70.0. -->

# Email inbox: design spec (0.70.0)
 · 

## Summary
The portal connects to one email inbox the association already has. It pulls in what arrives there, so every email conversation with an owner is kept in the portal. The portal keeps sending its own emails exactly as today.
What it does:

- **Replies land on their thread.** When someone replies to a portal email about a request, an architectural request, a notice or a work order, the reply is added to that item's thread, marked "by email".

- **The board answers from the portal.** The homeowner sees the answer as coming from "the board", or from the management company's name if one is set. On the board side, each message shows who actually wrote it.

- **Everything else goes to an Inbox.** The board and the manager sort it there: attach it to an item, turn it into a new item (a request, an architectural request and so on), or file it.

- **Each person's page shows their history.** That is every email to and from them, matched by the addresses the portal knows for them.
What it deliberately does not do:

- An email can never approve, vote, withdraw, pay, or change anyone's details. It can only add words to a conversation. Those actions stay behind sign-in with a second factor.

- No phone numbers.

- Paper notices stay for owners who chose post.

- The portal never replies to an inbound email automatically.

- It does not read anyone's personal mailbox, only the association's one inbox.

## Your decisions this is built on
This spec follows your Dec 3 answers. Nothing here changes them.

| Question
 | Your answer
 | 
| Which mailbox
 | Any IMAP mailbox (not tied to one provider)
 | 
| Name homeowners see on board replies
 | The management company's name when one is set in setup, otherwise "the board"
 | 
| Same in email and in the portal
 | Yes, the same name everywhere
 | 
| Who works the Inbox
 | Board and manager
 | 
| The portal's own outgoing email
 | Keep it; nothing is turned off
 | 
| Who wrote a reply
 | Tagged on the thread, visible to the board side only
 | 
| Turn an email into something
 | Yes (an ARC request, for example)
 | 
| History per person
 | Every email from an address the portal knows for that person
 | 
| Phone numbers
 | None anywhere
 | 
| Legal notices
 | Paper by post stays for owners who chose it
 | 
| Directory
 | Keeps contact details
 | 
## How it works
Every 2 minutes the background worker signs in to the inbox over an encrypted connection (IMAP over TLS, port 993). This is the same way the portal already reads its bounce mailbox. Each new message is read once, then moved to a folder named *Portal imported*. Nothing is ever deleted from the mailbox.
**Reply addresses.** Each portal email about a thread carries a reply address unique to that person and that thread, such as `board+r7k2m9x4q8wz@oakcreekhoa.com`. The code in it is random, 12 characters long, and means nothing without the portal's own list of codes. A reply to an older email without a code is matched by the email's message ID instead, which the portal already records for every email it sends.
**Matching.** An incoming email goes on a thread only when all three of these are true:

- Its reply code (or message ID) points to a thread.

- The sender is an address the portal knows for the person that code was issued to.

- The receiving mail server confirms the message really came from that address's domain (SPF, DKIM and DMARC, read from the mailbox's own authentication header).
If any of the three fails, the email goes to the Inbox for a person to look at. It is never dropped.
An email lands on a thread only after it passes every check; at any "no" it waits in the Inbox for a person, and nothing is dropped.
**What is kept.** The portal keeps:

- the text, as plain text, with the quoted earlier message and signature cut off where they can be found;

- the sender's name and address;

- the time;

- the attachments, after scanning.
The portal drops:

- the HTML (formatting);

- remote images, which are never fetched, so no tracking pixel ever fires;

- links as clickable links: they are shown as plain text.
The full original message is kept, unshown, for the period set in Community settings (default 24 months). A board member can also purge every original older than a chosen number of months. What the portal shows is never purged.
**Who the person is.** An address matches a person when it is the email on their login or their contact record. When two people share an address (co-owners often do), the email shows both and the board picks which one.

## What people see

| Who
 | Where
 | What they see
 | 
| Homeowner
 | Their request, ARC request or notice
 | Board messages signed "The board", or the management company's name. Their own emailed replies are marked "sent by email". No board member's name.
 | 
| Homeowner
 | Email from the portal
 | Same as today: the item and a link, never the message text. A board reply sends "The board has replied to your request" with a button to the reply, where they answer. Replying to the email still works and is added to the request.
 | 
| Board, manager
 | The same thread
 | Every message, with a small tag: "Sent as the board · written by Jane Doe". Emailed replies show the sender's address and an "Email checked" or "Email not checked" mark. Internal notes as today.
 | 
| Board, manager
 | **Inbox** (new page in the Communications group)
 | Every email that did not land on a thread, newest first. Each row shows the sender, the person it matched (if any), the subject, the first line, any attachments and a "Not checked" mark when the sender could not be confirmed.
 | 
| Board, manager
 | A person's page, new **Communication** tab
 | Everything to and from that person, newest first: emails in, portal emails out (subject and date only, as today), thread messages and paper letters, each linking to its item.
 | 
| Auditor
 | Inbox and Communication tab
 | Read-only.
 | 
| Sysadmin
 | Keys and connections
 | The inbox connection's status only, never the mail.
 | **Working the Inbox.** Each email has four actions:

- **Add to an item.** Pick the request, ARC request, notice or work order, and the email becomes a message on its thread.

- **Make it a new item.** A request, an architectural request, a records request or a topic for the board. The form opens filled in from the email, the attachments come along, and nothing is saved until a person presses Save.

- **Link to a person.** For an address the portal did not know. It can also be saved as that person's address. Owner, Dec 4 (0.71.0): one board member or the manager saves it with a fresh check, never for their own household; the person is told at their existing addresses and the board is told, because a saved address lets future emails land on threads.

- **File it.** It stays searchable and on the person's history; it is never deleted.
Every action records who did it.
**Topic addresses (owner idea, Dec 3).** Because the mailbox has a catch-all, the association can publish addresses by topic without setting up anything at Hostinger. The board keeps the list in Community settings, and each address points to a kind of item:

| Address
 | Tagged as
 | Who sees it first
 | 
| `arc@`
 | Home change request (ARC)
 | ARC reviewers and the board
 | 
| `finance@`
 | Account or payment question
 | The board and the manager
 | 
| `records@`
 | Records request
 | The board and the manager
 | 
| `board@`
 | General
 | The board and the manager
 | How it behaves:

- **A tag, not a decision.** Mail to `arc@` lands in the Inbox tagged "Home change request", in that topic's tab. "Make it a new item" opens the ARC form already chosen and filled in from the email. Nothing is created until a person presses Save. The ARC clock still waits for "Received complete" (your answer to question 3).

- **Faking is harmless.** Anyone can write to any address, so the tag only decides where the email waits. It never gives anyone a power.

- **Replies keep their tag.** A reply to a `board+code@` email goes to its thread as before. A new email to a topic address is a new conversation.

- **Everything else goes to "Other email"** (owner, Dec 3). This covers mail to an address that is not on the list (spam, typos such as `acr@`, newsletters) and new mail from senders the portal does not know. It lands in an "Other email" tab, not mixed in with real work. Each email there has the usual actions plus two more: - **Block sender.** Mail from that address is never shown again: it stays in the mailbox and is not imported. The block list sits in Community settings, where any blocked address can be unblocked. You can also block a whole domain, such as `@spam.example`. An address that belongs to a known owner, contact or vendor cannot be blocked here, so nobody is cut off from the board without anyone noticing. - **Delete.** The email is removed from the portal and moved to the mailbox's Trash, which the provider empties. Only junk can be deleted: mail in "Other email", and (owner, Dec 4, 0.71.0) bulk or marketing mail, automatic replies and bounces the portal filed automatically, shown in Filed as "Bulk or marketing (filed automatically)", where Block sender and "Block and delete" are offered too. Mail that became part of an item, or came to a topic address from a known person, is a record: it can be filed but not deleted (the purge by age in question 4 still applies to stored originals). The audit log records each delete and block by who did it, when and how many, with the address as a keyed hash only.

- **The list is checked.** The connection test sends one email to each topic address and confirms it arrives. If the catch-all is ever turned off, the health check names the addresses that stopped working.

- **Owners are told.** The topic addresses appear on the owner help page, in the welcome letter and in My requests ("or email arc@…").
**ARC reviewers (owner, Dec 3): yes.** ARC reviewers who are not on the board see the `arc@` tab only, to read and sort, the same as they see ARC requests today. They do not see the other tabs, "Other email" or the block list.
**Writing as the board.** The reply box on a thread says "Your reply goes to the owner as *The board*" (or the company's name). The writer's own name is stored with the message and shown only on the board side. This applies to every staff reply, whether or not email is involved, so the homeowner always sees one voice.
**The manager** can sort the Inbox, add emails to items and make new items, just as they can enter a request on an owner's behalf today. They decide nothing: making an ARC request from an email does not start its decision clock (question 3).

## Security and privacy
Email is easy to fake, so an email is treated as words from someone who says who they are, never as proof of who they are.

| Risk
 | What the design does
 | 
| Someone fakes an owner's address
 | An email only adds words to a conversation. It can never approve, vote, withdraw, pay, sign, or change contact details. A sender the mail server could not confirm goes to the Inbox, marked "Not checked".
 | 
| A reply code is guessed or a reply is forwarded
 | Codes are random and 12 characters long. A code only works with the address it was issued to, so a forwarded reply from someone else goes to the Inbox.
 | 
| Harmful attachments
 | The same rules as uploads today: allowed types only, 15 MB per email, scanned by ClamAV before anyone can open them, stored privately and opened only after an access check. A file that fails the scan is held in quarantine and never shown.
 | 
| Harmful content in the email
 | HTML is removed and plain text kept. Links are shown as text, not clickable. Images are never loaded from the sender's servers.
 | 
| Mail loops and floods
 | Auto-replies, out-of-office messages and bounces are recognized and filed without a thread message. At most 20 emails an hour from one sender reach threads; the rest wait in the Inbox. The portal never answers an email automatically.
 | 
| Someone sees mail they should not
 | The Inbox is for the board, the manager and (read-only) the auditor. An owner sees only messages on their own items. Internal notes never go out by email. The person a board member wrote for never sees that board member's name.
 | 
| The mailbox password
 | Entered only on Keys and connections, encrypted, write-only, tested before it is saved. Changing it follows the email-key rule already in place: a second board member at High, and a 24-hour notice any board member can refuse at Medium and Low.
 | 
| Records
 | Every email that is part of an item, or came to a topic address from a known person, is an append-only record, and so is every Inbox action: never edited or deleted, and a correction is a new record. Only junk in "Other email" can be deleted; the delete itself is recorded. Logs carry no addresses (only a keyed hash, as with outgoing mail today).
 | 
| A board member writing to an owner from their own mailbox
 | Not captured unless it is copied to the association's inbox. If it is, it shows in the Inbox as sent by that board member, to be added to the right item.
 | 
## Setup and settings
The inbox is off until it is connected, and the portal works exactly as today without it.

| Setting
 | Where
 | Who changes it
 | 
| Inbox connection: server, port (993), user name, password, folder to read
 | Keys and connections, new "Association inbox" card
 | Sysadmin, with a fresh second-factor check. Tested before saving; the email-key rule for second approval and notice applies.
 | 
| Reply address, e.g. `board@oakcreekhoa.com` (codes are added after a `+`)
 | Same card
 | Same
 | 
| Management company name, e.g. "Brightside Community Management" (blank = "the board")
 | Community settings, Management
 | Board member
 | 
| Turn the inbox on or off
 | Settings → Features, "Association inbox"
 | Board member
 | **Setup wizard.** It gets one new step in the "Optional, later" part (your decision 8). The step connects the inbox, sets the management company name and explains what owners will see.
**Health.** The system status page and the sysadmin's dashboard get an "Association inbox" check. It turns red after 30 minutes without a successful read, with the one fix that fits: test the connection again, or re-enter the password. While the inbox is down, the portal's outgoing email keeps working. Replies wait safely in the mailbox until it is back.
**What the mailbox needs.** Any provider that offers IMAP, which includes Hostinger. For the reply codes, it also needs either plus addressing (`board+code@`) or a reply subdomain (see below).

## Mail provider: Hostinger or Cloudflare
Recommendation: **keep the mailbox at Hostinger.** Add Cloudflare only for replies, and only if Hostinger fails the plus-address test.

- **Cloudflare Email Routing is not a mailbox.** It receives mail for your domain and forwards it, or hands it to a small program (an Email Worker). It holds nothing and has no IMAP, so it cannot replace the board's mailbox. It does support plus addressing (since July 2025) and subdomains.

- **Moving the domain's mail to Cloudflare would mean** every address forwards to some other real mailbox (for example, Gmail). The board loses one shared, provider-held mailbox and depends on two services instead of one. That gains nothing for the inbox.

- **Step 1, the test: ****passed (Dec 3).** `board+test@` reached the Hostinger mailbox, so the design works as written with no change.

- **Step 2, ****not needed now:** a reply subdomain on Cloudflare, such as `reply.oakcreekhoa.com`, with a catch-all forwarding into the Hostinger mailbox. Keep it as the fallback if plus addressing ever stops working. It is a Cloudflare change, so it needs your go.

- **Later, optional:** a Cloudflare Email Worker could hand each reply to the portal the moment it arrives, instead of every 2 minutes. That needs a signed delivery endpoint on the portal. It is not needed for 0.70.0.
Cloudflare's sending product (Email Service, in beta on the paid Workers plan) is not needed: the portal's outgoing mail stays on SMTP2Go.

## Edge cases

| Situation
 | What happens
 | 
| A reply to an item that is closed or resolved
 | Added to the thread with "Reply after the item closed". The item shows again in the board's My items. It does not reopen by itself.
 | 
| A former owner replies about their old home
 | Goes to the Inbox. Former owners are read-only, so nothing lands on the thread.
 | 
| A view-only contact or a tenant replies
 | Goes to the Inbox, because they cannot post on that thread in the portal either.
 | 
| The same email arrives twice
 | Recognized by its message ID and kept once.
 | 
| A reply to a ballot, vote reminder or neighbor-acknowledgement email
 | Goes to the Inbox, marked "Replies cannot vote or answer". The note in those emails already says to use the link.
 | 
| An email with no text, only attachments
 | Kept, with "(attachments only)".
 | 
| An attachment fails the scan
 | The email is kept; the file is held in quarantine and shown as "Blocked: failed the safety scan". A HEIC photo is scanned, then kept as a JPEG (D-HEIC); one that can't be read, or that the scanner gave no answer for, is not kept and the email says which.
 | 
| The inbox password expires or is changed at the provider
 | The health check turns red; the board is told once a day until it is fixed. No mail is lost.
 | 
| An encrypted or signed email (S/MIME, PGP)
 | Kept and shown as "Encrypted: open in your mail program". The portal does not hold keys.
 | 
| A spam or newsletter
 | It is not from a known person, so it goes to the Inbox. "File it" clears it. Mail the provider marks as spam is not read.
 | 
| Two people share one address
 | Shown with both names. On a thread, the reply code already says which person it was issued to.
 | 
| A board member replies by email to a portal email sent to them
 | Treated like any other reply: words on the thread under their own name, internal when the email was about an internal message. Nothing more.
 | 
## Your answers (Dec 3)
These answers change the build as follows.

- **Board replies in the email: no text, a link instead.** The 0.60.0 privacy rule stays as it is. When the board replies, the owner gets an email saying "The board has replied to your request" with a button that opens the reply in the portal, where they can answer it. Replying to the email still works and lands on the thread, but the email steers people to the portal.

- **Plus addressing: ****works (tested Dec 3).** Mail to `board+test@` reached the Hostinger mailbox, so reply codes use `board+code@` and Cloudflare is not needed. The mailbox seems to have a catch-all, which may be why it arrived. Either way the reply address lands in the right mailbox. The portal reads only mail addressed to the reply address (`board@` or `board+code@`). Mail to any other address caught by the catch-all is left in the mailbox and never imported. The connection test sends a real email to a fresh `board+code@` and checks it comes back. That way, if the catch-all is ever turned off and plus addressing stops working, the health check turns red.

- **ARC clock: as recommended.** It starts when a board member or ARC reviewer marks the request "Received complete". The manager can make the request but cannot start the clock.

- **Keeping originals: a setting, plus a purge button.** Community settings get "Keep full original emails for", from 6 to 84 months, default 24. A board member can also "Purge originals older than X months". It needs a fresh second-factor check (and a second board member at the High security level), it is audited with the count and date range, and it never touches what the portal shows: the text, attachments and actions on threads stay.

- **"Not checked" mail: held, then addable.** A "Not checked" email from a known address waits in the Inbox. Whoever works the Inbox can press "Confirm and add to the thread". The message then shows on the thread as "Sender not confirmed by the mail server · added by Jane Doe".

## Build plan, tests and estimate
Three builders in parallel once you have answered the questions, then one release, 0.70.0, about Dec 7, after 0.68.0 and 0.69.0.

| Part
 | What it builds
 | Main tests
 | 
| 1. Receiving
 | The inbox connection and its test, reading every 2 minutes, reply codes, the three-part match, plain-text extraction, quote and signature trimming, attachment scanning, the append-only email record, the health check
 | A faked sender never lands on a thread. A forwarded reply goes to the Inbox. A code from another thread is refused. Duplicates are kept once. Auto-replies are filed. HTML, remote images and links are made harmless. A bad attachment is quarantined. Nothing is deleted from the mailbox.
 | 
| 2. Replies on threads
 | Reply addresses on thread emails, the "the board has replied" email with a link to the reply, "The board" or the company name everywhere, the author tag for the board side, "Confirm and add to the thread" for held mail
 | An owner never sees a board member's name, on any page or in any email. Internal notes never go out. Another owner's thread code is refused. View-only, tenant and former owner replies are held.
 | 
| 3. Inbox and history
 | The Inbox page and its four actions, making a new item from an email, the person's Communication tab, the setup wizard step, the settings
 | Only the board, the manager and (read-only) the auditor can open the Inbox. An owner gets 404 on it. A new item is saved only on Save. Saving an address needs a fresh check, never one's own household, and tells the person and the board. The ARC clock waits for "Received complete". Every action is audited. Pages are in the URL matrix.
 | The release also gets:

- the usual security review (three reviewers), with an extra attack pass on spoofing and reply codes;

- manual checks with a real test mailbox on the test site, using fictional senders;

- new entries in the email inventory, the regression catalogue and the manual check list.
**What you would do after release:**

- Create or choose the association inbox.

- Enter its details on Keys and connections.

- Set the management company name, if there is one.

- Turn the feature on.
Until then nothing changes for anyone.

## As built (0.70.0)

The design above was built as described, with these points where the built inbox is more exact or differs. The shared contract (models, states, holds, policy names, service functions, audit events) is `docs/claude/inbox.md`; the pages are in `docs/claude/ui-navigation.md`.

- **Menu and page names.** The page is "Inbox" in the Association section, after the owner questions page, behind the feature `inbox` (default off) and the "Association inbox" card on Keys and connections. Tabs: one per active topic address, Held replies, Other email, Filed. ARC reviewers who are not board, manager or auditor see the ARC tab only; the auditor reads, with no forms.
- **Saving an address and purging.** "Also save the address" (owner, Dec 4, 0.71.0, D-INBOX-ADDRESS): one board member or the manager saves it at once (a fresh check only while its approval rule asks, D-SIMPLER), never for their own household; the person is emailed at their existing addresses with the new one partly masked, the board is told, and emails from it on a thread show "Address added by <name> on <date>" for 30 days. "Purge originals" goes through `core.delayed` (`inbox_purge`): a second board member with a fresh check at the High security level; in initial setup mode one board member with a fresh check completes them (D112), never on their own matter. The proposer never approves. A purge waiting for a second board member is in their My items and lapses after 7 days.
- **Staff replying by email.** A board member, manager or reviewer who answers a thread email posts an internal note; the portal never sends words to the owner side from an email alone.
- **Board voice.** Owners see "The board" (or the management company's name from Community settings) on every page and email, never a board member's name; board replies reach owners as an email with a button, not the text (0.60.0 rule kept).
- **New item from an email.** "Make it a new item" opens the matching form prefilled and saves only on Save, in the writer's name: only for a person the email is matched to (never linked by hand) when it is checked or from an address already theirs; otherwise, after the same confirmation as "Confirm and add", it is filed by staff and marked so (security review, 0.70.0). An ARC request made this way is submitted without starting the clock; only a board member or ARC reviewer marks it received complete.
- **Authentication results** are trusted only from the topmost Authentication-Results header (wherever it sits among `Received` lines) and only with the receiving provider's authserv-id (`INBOX_AUTHSERV_ID`; blank means Gmail's `mx.google.com` for `imap.gmail.com`, Microsoft 365's own form with Exchange Online's stamps for `outlook.office365.com`, else the IMAP server's domain). A topmost header that is not the provider's makes the email not checked; a lower one never counts. A header below `Received` lines counts only for a provider shown to stamp every message (Gmail, Microsoft 365, or the connection-test email came back with its header); otherwise only one above the first `Received` line. The email page says why in plain words ("Your mail provider's check was not found", "The check was not from your mail provider", "The sender's domain failed its check").
- **Settings.** Community settings, "Association inbox": management company name, keeping period (6 to 84 months, default 24), topic addresses (switched off, never removed), block list with Unblock, purge. The Community setup wizard has the optional step "Association inbox (optional, later)". Owners see the topic addresses on Help, on My requests and in the welcome letter.
- **ARC paper forms (0.71.0):** a scanned paper ARC form whose printed reference (subject, text or QR code) matches is filed on its request as "Paper form received, check it" for a reviewer to confirm; a blank paper application waits in the Inbox marked with its reference (D-ARC-PAPER, `docs/claude/governance.md`).

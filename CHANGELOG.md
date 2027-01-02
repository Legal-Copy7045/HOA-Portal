# Changelog

All notable changes to the portal, newest first. The version is in `VERSION`
and shows on System administration. Versions follow MAJOR.MINOR.PATCH: a new
feature or a change people notice raises MINOR, fixes alone raise PATCH, and
1.0.0 is the go-live with real owners. Every merge to `main` bumps the version
and adds an entry here.

Each entry opens with a short summary, then any `Action needed:` steps,
then the changes grouped under these headings, in this order and only where
they apply: Added, Changed, Removed, Fixed, Security, Maintenance. The format
is described in `docs/claude/development.md` (Release notes).

## 0.245.0 — 2027-01-02

Text the portal's helper and the answer is in the text itself: your balance, last payment, home, violations and requests, and the community's budget, decisions, events and news. A text never answers about another home, whoever asks.

### Added

- Answers by text hold the information instead of a link: balance, next and last payment (date and amount), home details, violation notices, architectural requests and questions to the board, and the community's budget, funds, board decisions, open votes, meetings, events, news and residents' vendor ratings. Statements and how you pay stay behind a link to sign in.
- Board members get the same by text, as every owner sees it. Items only for the board or a committee, and executive sessions, are never texted.
- What people asked marks the questions that came by text, can show only those, and shows the board the reply each one got. It still doesn't say who asked.
- Urgent texts and the Twilio page under Keys and connections show whether texting the helper is ready, what is missing, and what became of the last ten texts and why, without who wrote or what.
- A sysadmin can change the phone on a tester's line.

### Changed

- Add as tester on a person's page takes the cell phone on their record when they haven't confirmed one for texts, and says which number it used.
- The texting terms and the privacy policy say that the texts the portal sends never hold amounts, and that an answer to your own question may.

### Fixed

- On a test system, the Test phone set on the Testers page is used for ordinary texts too. Before, a text to the helper got no answer there and nothing said why.

### Security

- A text that names another lot, address or owner is refused, for every role, in words that don't tell whether there is such a home. Each answer names the home it is about, and whatever it comes from, words that name another home stay in the portal.
- A phone confirmed by people of different homes gets no account details by text, only a link to sign in.

## 0.243.1 — 2027-01-02

Backups reach the off-site storage also when the portal's background worker is using most of its memory. Nothing needs to be done after installing.

### Fixed

- The steps that use the off-site storage (sending a backup, listing and removing old ones, the lock check, fetching one for a restore or a recovery test) no longer share the background worker's memory. Together they could pass its limit; the server then stopped the worker, and the backup's off-site copy failed even for a very small file.
- The list of off-site backups, read every 15 minutes, can no longer stop the background worker in the same way.
- A file that doesn't reach the off-site storage is sent once more after 20 seconds before the backup is reported as failed.
- A nightly backup or one you start yourself that can't find out whether off-site storage is set up is reported as failed, no longer as a backup without off-site storage. The backup made before an update or a restore warns and goes on, because the copy on the server is enough there.

## 0.243.0 — 2027-01-01

The portal can tell its provider's control portal once a day which version it runs, how many homes the community has and how much was used. It is off until a sysadmin connects it, and the control portal can change nothing here.

### Added

- Keys and connections has an entry named Provider's control portal. Once its address and the community's key are saved, the portal sends the version, the number of homes and the month's number of letters, helper answers and online payments every morning. Names, addresses, balances and messages are never sent.
- The entry's page shows when the last check-in went out. If the control portal can't be reached, the portal works as usual and tries again the next day.

### Fixed

- The signal to the outside monitor is given up after 20 seconds, so a slow answer can't keep the background worker waiting.

## 0.242.1 — 2027-01-01

The nightly look at every page and the checks before a release now clean up fully after themselves on the project's own computer. Nothing changes on the portal.

### Maintenance

- The jobs that look at every page, and the weekly security scan, remove the copies of Python they unpack, which had been filling the computer's disk.
- A check's throwaway database takes its storage with it when it is removed.

## 0.242.0 — 2027-01-01

A bank line no longer starts on a category nobody chose, and a dozen pages say more plainly what is so and what to do next.

### Changed

- A bank line waiting for a category starts on "Choose a category" instead of the first one in the list. When lines with the same words always went to one category before, the line says which.
- My items, Community settings and the setup guide give the same number of settings that need attention. The setup guide's page names the ones that are set elsewhere and links to them.
- Invoices is one of the tabs at the top of the finance pages.
- An approved expense claim's bill is numbered "Reimbursement claim #2" instead of "R-2". Bills already made keep their number.
- The line at the top of board pages says "Switch to Owner" or "Switch to My home", like the two buttons in the menu.
- The glossary names the pages for violation notices and for a property's documents the way the menu does.

### Fixed

- Saving a bank line or a coding rule without a category is refused with a clear message.
- "Set up the books" shows only to people who can do it. Others read that a board member sets up the books.
- A meeting notice's page lists its matters by their titles instead of the portal's internal codes.
- "Ask the board" shows only to people who can send a request. Former owners get the association's mailing address instead.
- On a phone, the sign-up table on Site use fits the screen, and the search button stands beside its box again.
- Helper insights says where it is in the line of links at its top.

## 0.241.0 — 2027-01-01

The checks before a release now run on the project's own computer instead of GitHub's, and finish sooner. On the portal, a board member can no longer reset the sign-in of someone in their own household.

### Fixed

- Installing with a key accepts only the kind of key the Portal update card can show, and a copy that is cut off leaves the working key in place.
- The Repair page points to the emergency sheet for running the installer again, where those steps now are.
- Installing from a copy of the code that is already in the portal's own folder also goes to the newest release.
- The made-up community for trying the portal can be loaded in the first days of January, and has homes behind on their assessments all year.

### Security

- A sign-in reset for someone in a board member's own household is started and approved by another board member. The only board member can still do it, and it is recorded as done alone.
- The emergency sign-in steps go ahead when the only board members left to help live with the person who is locked out.

### Maintenance

- Every check of a release, except the scans of the finished program and its packages, runs on the project's own computer, so a private copy of the code needs few of GitHub's included minutes. A release that changes the building blocks the portal is made with is still checked on GitHub's.
- The tests start about three minutes sooner, and rarely have to rebuild their database first.
- Pictures from the nightly check of every page are kept for one day.

## 0.240.0 — 2026-12-31

Each server fetches the portal's updates with a key of its own, so the portal's code can later be made private.

- Action needed: on each portal, open System administration, Updates. Within about 15 minutes of installing, the Portal update card shows a key. Follow the steps beside it to add the key on GitHub, then press Check now. Updates should then come from "This server's own key".
- Action needed: print the emergency sheet again from System administration, put it in the envelope and shred the old one. Setting up a new server has new steps and needs the GitHub login, which the sheet now always lists.

### Added

- Each server makes its own key for the portal's code and starts using it as soon as GitHub accepts it. Until then, updates come from the same address as before.
- The Portal update card says where updates come from, and shows the key and the steps to add it while GitHub doesn't know it.

### Changed

- A new server makes its key first and is installed with it. The install guide, the recovery steps and the emergency sheet describe this.
- Repairing a server from the emergency sheet uses the program already on it, so nothing has to be fetched first.

### Security

- Added without write access, as the steps say, the key can only read the portal's code. The private half never leaves the server, and GitHub's identity is checked against its published fingerprint.
- Once a server uses its key, whoever controls the association's web address can no longer choose what it installs. A key removed from GitHub, or a server that can't prove to be GitHub, stops updates with a clear message.

## 0.239.0 — 2026-12-31

People can text a question to the number the portal's texts come from, and the helper they picked answers. It is off until a board member turns it on.

- Action needed: when you want it, a board member turns on Text the helper under Settings, Features. Urgent text messages and the Help assistant must be on. Turn it on in one portal only when two share a Twilio number. Then text the number from a phone confirmed on My profile, and see that the helper answers within about a minute.

### Added

- Anyone who confirmed their cell number can text a question. Meetings, events, news, the guides and the governing documents are answered in the text, under the name of the helper that person picked.
- Texts from the portal end with "Reply for help from" and that helper's name.
- A question the helper can't answer becomes the person's own request in the board's Inbox, and the person is told so. When the board replies or closes it, a text with a link goes out between 9 AM and 8 PM.
- My profile shows the number to text. The texting terms, the privacy policy, the Help guides and the page about the helper describe it, and Urgent texts counts the answers sent this month.

### Security

- Balances, payments, requests and anything else about a person or home are never texted: the answer is a link to sign in. The board's own view of meetings and news is never texted either.
- Only a confirmed number gets answers. Any other number is told, once a month, how to confirm it. The portal reads the texts from Twilio itself, so no page is open to the internet for this.
- This feature keeps that a text came in and what became of it, never the number or the words, for 90 days, or longer while the question is still open.
- STOP, also in a sentence, ends all texts. Words that sound like an emergency are answered with "call 911" first.

## 0.238.0 — 2026-12-31

Activating an account and setting it up is shorter and clearer, and the Paying step can't be passed by mistake. Nothing needs to be done after installing.

### Changed

- While Microsoft Clarity is on, the pages it records while an account is activated and set up say "By using this portal you agree to the privacy policy", in small print with a link, instead of the longer notice. Clarity still records these pages, and the privacy policy says so.
- The sign-in photo shows behind every sign-in setup page, also the choice of a sign-in method and the recovery codes.
- The recovery codes page has two buttons, Download and Print, and two short sentences.
- The portal no longer says "You're all set!" while there is still something to do. After the sign-in steps it says "Your sign-in is ready", and the last setup page says "Almost done" until payments and how to reach the owner are chosen.
- On the Paying step of account setup, Continue is grayed out while there is a payment to set up; Set up on each option opens the secure payment page, and Skip for now asks first.
- While checks are accepted, the step says where to pay by check, with the check fee when one is set.

### Fixed

- A payment page that can't open keeps the owner on the step with the reason.
- The Paying step says when a bank account is still being verified, or that automatic payments are paused after a payment didn't go through.
- A practice run shows where the payment page opens, and no longer marks Paying as done when it was skipped.

### Security

- Setting up a payment or a phone number for texts is refused on the setup steps too while viewing as a demo persona.

## 0.237.0 — 2026-12-30

The portal keeps why its background worker stopped, how long each job took and what came of it, so that "why" has an answer later. Nothing needs to be done after installing.

### Added

- Scheduled jobs and restarts lists the latest runs: when each started, how long it took, how it ended and its result. A sysadmin also sees what the run logged and the kind of error. A job's own page lists its last runs.
- When the background worker starts again, the event timeline says why the last one ended: an update, a restart, the server going down, a job that hung, an error, or no word at all, which most often means it ran out of memory.
- The Claude connector reads both, so a board member can ask "how long did the bank feed take last night?" or, as a sysadmin too, "why did the worker restart?".

### Fixed

- The Claude connector no longer tells which home added a photo to a vendor review, or that a sysadmin withdrew their own review.

### Security

- Passwords, keys, names, home addresses and contact details are taken out before a job's result is stored. An error gives its kind only, never its message.
- Runs are kept for 30 days, and for 2 days when the job runs all day long and went well.

## 0.236.0 — 2026-12-30

Board members can ask Claude whether an email or letter arrived, and who changed something. Nothing needs to be done after installing.

### Added

- The Claude connector reads every email and letter sent: when, its subject, which homes it went to, who caused it, whether it was delivered, bounced, refused or never confirmed, and the mail service's reference.
- It reads the activity log: who changed what and when, the portal's own work and sign-ins too, with the outcome and details of each action.

### Security

- Both need a board seat and the permission of their own page, and stay read only.
- An owner is given as their lot number. A board member is named only for board work.
- Who voted, was nominated for the board, answered a survey or wrote a vendor review is never told.
- What the page hides from a board member, such as their own matter, stays hidden from Claude.

## 0.235.0 — 2026-12-30

Board members can ask Claude why something failed or didn't happen: the Claude connector reads the portal's own logs. Nothing needs to be done after installing.

### Added

- The Claude connector reads the Failed work list: what failed, when, how many times, what it means, what to do and the error message.
- It reads when each of the portal's jobs was last due and runs next, every run started from a page and every failure, and how often the scheduled ones ran each day.
- It reads every server task with its result and what it printed, such as backups, removing old backups and restarts, the ones that worked too, and the last portal update.
- For a board member who is also a sysadmin, it reads the server's events, the health checks and the error reports.

### Changed

- The Failed work page tells the whole board how many times something failed, no longer only sysadmins.

### Security

- Everything stays read only: pressing Run it again stays with a person.
- Passwords, keys, names, home addresses, contact details, server addresses and rows quoted by the database are taken out before Claude gets a log's text.
- Each log needs a board seat and the permission of its own page.

## 0.234.1 — 2026-12-30

"Remove old backups" works with Cloudflare's storage and says what went wrong when it can't finish. Nothing needs to be done after installing.

### Fixed

- Old off-site backups are removed from Cloudflare R2 once its lock lets them go. The portal asked for a version of each file, which Cloudflare refuses, so the clean-up would have failed whenever a copy was due for removal. A copy the lock still keeps is counted and left, as before.
- A clean-up that had finished is no longer reported as failed when the background worker stops right after it. One that is cut off earlier is tried once more after half a minute.
- A clean-up that fails names the storage's own answer or the exit code. It no longer says that the storage did not answer when it did.

## 0.234.0 — 2026-12-30

The help assistant answers many more questions from the portal's own records, for owners and for the board. Nothing needs to be done after installing.

### Added

- Owners can ask the help assistant about their violation notices, whether a payment went through, what they still need to do and their closed requests.
- Everyone who may ask can also find out what's coming up on the calendar, which votes and surveys are open and when they close, the latest announcements, what the board decided, and how the reserves and the budget stand. Each answer shows only what that person's own pages show.
- In Board Mode, board members can ask which homes are past due, which vendor bills are unpaid, what one home has open (by its lot number or address), which violations and requests are open, whose insurance is ending, and which inspections are due.
- The published questions and answers of the FAQ page are among the sources the assistant reads.

### Changed

- A board question asked in Homeowner Mode says to switch to Board Mode and ask again.
- Common questions such as "Do I have a violation?" are answered at once and don't count toward a person's daily questions.
- About the help assistant lists what it can look up.

### Security

- The portal fills in every figure itself. None of them go to the AI, and neither does the lot number or address in a question.
- What the portal showed a board or committee member is left out when they send a conversation as a request, because others of the same home can read that request.
- A house number typed after "property", or with a comma or a dash before the street, is taken out of a question before it goes to the AI.

## 0.233.0 — 2026-12-30

The public Verify page, the certificate it offers and the Signing Details sheet have a clearer layout, and a signing's page shows the board how often the document was checked. Nothing needs to be done after installing.

### Added

- How often it was checked, on the page of a completed signing, for the board: the number of checks, when the last one was, how many copies did not match and how many certificates were downloaded. Checks made since the signing was completed count, those before this release too.
- A second page in the certificate from the Verify page: when each person signed, and that they were shown the document and agreed to sign electronically. Certificates with more than eight signers have further pages.

### Changed

- The Verify page fits a computer screen without scrolling, with the signers' names side by side and their titles below. A PDF is checked as soon as it is chosen or dropped on the page.
- A code alone is answered with "We found this document". "Your copy is genuine" appears only when the PDF itself matches.
- When a PDF does not match the code typed before it, the page says so and still shows the document that has the code.
- The Signing Details sheet shows each signer on one row with their signature, the time and how they confirmed it was them, then what they agreed to and how to check the file. Sheets of documents already signed stay as they are.

### Removed

- The Sign in button on the Verify page, which is meant for people without an account.

## 0.232.0 — 2026-12-29

Claude can now read the association's books, vendors, votes, one meeting, one home and the governing rules, and it gets lot numbers instead of owners' names and home addresses. Nothing needs to be done after installing. Connections stay as they are.

### Added

- More that board members can ask Claude about: the financial statements, the budget against actual, the reserves, vendors with their insurance dates and license numbers, one meeting with its agenda, motions and the board's votes, owners' votes, one home, and the governing rules with their values and citations. How an owner voted, contact details, bank and tax details stay out.
- A direct link on every row about a home, to that home's own page or record.

### Changed

- Claude gets the lot number in place of the names of owners, tenants and former owners and of home addresses, also in text people typed. This is always on. Vendors keep their names, and board members keep theirs for what they do on the board. A misspelled name, a nickname, a name that is also an everyday word or somebody not on record can still get through; the Claude connector page says so.
- Searching for a person or an address through Claude gives no result. Ask by lot number.

## 0.231.0 — 2026-12-29

Signed PDFs no longer end with an extra page, and the sign-in page offers a saved passkey first. Nothing needs to be done after installing: a document signed earlier gets a copy without the extra page within a day, or its page says why the page stays. Nobody signs again.

### Added

- Signing Details sheet (PDF), a download of its own on every completed signing: who signed, when and how. It was called the certificate page before.
- A signing whose PDF still ends with the sheet says why on its page, for example that somebody signed without a place on the document's own pages.

### Changed

- The portal leaves the Signing Details sheet out of a signed PDF by itself whenever every signature has a place on the document's pages. The first signed file is kept, and Verify accepts both.
- The sign-in page offers a saved passkey first: a browser or password manager that holds one for the portal shows it under the email box. Without a passkey, nothing opens by itself and the emailed code works as before.

### Removed

- The button Make a copy without it on a signing's page. The portal makes that copy by itself.

## 0.230.0 — 2026-12-29

The Claude connector is easier to keep connected: a connection lasts 30 days, and you renew it on your own page. Inspections work in Claude. Nothing needs to be done after installing: a connection that is in use now gets the 30 days.

### Added

- Renew for 30 days, on My profile, Claude connector. It asks for your passkey or authenticator app, and nothing changes in Claude.
- An email and an entry in My items in the last 5 days before a connection ends, only while it is in use.

### Changed

- A connection to Claude lasts 30 days instead of 7. It ends sooner after 7 days without a question instead of 24 hours.
- One board member can turn the Claude connector on, in setup mode and after it. A request still waiting for a second member ends when somebody turns it on.
- When a connection has ended, Claude says so and how to connect again.

### Fixed

- Asking Claude about inspections no longer fails.
- The photo step of the setup guide shows its picture in a full ring, and the count of features that are on matches the list.

## 0.229.0 — 2026-12-29

The small points left over from earlier reviews: the first year's budget, the year-end transfer to the reserve, 1099 figures, checks, late fees, home transfers and wording on board pages. Nothing needs to be done after installing.

### Added

- Automations says when each one last ran and whether it did anything, and what this month's PostGrid mail of statements, collection notices and standard notices came to together.
- The transfer was made another way, or not made, on the Reserve page. A transfer to the reserve made in parts or for another amount is matched to its bank lines there, or closed with a reason. My items asks after 30 days.
- Who keeps the home?, when a home is transferred without a sale, such as into the owner's own trust. Owners marked Stays keep their access, automatic payments and account.
- A check marked Cleared by mistake can be voided by a board member, as long as the bank shows no payment of it.
- The 1099 checklist names the payments booked straight from the bank without an invoice, so they are looked at in January.

### Changed

- In the first year, the budget so far starts with the portal's first charge instead of January, on the owners' page and the board's, and says so.
- What homes have not paid yet of a special assessment for the reserve is no longer counted as money to transfer.
- A waiting expense credit keeps a home out of late fees and collection notices only when it would pay everything the home owes.
- The backup warning says which of three things is wrong: no backups, no copy away from the server, or a restore test that is due.
- New folder and Publish an announcement are at the top of their pages, and a draft invoice shows its next step first.
- The word is "autopay" everywhere. A meeting that is too soon for its notice shows the first day that works, and paper voting notices on My items name their vote.

### Fixed

- A home that paid a special assessment installment together with another charge now gets a late fee for the months it then skips.
- A transfer to the reserve that somebody booked by hand first is found, so the reserve no longer looks fuller than it is.
- A voided check and a payment taken back are left out of the 1099 figures in both years.
- A home whose only login has an email address that doesn't work gets the voting letter by mail.
- The number beside a chosen filter can be read in dark mode, and the account of a called-off sale no longer reads Active.

### Maintenance

- PostgreSQL, the file store and the test mail server are on their newest pinned images, and the build's cache action on version 6.
- The shared build workflows are on project standard 1.7.1.
- The nightly walk expects the fresh sign-in check on the sign-in email page and the page for where logins are kept.

## 0.228.0 — 2026-12-29

A board letter sent through PostGrid now shows where it is: on its way, delivered or returned. Nothing needs to be done after installing; letters mailed in the last 60 days are followed too.

### Added

- Where it is, on the page of a letter sent through PostGrid: the status of each piece and, for certified mail, the USPS tracking number with a link to USPS. The Board letters list shows the certified piece's status, or what went wrong with either piece.
- My items asks for a look when a letter comes back, is refused or lost, or PostGrid did not mail it. The reminder ends when a board member presses I dealt with it, or when USPS has a lost letter moving again.

## 0.227.0 — 2026-12-29

Board members can now ask Claude, Anthropic's AI assistant, about the association's records. Claude only reads: it can't change, send, approve or pay anything. The connector is off until the board turns it on, so nothing needs to be done after installing.

### Added

- Claude connector, under Features. One board member turns it on and a second one agrees. Any board member can switch it off, which ends every connection at once.
- Claude connector, on My profile, for board members while it is on. Each member connects their own Claude account with their passkey or authenticator app, sees their connections and can end them.
- With a connection, Claude can read what needs the board, the member's own items, the calendar, architectural requests, violations, owners' requests, inspections, meetings, elections, homes past due and unpaid vendor bills, and can search them.
- Claude connections, on System administration, lists who is connected and ends a connection.

### Changed

- While the connector is on, the privacy policy names Claude among the services in use.

### Security

- Claude sees only what the member's own pages show. Contact details, ballots and secret choices are left out, and of a matter the member is recused from Claude gives at most the number, home and status.
- A connection lasts 7 days, or 24 hours without use. It also ends when the member signs out their other devices, removes a passkey, changes their password or leaves the board.
- The board is emailed about each new connection, and every question is recorded in the audit log without its content.

## 0.226.0 — 2026-12-29

Letters now have one path: write one in the portal or upload it as a PDF, have it signed, then mail it, email it or only file it. Every letter sent through a print-and-mail service is checked against the person and address it goes to, before it is sent and again after PostGrid took it. Nothing needs to be done after installing.

### Added

- Upload a PDF, on a new board letter to a person or company. The board agrees it and it is signed like a letter written in the portal.
- Send this as a letter, on the page of a document everybody signed under Signatures. Nobody signs again.
- File it, send nothing, for a signed letter that goes to nobody. It can still be sent later.
- File a signed document, on Signatures, for a PDF signed on paper or by another service.

### Changed

- PostGrid places the addresses on an uploaded letter too. The letter's page lists the words left out of the mailed copy and shows that copy; the signed PDF never changes. When something other than the two addresses stands in that place, PostGrid adds a page for the addresses instead.
- The association's return address on letters sent through PostGrid lines up with the letter's text.
- The letter's page names the person and address the letter goes to, next to the button that sends it.

### Fixed

- A letter to an owner who sold their home is no longer mailed to that home. A letter whose owner has a new mailing address waits until a board member looked at both addresses.
- A letter is no longer mailed to a former owner at the home they sold when the portal has no other address for them.

### Security

- The first page of every letter sent through PostGrid or Click2Mail must name the person and the whole address it is mailed to, or it is not sent.
- After PostGrid takes a letter, the portal compares the recipient PostGrid recorded. If it is somebody else, the letter is canceled, nothing more is sent, and the page says so.
- A signed letter whose file is not the one that was signed is never mailed or emailed.

## 0.225.0 — 2026-12-28

A PDF you upload and have signed no longer gets an extra page when every signature is on the document itself. Nothing needs to be done after installing.

### Added

- Make a copy without it, on the page of a signing already completed with a certificate page it didn't need. Nobody signs again, the first signed PDF is kept, and Verify accepts both.

### Changed

- When every signer has a place on the document, the signed PDF has only the document's own pages. The foot of each page gives the Verify address and the code; who signed and when is online there.
- The line at the foot of a signed PDF's pages is a little higher, so a print-and-mail service no longer cuts it off.
- Someone who signs with their typed name only now has it printed at their place on the document.
- A certificate page is still added when a signer has no place on the pages, when a typed name is too long for its place, when the document was already signed here before, when a page is too narrow for the line at its foot, and for a document of an executive session.

## 0.224.0 — 2026-12-28

A PDF, such as a table or a checklist, can now go with a mailing, behind every paper letter and with every email. Nothing needs to be done after installing.

### Added

- Attachment (PDF) on a board letter, an announcement and a new paper mailing: up to 10 pages and 5 MB. Save a Word or Excel file as a PDF first.
- The preview shows the attachment behind each letter, the price counts its pages, and the letter or email names it. Save as draft keeps it.
- On a board letter, the attachment is part of what the board agrees and of the signed PDF, so it is mailed and emailed as one file.
- An announcement's page has its attachment for owners to download.

### Changed

- A mailing with an attachment goes in its own envelope, not a combined one. DocuPost can't print it; PostGrid and Click2Mail can.

### Security

- An uploaded attachment is scanned and laid out again without links, scripts, form fields or hidden files. Only the person who uploaded it and people who may read what it goes with can open it.

## 0.223.0 — 2026-12-28

What the last review of the whole portal found: whose records and money are whose after a recorded sale is changed, and two gaps in counting a vote on the Declaration or the Bylaws. Nothing needs to be done after installing.

### Added

- When the independent teller of an open amendment ballot can't finish the count, because they joined the board, sold their home, or a paper ballot waits that they can't check (from their own home, or they have no portal login), the ballot page and My items ask the board to name another. A teller who can finish stays.

### Changed

- The count of an amendment vote is certified once its owners' meeting has started or is marked held. If the meeting is canceled, the vote has no result and the page says to put the amendments on a new ballot.
- While the pre-launch message hold is on, Change this sale says its emails are not sent yet instead of naming people as emailed. If they are never sent, My items asks the board to tell each person.
- In January, the Forms 1099 item says to ask the previous manager about a year whose vendor payments are not in the portal, instead of showing 0 vendors.

### Fixed

- After a sale is moved or called off, the previous and the new owners no longer see each other's architectural requests, resale requests, notices or messages, and each keeps its own.
- A seller's check comes back to the seller's account, with the month it paid, when a sale recorded with too early a day is corrected.
- The fee for a buyer's check, or for its return, stays on the buyer's account when the sale is changed.
- A monthly charge that reaches an account because a sale was changed gets its grace days before it appears on the board's list of late homes.
- A capital contribution already in the bank keeps its day in the books and still pays that contribution when the sale moves.
- The help assistant no longer shows a sentence saying that an owner's own plans are approved or denied; it shows the document's own words.

## 0.222.0 — 2026-12-28

A signed board letter can now be emailed as well as mailed: the way the owner chose, or from a board member's own email. Nothing needs to be done after installing.

### Added

- A board letter can name the owner it is to. The owner's name and mailing address are filled in, and once signed the letter can go the way that owner chose. For an owner who chose email, Email the letter sends the signed PDF.
- Emailed by you: after sending the signed copy from your own email, mark the letter as sent by email with the date. This works for anyone, not only owners.
- A letter that has to go by mail can be marked so when it is written. It then can't be emailed or marked as emailed. A certified letter always goes by mail.

### Changed

- An emailed letter is finished, but can still be mailed from its page, and the page and My items say so if the portal's email did not arrive.
- While the pre-launch message hold is on, the portal emails a letter only to an owner the hold lets through (a board member or system administrator); mail the others, or email it yourself and mark it as sent.
- A letter to a board member, their household or a vendor of theirs is handled by another board member: they can't agree its wording, send it or put it aside themselves. Setup mode and a board of one are the exceptions.

## 0.221.0 — 2026-12-28

The second part of what the review of the whole portal found: a recorded sale can be moved or called off, a sign-in email can be changed, an election can be run when the whole board stands and can follow its meeting to a new date, and an invoice payment typed by mistake can be undone. Nothing needs to be done after installing.

### Added

- Change this sale, on a home's page for 180 days after the sale's day, moves a recorded sale to another day or calls it off. Owners, accounts, monthly charges and the capital contribution follow, and both sides are emailed. Automatic payments and requests the sale ended don't come back; the email says so.
- Change my sign-in email on My profile: after a fresh check, a code goes to the new address, and every address on record is told.
- On an owner's page, a board member can change the sign-in email of an owner who lost the mailbox. The owner and the board are told, and for seven days emailed recovery and new setup links are off for that login.
- A payment recorded on the wrong invoice, or by mistake, has an Undo beside it on the invoice. The invoice waits for its payment again, a bank line matched to the payment is free for the right bill, and the board is told by email.
- When a vendor takes less than the invoice, a board member presses Close the rest on the part-paid invoice and says why. The rest is no longer owed and doesn't count as spent; Undo makes it owed again.
- If an owners' meeting is canceled, its election can be moved to the new meeting with one button. Nominations, ballots already cast and proxies come along, and the board is reminded until it is done.

### Changed

- When every board member is running for re-election, any of them can open, extend, close and certify the election. The election page says so, and the portal still does the counting.
- The seat of the board member who certifies an election is proposed for another board member to approve instead of being left out.
- When the reserve's bills are paid from the operating account and the reserve pays that back by a bank transfer, the books clear the debt between the funds, overnight and before a month closes.

### Fixed

- A closed election on a canceled meeting without a quorum waits to be moved instead of being certified with nobody elected.
- While the pre-launch message hold is on, the daily mail check no longer reports a mail fault or adds a held message every hour; it waits until mail to the community is opened.
- Large files go to and from the off-site backups one part at a time, so a long upload no longer uses up the server's memory. When a copy fails, the message names the file that was not sent.

### Maintenance

- The simulated 18 months answer the portal's question for Amazon's bill, and the page check knows the printed letters are a PDF, so the weekly full check no longer reports either.

## 0.220.0 — 2026-12-28

Faults found by a review of the whole portal, the ones that matter for setting a new portal up first: the Setup guide, the books' start, bank files, opening balances, automatic payments, home sales, the message hold and architectural decisions. The help assistant's answers now link their sources instead of printing them.

### Changed

- The help assistant's answers name and link their sources instead of printing the documents' text. Read the exact words, under the sources, opens the passages. A board's exact answer still shows in full.
- A conversation sent to the board names the sources of each answer instead of copying them.
- When the board decides an architectural request or appeal that was referred to it, by written consent or by typing in a meeting's votes, the request is decided with it and the owner gets the decision letter and email. The form asks what the board decides on the request.
- A board member who has not signed up to the portal is left out of a board vote on their own home's matter, like one who has. A written consent waiting for a board member who cannot sign in yet says so at the top of the item's page.
- When a sale is recorded some days after its date, what the seller filed in those days stays the seller's. The new owner's time for requests and other records begins when the board records the sale.
- A sale recorded while the pre-launch message hold is on says that the previous owner's email is held. It is sent when mail to the community is opened, and if it is never sent My items asks the board to mail it.
- An owner notice whose held email is never sent (left out, or older than 60 days) gets its letter in Paper mail.
- When the committee denies a request whose applicant has no email address, My items shows "Mail the decision letter" with the home until the letter is sent.
- The preview of a bank statement file lists the rows it left out, with their row numbers.
- Bank categories and rules suggests a rule only for words that name somebody, never for words like CHECK or DEPOSIT, and flags an existing rule on such a word with a button to end it.
- With exactly two board members, the member who agrees to a file of opening balances may post their own home's balance, because the other member checked and sent that amount. With three or more members another member still agrees.
- When the person whose card or bank account paid a home's automatic payments leaves the deed, the automatic payments end at once and the owners still on the account and the board are told.
- The notice of a sale dated ahead says that automatic payments stop on the day of the sale and that a payment due before it is still made.
- With no email service entered, System status and the Setup guide's Server and email step say "Not set up yet" instead of "OK".

### Fixed

- Pressing Save and next on the Setup guide's Homes and owners step with no home loaded, or on Server and email with no email service, no longer marks the step done, so initial setup mode does not end on an empty portal.
- The books' start date and an account's first opening balance can be entered after bank lines are already in, from a bank feed or an uploaded statement.
- A bank file whose amounts carry no sign and whose own column says DEBIT or CREDIT is read as money out and money in.
- A balance in an OFX or QFX file dated after the days the file covers is no longer taken as the month's closing balance. The page asks for the statement's ending balance.
- A bank line that carries the number of a recorded check or the reference of a deposit is matched to it and never booked by a rule as a second cost.
- A doubled quotation mark in a bank file's row no longer makes the row disappear.
- An invitation sent to a duplicate record no longer leads to an empty account after the duplicate is merged. It moves to the kept record or is closed, and a merged record can't be invited.
- An appeal of an architectural decision that is still open closes with the sale of the home, like every other open request.
- When the co-owner who filed an architectural request leaves the deed, Changes requested, Township permit needed and the project reminder go to the owners who stay.
- After a "Send now, before launch" announcement, the letter for an owner whose email bounced can go through the print-and-mail service right away.
- An architectural decision held for an applicant who chose paper is sent when mail is opened, instead of being skipped.

### Maintenance

- Tests for each fault above, and page read limits raised by one on board pages that draw My items.

## 0.219.0 — 2026-12-28

Small faults left all over the portal, most of them rare: payments, late fees, statements and the books; minutes, documents, home sales and backups; announcements, reminders, letters and sign-in. None charged an owner twice. One closes a privacy gap for board members' own matters. Nothing needs to be done after installing.

### Changed

- Until the opening balances are loaded, or the board records that there are none, the portal never states in writing that a home owes nothing: no resale certificate or payoff page is issued, and statements, emails and the notice to a previous owner say that the older balances aren't loaded yet.
- When the email about a month that was posted late can't reach the person who pays, the automatic payment waits, and after a week the board gets an item to ask them to pay that month themselves. A co-owner's copy no longer counts.
- "There are no opening balances to load" can't be recorded while a file of opening balances waits for its second board member, and the whole board gets an email when it is recorded.
- A bank payment recorded by hand after a restore, with its Stripe reference, is followed: when the bank refuses it, the portal takes it off the account and tells the board.
- When the bank refuses a payment months later, the month it was for shows on Late this month again for two months.
- An invoice that waited for its vendor's approval is approved by itself only while the automation or person behind it still could do so.
- The yearly summary, My requests and the Violation notices list show a former owner each notice by the status it had when they left.
- When a home is sold, the sellers' waiting requests to add, remove or rename someone close by themselves on the day of the sale, and the owner who asked is told.
- Reminders to finish setting up and reminders to sign wait after a restore from a backup, like the other reminders.
- Backups no longer keep who was using the portal at that moment.
- Invitations offers no printed letter to an owner whose code would be refused (the home has other owners, and this owner also has a role, a seat or another home). It asks for their own email instead.
- While the portal is in setup mode, "Approve and send" on an owner notice asks for the passkey or app check first, instead of recording one of two approvals and sending nothing.
- When a review ends with a permit already uploaded, the committee's email says the review time ran out, not that the homeowner sent the permit.
- A passkey made in Safari on a Mac or an iPad is named "Mac or iPad", because an iPad says it is a Mac.

### Fixed

- One payment that can't be read no longer stops the day's reconciliation for every home.
- Clearing the first portal charge date says what happens now: automatic posting waits for the date.
- My items stops asking for a month that was never charged once its books are closed.
- A yearly payment's second try also waits for the first portal charge date.
- A refund of another amount than the approved one keeps its credit until the board records it; closing its item frees the credit at once.
- Giving back only the card surcharge no longer stops an approved refund from being recorded by itself.
- "Dispute to answer" closes when the bank closes its question in the association's favor.
- When every opening balance was reversed, the board reads why automatic payments wait again.
- The next automatic payment shown is the first one to be charged when two months were posted late.
- No late fee is lost because a month was posted while a failed bank payment was on its way, and no home that is behind is spared one after the monthly amount went down.
- An owner reads why, when a higher monthly amount uses up the money they paid ahead exactly.
- "Send reminder now" leaves out what a kept payment plan or an automatic payment covers.
- The printed statement no longer calls past due what a raise left for the yearly automatic payment, nor asks at once for what waits until the end of a payment plan.
- A statement sent by hand for an older month no longer stops this month's refused statement from being sent again, and a letter for a bounced statement is not made once a newer statement went.
- The treasurer reads when a payment was recorded as the closing's, and refusals about a payoff page call it that.
- Undoing a reserve transfer that paid two months takes each back on its own day.
- The refund page also names recent bank payments the board moved to another account.
- A co-owner of the claimant who may only decline a claim sees the Decline button.
- A check is voided only together with the email that tells its holder not to cash it.
- Saving a mailing price without changing it keeps what the portal learned from the charges.
- "Accept the difference" is not offered on a charge whose difference another invoice already holds.
- A tax number after "Fed. ID No." or "SS No." is recognized, so such a page is not read by the AI service.
- Privacy: a board member could read the title and outcome of a private written consent about their own home, once an earlier meeting was marked held.
- Home sales: the seller's copy of a violation letter keeps the date they were given, and they can open the hearing and decision letters of their own time again. A notice sent just before the sale was recorded no longer disappears from their history.
- Home sales: a notice that was set aside at the sale can't be sent to the buyer by mistake; the buyer gets one of their own.
- A co-owner added after a violation notice finds the later hearing and decision letters under the home's documents.
- An owner who stays on the deed no longer gets the letter for new owners when a spouse is added.
- Approving a new person whose login can't sign in any more now says so, and where to help them.
- Elections: a home that gets its first owner after Open voting is pressed, before voting starts, counts in the total too. The sentence about a vote's quorum shows the same number of homes as its result.
- A proxy taken back at the moment its ballot is saved no longer votes, in votes and in elections.
- The base calendar counts the days to send the adopted budget from the day it was adopted.
- Minutes: "Approve and publish" is not offered while a vote taken by phone is disputed; the page says what they wait for.
- Certified minutes name the day the offices in the table are of.
- Board letters: the page says why a letter to its own writer waits for another board member.
- Architectural requests: the committee is told when a paper form was signed before the neighbors were asked again about a changed project.
- Dues: an old page can't charge a month again that was charged and reversed twice, and a first part month stays with the right owner.
- Search finds an owner's older messages behind many of an earlier owner's.
- Owner import: a person's own email on somebody else's row is no longer taken for them when their own row is in the file.
- Files: a form that fails leaves no stray copy behind, a file refused by the malware scan is always on record, and Word files are read with a time limit.
- Announcements: people recorded as not emailed because an announcement was taken down are not emailed later without the page saying so. A correction can't be put back beside another one posted in its place.
- Reminders: a phone alert already waiting is not sent once its event is canceled. An event changed and changed back before anyone was told is announced to nobody. A hearing that was moved is not announced twice after a failed email. While outgoing mail is held, only one reminder of an approval waits.
- Invitations: no reminder goes to an address another account uses by now, reminders sent again count toward the daily limit, and a failed invitation tried again no longer replaces the link the board has sent since.
- Printed letters: a letter that was never printed marks no other owner as mailed, and a mailing address with a unit number is recognized as the home it belongs to.
- Drafts: Delete keeps a draft that was saved again since the page was opened. A reply too long to keep, a correction's changed title and an urgent text that can't be kept are given back.
- Sign-in: a new sign-in phone is not saved when "This wasn't me" is used at the same moment, and the refusal is on record. Texts stopped in another tab are not turned on again without a new code.
- My account shows no empty "How to pay" heading before the first charge. The opening statement says when the first charge is paid automatically. Two bank payments on their way are said as two.
- The words about disposing of records, sign-in resets and approving a vendor follow today's Approval rules instead of always naming two board members. The helper understands "log out".
- Sending permits asks its question once, and the check of a scheduled job's time says when it could not be made.

## 0.218.0 — 2026-12-28

What a review of the security and money code before launch found. Nothing serious: owners who keep a payment plan are asked only for what is due, and the bank rules, late fees and meeting notices handle a few rare cases correctly. New servers download the portal from the association's own address.

- Action needed: Print the emergency sheet again from System administration, put it in the envelope and shred the old one. Its install address and some of its steps changed.

### Changed

- When a meeting is canceled, its notice emails not sent yet are stopped, the board is no longer reminded to mail the letters, and My items asks to stop the letters still waiting. The same holds for the letters of an announcement taken down.
- The Invitations page says that a printed letter's code works only once owner sign-ups are open.
- New servers download the portal from updates.oakcreekhoa.com, and from GitHub if that address doesn't answer. The emergency sheet and the setup guide print both addresses.

### Fixed

- An owner on a payment plan who pays each installment and each month's charge on time is no longer asked for the month again, reminded, or taken off the plan early.
- A home that paid an opening balance or a fine, and later stops paying, gets its late fees. The old payment counted a second time for the later months.
- Co-owners who split a month and pay it well ahead are treated like one who pays it alone: no late fee.
- The friendly reminder never asks for more than the account owes while a refund waits to be paid.
- A bank rule no longer books an expense claim's repayment, or one transfer that paid several bills, a second time.
- A printed invitation letter used while sign-ups are closed says so. It promised an emailed code that never came.
- Uploading the owner register again keeps a collection stage the board corrected on the Collections page, and the check page says so. The file's older stage replaced it, also when a home was already with the attorney.
- A former owner who keeps a payment plan after selling gets no collection notice for the whole balance. Their statement says what is not due yet and names a bank payment on its way.
- A former owner whose case is with the attorney gets no more statements or notices from the portal.
- When the previous owners' case is still with the attorney and the new owners fall behind, Collections says to close that case first. It said that the new owners were with the attorney.
- A duplicate record can't be merged away while it stands in an election or waits for a board seat. The seat would have gone to the hidden record.
- The update page links to all release notes again.

### Security

- An owner who is still signed in sees on every page that a recovery of their account was asked for, and can cancel it.

## 0.217.0 — 2026-12-27

The weekly full check of the portal can finish and report again, and a page it found squeezed on a phone is fixed.

### Fixed

- On a phone, Scheduled jobs and restarts and each job's page show how long a job takes on a line of its own. Many were squeezed into a column one letter wide.
- On a phone, the status of an email service that is chosen but not set up fits its box on Keys and connections.
- The email limits keep each label above its box, and the yearly limit of an automation has a row of its own.

### Maintenance

- The weekly full check no longer repeats the tests and the page checks that the other weekly run does the same day, so the simulated 18 months and the page walkthrough have the time they need.
- The report of the full check names the parts that ran elsewhere and where to read their results.
- The page walkthrough reads pages in a font as wide as the one readers see, so it no longer reports overflowing text that nobody has.
- In the simulated 18 months, jobs that run all day run at most 8 times a simulated day.
- The simulated 18 months send the emails about home change requests to reviewers and the board meeting notices the portal drafts, which they skipped before.
- The secret scan of the full history recognizes five made-up test values in old commits.

## 0.216.1 — 2026-12-27

The project's GitHub account has a new name, and every install and recovery address uses it. No page changes.

- Action needed: print the emergency sheet again. The command on an older print names the old account.

### Changed

- A board member's front page reads their passkey from the database once instead of once for each waiting item. Forms still read it every time.

### Security

- The install command, the emergency sheet and the setup guide fetch the portal from the account's new name, so they don't depend on GitHub passing the old name on.
- The example install commands name this release: older ones still fetch the portal from the old name.

### Maintenance

- The build, the nightly walk and the weekly scan use the new name, and a test keeps the old one out of the install addresses.

## 0.216.0 — 2026-12-27

Pages open faster, above all for the board and the manager. Nothing on them has changed.

### Changed

- The front page, My items and every page with the menu ask the database for each thing once, also when all automations are on. The treasurer's front page needs about a quarter fewer reads than before.

### Maintenance

- Tests hold how much the front page and My items may read with the automations on, and check that My items and the shared figures are the same as when everything is read afresh.

## 0.215.0 — 2026-12-27

What a second go-live rehearsal found: no month is charged by itself before the board records the first portal charge date, and owners who share an email address are told what to do.

### Changed

- On the live portal, automatic posting of the monthly charge waits until the first portal charge date is recorded or a month is posted by hand. Yearly automatic payments wait with it. My items and Owner accounts say so. They also name a month already past that no home was charged for.
- The Invitations page marks an owner whose email already signs in to another account, and offers them a printed letter in place of an emailed invitation or reminder.

### Fixed

- An owner whose email already signs in to another account now reads why the invitation can't be used and what to do. Before, Continue only repeated the same message.
- The reminder to finish setting up an account goes out while owner sign-ups are open. The message hold kept it back.
- The question before invitation letters are mailed says that they go through the mail service. It said they would wait in Paper mail to be printed.
- The sign-up pages and the printed letter name a text code only where owners can use one.
- Someone who is signed in and opens another person's invitation can sign out on that page.
- When part of an amount owed is already on its way from the bank, the owner's first page says so beside the balance.

## 0.214.0 — 2026-12-27

The Cloudflare set-up tool knows that the domain is now in the association's own Cloudflare account.

### Added

- DNSSEC can be left alone for one run of the Cloudflare plan, for the days around a move to another account.
- The sysadmin manual explains how to move the domain to another Cloudflare account or registrar.

### Changed

- The Cloudflare plan ignores the account the domain left. While two accounts list the domain before a move, it stops and asks for the account.
- The plan names the test site's new sign-in lock.

### Fixed

- A saved Cloudflare state from another account is refused, so it can't put back records that point to that account.

## 0.213.0 — 2026-12-27

A background job that hangs, or that a restart cuts off, now recovers by itself and no longer raises a false health alert.

### Changed

- A background job that hangs is freed by the portal itself. Before, somebody had to restart the portal.
- The Background jobs health check reports a job that hangs only when the portal could not free it.
- Reading a long scanned document may take up to 8 hours before it counts as hanging, so a restart waits for it like for any other job.

### Fixed

- A job cut off by a restart is no longer reported as failed for a day. It runs again by itself where that is safe, and Failed work lists it.
- A weather service that answers very slowly can no longer hold the weather job for ever.

## 0.212.0 — 2026-12-27

A reminder is sent only while it is still needed. Neighbors are no longer reminded to answer a home change request that has already been decided.

### Changed

- Neighbors are not reminded about a home change request once it is approved, denied or withdrawn, whether the reminder would come from the daily job, from the Send button, or in a weekly summary.
- Every reminder checks right before it goes that what it asks for is still to be done. This covers approvals to acknowledge, reviews and votes, appeals, projects to mark complete, events, volunteer turns and shifts, inspections, deadlines, renewals, refunds and account setup.
- The weekly summary and the board's daily or weekly digest leave out reminders of things done since.
- Reminders about tomorrow's event or a volunteer turn, and notices that a turn was missed, are emailed at once, also to people who get the weekly summary, which could name them too late.
- When mail to the community is opened after the message hold, held automatic reminders about home change requests that are already answered or decided are skipped, and the page says why.

### Maintenance

- A test compares the list of reminders with the portal's code, and fails for a new one without a check.

## 0.211.0 — 2026-12-27

Corrections from a practice year: better limits for regular bills, no second set of statements after a restore, and fewer repeated warnings.

### Changed

- The yearly limit offered for a regular vendor's bills covers a full year of them, plus a tenth. A limit already approved is not changed.
- After a restore, statements that the portal may have sent before it wait on Failed work until somebody presses Run it again or Dealt with.
- The email about differences between the portal and the payment processor comes when something is new, and otherwise only on Mondays.
- The warning that one person set up a vendor and approved its invoice is given once a year for that vendor and person, and again when the vendor's payment details change.

### Fixed

- The portal's own invoices for mailings are no longer reported as possible duplicates of each other.
- A payment recorded again by hand after a restore, with the reference given, is no longer reported as a difference.
- A mailing invoice that was never charged no longer stops a later charge for exactly one newer invoice from settling.
- A mail service is no longer asked for a W-9 or proof of insurance.

## 0.210.0 — 2026-12-27

The manuals, step-by-step guides and help pages match today's portal, and the helper finds the right guide for more everyday questions.

### Added

- Step-by-step guides for signing out a lost or sold phone, charging a month again after it was reversed, and restarting the portal.

### Changed

- When Google Gemini can't be asked or picks nothing, the helper's own search finds the right guide for about three in four questions it was not prepared for, up from about half. A question told as a story gets the nearest guide, marked as close.
- The sysadmin manual explains all 45 steps of the setup guide in their order.
- The feature index lists every optional feature with its starting state.

### Fixed

- The manuals and help pages name today's menu paths, buttons and approvals. They no longer send owners to My items, which is the board's list; an owner's is For you to do.
- The descriptions of six optional features say what they do today: the Neighbor directory, common area reservations, records retention, vendor onboarding, sign-in codes by phone and the encouragement to stronger sign-in.
- Email addresses in the sysadmin manual's examples have their @ again.

### Maintenance

- Tests compare the manuals and guides with the portal: optional features, setup steps, menu sections and links.
## 0.209.0 — 2026-12-27

The scheduled jobs are shown as a timeline by day, week and month, with how long each one takes and what it overlaps. Autoschedule spaces all jobs out in one press.

### Added

- Scheduled jobs and restarts has a Day, Week and Month view. Day shows the whole 24 hours and each job in its hour, with how long it takes and any job that runs at the same time.
- How long a job takes comes from its own runs in the last two weeks. A job that did not run in that time is marked as an estimate.
- While a job's time is changed, the page names what else runs then and offers the nearest free time.
- Autoschedule proposes new times that leave 3, 5 or 10 minutes between all jobs. It keeps the order of the jobs, messages in the daytime, and the restart window and the backup free. Jobs that run every few minutes or hours are never moved. One press applies what the page shows, from the next day.
- Every job can be put back to its usual time in one press.

### Changed

- The jobs are listed by the hour they run in instead of by subject. A color shows the subject.

## 0.208.0 — 2026-12-27

Emails that did not go out are sent again, and a set of small corrections across the portal.

### Changed

- When the time or place of an event is changed several times within ten minutes, the people going receive one email with the final time and place. A change to an event within the next day is still sent at once.
- Taking down or correcting an announcement that was also mailed stops its emails that have not been sent yet. Its letters on Paper mail are still canceled there by hand.
- A request to swap a volunteer turn says until when it can be accepted, and the Accept button goes away after that.
- The pay link in a monthly statement email opens the amount the statement asks for, not the whole balance, when part of it is covered by a payment plan or a payment already on its way.
- Five buttons on the server pages no longer ask "Are you sure?" before an action that changes nothing lasting.
- The architectural requests report shows the same status and decision date as the request's page.

### Fixed

- A violation hearing or decision email that the email service did not accept is sent again, only to the owners still without it.
- A monthly statement refused at an old email address is sent to the corrected address.
- The email about a new passkey or authenticator app, with its "This wasn't me" link, is sent again when the email service did not accept it.
- An urgent text that is refused keeps its words as a draft, and a reply that cannot be posted is given back on the page.
- An urgent text held back because its announcement was taken down says so in the list of sent texts.
- The board is told when the invoice of a mailing could not be sent on for approval.
- A board member who is re-elected, or keeps the same office, is not shown the first month list again.
- After a payment from a saved bank account is refused, the page opens at that home.
- Importing a configuration file says when its first charge date turned automatic posting on or off.
- The closing page of a home sale links to Invitations when sign-ups are still closed.
- The settings workbook keeps a due day saved before the latest allowed day was lowered.

### Security

- After a home is sold, a seller's bankruptcy hold still stops letters about the seller's account.

## 0.207.0 — 2026-12-27

The board's pages are easier to use on a phone and with large text. The vendors' 1099 checklist also covers tax withheld for Pennsylvania.

### Changed

- On a phone, the button of an item in My items, on the agenda and in similar lists is under its text instead of squeezing it into a narrow column.
- The live meeting page starts with what is happening now: the current item, the vote and the next step. The agenda and the notes follow.
- Reports show each row as a card on a phone, with the name of every figure beside it.
- The list of ARC requests says "Permit sometimes needed". The full advice is on the request.
- The checklist for vendors' 1099s asks whether Pennsylvania income tax was withheld from individuals and single-member LLCs outside the state. It is optional below $5,000 a year, and the portal does not withhold it.
- The 1099 checklist says that an association that doesn't have to file electronically may mail Pennsylvania's copy.

### Fixed

- The activity log, budgets, vendor onboarding, work orders, notices and several other pages were wider than a phone's screen.
- With very large text, labels and boxes ran past the edge of the page, and the link to Homeowner Mode covered the text beside it.
- Adding a person or a committee kept nothing of what was typed when one box was wrong.
- Boxes on a person's page, a home's account, My profile and an insurance policy have names of their own, so a screen reader and voice control find the right one.

## 0.206.0 — 2026-12-27

The days to fix a violation count from the day the letter goes out, a raise no longer leaves a small amount for yearly payers to pay by hand, and small points from earlier releases are put right.

### Added

- Each October the board agenda has a reminder to compare the owners on record with the county's deed records, for sales nobody reported. It can be switched off in Community settings.

### Changed

- The days to fix a violation start when its letter is emailed or mailed, not when the notice is recorded, and the letter names that date. A second copy keeps the first date. Notices already recorded keep theirs.
- After a rise in the monthly amount, the next yearly automatic payment also collects what the rise left open of the months paid ahead. My account and the statement name the whole amount beforehand, and until then the portal sends no reminder or notice for it by itself and charges no interest on it.
- The helper says which address letters go to, and names the next meeting of the kind that was asked for.

### Fixed

- An agenda item that is taken off a meeting and then made private also leaves the owners' packet already published for that meeting.
- The payoff page no longer lists a late fee for a coming month that is short only because the monthly amount rose.
- A check cleared by a bank line has the bank's date.
- The vendor form keeps the cents of an insurance amount, and an insurance policy with 12 parts can be saved.
- Board updates held for a digest are sent when the member goes back to an email for each one.
- Download my data names the homes a person sold, and a former owner's account history is no longer empty; it shows their own time on the deed.
- A file over the size limit gets the page that says so. Remove photo also works after a new photo was chosen.

### Maintenance

- Two database changes, both small. They run by themselves during the update.

## 0.205.0 — 2026-12-26

One page lists every scheduled job and when it runs, and a sysadmin can change the times. Restarts and updates have a window of their own that no scheduled job falls in, and every restart lets running jobs finish first, for up to 20 minutes.

- Action needed: After installing, open System administration, Scheduled jobs and restarts, and check the restart window (1:00 AM to 2:00 AM to start with). Try Restart the portal on a test portal before relying on it: the changed server scripts have not been tried on a real server yet.

### Added

- Scheduled jobs and restarts, under System administration, shows each job with its time, last run and next run. The board can read it. A sysadmin can change the time of day of any job that runs once on its day.
- A new time counts from the next day. The page refuses a time that is too late for a charge, that would write to people at night, or that breaks the order of the jobs.
- The restart window can be changed there. A window with a scheduled job or the backup in it is refused, and the page names the job.
- The portal or the server can restart in the window by itself when a restart is needed and nobody is using the portal. This is off until a sysadmin turns it on.
- Restart the portal can wait for the next restart window, and can be canceled until then.

### Changed

- Install tonight and Restart the server start at the beginning of the restart window instead of 4:00 AM.
- The weekly update of the server's own software runs halfway through the restart window, on the night chosen there, instead of early on Sunday by the server's clock.
- Every restart, update and key change first waits up to 20 minutes for the background jobs that are running.

### Removed

- The `UPDATE_NIGHTLY_HOUR` setting. A value left in the server's settings file has no effect.

## 0.204.0 — 2026-12-26

Refunds on their way, home sales, interest dates and payment plans behave as people expect, along with smaller corrections.

### Added

- Sign-in and security has a Sign out my other devices button for a lost or sold phone. Every other device is signed out and forgotten; the one in use stays signed in.
- The review of a home sale says when a seller also holds a board seat, an office or a role, because the sale does not end it.

### Changed

- A refund that Stripe still shows as pending is marked "Made, waiting for the bank". Nobody is asked to make it again unless it fails, and the request can't be canceled while the bank has it.
- Interest is posted from the day after the posting day, by hand as well, so a payment made on the posting day counts in time. The posting day can be 27 at the latest, and assessments are due on a day from 1 to 28. A later day already saved stays until it is changed.
- Payment plans and special assessments that start on the 29th, 30th or 31st fall on the same day each month, or the month's last day, instead of the 28th.
- Money set aside for the reserve has its own heading in the budget's wording and charts and is not counted as spending.
- Only a home's own owners can take back its proxy.
- An owner's agenda topic that is taken off a meeting is considered again, and the owner hears the new date.

### Fixed

- After a home is sold, payment plan letters, lien releases, the amounts owed to the association and moved entries go by each owner's own account.
- A bank line that already cleared a check can no longer be given a category or matched to another payment.
- An entry moved to another account no longer lands in a closed month.
- The statements of a closed month whose filing failed are filed by the daily check.
- A former owner's statement gives the address for checks unless the board accepts no checks.
- Taking a common area out of use from its form is refused while it has upcoming bookings, and a booking past midnight names the day it ends.
- Every kind of welcome letter moves to a new portal, and merging two records keeps the choice of mail to the home.
- Vote records' emails and citations give the day a meeting was held when it started on a later day than planned.
- The finish page of a home sale says when the closing agent's copy could not be sent.
- Adding lines from the base calendar keeps a board member in Board Mode.

### Security

- A sale recorded late no longer shows the buyer what was decided about the seller's violation, on the page or in the yearly summary.
- An agenda item no longer links the manager to a tax page that refuses them.

## 0.203.0 — 2026-12-26

What you write can be saved as a draft and finished later.

### Added

- Announcements, corrections, urgent texts and replies to messages have a Save as draft button. Nothing is sent, only the writer sees the draft, and it goes away once it is sent or deleted, or 60 days after it was last saved. Leaving an announcement or an urgent text with unsaved words offers it too. The Inbox is not included.

### Changed

- The manual, the "Who can do what" page and the board's email about an announcement sent before the portal opens now say that the board member who wrote a communication may send it.

## 0.202.0 — 2026-12-26

The portal asks once, in its own style, before anything formal goes out, and a communication no longer waits for a second person.

### Added

- Before a formal communication goes out, a box says what is being sent, to whom, how, and the postage where it is known. Its button works once SEND is typed. The Inbox, replies to messages and automatic messages never ask.

### Changed

- Meeting, budget and special assessment notices, the announcement sent before the portal opens, the Annual Board Letter and the wording of a board letter can be sent by the board member who wrote them. The board is emailed each time a notice goes out this way. At the High security level, or where the board set its own approval rule, a second person still approves. Approvals of money and decisions are unchanged.
- The portal's warning boxes are its own instead of the browser's, on computers and phones. The browser still draws the one for closing a tab with unsaved changes.

## 0.201.0 — 2026-12-26

A board member who sends a mailing approves its cost by sending it. Bank charges of a vendor that bills as it is used, such as PostGrid, can settle themselves, and the prices letters are estimated with follow what PostGrid really charges.

- Action needed: Once the association's own card or account pays PostGrid, open Settings, Automations, find "Settle charges of a vendor that bills as you use it", choose PostGrid with the most one charge may be and a tolerance, and propose it; another board member approves it. Until then nothing settles by itself.

### Added

- Automations can settle a vendor's bank charges. Each charge is matched with that vendor's oldest unpaid invoices, exactly or within the tolerance the board approved, and the difference goes on the same expense lines. The President or the Treasurer can change the tolerance up to what the board approved.
- A larger difference, a charge that fits two sets of invoices or none, one over the limit, a possible double charge and money back wait in Bank payments to check, where a board member accepts the difference or chooses other invoices.
- Print and mail service shows what PostGrid charges for each kind of letter. Settled charges update a price by themselves only when one price explains the difference and it stays within the tolerance, never more than a tenth from the price a person last approved. Otherwise the board is asked to enter the prices from one PostGrid invoice.
- Paper mail settings has a usual expense line for each type of mailing.
- The monthly Disbursement register lists top-ups of prepaid services and their refunds.

### Changed

- The send page of a mailing or a board letter shows its estimated cost and says that sending it approves that cost. The invoice is then approved, with a record of who sent it, the estimate and when, as long as it is no more than half again or $25 over the estimate. A mailing sent by an automation is covered by the board's approval of that automation.
- A mailing the manager sends, one that costs more than that, an amount that needs two approvals and a sender with an interest in the vendor still go to the board for approval.
- PostGrid's own bill, uploaded or emailed, opens on PostGrid's bill page and can't become a second invoice for the same letters.
- A Disbursement register signed earlier for a month with top-ups shows that it changed since it was signed, because it now lists them. Its other lines are the same.
- Estimates count tenths of a cent, and later collection notices use the newest price. Letters already sent keep their cost.

## 0.200.0 — 2026-12-26

The automations that only save work are on from the start. The ones that spend money or write to owners are set up on one page, with one approval by a second board member and one board resolution.

- Action needed: After installing, read the email that lists the automations turned on, and turn off any the board does not want. Then open Settings, Automations, Set them up together, and propose the ones the board wants; another board member approves them there.

### Added

- Automations has a page, Set up automations together, with the limits filled in for paper statements, the first two collection notices, late fees, standard notices, vendors' insurance certificates and routine bills. Another board member approves them all with one button, and the page gives the wording of one resolution that covers them.
- Routine bills are suggested for vendors with at least three similar approved bills in the last year.
- The board gets an email whenever an automation is turned on or off.

### Changed

- These turn themselves on once they can work: entering clear bills, recording bill payments from the bank statement, learning how to book bank lines, asking vendors for missing papers, preparing board meetings, acknowledging owners' requests, drafting next year's budget and counting the quarterly recovery test as the restore drill. An automation the board has already set, declined or turned off is left as it is.
- One board member can finish a journal entry or charge-back of up to $100 and a letter to one person, and a payment plan of up to $1,000 over six months needs no other approval. A plan the manager prepares still waits for a board member until the board has approved the terms. These are on from the start at the Medium and Low security levels, unless the board set a rule that wants another board member for that step. At High they are off until the board turns them on.
- A new owner who already has a login gets the welcome letter by email after a sale.
- Many "Are you sure?" questions are gone. They stay for money, mailings to many homes, server updates, deleting and taking access away.
- Nothing in architectural review is turned on by itself.

## 0.199.0 — 2026-12-26

Fewer approvals and shorter waits: one board member sends a mailed announcement or approves a vendor, most seven-day waits are 24 hours, and an owner's new passkey works at once. These are starting values at the Medium and Low security levels. At High the approval rules stay as they were, and so does any rule the board set itself. The changes to how owners sign in apply at every level.

### Added

- A mailed announcement's page shows how many emails and letters go out and what the letters cost before anyone sends it.
- The email about an owner's new passkey or authenticator app has a "This wasn't me" link. It removes the new method, anything added after it and a changed sign-in phone, and signs everyone out of the account. It works for 7 days without signing in.

### Changed

- The board member who wrote a mailed announcement sends it alone after confirming it's them, and the board is emailed. Meeting, budget and special assessment notices still need another board member, and a pre-launch send still needs two others.
- One board member approves a new vendor or a work order estimate, including one they entered themselves.
- A vendor's first bill always needs a board member other than the one who entered it, whatever its amount.
- Loosening an approval rule, lowering the security level, a longer sign-in check, removing a login and changing the reporting basis wait 24 hours instead of 7 days. Reopening a closed month has no wait. Destroying records and keeping fewer backups still wait 7 days.
- An owner who recovers a lost sign-in waits 24 hours instead of 48, and sensitive steps stay locked for 24 hours afterwards instead of 48.
- An owner's new passkey or authenticator app works at once, and an owner's device is remembered for a year instead of 90 days.
- When another board member confirms a board or staff member's new passkey, it works right away instead of after 24 hours.
- Confirming it's you lasts 30 minutes instead of 15. It is no longer asked for when closing an agenda topic with a reply, recording an owner's email or mail choice, or saving an address from the inbox.

## 0.198.0 — 2026-12-26

A new board member or reviewer gets a short list for the first month, decisions about to lapse come first, and a published announcement can be corrected or taken down.

### Added

- Getting started opens with a first-month list for the president, treasurer, secretary, other board members and architectural reviewers. Each line opens its page, and the Dashboard shows one line about it while the role is new.
- Search finds the how-tos by the words of the task and opens the steps on a page of their own. There are new ones, among others on moving a board meeting, correcting published minutes, waiving a late fee and leaving the board.
- A board member can correct a published announcement. The correction goes out as a new announcement and the old one links to it.
- An announcement can be taken down and put back. Owners no longer see one that was taken down; the board does. Emails and letters already sent can't be taken back.
- A reviewer who agrees with another reviewer's conditions votes for the same words with one press.
- My items has a Decisions waiting for you button.

### Changed

- The decisions page has Check my decisions, then Record my decisions for the board. Nothing is saved before the second button, and Change my choices keeps what was chosen.
- Decisions due within a week come before overdue items. Minutes and owner notices waiting for approval are listed with the other decisions.
- The outcome of an architectural review starts empty instead of on Approve. The page says when the votes don't match, when no plans are attached and which reviewer is being reminded.
- A long Waiting for you list shows the five most urgent items and folds the rest.
- After the first day, the reminder to add a second way to sign in is one line.
- Pages and messages say how many board members approve an owner notice under the current approval rule.

### Fixed

- The how-tos, the board guide and the board manual name the buttons as they are on the pages.
- The review of held messages says when the mailing behind a message was marked as mailed or not sent after the message was held. The warning never appeared before.

## 0.197.0 — 2026-12-26

People going to an event hear when it moves or is canceled, letters and texts are not sent twice by mistake, and letters name the board where no contact is set.

- Action needed: After installing, enter the contact for letters under Letters and certificates, if it is still empty. Without it, letters say to write to the board.

### Added

- Everyone marked Going is emailed when an event's time or place changes or the board cancels it, also people without a login. The reminder goes again for the new date.
- Sending the same urgent text again within a day, or mailing a letter that already went out, is refused until the person confirms that a second copy is meant.
- A letter the mail service cancels after accepting it shows on My items, with any mailing cost still on the owner's account.
- An email that arrives with more files than the Inbox takes shows the names of the files left out.

### Changed

- Letters refer to the board, not to a management office, when no contact is set.
- Owners who chose email and have no login receive a committee's announcement with its whole text.
- A violation notice says how to answer without a login and is addressed to everyone on the deed.
- Emails to people without a login no longer point them to My profile. Only emails that take no replies say not to reply.
- The agenda item for an architectural request that waits for a board meeting gives the date the request would be approved by itself, where that rule is on.
- The first ten failed answers of the help assistant a day don't count against a person's questions; later ones do.
- An executive session is no longer offered when a resolution is recorded by hand, because every owner can see a resolution.

### Fixed

- People who share a phone number or an email address get each reminder, text and email once.
- An email that arrives keeps everything its sender wrote, also answers between quoted lines and text after a photo. An attached email is no longer shown as the sender's own words.
- A letter to someone whose name can't be printed is addressed to "The Owner", and a letter with an unknown placeholder is refused with the name of the placeholder.
- The receipt of a refund that failed no longer says that the money was returned.
- The help assistant never says something is allowed when the rule it quotes forbids it, and compares whole numbers. A quote from a scan that nobody compared says to check the figures on the page.
- A signed form is added to an architectural request only while the request is open.
- A line typed into the emergency sheet while the server's encryption key is being replaced is no longer lost.
- A missing file no longer stops the virus scan of the files behind it, and opening one explains what happened.
- The daily matching of bank lines leaves a top-up that waits for a person alone.

### Security

- A plan on an architectural request can't carry the name of a signed form, which would have hidden it from the neighbors.
- Social Security numbers, employer tax numbers and names after a title are removed from questions before they go to the AI service.

## 0.196.0 — 2026-12-26

A unanimous written consent asks the directors in office now, a reversed monthly charge can be charged again, and closing a month asks only for the late fees and charges that are really due.

- Action needed: Before installing, open Community settings and check the month the fiscal year starts in. After installing, it can't change once a budget is adopted or a month is closed.

### Added

- A monthly charge that was reversed has "Charge again" beside it on the home's account. It posts the month at the amount now set for that month, dated that day, on the account of whoever owned the home for that month. It never happens by itself.
- Verify says when a signed document was replaced by a newer signed version, with the day.
- A person who sent a document for signatures sees on My items when someone asked to sign no longer can, and can replace them or cancel.
- The privacy policy also says how long the list of sent email, email people send in and a former owner's address are kept.

### Changed

- A unanimous written consent needs every director in office. Someone who joins the board while it is open is emailed and asked too, and someone who left without signing no longer holds it up. When the last missing signer leaves and most of the directors first asked have approved, the decision is recorded under the last person who approved it.
- A denial of an architectural request names the section of the governing documents it rests on. The section for the review period is no longer filled in for it. A denial voted at a board meeting names the meeting instead.
- Votes on an architectural request that already agree decide it, also when the board lowers the number needed after they were cast.
- The committee and staff can mark a project approved with conditions as complete only after the last day to appeal the conditions. The owner can do so at any time and is told that it ends the right to appeal.
- The first month of the fiscal year can't change once a budget is adopted or a month is closed. An earlier change is recorded in the audit log.
- Month and year close and Reconcile say in words whether the books are higher or lower than the bank, and say when only a bank account is missing from the books.
- The year-end owner credit no longer counts what the board wrote off as bad debt, unless the owner paid it later.

### Fixed

- Closing a month asks only for late fees that can be posted now, and says how many homes were late but owe none. It no longer asks for the monthly charge of a home that had no owner on the 1st.
- Minutes, their copies and recordings go by the day the meeting was held. They name who called it to order and who took the chair later, and mark a vote as by phone only when that was the member's last vote.
- Private written consents are in the board-only part of the next board meeting's minutes, also when the meeting was run live.
- An architectural request sent back for changes stays open through the last day the owner was told.
- The decision letter no longer prints a neighbor's answer about an earlier version of the project.
- A bank line that paid a bill can't clear a check as well, and a bill isn't entered by itself when that automation was changed while the bill waited.
- The guidance on Pennsylvania law beside the settings follows the text of the law more closely, among others on removing a board member, rejecting a budget and amending the Bylaws.

### Security

- After a sale, the buyer no longer finds the seller's messages on a violation notice in Search. The buyer's own photos of the fix no longer share a limit with the seller's.
- A request for changes to an architectural project never goes to an owner who has sold the home.
- Someone who enters the code of a paper from an executive session on Verify learns nothing about it unless they may open it.

### Maintenance

- Tests open every restricted page as a tenant, an authorized contact, a former owner, a committee member and someone whose roles ended.

## 0.195.0 — 2026-12-26

Emails about an architectural request after a sale reach only the owners it concerns, a bank reconciliation says when it can't be sure of a balance, and owners are told of their right to reject a budget.

- Action needed: After installing, a month whose reconciliation says it is not sure whether the bank's balance includes a line can't be closed until the bank's next balance arrives. To close it sooner, enter the balance from the bank statement.

### Added

- The notice of an adopted budget names the owners' right to reject it, with the last day and the vote it takes (68 Pa.C.S. § 5303(b)). A notice sent again after that day leaves it out.
- For 30 days after the board approves a capital project, its page reminds the board to tell every owner, with a link to write the announcement.
- Board agenda, Invoices, People, Reserve plan, Vendors, Tasks and Recurring deadlines have their "Add" button at the top of the page.

### Changed

- When a statement file brings a line for the same day as the bank's balance, the bank's next balance settles whether it was included. Until then the reconciliation says it is not sure instead of guessing.
- A returned payment stays in the bank account that holds its deposit until it is matched itself.
- Recording a payment of an invoice has no method picked beforehand, and the page confirms the amount recorded.
- An urgent text to a number that two owners share goes out while one of them still gets urgent texts.
- A meeting whose last day to send the notice has passed says so and what to do.

### Fixed

- A neighbor's answer to an architectural request counts only for the round it was given in, and two answers in the same moment are taken one after the other.
- A neighbor who answers on a page opened before the project was changed is asked to look at it again first.
- An approval email no longer asks for an acknowledgment the home already gave.
- A scanned architectural form with a file nobody can see stays in the Inbox for a person to look at.
- iPhone photos are converted before a record is locked, and many emails with slow photos no longer hold up one check of the mailbox.
- Two inspected places with the same name are told apart, and a volunteer's missed-turn and taken-over emails are each recorded and tried again.
- When two records of one person are merged, what either received about a vote is kept.

### Security

- The emails about an architectural request made before a sale never go to the buyer, and a payment text stops when its reader has left the account.
- A board member's email reply to an appeal notice waits for that person to confirm it in the portal.
- The server scripts' locks are in a folder only the server's administrator can open, and one masked copy is sent at a time.
- Undoing the Cloudflare set-up keeps the current order of other services' routes and uses only the rollback files of the same tunnel. It still restores the domain's records when the tunnel was deleted.

## 0.194.0 — 2026-12-26

Private matters stay closed in meeting packets and minutes built or filed earlier, interest on overdue balances keeps to the limit Pennsylvania law sets, and a restore or restart that is interrupted recovers cleanly.

- Action needed: After installing, open Community settings and check the yearly interest rate. A rate above 15% now charges no interest until the board sets a lower one.

### Changed

- Interest on overdue balances is at most 15% a year, the limit in 68 Pa.C.S. § 5314(b). Community settings takes no higher rate, and Fees and fines says when a rate saved earlier is too high.
- The cell number for texts of a former manager or board member who never had a home in the community is cleared 90 days after their last role ends. Contact retention and the privacy policy say so.
- A vote record gives the day the meeting was held. Records and certified copies made earlier keep the day they print.
- A reserve purchase that the board member who recorded it may finish alone is in that person's My items.
- The minutes page says when an earlier meeting was never marked as held, since a written consent can then be listed twice.
- When the portal can't tell who else is using it, it says so, and a restart or an update can still be asked for.

### Fixed

- A packet that could not be rebuilt after an agenda item was made private is tried again, and listed under Failed work if it still fails.
- "Everyone in person except" one member who joined by phone counts that member as present in certified minutes, and an officer without a board seat no longer counts toward the quorum.
- Approved minutes put back in the library never cover a correction uploaded at the same moment.
- Undoing a merge of two people keeps a seat's end reason that was changed since, and an office that would begin after a seat's new end never begins.
- Photos printed behind the Architectural Review Committee form keep their colors, and exchanged pages in a signed PDF are named.
- A restore that stops before the portal does, or whose portal does not start, leaves the server in a known state, and a second restart no longer disturbs one that is waiting.
- The off-site clean-up removes a backup whole or not at all, and stays with the storage it began with.
- A test email to the administrators alone is counted, and an inspection plan starts within ten years.

### Security

- Making an agenda item private rebuilds the packets of its meeting, the owners' packet included, and a packet drawn just before that is never saved over them. Only the newest build of a member's own copy or the auditor's copy can be downloaded.
- Each night, private minutes filed earlier are closed to members who were kept from a part of them.
- Changing the first lines of the emergency sheet asks for a fresh sign-in check, and a safe's combination is refused in more wordings.
- A file flagged by the malware scan is in the audit log whoever files it.
- Server logs hide a quoted secret in full.

## 0.193.0 — 2026-12-26

Emails, bills and work orders that arrive or go out through the portal are handled once and say truthfully where they stand. An email about a person's own private matter is closed to that person, with the bills it brought.

### Changed

- While paper ballots are out, and for 14 days after the vote closes, an emailed scan or photo that the portal can't look through waits for a person to press Read it and suggest. Scanned bills wait too during those weeks.
- A work order says when its email is still held, when it was sent once released, and when it was never sent.
- An emailed file opened as an insurance policy by mistake can be opened as something else.
- A capital project or an insurance claim saved from an older page changes only what that person changed.

### Fixed

- One file makes one bill, even when the portal restarts while the bill is made, and pressing save twice on a cost charged back to a home records one cost.
- An email is read whole or waits for the next day's allowance, and its retries count from the first try.
- A notice that is tried again reaches each person once, in the summary email and as a phone notification.
- An AI key that was deleted or has expired is reported as a refused key, and waiting mail is read once a new key is saved.
- Payouts to a bank account that used to be the main one are still found.
- The person who recorded a quote hears when its file is refused.
- Bill numbers, amounts and the warning about changed payment details are read exactly.
- A PDF cut into parts keeps every name its pages use.

### Security

- An email that brought a paper of someone's own private matter is closed to that person, Architectural Review Committee reviewers included, and so is every bill made from the same email until it is entered as an invoice.
- A neighbor's email about a board member's own home is closed to that member in the Inbox, with its sender, its files and any bill opened from it. The rest of the board reads it as before.

## 0.192.0 — 2026-12-26

When something the portal does by itself fails, it now tries again where that is safe, and tells the board only what it could not fix. A monthly statement email that was refused is sent again, and one that bounced goes on paper.

- Action needed: Nothing to set up. Once the test server has run this version for a day, shut it down for a night and start it in the morning: Failed work (search for it) then lists the night's jobs as ran late.

### Added

- Failed work, a page for the board and the system administrators, lists what the portal could not finish: what it means, what to do, and Run it again where that is safe. One person presses, and whatever was already sent or charged is skipped.
- What the portal could not fix alone is an item in My items, and the board gets one email for everything new, at most one an hour. When the background worker itself stops, the server still tells the board.
- A monthly statement the email service refused is sent again for six days, only to the people it was refused for. An address the email service refuses for good is not tried again. If nobody in a home could be reached, the board gets one item with the number of homes.
- A monthly statement email that bounces becomes one letter that month, for the owner whose address it was. It waits in Paper mail.

### Changed

- A failed background job runs again after 10, 30 and 90 minutes where it skips what it already did. Anything that writes to people waits for the daytime.
- A daily, weekly or monthly job that never ran because the server was off starts late, once.
- After a restore from a backup, nothing runs again by itself for a day, nor while the automatic jobs wait for the payments made since the backup.
- One reminder, digest or signed document that fails no longer hides the failure: the others still go, and the failed one is tried again.

### Fixed

- A job that a restart cut off no longer stays "running" and holds up the later ones.
- An announcement email that did not reach everyone continues with only those who missed it.

## 0.191.0 — 2026-12-26

Meeting notices say what will be decided, and votes that belong at an owners' meeting are held only there. An election without a quorum elects nobody. Owners hear when a violation hearing is set and what the board decided, and decisions typed in later carry the day they were made.

- Action needed: After installing, create any draft vote to amend the Declaration or remove a director again, with its owners' meeting chosen. Such a vote opens only once that meeting's notice was given.
- Action needed: Before the first real violation hearing, schedule one for a practice home and check its two letters.

### Added

- A violation hearing has a date, a time and a place, no sooner than the notice the board's rule asks for. Owners with a login are emailed when it is set or moved and when the board decides.
- The hearing notice and the decision each have their own letter, sent by email or paper mail from the violation's page, which says by when to mail the hearing notice.
- The holder of a home's proxy casts that home's ballot in the meeting's formal votes and amendment ballots, marked "by proxy".

### Changed

- A meeting notice lists the agenda, the proposed amendments and the owners' votes and elections. An owners' meeting without an agenda can't be noticed.
- A vote, amendment or election set after the notice went out needs a second notice that names it, and so does a notice whose letters were closed as not sent. The first notice's day stands for everything else.
- Notice counts from the day its letters are marked mailed. An owners' meeting's notice goes out no more than 60 days ahead.
- Votes to amend the Declaration or remove a director need a noticed owners' meeting, as votes to amend the Bylaws already did.
- An election keeps the quorum it opened with, and homes represented at the meeting count toward it. Without a quorum nobody is elected, and certifying waits until the meeting is marked held or canceled.
- A vote to reject the budget closes within 30 days of the budget's adoption.
- Two-thirds is counted exactly for removing a director and for capital improvements.

### Fixed

- Votes typed in after a meeting give the resolution, its number, the budget and its deadlines the day of that meeting.
- An owner's written answer no longer cancels the hearing.
- The waiting notice of a canceled or past meeting can no longer go out.
- A vote led by "Against" is shown as voted down, not passed.
- A capital improvement approved by exactly two-thirds of the homes can be linked to its special assessment.
- Resuming the automatic jobs after a restore says when an online payment is still being recorded, so nobody records it twice.
- Helpers are no longer told that a request is short of people once its time has come.

## 0.190.0 — 2026-12-25

Payments on an overdue balance follow the order the law sets, and paying a month in full never brings a new late fee. A payoff page for the closing goes with the resale certificate or out by itself. A new officer sees what to change outside the portal, and the tax deadlines name Pennsylvania's own 1099 copy.

- Action needed: Install this before the portal posts its first monthly charge. The new order counts for payments recorded from then on.
- Action needed: Before the first real closing, issue a payoff page for a practice home, print it and check who the check is payable to and where it is sent.

### Added

- A payoff page follows every resale certificate: today's balance, what comes due by the good-through date, the certificate fee, the buyer's capital contribution and one total to pay at closing, with where to send the money. The certificate itself is unchanged.
- Payoff page only, under Resale certificates, for a refinance or once the date has passed. It is free, due in ten business days, and issued in one step when the board or manager asks, never for their own home.
- Record the closing check, on the request's page, fills in the account and the amount. That payment has no check fee, and one check pays a page.
- For 60 days after an office starts, the officer's page lists what to change outside the portal, with links.
- The tax deadlines and the 1099 checklist name Pennsylvania's own copy (January 31), the IRS access code to ask for in November and, in the first year, what the previous manager paid.

### Changed

- A payment on an overdue balance pays interest first, then late fees, then collection costs, then the oldest dues (68 Pa.C.S. § 5315(i)), whatever the payer chose. Among charges that are not past due the payer still chooses. The total owed is the same either way.
- The payment page lists what a payment will pay before the owner picks a way to pay.
- A month, or a payment plan's installment, counts as paid when the owner paid it in full, although an older fee took part of the money. What the fee took is still owed. A plan ends when every installment was paid.
- Money the association refunded no longer counts as having paid a month.

### Fixed

- A closing check dated on the day of the sale stays on the seller's account when it is recorded from the payoff page.
- A month posted late and paid in full by its own later deadline brings no late fee.
- An old late fee paid from money sent ahead no longer brings a late fee for the last month that money covers.

## 0.189.8 — 2026-12-25

Follow-ups for the automatic collection notices, late fees and notices, and for the automations and expense claims of the last week. A hold on a home's account now stops everything up to the last moment, and a late fee is charged only when an owner really had the grace days.

### Added

- Any board member can open Automations and turn one off or decline it, whatever Board permissions says. Turning one on and changing its limits stay with the members who may change the community's rules.
- The claimant of an expense claim is told when their check is voided: not to cash it, and that the amount is owed again.
- The nightly backup warns when it has no off-site copy because the key to write one is missing on the server.

### Changed

- No late fee is charged for a month that fell late while the home's account was on hold, also after the board lifts the hold. The button that lifts it says so.
- A month posted after its due day gives owners the full grace days from the day it was posted before the portal charges a late fee by itself. While the portal charges them, Late this month lists the home from that day too. A list without the automation, and month close, still go by the due day.
- A bank payment counts for late fees from the day it was sent, not from the day its payment page was opened.
- When two owners of one home are involved in an expense claim, another board member decides, pays or credits it if one can. If nobody else can, the co-owner still may.
- A bank line that names a vendor is matched to a bill of that vendor, never to another vendor's bill of the same amount.

### Fixed

- A hold placed while notices, reminders or statements are being sent stops the ones not sent yet, up to the moment the mail service takes the letter. My items no longer asks anybody to mail a notice a hold stopped.
- A hold placed while nobody owned a home ends when somebody buys it, also when the sale is recorded late.
- A bank payment that fails or is returned brings a late fee back only when it would have paid that charge.
- Grace periods longer than a month still reach the month they belong to.
- An automation that is turned off, or whose limits change, while it is working saves and sends nothing more.
- The only board member can lift a hold on their own home. The page doesn't say why it was placed.
- The notice of a meeting canceled meanwhile isn't sent.
- The meeting packet is built again when a file on its agenda passes its virus scan. Draft minutes sent again for the next meeting carry the edits made since.
- A vendor certificate waits for the board when the vendor's address changed while the certificate was read, and the board is emailed when the reading can't start.
- An automatic paper statement waits when a deposit could belong to any of more than three homes. A charge dated later no longer counts as a jump in the balance.
- No bank transfer form is offered for an expense claim while a printed check for it is still open.

## 0.189.7 — 2026-12-25

What a practice run of the portal's first full year found. Statements and reminders ask only for what an owner still has to pay, reviewers of architectural requests are emailed before a deadline passes, and formal collection notices and late fees leave more room at the start.

- Action needed: After installing, tell the architectural reviewers that the portal now emails them when a review starts, and again 10 and 3 days before its deadline while they have not voted.

### Added

- Reviewers are emailed when an architectural review starts and before its deadline. The reviewers and the board are told when a request is approved because the deadline passed.
- An owner whose emailed sign-up link is about to run out gets one reminder with a fresh link, by itself, in the link's last two days. Links still last 7 days.
- An owner who paid ahead is told when a new assessment uses the money up sooner, in which month, by how much, and when to pay the rest.
- A friendly payment reminder reaches owners who chose email and have no sign-in.
- A former owner who still owes money sees the balance on the home page, with how to pay it.
- The first year's Form 1120-H worksheet and the 1099 list name the months the books don't hold.

### Changed

- No late fee is charged on a month paid ahead that is short only because the assessment was raised later. The difference is still owed.
- Formal collection notices count their days from the end of the grace period at the start, also for former owners. The Collections page says from which day. A home the previous manager already gave a formal notice keeps its place.
- Reminders to acknowledge an architectural approval end after 12 emails. The owner can still acknowledge it, and the board can take it off its list.
- Statement emails and reminders leave out a bank payment on its way, what an automatic payment will pay, and the later installments of a payment plan that is being kept.
- The weekly email to the board about owners who haven't signed up stops four weeks after it first goes out, unless somebody is invited or reminded again.

### Fixed

- A re-elected board member's next term can be recorded and approved while the present one still runs. It ends the present term on the day the new one starts.
- A vendor's next monthly bill is no longer reported as the same number typed twice.
- The yearly automatic payment's estimate takes off only the credit that is left after the months before it.

## 0.189.6 — 2026-12-25

An owner's first day, part two: setting up, paying and the first letter. Owners who already live in the community get a letter of their own instead of a welcome to the neighborhood, and no document uploaded for an architectural request counts until a person has looked at it.

- Action needed: After installing, open Letters and certificates, read "First letter for owners already here" and save it. If the board saved its own welcome letter, owners already here keep getting that one until then.
- Action needed: After installing, check in Settings, Community settings that "Request is deemed approved if not decided in time" is off, because the Declaration (§ 6.1(a)) asks for approval in writing. It is off unless the board turned it on.

### Added

- "First letter for owners already here" on Letters and certificates, with its own wording and preview. Invitations to owners who lived here before the portal opened use it.
- A photo, plan or permit chosen but not added to an architectural request stops the sending once and asks whether to add it or send without it.
- "Find a document" is among the tasks on an owner's dashboard.

### Changed

- When the review time of an architectural request runs out and a township permit was uploaded, the request waits at Check the permit until one committee member has looked at it. The owner is told not to start yet and that nothing has to be uploaded again.
- The setup steps count on from the three steps of activating the account. Afterwards the list is called "More to set up" and shows the same count on every page.
- Urgent texts need no second code when the owner confirmed the same number by text for signing in within the last hour.
- The step about statements and notices is one form, so Continue also takes the code from a text message. It says so when neither email nor mail was picked.
- Before the first portal charge the step about paying no longer says that checks are not accepted.
- A bank payment on its way is named first on the dashboard, ahead of the balance.
- A printed invitation has one QR code, the one that activates the account.

### Removed

- The setting "Accept neighbor acknowledgments read from scanned forms without a person checking". A person now confirms every signature read from a form.

### Fixed

- A refused payment amount opens the page at the reason.
- Owners asked to acknowledge an approval that still waits for the permit check are no longer told that they may start the work.

## 0.189.5 — 2026-12-25

Go-live steps that could fail without a word now say so, the first portal charge posts by itself, the owner import keeps every phone number and mailing address, and the owners' pages are easier to use on a phone, with large text, by keyboard and with a screen reader.

- Action needed: After installing, if a first portal charge date is already recorded, open Settings, Community settings and check that "Post the monthly charge automatically" says Yes.

### Added

- From two weeks before the first portal charge, My items tells the board when the message hold would keep statements back, or when nobody has chosen whether the charge posts by itself.
- With automatic posting off, the board is told in My items and by one email when a month is on no home from the 2nd on.
- The owner import adds the phone number and mailing address in the file to people already in the portal who have none on record. A different one is listed on the check, and the one on record is kept. They are told by email, as when the board changes their details by hand.
- The check of an owner import names each owner who may be recorded twice because the file has no email for them, and each phone number or mailing address it would not use.

### Changed

- Recording the first portal charge date also turns on automatic monthly posting, unless the board already chose yes or no. Clearing the date before anybody was charged turns it off again.
- In the owner import, an email that two owners share stays with the one who already has it in the portal, and owners whose middle names differ are two people.
- Owners can't be invited while sign-ups are closed. The page says so and how to open them. Board members and system administrators can still be invited.
- A printed invitation letter shows "Letter not mailed yet" until it is mailed.
- An appeal shows its answer, such as "Appeal denied", and an architectural request shows "Decision due" only while a decision is still to come.
- Volunteering deadlines at midnight read as the end of the day before.
- The pages about automatic payments say what they pay: the regular charge, never late fees or fines, and special assessment installments only when the owner includes them.
- Fees and fines lists the fees that are not charged in one place.

### Fixed

- "Post to every home" offers the current month while it is on no home, instead of the next one.
- An invitation that the message hold would have stopped is no longer shown as sent.
- An owner import no longer takes someone else for the only board member because their row has the same email, no longer adds a home to a record that was merged into another, and is no longer stopped by one phone number that can't be added.
- An owner whose printed letter was never mailed can be invited by email once an address is on record.
- A form sent with a mistake opens at the message that names it, and a refused common area booking keeps everything that was typed.
- On a phone the calendar menu stays on the screen, and more pages fit when the text is very large.
- Moving by keyboard, the item in use no longer hides behind the bottom bar, and a screen reader reads a choice's error with its question.

## 0.189.4 — 2026-12-25

An owner's first day, part one: activating an account and signing in. Invitations say what happened and what to do next, an owner who stopped halfway can go on without waiting for the board, and a printed invitation no longer reaches a tenant unasked.

- Action needed: Before printing invitation letters, add the owner's own mailing address for every rented home. The letters page now asks for it.

### Added

- An owner who stopped before choosing a way to sign in can have a new setup link sent to the email address they confirmed. Board members, staff, and anyone who ever had a way to sign in still ask the board.
- A printed invitation for a home with a tenant waits until someone adds the owner's own mailing address or confirms that the letter goes to the home.
- The whole board is told when a login is made at an owner's first email address that one board member recorded on the owner's page shortly before.

### Changed

- An invitation that was used, replaced or expired says which it is and what to do.
- A mistyped code from a letter stays in the box, and the page says what is wrong with it.
- The page that asks which owner you are no longer picks someone beforehand, and a co-owner's invitation names the person who asked for it.
- The second step of signing in asks only for what the owner has set up. The passkey page uses plainer words, and a new passkey is named after its device.
- On a phone, setting up an authenticator app starts with a button instead of a QR code.

### Fixed

- The box about setting up a passkey no longer appears again and again during sign-up.

### Security

- Printed invitation letters, with their code and QR link, stop working when the ownership ends, also on the day a planned sale takes effect. An owner who stays can still use the home's shared letter.

## 0.189.3 — 2026-12-25

Checks, budget figures, emails and letters, and recovery. A check that the bank has paid counts as cleared by itself, announcements and notices reach everyone they are for once, and a server that lost power in the middle of an update starts the portal again by itself.

- Action needed: After installing, print the emergency sheet again under System administration, Backups and recovery, because its words changed.
- Action needed: After installing, and before owners start signing up, turn on the Bounced email feature. Notices and statements to an address that no longer accepts mail then go on paper.

### Added

- Owners who chose email and have no sign-in receive the whole text of an announcement by email.
- An owner notice that bounces becomes a paper letter with Amazon SES and SMTP2GO too. The next notice to an address known to bounce goes on paper straight away.
- Statements go on paper, without the paper statement fee, while an owner's email address bounces.
- After a power failure in the middle of an update, the server starts the portal by itself after about 10 minutes. It never starts a portal that a person stopped or a restore that did not finish.
- The draft of next year's budget says which months its actual figures cover.
- The Form 1120-H worksheet shows money moved to the reserve on a line of its own.

### Changed

- A check matched to its line on the bank statement counts as cleared, with nothing more to press. One cashed months later is found by its number.
- People added to a conversation stay for the owners they were added under. After a sale the board can add someone again.
- A letter to co-owners goes to the owner who is still on the deed, at that owner's own address.
- Budget pages show the yearly contribution to the reserve and the November sweep on separate rows, and Other income shows what came in.
- An adopted budget keeps its monthly amount when the current year's amount is raised later.

### Fixed

- One refused address no longer stops an announcement for everyone after it, and a second try goes only to the addresses that were missed.
- Emails kept by the message hold are tried again for six days when the email service is down, instead of being marked as skipped. The page says how many wait.
- A failed statement email makes a paper statement only for the owners who were left without one.
- A bank line that already has a category can no longer be matched to a check or an owner's payment too.
- My account names the next yearly payment that will really be taken.
- Bills paid from the reserve no longer use up the operating budget, and the November sweep leaves borrowed money out of what goes back to owners.
- The Form 1120-H worksheet no longer counts money moved to the reserve as spent. It counts when the reserve spends it.
- A first installation waits while the empty database is set up, instead of stopping with an error.
- A backup and a restore work while the web site or the background worker is stopped.
- A restore no longer ends with a false mismatch on Records integrity.
- An update that changes the database goes on when only the off-site copy of its backup fails.
- An update that changes the database takes its backup first even when the web site is stopped. Only a stopped database prevents it.

## 0.189.2 — 2026-12-25

Corrections for the first import of owners, for homes that are sold, and for the hours after a restore from a backup. Daily jobs also catch up when the portal was off at the moment they were due.

- Action needed: After installing, make a new recovery kit under System administration, Backups. It now carries two more server keys.

### Added

- When a home is sold, the seller's open architectural requests close as withdrawn, and the committee gets one email.
- When a home is sold with a violation notice open, the notice goes back to Reported without a date and the board is told. The new owner sees nothing until the board presses Send notice.
- When a home is sold, a volunteer turn the seller still held opens again and the backup list is asked. The seller's answers, guests and volunteer slots for coming events stop counting.
- After a restore from a backup, automatic payments, late fees, reminders and most scheduled emails to owners wait until the portal has checked which online payments were made since that backup. With none missing they resume by themselves; otherwise the board gets the list and a sysadmin presses Resume automatic jobs.
- An update that changes the database takes a backup on the server first, by itself, whenever the database and the web site are running.
- Owner accounts and the draft budget say when a month was posted at the old amount, and when a home's monthly charge was reversed and not charged again.

### Changed

- Import homes and owners matches an email to a person only when the name agrees too. Two owners who share an email are both added, the second without the email, and the check page lists them.
- Item 10 of the resale certificate states every violation record of the home that was not withdrawn or marked cured, including one still under review and one upheld and later closed. The request page shows these lines before the certificate is issued.
- Item 9 of the resale certificate lists every insurance policy in force.
- The board can mark a notice cured after upholding it, and record a notice closed as upheld as put right, so the resale certificate stops stating it.
- The restore list marks backups made before the last change of the key-encryption key.

### Fixed

- Adding someone who already signs in to a home's deed makes that same person the owner, instead of a second record.
- Adding a spouse or a trust with Transfer to new owner no longer switches the owner who stays from email to paper.
- An architectural request is never approved by the deadline for someone who no longer owns the home.
- A change waiting out its notice period that can't be carried out ends as "Did not take effect" and the board is told. It no longer holds up later changes.
- The monthly charge, volunteer reminders and the rain watch catch up after the portal was off, and one storm that runs over midnight counts as one.

### Security

- The new owner of a home never sees the former owner's answers and photos on a violation notice, and the former owner sees nothing recorded after the sale.

## 0.189.1 — 2026-12-25

Corrections to payments and the books before owners pay through the portal. Automatic payments wait for the opening balances, a bank payment counts on the day it was sent, and refunds, returned payments and transfers to the reserve are recorded more exactly.

- Action needed: After installing, and before the first portal charge day, post the opening balances, or record in Community settings that no home has one. No automatic payment is taken from that day on until one of the two is done. My items asks for it from 14 days before.

### Added

- The setting Go-live: there are no opening balances to load, with its citation, for a community that starts with every account at zero.
- A month's charge posted more than a week after its due day is paid by automatic payment too. An email names the amount and the day first, and nothing is charged without that email.
- A refund shows bank and check payments received in the last 10 days, because the bank can still take them back.

### Changed

- Only the person whose card or bank account pays can change how often it is charged. Another payer of the home can still turn automatic payments off, and the person who pays gets an email.
- The month's interest is posted the day after the posting day, dated the posting day, so a bank payment sent that day counts in time.
- Credit approved for an online refund is kept for that refund while the account owes something, and later charges no longer use it up.

### Fixed

- Interest is no longer charged on what a bank payment sent in time pays while the bank is still working on it. If the payment fails in the same month, the interest follows.
- One transfer to the reserve that covers two months pays both, so what operating owes the reserve is no longer too high.
- Bank payments returned after they were recorded, and refunds made while the portal was offline, are picked up more reliably.
- A bank statement uploaded twice can't add its lines twice: lines that came in since the preview are marked and unchecked.
- A refund paid by check is taken back only by voiding the check, never by reversing its entry.
- A refund that Stripe shows as made is not asked for a second time. My items and the request's page say to cancel the request instead.
- The time limit of the assessment lien reads four years, as in the Uniform Planned Community Act, instead of three.

### Security

- A scanned certificate waits for the board instead of being read by Gemini, because it could be a W-9 with its tax ID.

## 0.189.0 — 2026-12-25

The portal can send the first two collection notices, post late fees and send the standard notices of an adopted budget or a board meeting. Every part is off until the board turns it on, and anything unusual still waits for a person. A home can be put on hold so that nobody writes to it by mistake, and a late fee now always needs the board resolution that sets it.

- Action needed: After installing, no late fee can be charged, by hand or by the portal, until the board resolution that sets it is recorded as the citation of the late fee amount in Community settings.
- Action needed: After installing, late fees that post automatically today stop. To go on, a board member proposes Post the late fees on Settings, Automations, and another board member approves it.

### Added

- Collection notices: on working days the portal can send the collection policy's reminder email, first notice and second notice, on paper and by email. The final notice and everything after it stay with people.
- A home with an open billing question, a payment plan, a payment on its way, a high balance or a board member in it waits for a person, and the page says why. Where waiting is enough, nobody is asked. Old bank information stops the whole day; too many notices for one day go out over the next ones.
- Hold collection for a home: hardship, a dispute, a bankruptcy or a payment on its way. The board or the manager places the hold; only the board lifts it. No reminder, notice or late fee goes out while it stands.
- Late fees can post by themselves within limits the board approves: the highest fee, the most homes in a month and the age of the bank information.
- Adopting the budget or calling a board meeting can send its standard notice, by email and on paper together. The estimated cost shows at the decision. Annual and special owners' meetings are never included.

### Changed

- A late fee can't be more than the amount the board set, and can't be charged in the period without late fees at the start.
- A home on hold gets no paper statement by itself, and in a bankruptcy no monthly statement email. A person decides whether to write.

### Removed

- The setting Post late fees automatically. An automation with limits and a second board member's approval takes its place.

### Fixed

- A bank payment sent inside the grace days counts on the day it was sent, so no late fee is charged while it is on its way. If the payment fails, the fee follows.
- When the grace days end in the next month, the late fee is posted then. Until now that month was never charged.

## 0.188.0 — 2026-12-25

An approved expense claim can be credited to the claimant's homeowner account instead of being paid out. One reimbursement request can hold several items, decided and paid in one step. Nobody approves, credits or pays their own claim, also as the only board member.

- Action needed: After installing, note that expense claims made by the only board member wait until another board member can sign in.

### Added

- An approved claim can become a credit on the home's account: the claimant asks for it on the claim and agrees to what it means, and another board member credits it. The claimant can ask to be paid instead until then.
- Undo the credit takes back both the account's side and the claim's payment, with a reason, and the claim is owed again.
- One reimbursement request holds up to 10 items, each with its own amount, date, expense category and receipt. The board decides them together, and can decline a single item with a reason.
- One check, bank transfer or credit covers everything approved on a request, and one bank line matches it.
- An approver can move a claim to another expense line before anyone has approved it. The budget is checked on the new line and the claimant is told.

### Changed

- Whether a claim needs a second approval goes by the request's total, not by each item.
- The Disbursement register lists a credited claim as credited, no cash. Bank balances, deposits and cash flow leave it out.
- A bank transfer for a claim is refused while a printed check for it could still be cashed: the check is recorded and voided on Checks first.

### Security

- The claimant, and whoever entered the claim, never approve, decline, credit or pay it, also in setup mode or as the only board member. An owner of the same home never credits it.
- A former owner's login, which is read-only, no longer withdraws an expense claim.

## 0.187.0 — 2026-12-25

The portal can prepare board meetings and take routine board steps by itself: booking bank lines it has seen before, sending complete home change requests to review, acknowledging owners' requests, drafting next year's budget and counting the recovery test as the restore drill. One board member can finish small things alone. Every part is off until the board turns it on.

- Action needed: After installing, confirm the year's meeting calendar, then open Settings, Automations, and turn on the parts the board wants. A second board member approves each one. The restore drill part can be turned on once a recovery test has passed.

### Added

- Prepare board meetings: a set number of days ahead, the portal puts what waits for the board on the next meeting's agenda, drafts the notice to owners, builds the packet and lists what is missing. A person sends the notice, and motions, votes and minutes stay with the board.
- Learn how to book bank lines: a line that people booked the same way several times becomes a rule for that bank account and amounts near those seen. Only money out. The board gets a list of new rules each month.
- Check home change requests in: a request with every required item goes straight to the committee's review. A request with something missing, or made from paper or an email, still waits for a person.
- Answer routine owner requests at once: the owner is told that the request arrived and is offered documents about it that every owner may open. The request stays open until a person answers it.
- Draft next year's budget: each line is the higher of this year's budget and spending, and at least what the contracts in force cost. The board changes and adopts it.
- Count the quarterly recovery test as the restore drill, for 100 days after it passed.
- One board member can finish a small journal entry, a small charge to a home or a board letter's wording, and a standard payment plan can start without another approval. Each has its own switch and, for money, its own limits.

### Changed

- When complete home change requests are checked in by the portal, the committee's time to answer starts at once, so it also ends sooner.

### Security

- Letting one board member finish small things has its own approval rule: another board member turns it on after a passkey or app check. Each use asks for a fresh check and is emailed to the board. The reserve fund, transfers between funds, refunds, write-offs, the Annual Board Letter and a member's own matters keep their approvals.

## 0.186.0 — 2026-12-25

The portal can mail the monthly paper statements by itself, and ask vendors for a missing W-9 or a new insurance certificate. Each part is off until the board turns it on in Settings, Automations, and anything unusual still waits for a person.

- Action needed: After installing, nothing changes until the board turns a part on. Before Mail the paper statements can be turned on, send one batch of statements through PostGrid by hand and look at what arrives.
- Action needed: The emergency sheet will show as out of date, because one of its steps is now clearer. Print it again.

### Added

- Mail the paper statements: each month's batch goes to PostGrid once the month's assessment is posted, up to the cost the board set for a batch. The whole batch waits, and the board is emailed, when it costs more, is much larger than the last one, or is mostly out of the ordinary.
- One home's statement is held back when its balance jumped, a deposit at the bank may be that owner's payment, its account is with the attorney, or its address can't be used. My items lists each with the reason.
- Ask vendors for insurance certificates and W-9s: a vendor is emailed its secure form before its certificate runs out, or when its W-9 is missing, and reminded twice. My items says when it doesn't answer.
- Accept a vendor's clear insurance certificate: the certificate is read and compared with the vendor's record, what it typed and the board's minimum cover. One that isn't clear in every point waits for the board, with the points listed.

### Changed

- While the portal asks a vendor for a certificate, the board isn't reminded about the same one.
- A statement that was held back can be marked as not needed, though not by a board member for their own home.

### Fixed

- A restore goes on when its safety backup is complete on the server but can't be copied off-site, and says so. Until now, a new server set up from the recovery kit refused every restore.

### Security

- A vendor's W-9 isn't sent to be read, because it holds a tax ID: a form that asked for one, or a certificate file whose text shows one, goes to the board.
- A board member with a declared interest in PostGrid can't turn on or change the mailing of statements.

### Maintenance

- The programs that read uploaded files start the same way on every test computer, and a check finds one that wouldn't.

## 0.185.0 — 2026-12-25

The portal can take over the routine steps of paying and matching bills: entering a clear bill, approving one the board already agreed to, and recording its payment from the bank statement. Every part is off until the board turns it on, and anything unusual still waits for a person. An invoice can be moved to another expense line when it is approved, and there are clearer rules for a bill approved by whoever entered it.

- Action needed: After installing, a bill entered by a board member needs somebody else to approve it, unless they are the only board member. To allow it for small bills, open Settings, Approval rules, Approve a vendor invoice, and set May approve a bill they entered, up to.

### Added

- Settings has an Automations page: every automation with its switch, its limits, what waits and what it did lately. Turning one on or raising a limit needs a second board member; any board member can turn one off at once.
- Enter and submit clear bills: an uploaded or emailed bill that reads clearly, from a vendor whose bills the board has approved before, becomes an invoice waiting for approval.
- Approve routine bills: for each vendor, the board sets the expense line, the expected amount, a tolerance and a yearly limit. A bill inside all of them is approved when it is submitted, if the portal read it itself.
- Record bill payments from the bank statement: a bank line that names one vendor and is exactly its open bill, or all its open bills together, is recorded as the payment. Other lines wait under Bank payments to check on Invoices.
- The President and the Treasurer can each set a tolerance within the most the board approved, and the board is emailed. Board permissions says who may.
- An approver can move an invoice to another expense line first. The change is recorded and the budget is checked again.

### Changed

- Whoever entered, sent in or submitted an invoice needs somebody else to approve it, except up to a limit the board sets for this, or while they are the only board member. Each such approval asks for a fresh passkey or app check and is marked.
- Setup mode no longer lets somebody approve a bill they entered themselves.
- The invoice page names who can approve instead.
- Decisions waiting for you shows each invoice's expense line, and refuses an approval when the line has changed since.
- The bank feed's automatic match no longer gives a line that names one vendor with an open bill to another vendor's payment of the same amount.

### Security

- Nobody approves a bill of a vendor they are, are paid by or have a declared interest in, at any amount, also as the only board member.
- A bill that prints bank or payment app details, or comes from a vendor whose details changed lately, always waits for a person.
- A bill of an amount the bank already paid to its vendor, booked as an expense without a bill, is pointed out when it is entered and always waits for a person.

## 0.184.0 — 2026-12-25

Outside services that are topped up in advance, such as Twilio, can be matched from the bank statement: the top-up is the expense. The board first says how each service is paid, and nothing is entered for one that somebody still pays personally. The emergency sheet can be printed with the places where each login is kept, typed in instead of handwritten.

- Action needed: After installing, a board member opens Outside service costs and answers How each service is paid. Until then no service's monthly bill is entered as an invoice, also where that was already switched on. Reject or void any invoice listed there that the association doesn't owe.

### Added

- Outside service costs asks how each service is paid: topped up in advance, billed afterward, or not on the association's account yet.
- For a service topped up in advance, a rule says which bank lines are its top-ups, the expense line, and the most for one top-up and for a month. Another board member approves it, and from then on the portal books each top-up within the limits by itself.
- Only exceptions are shown to the board, on the page and in My items: a top-up over a limit, one that looks already entered, one that was undone, and money coming back.
- The emergency sheet's lines for where each login is kept can be typed in, on Where things are kept, and are printed on its back.

### Changed

- A service's monthly bill is entered only when the board says it is billed afterward, from the first month the association pays.
- PostGrid's bills can be entered as often as they come, each with its own number and dates. The page lists the mailings that are not on a bill yet, and a mailing is on one bill at most.
- PostGrid's mailings enter no invoice while PostGrid is topped up in advance or not on the association's account yet.
- A bill, an uploaded bill or an expense claim for the same money as a booked top-up is pointed out before it is approved.

### Fixed

- A bank rule no longer books a payment of an approved invoice as a second expense when the bank line names the invoice's vendor.

### Security

- The emergency sheet's typed lines are saved encrypted, are shown and printed only for a system administrator after a passkey or app check, and what looks like a password, code or key is refused.

## 0.183.1 — 2026-12-25

Approvals of a vendor count only for the record they were given for. Papers about a board member's own matter are withheld in more places, and a server update that was put off is checked again by itself.

### Changed

- When a vendor's record changes, earlier approvals stop counting and those board members approve again. Approvals given before this update count as before.
- A board packet for a coming meeting is made again overnight when a paper in it became withheld from one of its readers. Packets of past meetings stay as they are.
- "Check and send the minutes" shows in My items to everyone who may do it.
- A server update that was put off during a network outage is checked again after a restart and every week.
- An update started by hand on a server that runs a release taken back says so and installs nothing.
- Correction to the notes of 0.177.1: a former owner with no working email and no mailing address is not told of a balance. My items tells the board instead.

### Fixed

- While a corrected certified copy of the minutes waits for its malware scan, the earlier copy, still valid, can be downloaded.
- A board packet is made again even when a document in it was archived since, or when the member who built it no longer serves.
- A volunteer whom the runners take off a list counts as one who dropped out, so the runners hear again once the place is filled.
- A deed change that keeps the owner's account keeps the hours at which it was first recorded.
- An opening balance moved to another owner's account by a backdated sale still counts as loaded.
- A sole board member can read the records that were withheld from them while there were other members.

### Security

- The PDF record of a private decision is closed at once to the board member or manager whose own matter it is.
- The scan reader takes work only from the portal's worker, never from a program inside its own container.
- On a server where a restore stopped halfway, no server task starts, and new backup keys are kept beside the earlier ones.

### Maintenance

- Tests that run over midnight no longer mix two days.
- The clean-up script for test databases refuses a server address that is not written plainly.

## 0.183.0 — 2026-12-24

Architectural (ARC) decisions are plainer. A denial says not to start the work and shows how to appeal, once, by the deadline. An approval letter asks for the acknowledgment in a box under the decision. A neighbor's objection stands out to the people who decide. Text messages are no longer only for homeowners.

- Action needed: After installing, print one ARC denial letter and one approval letter from a test request and scan each code with a phone before mailing real ones. Each should open the request after sign-in.

### Added

- A denial's letter has an "If you disagree" box with the appeal deadline, the steps and a code that opens the appeal form.
- One reminder email goes out a week before the appeal deadline, while the denial has not been appealed.
- Board members who may decide an appeal are emailed when an owner files one, and are asked in My items until they vote.
- Household members, tenants, view-only contacts, board members and the manager can sign up for urgent texts without owning a home. Reminders and payment texts are only for owners and household members.
- Whoever checks an ARC paper form that came by email sees who sent it: the requester, a homeowner by name and home, or an address not on the association's records.
- The Text messages card on My profile says what is missing when there is nothing to switch on.

### Changed

- Every denial letter and email says in plain words that the work is not approved and must not start.
- A denial is emailed to the applicant and to the home's other owners who chose notices by email.
- The appeal is a section of its own at the top of the request, with a required reason that the board reads before it votes.
- A request can be appealed once. The board's decision on the appeal is final, and the letter, email and page say so.
- An approval letter asks for the acknowledgment in a bordered box with a code, right under the decision. Letters already sent print as they did.
- A neighbor's objection has a red label and comes first on the request, objections on signed paper forms included. Reviewers also see it in the review queue, in My items, beside the vote form and in the board packet.
- Reviewers who are not recused read a neighbor's whole comment on the request.
- The texting terms and the standard privacy policy say who can get which texts.

### Security

- The link to a home or the role is read again before every text, so texts stop when it ends.
- Texts also stop when the person's login is switched off.
- A board member recused from a request is not pointed to its objections: no notice, no mark in the queue, nothing in My items and no email.

## 0.182.0 — 2026-12-24

iPhone photos (HEIC) and WebP pictures can be uploaded wherever a photo is taken, and are kept as ordinary JPEGs. The paper form neighbors sign for a home change (ARC) request now prints with the request's plans and photos behind it.

### Added

- HEIC, HEIF and WebP photos are accepted on ARC requests, signed neighbor forms and permits, violations, owner requests, receipts and bills, claims, paper ballots, the document library, Add a document, profile and sign-in page pictures, and in email sent to the association's inbox. Each is turned upright and kept as a JPEG. The original file is not kept, except inside an email that brought it.
- The paper neighbor form a person prints from an ARC request is followed by the plans and photos a neighbor sees online, each page labeled with the form's reference and the file's name. A file that cannot be printed is named on the form with the reason, and the form can also be printed without them.

### Changed

- A refused file says what to upload instead, such as saving a drawing as a PDF, and an email in the Inbox says why a photo in it was not kept.
- The mailed neighbor form and paper reminders go without the plans and photos, so postage does not rise, and say where to see them.
- The ARC vote and appeal forms say that the owner reads the comments given with a decision, approvals included.

### Fixed

- A damaged HEIC photo in a vendor review is refused with a message instead of an error page.

### Security

- A HEIC or WebP photo is opened only after a clean malware scan, in a separate process with limits on time, memory and size, and the portal's own processes no longer let such a process read their settings.
- Plans and photos are laid out for printing in a separate, limited process, without links, scripts, attached files or a photo's location, and each printed file is recorded as a download.
- An emailed amendment ballot stays in the Inbox for a person when another photo in the same email could not be kept.

## 0.181.0 — 2026-12-24

A vendor's bill or a home change (ARC) request that arrives by email can open as a filled-in form. The portal reads the email and its files, says what each one looks like, and a person checks the form and saves it. Nothing in an email saves, approves, pays or answers anything by itself.

- Action needed: After installing, a board member confirms on Outside service costs that the Gemini key is on a paid Google plan, if nobody has. Then open Community settings, Association inbox: add a topic address for bills, such as invoices, tagged Vendor bills, and press Read documents beside it and beside the ARC address. Run the inbox connection test to see that both addresses arrive.

### Added

- An email in the Inbox lists its documents, with what each one looks like and one button that opens the matching form filled in: a bill, a contract, a quote, an insurance paper, a bank statement or a document for the library.
- Each topic address has a Read documents switch, off until the board turns it on, for mail that arrives from then on. Any other email can be read with Read it and suggest.
- A new type of topic address, Vendor bills, which is never in the list of addresses owners are given.
- An ARC request by email opens Make it a new item with the project, its type, the home and the owner filled in, and shows the home's open requests first. A paper ARC request can also be uploaded to Add a document.
- A bill or a request written only in an email's words is read too, and a bill becomes a PDF of that email.

### Changed

- A forwarded email is kept whole: the part under the forwarding line is no longer cut off as an earlier message.
- An email stays in the Inbox until each of its documents is saved, and then says where each one went.

### Security

- A bill from a sender who is not known for that vendor, or from an email with signs of phishing, must be confirmed on its form, and the approver sees the same warning.
- Files are read only after a clean malware scan and only on a Gemini key confirmed as paid, except that an insurance page or a bank statement a person opens may be read during the 14 days the portal gives the board to confirm the key. Reading by itself is limited for each sender, each day and each month.
- When a file filed from an email is a paper of a private agenda item about a board member's own matter, the email, and any other email with the same file, is closed to that member as the paper is in the library. The auditor sees no email that holds a paper of an executive session.
- An email that carries an amendment ballot's reference or code is never read by itself, also when its safety scan was late.
- The privacy policy names the email that is read by Google Gemini.

## 0.180.0 — 2026-12-24

Restarting the server or the portal, or installing an update at once, now warns when someone else is using the portal. The help assistant can look up a board member's "why" or "what if" question in the board's manuals and quote them.

### Added

- Restarting the server or the portal, or installing an update at once, says who is using the portal by type of member and whether a live meeting is in progress, and asks for one more check of a box before it goes ahead. A restart or an update scheduled for the night is not held up.
- Board members in Board Mode can ask the help assistant why something works as it does, or what happens in a case: where no guide or document answers, it looks in the board's manuals and quotes them, with the manual and section. Each member sees only the manuals their role covers.
- On a test portal, the help assistant can be scored on made-up questions with the portal's own Gemini key. This counts toward the monthly AI limit and is refused on a live portal.

### Fixed

- The help assistant's steps for meeting notices and budgets point to the notice's own page for who approves it, and say that a board member marks the minutes approved.

### Security

- For the restart warning, the portal keeps one short-lived record for each signed-in browser: the login, the type of member, phone or computer, and the latest moment of use. No page, address or name is shown, and the record is removed on signing out or half an hour after the last use.
- The help assistant never quotes the manuals to owners, and leaves out passages about sign-in security, keys, servers and how the portal is built.

## 0.179.7 — 2026-12-24

Bank statements, insurance pages, scanned papers and signed forms go to Google Gemini only once a board member has confirmed that the portal's key is on a paid Google plan, as vendors' bills already do. A portal that already reads them goes on for 14 days after the update, and says so where the board will see it.

- Action needed: After installing, a board member opens Outside service costs within 14 days and confirms that the Gemini key is on a paid Google plan. If nobody does, these papers are entered by hand from then on, until someone confirms it.

### Changed

- PDF bank statements, insurance declarations, scanned documents, the governing documents and signed neighbor forms wait for the same confirmation as vendors' bills. My items tells board members the last day they are read without it, and so does each page that reads them.
- A new portal, or one whose Gemini key is saved or removed on Keys and connections after the update, asks at once instead of after 14 days.
- When papers are not read, the page says what to do instead: a bank statement can be imported as a CSV or Excel file, and a scanned document is still read by the portal's own reader.
- A board member can answer that the key is on a free plan, which stops these papers at once.

### Fixed

- Reading a scanned document again while Gemini is busy or can't be asked keeps the lines the board has already checked.

### Security

- On a free Google plan, Google may use what is sent and people may read it. After the 14 days, no paper that can name an owner is sent on a key whose plan nobody confirmed.

## 0.179.6 — 2026-12-24

A printed pay code that stopped because an owner signed up now says so and offers to sign in and pay. Papers attached to a private agenda item are closed in the library to the board member the item is about, and several steps that one board member may finish alone always ask for a sign-in check.

### Added

- A pay code that ended because an owner of the home signed up says so and offers Sign in to pay. Any other code that no longer works keeps its earlier message.
- Volunteers on a backup list are told when a turn ended without being marked done.

### Changed

- A board member can only decline the disposal of a record withheld from them because it is about their own matter. Other board members propose and confirm it, and where too few others may see the record it stays as before.
- Statements sent through DocuPost wait while it is uncertain whether a letter was mailed, so no home gets two. My items asks someone to look the letter up first.
- Backup schedule counts every off-site copy, not only the sixty listed.
- Minutes the portal mails by itself are recorded as the portal's act, with the member in whose name they went.
- A volunteer who agrees to terms on an outdated page is asked to read them again.
- The rain watch shows as failed on System administration when the weather service refuses the key or its monthly reads are used up.

### Fixed

- Approved minutes that an earlier release replaced with a file made from the agenda are filed again as the newest version when the agenda is published again.
- After-storm and urgent-finding emails that failed are sent again once, and only to the people who missed them.
- A common area that was renamed keeps its past inspections under the name it had then, and a new area with the old name never shows them.
- A sole board member's own refund leads to the sign-in check instead of a refusal with nothing to press.
- A refund request that is already decided says so first.
- The weather page keeps the night picture for an evening storm.

### Security

- A board-only document attached to a private agenda item is closed in the library to the board member or manager the item is about, until it is also attached to an item they may read. Attaching a general board document to such an item closes it to them too.
- A board packet no longer holds papers for a member from whom the library withholds them. That member gets their own copy without them, whoever built the packet. The manager gets one too, without a private item that is their own matter.
- Approved minutes of an executive session, filed on a document attached earlier, are closed to members who stepped aside since.
- Removing stored original emails, turning Anonymous mode off, noting a money difference in the books and any proposal that takes effect at once always ask for a sign-in check when one board member may finish them alone, and are recorded for the board.
- The scan reader stops any program a scanned file left running.
- The update log hides the whole of a secret value that follows two backslashes.

## 0.179.5 — 2026-12-24

A board member who is recused from a private item no longer reads how it stands, on its page, in its vote record or in the activity log. A restore that fails half way leaves the portal stopped and says what to do, and the assistant explains how to turn off automatic payments, also while payments are off.

### Added

- The assistant has steps for turning off automatic payments, shown when that is the only thing left to do with them.

### Changed

- A vendor is approved as the page showed it. When its record changed meanwhile, the page asks the approver to read it again, and it says when insurance has expired or is below the board's minimum.
- The assistant offers steps for paying only while payments can be taken.
- A volunteer whose place was taken while their login was on hold is told by email.
- The daily check against the payment service fails when it can't read every page, instead of stopping early, and looks further back for a payment with no balance line.

### Fixed

- An owner vote whose total is over a spending limit is filed as a capital improvement, also when one phase of it is said to be under the limit.
- A certified copy of the minutes is called ready only once it can be downloaded, and the earlier copy stays valid until then.
- An officer without a board seat is no longer counted as a board member in certified minutes where the settings allow such officers.
- Someone taken off a volunteer list keeps a yes for work that has begun or is due that day at no set time.
- Each person who corrects the minutes of an executive session reads back their own correction.
- The note that a permission for Amazon email is missing stays until someone tests the keys or a day has passed. The hourly check no longer clears it.

### Security

- A private item about a board member's own matter shows that member its title only. The vote record, its copy in the library, the Verify page, the votes in the activity log and the email that the vote closed are withheld too. A sole board member still reads everything. A document attached to the item is still listed in the library, so keep papers about a board member out of it.
- A disputed phone vote about a board member's own private matter is shown to, and settled by, another member.
- A conversation with the assistant ends when the board changes what a role may do.
- The assistant removes names from a question before it is stored, also before its library is first built.

### Maintenance

- When a backup and the safety backup both fail to load, the portal stays stopped, and restarts, updates and set-up scripts wait until a restore has finished.
- An update run by hand skips a release that was taken back and goes on to the newest one still there.
- After a change of the server's key for service keys is given up, service keys can be saved again at once.
- The development clean-up drops only test databases on its own machine and keeps every commit.

## 0.179.4 — 2026-12-24

Reminders the mail service failed on are sent again instead of being marked as sent. A recorded online payment is never undone by an older answer from the payment service, insurance money typed twice counts once, and the server's scripts no longer get in each other's way.

### Changed

- Deadline reminders and volunteer reminders are tried again for about three hours when the mail service fails, and the email about a month not posted the next day. They are marked as sent only once somebody got them.
- An estimate is approved on its own quote file. When that file can't be used, the page asks for the quote again.
- A refund of the same amount as a card surcharge still owed back is refused, with the reason.
- An update of the portal waits while another one is still running, then starts by itself.
- The daily check against the payment service closes its earlier items once no difference is left, and a proposal whose difference went away can still be answered.

### Fixed

- A payment already recorded stays recorded when an older answer arrives, and the page says that nothing was charged only after asking the payment service.
- An automatic charge that got no answer is never sent again until every page of payments was read.
- Ending automatic payments because the payer lost access leaves a set-up made a moment later alone.
- A refund or a dispute is always shown to the board, also when storing it failed at first. A surcharge refund closes its item only once it went through.
- Two people working on the same project, change order, claim, contract or request at once can no longer change an approved budget or a closed claim, go past a contract's total, or take a budget below zero.
- Insurance money recorded twice within ten minutes, or typed by hand and then linked to its deposit, counts once.
- A charge-back's rule is always printed whole on the statement, pressing twice makes one charge-back, and one moved to the buyer after a sale can be reversed.
- A monthly deadline on the 31st keeps its day after a shorter month.
- A work order that the message hold keeps back is no longer shown as sent, and neither is a test email.
- The disbursement register shows the Sign button only to someone whose signature is accepted.
- The inspection plan finds its next date when the plan starts more than two years ahead.
- When a closed month reopens, a bank import matches the lines the bank feed has word for word first, and a line a person left out stays out.

### Maintenance

- Server scripts change the settings file one at a time, and a script that only restarts the portal keeps the version it was running.
- A masked test copy is uploaded only when its export finished, and its temporary database is reported gone only once it is.
- The disaster recovery test passes only when its copy is gone and the portal has its result. A backup's checksum is uploaded last.
- The Cloudflare set-up's rollback changes only the portal's own routes, and a missing zone or a tunnel that is down fails its check.

## 0.179.3 — 2026-12-24

Bank feeds count every line once and never change a closed month. A request to reverse a bank import can be taken back or refused, so it no longer holds up the month close. Owner setup totals hide more small numbers, and minutes of a meeting held on another day than planned use that day's board.

### Added

- A request to reverse a bank import can be closed without reversing it: the person who asked takes it back, or a board member refuses it, with a reason.

### Changed

- More numbers on the owner setup totals read as hidden, so that nobody's choice can be worked out from the others.
- A list of bank lines longer than the portal can read is refused instead of cut.
- A bank connection can't be removed while the server's own settings still hold its key.
- Minutes and their certified copy take attendance, offices and quorum from the board of the day the meeting was held, also when that is not the planned day. The attendance log shows roles as of the same day.

### Fixed

- A bank feed stopped, or a connection removed, while the bank was answering stores nothing.
- The same bank ID in two accounts of one statement file gives two lines, and an import says how many lines it really added.
- A bank balance read during the day is not taken as that day's closing balance.
- A match on an item of a closed month can't be undone until the month is reopened, and an import checks the closed months again before it stores its lines.
- Bank sync waits behind a refresh instead of being dropped, and a job that could not be started is not shown as waiting.
- A board member who approved a capital project's budget can approve it again after the budget changed.
- An edit form opened before a deadline was marked done no longer changes the deadline.
- A task can be given only to someone who can open it.
- Reading an insurance declaration accepts a printed zero where zero makes sense, and a package policy's figures fill only a package form.
- Compare portals reads the standard approval wording, project types that differ only in capitals and account numbers with a dot correctly, warns about a test portal that can charge real money whatever the other file holds, and adds no account to the chart.
- Compare portals does not save a file that is too large to be read back.
- Resolutions are found by the citation as the page shows it, and words the board wrote in a citation stay.
- The notes of a waiting update keep every skipped version and their action steps, and say when they are shortened.
- A server restart that was given up is reported on its task.

### Security

- A second run of the server's set-up script never replaces the secrets of the first.
- The server's file watch covers the backup key once it is made.

## 0.179.2 — 2026-12-24

Off-site backup copies follow the Backup schedule wherever their storage was set up. Decisions on vendor reviews are recorded only on what the page showed, results of server tasks are not lost when the server stops, and minutes, neighbor reminders, records retention and the masked test copy get corrections.

- Action needed: Before installing, open Backup schedule and read how many off-site copies would be removed. The page counts the newest 60 copies only. The first nights after the update may remove many, up to 31 each time the clean-up runs. To keep more, raise the numbers under Keep off-site, or add a bucket lock rule in Cloudflare for a copy to keep.

### Changed

- Off-site copies are kept and removed by the Backup schedule page also when the storage was set up on Keys and connections. A pause, the safety backups and the smallest number kept apply as shown there, and one run of the clean-up removes at most 31.
- Records retention lists a document the reader may not open without its name, file name or reason, and does not tick it.
- Compare portals says before saving which sections can't be read and are left out of the file.

### Fixed

- A removal of an old off-site backup that stopped halfway is finished on a later night, and every stored version of the copy goes.
- The result of a server task or an update is told again when the email did not go out because the server stopped.
- A vendor review decision made on a page that is out of date records nothing, and the page asks to read the review again first.
- Merging two people leaves no gap when the kept record's seat, role or contact starts later than the duplicate's.
- A member suspended by one person alone still counts as able to approve a vendor until a second member confirms the suspension.
- A neighbor reminder goes only to an owner who can open the review page. A home sold since then is asked on paper.
- Published minutes go on paper, once, to an owner whose email failed and who chose paper since. When no approver may send letters any more, another serving member who may can send them.
- A certified copy of the minutes says before signing that a file has a password, has too many pages or can't be read, and "everyone except" a member reads that member as absent.
- Publishing an agenda again after its live minutes were approved keeps the approved file and text.
- A vote, election or survey that is refused while opening reads as not opened.
- Verify no longer calls pages missing or out of order that it did not read in a very long signed copy.
- A finished move of the files is no longer reported as failed when its last progress note can't be written.
- The help assistant reads a size such as "12x9 feet" as 12 feet by 9 feet.

### Security

- The masked test copy replaces a word in lower case unless it stands in a field where the portal itself writes codes.
- The nightly records scan and a move of the files can't bring back a file the other has deleted.

### Maintenance

- The audit log says for each try how many minutes emails went out and how many did not.
- Tests and review notes say "the owner" instead of a name.

## 0.179.1 — 2026-12-24

A step that one board member may finish alone now always asks for a sign-in check. Scanned documents are read in a small container of their own, away from the portal's keys. Former owners' statements, mailed statements, the weather page and the help assistant's answers get corrections.

### Added

- The board and the sysadmin are told how many files the Cloudflare R2 bucket holds that the portal does not know, after files are moved there.

### Changed

- The only board member gets the approve button on their own charge-back, claim, write-off, payment plan, capital contribution or account change, and pressing it asks for the sign-in check. With a second board member, nobody decides their own.
- A step that is already decided says so before any sign-in check.
- The weather page says the chance of rain or snow in the next hour when it is under half, and names the kind that keeps coming.
- An exact answer and guidance for the help assistant can't share a question or a wording. Saving the second is refused and names the first.

### Fixed

- A former owner whose emailed statement failed gets it on paper, also when a letter to another former owner was made at the same moment.
- The last page of a mailed statement always carries the last lines of the activity with the balance.
- A certified statement no longer asks the reader to go paperless.
- A home's page gives both days when part of a statement mailing went by hand.
- A closed project shows no buttons on its change orders.
- A reminder to mark a project complete that failed at one of two addresses is tried again at that address only, for three days.
- A document deleted after a move to Cloudflare R2 that stopped halfway is deleted there too.
- A failure of the backup email service clears once its delivery reports can be read again.

### Security

- Where the rules let one board member finish a step that otherwise needs a second person, also buying an investment, the sign-in check is asked even when that rule's own check is off. Without it the step waits for approval.
- Scanned documents are opened in a separate container without a network, keys or settings. The update starts it by itself. While it is away, readings wait and are tried again, and the rest of the portal is not affected.

### Maintenance

- An update stops with its own reason when the installation folder has a name the settings file can't hold.
- The off-site lock check and the cash flow forecast read everything as of one moment.

## 0.179.0 — 2026-12-24

The board and the manager get one place to add any document. The portal suggests what it is, opens the form that belongs to it filled in, and a person checks and saves it. The real monthly bills of Twilio, Amazon and Cloudflare can become invoices for the board to approve.

- Action needed: After installing, a board member opens Outside service costs and chooses the expense line and the vendor for each service whose bills the portal should enter. Nothing is entered until then.
- Action needed: After installing, try Add a document with a real contract, quote or letter, and compare what the form shows with the paper.

### Added

- Add a document, on the dashboard and on Documents: upload a bill, contract, quote, insurance paper, bank statement, letter, notice or anything else to keep. Google Gemini suggests where it belongs, and the form that already does that job opens filled in.
- Nothing is filed, sent or shown to owners until a person saves the form. What is saved follows the same rules and approvals as something typed in.
- File it by hand keeps a document away from Google Gemini. The person then chooses what it is.
- An unfinished upload is seen only by the person who added it, and is deleted after 7 days.
- Bills of outside services as invoices: once the board has chosen an expense line for Twilio, Amazon or Cloudflare, the portal enters one invoice for each finished month and submits it for the usual approval. It never enters an estimate, and it approves and pays nothing by itself.
- A service's bill that looks already entered is held until a board member says which one it is, or enters it. Whoever approves it is told that it looked already entered.
- PostGrid's monthly bill can be uploaded as a PDF. The month and the total are filled in for a person to check.
- The help assistant guides people through adding a document and entering the services' bills.

### Changed

- The public privacy policy says that documents added this way are read by Google Gemini.

### Fixed

- A bank statement file with a made-up row number can no longer hold up the portal, and a file that can't be read leaves no unfinished import behind.

## 0.178.0 — 2026-12-24

A page shows what each outside service costs by month. Any vendor's bill can be uploaded: the portal reads it and fills in a draft invoice for a person to check. An invoice typed in by hand gets the same warnings about duplicates and changed vendors.

- Action needed: After installing, a sysadmin adds the permission `ce:GetCostAndUsage` to the portal's Amazon user, so the page can show Amazon's own figures instead of an estimate. The steps are in the system administrator's manual, section 5.16.
- Action needed: After installing, a board member opens Outside service costs from the Finance overview and confirms that the Gemini key is on a paid Google plan. Until then an uploaded bill is not sent to Google, and its invoice is filled in by hand.
- Action needed: After installing, to see Cloudflare's charges a sysadmin creates a Cloudflare token that can only read billing and saves it on Keys and connections. This is optional and free.
- Action needed: After installing, the board or a sysadmin types in the prices no service can report, such as the domain name and the bank feed, on Outside service costs.

### Added

- Outside service costs, for the board and the sysadmin: this month and the five before it for Twilio, Amazon, Cloudflare, Stripe, PostGrid, Google Gemini and any price typed in. Each figure is marked Billed, Estimated or Typed in. The page never enters an invoice or changes the books.
- The bills of Twilio, Amazon and Cloudflare are read once a week, or with Read the bills now. A bill that can't be read says why and what to do.
- Upload a bill on the Invoices page: a PDF or photo is scanned for malware, read by Google Gemini and shown beside a filled-in form. Nothing becomes an invoice until a person saves the draft, and it then needs the usual approval.
- A bill that asks for payment to another name or address, prints new bank details or looks already entered can't be saved until the person confirms the warning. The board member who approves sees it too and writes why.
- The help assistant guides people through uploading a bill and reading the service costs.

### Changed

- An invoice typed in by hand that looks already entered, or whose vendor's record changed lately, asks for the same confirmation.
- The public privacy policy says that vendors' bills are read by Google Gemini.

### Security

- Vendors' bills go to Google Gemini only after a board member confirms that the key in use is on a paid plan, where Google does not use what is sent to improve its products. A new key asks again.

## 0.177.2 — 2026-12-24

Whoever approves a vendor reads what changed and whether another vendor has the same name. The runners of a volunteer list can take someone off it, a document sent for signature can always be completed, and opening balances, voting letters and server updates get corrections.

### Added

- The runners of a help-when-needed list can take someone off it.
- The page to sign a document links to the page the signature goes on.
- Weather is one of the hourly tests on System administration: a refused key or a used-up month shows there.

### Changed

- The type of work of a vendor in use changes only when the board approves. "Send the vendor the form" asks which work the form is for, and nobody is reminded while the vendor waits for the board.
- Whoever approves a vendor reads whether its type of work changes, what changed since it was sent without the form, and whether another vendor has the same name or a conflict of interest on record.
- An online service or a utility is asked for no insurance or W-9 on work orders or in the unusual payments check.
- A document to sign has at most 450 pages, so its signed copy with the certificate always fits.
- Codes by phone read "available once owner accounts open" until the board opens sign-ups.

### Fixed

- Loading opening balances names the homes that were left out, on the page and in the "Took effect" email, and says what to do for a home with one of two entries reversed.
- The first upcoming charge is never shown before the portal's first charge day.
- A box below zero is left empty in the 1099 file for the IRS.
- A home's paper voting letter is never prepared twice when two sends run at once. An email about extra voting time that did not go is tried again when the message hold ends meanwhile.
- A scanned document with too many pages no longer offers a second reading, and making its page pictures has a time limit.
- A volunteer place taken over from someone on hold is never filled twice, and the shift page says when its event was canceled.
- Two signatures placed on a document never touch.
- A server set-up script that has to undo says whether the earlier settings are back, and keeps the copy when they are not.
- A checked release that was taken back on GitHub is not installed from System administration, and a newer version on the server is never replaced by an older one.
- A restored portal sends email only once the site answers, and a file store move says when the tunnel did not start.

### Maintenance

- Board letters in a masked test copy keep a matching fingerprint. The test tools keep each run's failed tests apart and remove a stopped job's test database after a day.

## 0.177.1 — 2026-12-24

The help assistant finds its step-by-step guides from everyday questions. The member who runs a meeting never reads private notes about their own matter. Former owners always hear of a balance, two people never overwrite each other's minutes, and server updates, automatic payments and vendor checks get corrections.

### Changed

- A board member who chairs a meeting no longer reads or changes the private notes about their own matter: in the meeting, on the shared screen, in the minutes or in the filed PDF. Another board member finishes those minutes, and My items tells them.
- Members present without voting are named by number in the result email, the minutes and the archive.
- The help assistant picks from the list of guides itself, so everyday wording, contractions and typos no longer leave it without an answer.
- Several tasks asked about at once are each shown, in working order, and the assistant names who does the parts that are not the reader's.
- New guides cover a new vendor's first invoice, a repair, a home sale, the annual meeting, the monthly dues, a new board member, and voiding or correcting an invoice.
- Each person who sends a reworded motion is told when its record's figures changed since, not only the first.
- The approval count on the Board agenda list is as small as the rest of the row.
- An automatic payment that could not be looked up for two weeks is told to the board, and is followed until it has an end.

### Fixed

- An edit to the minutes from an older page is refused and shows what was typed, so two people cannot overwrite each other.
- The minutes of a whole executive session include the chair's general notes.
- A former owner whose statement email failed gets their own letter, also when a co-owner's was already made. My items names a statement that reached somebody neither by email nor on paper.
- A home sold twice in one day shows each owner the records of their own hours, and a first owner keeps the morning they bought.
- No line can be added to a budget while the board is deciding on it.
- The annual letter says "Not kept in the portal" for the reserve of a year before the books started, instead of $0.00.
- Printing and issuing a vendor's check take turns, so two people cannot do both at once for one invoice.
- A vendor's sign-up link stays valid when only the note about its email failed, and an email that was held back is shown as held back.
- An emailed paper ballot of several pages that could not all be read stays in the Inbox.
- A server update kept during a Cloudflare outage is checked again until its tunnel could be checked, also after updates were paused.
- Minutes whose chair left the board are listed in My items for another board member.
- The off-site lock check says that it could not test a lock when the refusal gives no reason and the storage reports no number of days it keeps files.

### Security

- An account recovery is not finished on the strength of a board alert that only asked a member to sign in.
- A member recused from a private item never reads the shared notes or action items, however the minutes' headings are edited, also once the item was taken off, tabled or sent to another meeting.
- For a home sold twice in one day, a letter names the owner of that hour, and the yearly summary mailed to the last buyer leaves out the middle owner's records.
- Secrets written in several quoted pieces are hidden whole in the update log.

## 0.177.0 — 2026-12-23

Inspections keep the checklist they were begun with and never lose what two people write at once. Sign-in, letters, refunds, the automatic payment note and the System administration page get corrections.

### Added

- Where the board's documents make an owner pay for damage to the stormwater facilities is a setting, used when an inspection finding starts a violation. It starts at Declaration § 3.3.
- The list of questions put to the help assistant can show only those it could not answer.

### Changed

- An inspection keeps the checklist and places it was begun with. A later change to the plan applies from the next inspection.
- Notes and reports can be added to a filed inspection after its plan is retired. A records package covers at most five years.
- An answer typed in Helper insights after someone else answered the question opens with both texts, so nothing typed is lost. An exact answer and guidance for the assistant are never joined.
- Helper insights shows how often a helper is asked, and how well it answers, only when three or more people use it.
- The System administration page shows "Not reported" when the server has not reported, instead of saying that all is well, and its count covers everything on the card.
- A letter that DocuPost could not confirm keeps its mailing open until someone has looked at the DocuPost dashboard and marked it.

### Fixed

- Two people who save the same inspection no longer undo each other's answers, and a problem marked urgent keeps its mark.
- An inspection email that failed is sent again for three days, only to those who missed it. An inspection opened during a rainy day takes the day's later, larger total.
- The note about what automatic payments leave owed counts a bank payment already on its way, and says past due only of what stays.
- A vote about a capital improvement said to be over one limit counts as a capital improvement vote, whatever other limit it is under.
- A storm that the weather service names only in words shows as a storm.
- A refused step on a sole board member's own refund is no longer recorded as taken.
- The code page says how to get a new sign-in code, and the sign-in pages say when the portal has trouble sending email.
- Documents attached to votes, elections and surveys are switched off together with the feature.

### Security

- Sign-in codes and password reset links are sent just after the page answers, so the time it takes says nothing about whether an address has an account.
- The vendor form reads nothing of an uploaded file for a browser that did not open the link or is over the limit.

## 0.176.0 — 2026-12-23

Owners can end automatic payments and remove a saved bank while online payments are off, and pages and emails say plainly when no payment is taken. A statement mailed to one home on its own now carries its own pay code, and letters and statements sent through PostGrid no longer hold hidden text where PostGrid prints the addresses. Corrections to texts, paper mail, volunteer sign-up and statements follow.

- Action needed: After installing on the test site, send one home's statement with the PostGrid test key and check on PostGrid's dashboard that it is not canceled, and that the statement has its own pay code. Send no real letters or statements through PostGrid before that.

### Added

- While online payments or automatic payments are switched off, My account shows a small card to cancel automatic payments or remove a saved bank.
- Sending a document by paper mail a second time asks first, and says whether the earlier copy was sent, is with the mail service or still waits in Paper mail.

### Changed

- Yearly automatic payments are not offered for a home once its sale is on record. Monthly payments stay available.
- Closing or reopening volunteer sign-up ends the offers and trades still waiting for an answer.
- An emailed statement speaks to someone who has not finished setting up a login as to someone without one, as the mailed statement does.
- The voting choices for an architectural request at a board meeting leave out a decision that could not be recorded, such as an approval while a permit is missing.

### Fixed

- Letters and statements sent through PostGrid no longer hold hidden text where PostGrid prints the addresses. PostGrid canceled a test statement with "Content found overlapping address region", and that text is the likely reason.
- A statement mailed to one home on its own, also one of a past month, has its own pay code and QR code on the copy that is mailed.
- The foot of a page no longer shows a line with nothing under it, and a long charge name on a statement no longer wraps for its month.
- With live payments off, the Keys and connections page, initial setup mode and the emails to the board say that no payment is taken, and switching off what was already off says that nothing changes.
- The server's check of the Stripe key accepts a live key that waits for live payments to be switched on.
- When the text service does not answer in time, the page says that a code may still arrive instead of saying that none was sent.
- Payment reminder texts stop as soon as the board switches them off, and a long batch stops when the evening comes.
- An urgent text held before opening stays urgent when the community's name changes, and an urgent text sent over the end of a month counts in the month it finished.
- Turning on texts from a page opened before the board switched them off explains that nothing was changed.
- An automatic payment held because its amount grew is no longer described as paying the month.
- Open invoices as of a past date include those closed later.
- The step for urgent texts in Finish setting up is done only once urgent texts are on.
- The photo file of a removed profile picture is deleted later when the file store does not answer the first time.
- Collection cases no longer offer to reprint a notice or post legal costs after the home was sold.

### Security

- The password lockout counts an IPv6 network as one address, as the other sign-in limits do.
- A live key that is held back can only cancel a saved payment method or close an unpaid payment page. Everything else still needs live payments on.

## 0.175.1 — 2026-12-23

Approved minutes can be given to a bank as one certified PDF, and the help assistant guides people through the portal step by step.

### Added

- Certified copy for a bank (PDF), under a meeting's Minutes once the board has approved them. It lists each board member with the office held on the day of the meeting and whether they were present, the minutes, how and when the board approved them, and the Secretary's certificate.
- The Secretary checks who attended and signs. The board and the manager can then download the copy, which is also kept in the board's Certified minutes folder.
- Uploaded minutes keep their own pages and get a cover page. Minutes of a live meeting are printed in full.
- The bank can check a copy on the Verify page, by uploading it or by typing the code printed on it.
- Asked how or where to do something, the help assistant shows numbered steps with a button to the page. About 160 short guides cover owners' tasks, meetings and votes, the board, finance, home change requests and server settings.

### Changed

- The help assistant offers a guide only to someone who may do the task. In Homeowner Mode a board member is told to switch to Board Mode for the board's tasks.

### Security

- Only the Secretary can sign, or the President while no Secretary can sign in to the portal. No copy is made for an executive session, or of minutes that only the board may read.

## 0.175.0 — 2026-12-23

Meeting minutes give each board member's office, pages no longer add reminders to check with counsel, the board sees where owners stop while setting up their account, and the live and test portals can be compared setting by setting.

### Added

- Meeting minutes name each board member with the office held on the day of the meeting, such as "Jane Smith, Treasurer". Minutes already assembled, approved or published keep their text.
- Site use opens with Owner setup: how many owners started, finished or left partway, the step they left on, and what became of the email or mail choice and automatic payments. These are totals without names, and small numbers stay hidden.
- Compare portals, under Settings, shows what is set differently on two portals, the chart of accounts included. One portal saves a small file and the other opens it. The file holds no service keys, people, homes or balances.

### Changed

- Pages, settings, the setup wizard and the Help guides give the law reference and the rule without a reminder to check with counsel. Steps a lawyer takes part in, such as a collection case or a lien release, still say so. Decisions recorded with the old words are shown without them.
- The people listed in the minutes, and the quorum, are the board of the meeting day, so minutes published after an election do not list the new board.
- The privacy policy and Help say that the board sees totals of how owners finish, skip or leave each set-up step.

### Fixed

- Someone who joined a meeting by the portal's link is shown in the minutes with a time.
- Publishing an agenda again after the minutes taken live were approved no longer adds a second list of who was there.

## 0.174.0 — 2026-12-23

Decisions are recorded only on what the page showed, merging two records of one person keeps the endings already recorded, and the clean-up of old backups leaves safety backups alone. Corrections to forms, background work and the server side follow.

### Changed

- A vendor review, a capital project on the Decisions page, the register import and a planned sale refuse a choice when the item changed since the page opened, and show it again. The other choices on the page still go through.
- The off-site copy of a safety backup, made before a restore, is no longer removed by the portal's clean-up. A deletion rule set on the bucket itself still applies.
- When no email about a finished server task could be sent, the portal tries again every ten minutes for a day.
- A planned sale says before it is recorded when the person may not send invitations or record a forwarding address.
- Loading the demo data either finishes or leaves nothing behind.

### Fixed

- Merging two records of one person keeps the endings already recorded for homes, board seats, offices and roles, and undoing a merge restores them.
- An owner's history of a home they sold includes requests made on the morning of the sale.
- A budget line keeps its saved category when it is opened for editing, and words typed while the live meeting saves are saved too.
- A part of a page is no longer replaced over unsaved words without asking, and its forms work after it is replaced.
- A background task that finished while the portal was checking for stopped ones stays finished.
- A legal hold keeps every backup made on the day it was placed.
- Removing an old backup from a bucket that keeps versions removes the stored versions as well.
- Putting releases on the test server first works without giving the web server access to the backup bucket.
- Comparing two versions of a document stops after a few seconds when they repeat the same lines too often.
- The help assistant keeps the condition that follows a measure in brackets, such as "six (6 ft.) if the committee approves".

### Security

- Whoever added a vendor can't approve it alone by recording the other board members as conflicted.
- A legal hold and the signatures page never name a document to a board member who may not open it.
- Checking a signed document reads the file in memory only, and refuses one that is too large before reading it.
- A helper conversation is offered for sending to the board only while the person's access is the same as when it was held.
- The masked copy for the test server also replaces names and notes written in lower case in imported history and in vendor forms.
- Clearing former owners' contact details looks again at each person before clearing, so someone who has just come back keeps theirs.

## 0.173.0 — 2026-12-23

More emails that fail are sent again, and only to those who did not get them. What a vote is about is fixed once it opens, and corrections to architectural requests, signatures, stored files and vendor approvals follow.

### Added

- A vendor nobody is waiting on can be set aside with Not adding this vendor on its page. It stays on the list, inactive, and can be sent the form later.
- An appeal of an architectural decision can be approved with conditions.

### Changed

- Neighbors asked again after a project changed get their own reminders and their own deadline. A reminder sent by hand never gives more time.
- The motion of a vote at a meeting, and the outcome it stands for, can't be changed once the vote opens or after it. While it is open, the board can withdraw it and open another.
- An annual meeting proposed too soon to give owners their notice moves to the first meeting day that leaves enough time. A date typed for one already scheduled is refused.
- Whoever added a vendor does not approve it, also when someone else sent it on, as long as enough other board members can. The rule's exceptions stay the same.
- Switching Vendor onboarding off says how many vendors are not approved yet, and their pages say why they can't be paid.
- The helper permits a size, a count or a time limit only when the governing document it cites gives the same figure.

### Fixed

- Approved minutes, a request sent back for changes and a township permit asked for are emailed again when they fail, and only to the addresses that did not get them. A renewal or completion reminder that reached nobody is tried again too.
- A home without a mailing address no longer holds up the annual letter or the minutes for the other homes.
- When a changed document can't be sent for signature, the earlier signing stays open and the library keeps its current version.
- A signed copy of a document of the greatest length allowed is made with its certificate pages.
- A form taken off an architectural request is no longer read or confirmed, and a renamed project type keeps its permit rule for older requests.
- A committee member who changed their vote at the board meeting is counted with the new vote.
- An insurance policy that excludes a kind of cover shows that cover as missing.
- A step on the Annual Board Letter from a page opened before someone else's change is refused instead of overwriting it.
- Files added or deleted while the file store is moved are carried over, and deleting a file after a move also tries to remove the copy the move left.
- A vote never opens on a document that was disposed of under the retention schedule, or once its last candidate has withdrawn.

### Security

- The programs that read scanned documents run without the server's keys, and the background worker that starts them closes its own memory to them.
- A pay code stays ended when the person who left a home's account comes back to it, and a phone sign-in check counts only for the code it answered.
- Inviting a vendor refuses a tax ID or an account number in its name or services, like the other ways of adding one.
- The database permissions that protect permanent records hold under any search path.

### Maintenance

- The reference documents describe placing signatures and the kinds of volunteering.

## 0.172.3 — 2026-12-23

Approval pages in initial setup mode no longer lose their Approve button when the last sign-in check is too old, and the weather page says what the next hour brings and shows rain, snow, sleet and ice apart.

### Changed

- Charge-backs, journal entries, Stripe differences and loans between funds let the person who started them finish alone where the approval rule allows it, after a passkey or authenticator check. Before, they always refused. A charge-back on one's own home is still refused.
- The weather page says in a sentence what the next hour brings and when, counted from now, and draws its bars on a fixed scale of light, moderate and heavy. The minutes the forecast does not reach yet are named.
- Both weather charts show rain, snow, sleet, freezing rain and a wintry mix apart, each with its own pattern and color, and a key of those drawn.
- The current weather details come in three groups: rain and snow today, wind and sky, and air. The 48-hour chart prints the chance of rain or snow over its bars and names each new day.

### Fixed

- In initial setup mode, every approval page shows Approve to a board member who may finish the step alone, and asks for the passkey or authenticator check when it is pressed. This covers 28 more steps, among them invoices, reimbursements, journal entries, loans between funds, charge-backs, capital projects, removing a login and owner notices.
- A person who entered an invoice or recorded a capital contribution is no longer offered a Reject or Decline button that would be refused.

## 0.172.2 — 2026-12-23

One home's statement, sent on its own by mail, is now the letter itself, with no page before it saying it is enclosed. A vendor added without the vendor form waits for the board's approval, and faults left by the last releases are corrected.

- Action needed: After installing and before the next live mailing, send one home's statement with a PostGrid test key and look at the preview: the address, the amount due and how to pay are on its first page.

### Changed

- One home's statement, or a former owner's, sent on its own has the address, the amount due, how to pay and the Go paperless box on its own first page. A statement for a past month or year asks for what is due on the day it goes, with that date beside it, and a yearly summary asks for no payment. Notices keep their letter, and so does a copy printed here with the USPS tracking barcode.
- While Vendor onboarding is on, a vendor added without the onboarding form stays inactive until the board approves it. Vendors already active are not affected.
- An answer the helper gives with the board's guidance never waives or permits something unless a governing document or setting it cites says so about the same thing. Otherwise the helper has no answer and offers the board.
- A question still unanswered after the board's guidance comes back to the list on Helper insights, marked so. An exact answer to it is added once the guidance is taken down.
- Someone who recorded or already approved a settlement, a change order or a project, and may finish it alone once the rule's days have passed, is asked for the sign-in check instead of being refused.
- Voting emails say to sign in and no longer promise an identity check.

### Fixed

- A former owner's letter that was marked not sent can be made again, a double click makes one letter, and a failed letter no longer sends the emails again.
- In initial setup mode, a vendor's approval page always shows Approve to a board member who may finish it alone, and asks for the passkey or authenticator check when it is pressed.
- The check of a mailed statement covers both copies of a certified mailing and is made again when a refused letter is retried.
- A home's statement history says which letters were held back, also in combined mailings. Marking a held statement as mailed says when its paper statement fee could not be charged.
- The notice that a yearly automatic payment was not made is tried again unless it is held for that person, and never goes to someone whose ownership starts later.
- The backup email service counts an email even when the work around it was undone, an older failure never replaces a newer one, and the Email card says when its delivery reports cannot be read.
- Copying the setup takes the email sender along when its keys are only on the server, and a service saved for later never replaces the sender in use. A guide file from a newer portal is refused.
- The pages after a payment by code offer automatic payments only while they are on.
- The cash forecast reads all its figures at one moment.
- Very long contact details and portal addresses are printed whole on statements.

### Security

- An address, name or list of services typed for a vendor is refused when it holds a tax ID or an account number, however the vendor is added or changed.
- A portal folder whose name has a dollar sign or number sign and ends in a backslash is no longer written to the server's settings file, where it would leave a quote open.

### Maintenance

- The test runner pytest-xdist is updated to 3.9.0.
- The runbook says what to check before going back to an older version once letters, live payments or pay codes are in use.

## 0.172.1 — 2026-12-23

The board can click where each signature goes on an uploaded PDF. Volunteering gains two more types of activity: shifts on a set date, and a list of neighbors to ask when help is needed. Online services become vendors without insurance or a W-9.

- Action needed: For an online service still waiting on the vendor form, open its page under Vendors, choose Continue without the form with the work type Online or software service, and approve it as the Approval rules page asks.

### Added

- Send for signature has one more choice, Where I click on the pages. The PDF opens page by page, and each signer's signature goes where the sender clicks; it can be dragged, moved with buttons or arrow keys, and removed. Nobody is asked to sign until Send is pressed.
- A document whose signatures are not all placed yet waits under Not sent yet on Signatures. Only its sender sees it, and it is deleted after a week. An uploaded PDF is filed in the library, board only, when the sender goes on to the pages.
- A new kind of work for vendors, Online or software service (no work on site), needs no insurance or W-9. Such a vendor, like a utility, is not sent the vendor form and goes straight to the board for approval. One already waiting on the form can be moved with Continue without the form on its page.
- A new volunteer activity starts with its type: take turns, shifts on a set date, or help when needed.
- Shifts have a day, a time and a number of people. Neighbors sign up while places are left, leave until 48 hours before, and get a reminder a week and a day ahead. A shift can belong to a calendar event, whose page then links to it.
- For help when needed, neighbors join a list. The committee asks the list for help on a day, and each person answers I can help or Not this time. Such an activity can also ask by itself after heavy rain; this is off until it is set.
- The committee records who helped on a shift or a request, with a note and photos. The people who helped see that record.

### Changed

- A changed version of a document sent for signature keeps each signature where it was placed. The earlier signing is canceled only once the new one is sent.
- The vendor list says Not needed, in place of Not recorded or No, for insurance and a W-9 that a vendor's kind of work does not ask for.

### Fixed

- A PDF that cannot be read, or is too long, is refused before it is filed in the library.

## 0.172.0 — 2026-12-23

When Amazon SES cannot take an email, SMTP2Go sends it, so sign-in codes still arrive. Board letters and Signatures are in the side menu, with the Annual Board Letter as one type of board letter, and the board can give the helper guidance for questions it could not answer.

- Action needed: If email is sent with Amazon SES, check on Keys and connections that an SMTP2Go key is saved and that the sender's domain is still verified in SMTP2Go. Without the key there is no backup, and email works as before.

### Added

- With Amazon SES sending and an SMTP2Go key saved, SMTP2Go is the backup. It sends what Amazon SES refuses or cannot be reached for, except a message refused for its content or size, and the portal goes back to Amazon SES by itself once it answers. When it is unclear whether Amazon SES took an email, or it asks to slow down, only sign-in email is sent through SMTP2Go.
- Email that can wait, invitations included, uses at most 100 a day and 700 a month of SMTP2Go's free allowance. The rest is kept for sign-in email.
- System administration says whether the backup is ready or in use, since when and why, and how much was sent through it. The Outgoing email check fails while it is in use, and a test email never passes because of it.
- An unanswered question on Helper insights, or a new entry in the Community guide, can be given guidance instead of an exact answer. The helper follows the guidance in its own words, below its rules on privacy, money and approvals. The guidance is not listed for owners.

### Changed

- Board letters and Signatures are in the board's side menu under Publish & decide, after Announcements, and on its overview. They were on the Association overview.
- The Annual Board Letter is one type of board letter. Board letters lists both types, with finished letters and the years not being sent below, and New letter offers both. Its steps, approval and sign-off are the same, and old addresses still open.
- Board letters stays when Electronic signatures is switched off, with the Annual Board Letter only.

### Fixed

- A question about one's own account, such as when the next payment is, is answered from the records and is no longer listed as a question the helper could not answer. A login that is not on a home's account is told so.
- Removing the key of an email service that is not in use no longer removes the sender address that the other service uses.

## 0.171.5 — 2026-12-23

Mailed statements have a small "Go paperless" code beside the address, and How to pay shows the address and the pay code in large type. Account numbers and secrets are recognized in more forms, and several smaller faults are corrected.

- Action needed: After installing and before the next live batch of statements, send one batch with a PostGrid test key, print a preview at full size and scan both codes with a phone: the pay code and the small Go paperless code beside the address.

### Added

- A statement mailed through PostGrid has a small "Go paperless" box beside the address in place of the full email box. For a home without a login, and for a former owner, its code starts an email to the board with the account number as the subject; for any other home it opens the email notices page. The full box stays when the board's contact has no email address or a very long one.

### Changed

- How to pay on every statement, mailed, printed or emailed, has fewer words, and the address and the pay code are its largest text. The credit card surcharge is still stated there.
- The page for paying without signing in says beside the surcharge that it is never more than the cost of accepting the card.
- On a statement mailed through PostGrid, the paper statement fee is stated beside the amount due.
- A Board letter wraps a long address on up to six lines, and the letter's page says when the address is cut short or may not show in the envelope window.

### Fixed

- Someone who may act alone can finish an insurance settlement or a change order that they approved when it still needed a second approval; their pages and My items offer the step. A second approval that cannot count is refused before any sign-in check.
- The notice that a yearly automatic payment was not made is sent again only to the people it never reached.
- A board member transferring their own home returns to the confirmation after the sign-in check.
- Sends and deliveries: an envelope of a combined mailing is hidden from a board member only for what that envelope holds, two emails sent in the same second have their own references, and a board notification sent again is not shown as meant for someone who joined the board since. Newer no longer skips days there or on the two activity pages.
- PostGrid: a rural route is accepted as the street under a care-of line.
- Quarterly budget figures that are all equal are no longer taken for a card number when a motion is drafted.

### Security

- Account numbers written after a bank's name, a bracket or a dash, or listed on lines of their own, and phone numbers typed with extra spaces, spaces around their dashes or over two lines, are removed before a text goes to the AI service.
- The update log hides the rest of a line that names several secrets in a row.
- A portal folder with a dollar sign or number sign in its name is written so that Docker Compose reads the whole name.

## 0.171.4 — 2026-12-23

Owners activate an account that already exists: pages, emails, letters and help say "activate your account" instead of signing up or creating one. A list of decisions is recorded only when it is the list that was confirmed.

- Action needed: After installing and before printing invitation letters, read the welcome letter on Letters and certificates. A letter the board saved in its own words is not changed; if it asks owners to sign up or create an account, correct it there.

### Changed

- The invitation and activation pages, the sign-in page, the pay-by-code pages, the paper ballot's photo page and the architectural forms say "Activate your account" and "activation code".
- The invitation emails, the printed letter and its QR code, emailed statements, the email box on mailed letters, and voting letters and emails to homes without a login use the same words, and so do the Help guides. The letter itself is called the invitation letter.

### Fixed

- Decisions waiting for you: a list confirmed after an expired sign-in check is recorded only if no other list has replaced it in another tab. If one has, nothing is recorded and the page shows the new list to check and record.

## 0.171.3 — 2026-12-23

Every letter and statement mailed through PostGrid starts on its own first page, with no address sheet, and the portal reads each finished statement before it is mailed. Former owners' statements, transfers to the reserve and the forecast are corrected.

- Action needed: After installing and before the next live batch, send one batch of statements with a PostGrid test key and look at two previews on PostGrid's dashboard: both addresses at the top left of the first page, each once, and nothing covered.

### Added

- Before a statement is mailed through PostGrid, the portal reads the finished pages: nothing cut off or printed over, and, for a statement mailed on its own, the whole address in its place, the amount due and how to pay on the first page and no last page that is almost empty. A statement that fails is held back while the others go, and it waits on My items until someone prints it, looks at it and marks it as mailed by hand.
- A collection letter, a notice that every owner must get, or a combined mailing that holds one of these is stopped as a whole, with the reason, when one of its statements fails that check.

### Changed

- Notices, collection letters, sign-up letters, mailed announcements, architectural decisions, statements, combined envelopes and sent documents show both addresses at the top left of their first page, where PostGrid prints them. No address sheet is added or counted in the price, unless a document leaves the addresses no room.
- A batch of statements mailed through PostGrid has no page saying that the statement is enclosed: each statement goes by itself. One home's statement sent on its own keeps its letter.
- A statement mailed in a batch shows the last twelve months of activity, or as few as six when that saves a page, with the earlier balance brought forward. Everything still owed is always listed, and a line says that older activity is available on request.
- The paper statement fee of a statement that was held back is charged when it is marked as mailed.

### Fixed

- A name with letters the documents' fonts lack is printed with the plain letter instead of a question mark, and a long description on a statement is printed whole.
- A former owner gets one statement a month, by email or on paper. A letter marked as not sent no longer keeps the monthly email from going, and a letter is listed under its own month.
- A yearly summary sent to a buyer after a sale was recorded late has the documents of the sale day, and violations go by the day they were noticed.
- A closed month stays reconciled when an investment entry is reversed later and its bank line is used for another entry.
- A real transfer to the reserve is no longer left unpaid because an earlier transfer could have had its bank line.
- The cash-flow forecast shows a payment dated ahead in the month it is dated.
- The proof that off-site backups are locked counts only for the storage in use, and System administration says when the last check could not tell.
- My profile shows About me beside How we reach you, with Neighbor directory below them, so no large blank is left on a wide screen.
- Edit this policy on the Privacy policy no longer touches the card below it, and Cancel on Confirm it's you leads back to the System administration page the step started from.

## 0.171.2 — 2026-12-23

A signed Board letter is mailed without a certificate page or an address sheet: each signature shows when it was made, and whoever receives the letter can download a certificate from the Verify page. Mailing a first Board letter also needs fewer detours.

- Action needed: After installing and before the next live Board letter, send one signed letter with a PostGrid test key and look at its preview on PostGrid's dashboard: both addresses at the top left of the first page, each once, and nothing of the letter covered.

### Added

- Under each signature on a Board letter is "Digitally signed" with the date and time, and the footer says how to check the letter: the Verify address and its code.
- The public Verify page offers Download certificate (PDF) for a completed signing: its title, each signer's name, office and time of signing, and the code. It never names the recipient or shows a signature picture.
- The full Signing record (PDF) is on the signing's page for the board and the signers.
- After signing a Board letter, the page leads back to it to mail it, or says who is still to sign.

### Changed

- A Board letter shows the return address and the recipient at the top left of its first page, where PostGrid prints them, so PostGrid adds no address sheet and none is counted in the price. The name and logo are at the right margin.
- No certificate page is added to a signed Board letter, unless a replacement signed whom the letter does not name. Letters sent for signing before this release keep their certificate page and PostGrid's address sheet.
- A Board letter that runs a few lines over a page is set slightly closer to save the page. On a longer letter the closing stays with some of the text and all signatures stay together, and later pages have a small heading. The number of pages shows before the letter goes for signing.
- A step that one board member may finish alone after confirming with a passkey or authenticator app now asks for that check at once and then finishes the step. Nothing is allowed that was refused before.
- Board letters, Paper mail, invoices, expense claims and contracts say when there are no expense lines yet and lead to the Chart of accounts.
- When PostGrid refuses an address, the portal says whether it is the recipient's or the association's return address, and gives PostGrid's name for the error.

### Fixed

- A return address that starts with "C/O" and no name is pointed out on Letters and certificates, and nothing is sent through a print service until it is corrected. "C/O" with a name goes to PostGrid as a name, not as the street.
- The board member who recorded the purchase of an investment can withdraw it, as its button says.

### Security

- The record of a portal update hides the value after a setting name of any length, and a web address that is cut off at the reading limit.

### Maintenance

- A test of the virus scanner's settings no longer fails in the last half hour of the day, and the glossary and feature index describe the list of sent email.

## 0.171.1 — 2026-12-23

Online payments are always in US dollars, more account and phone numbers are kept from the AI, and the emergency sheet, refunds, interest and the Board agenda are corrected.

- Action needed: After installing, print the emergency access sheet again once and replace the copy in the envelope. Its words changed, and the portal shows the older sheet as out of date.

### Changed

- Every online payment page is in US dollars only. A payer abroad is no longer offered another currency at a rate that includes a conversion fee.
- The emergency sheet names the folder the portal is installed in and is confirmed by its full printed number. After a restore from a backup, the portal asks someone to open the envelope and check the sheet.
- An owner can ask to change their name, and the board can approve it, until the closing day of a recorded sale.

### Fixed

- Owners whose email about a yearly automatic payment that was not made could not be sent are emailed again a day later, for up to a week.
- The date of the second try of an automatic payment shows again once the board has approved it.
- A month's interest goes to the accounts open on the day it is posted, also when the home was sold since. A payment plan kept on that day still holds the interest off, even if it was paid off later in the month.
- The Collections page and the referral packet take the amount past due, the amount held for the go-live period and their dates from one reading.
- Starting a payment with a pay code closes only the payment pages opened before it.
- A refused step on the Board agenda (Send, Edit or Record votes) keeps the words already typed.
- Motion drafts compare rates by value, so 2.50 percent and 2.5 percent are the same, and no longer take "a third party" for a number.
- The Cloudflare setup tool treats a reply that is cut off or unclear as a refusal, so it still puts the earlier records back.

### Security

- More phone numbers from abroad, and more account and card numbers written in groups, over two lines or on the line below their label, are kept from the AI in letter drafts, motion drafts and questions to the assistant.
- A board member can't ask for or approve a refund of a payment that became their own while the step was under way.
- A step on a check to a board member's own business that was already cleared or voided is refused and recorded.

## 0.171.0 — 2026-12-23

Microsoft Clarity no longer receives page titles that name a home or a person, and can record the pages where homeowners set up their account. The board can preview a mailed announcement before publishing it, and can see who was emailed, what about and when.

- Action needed: After installing, a board that saved its own privacy policy checks its Cookies part (Privacy policy, Edit), so that it agrees with the new Page recordings part.

### Added

- While Microsoft Clarity is on, it also covers the pages where a homeowner sets up their account: Which owner are you?, Create your account, How would you like to sign in? and the setup steps. Each page says so and links to the privacy policy.
- The privacy policy has a part called Page recordings while Microsoft Clarity is on: what is recorded, what is hidden and what is never recorded. It shows whether the wording is the standard one or the board's own.
- Publishing an announcement with Also mail this to paper homes checked offers Preview the letter (PDF). It opens the letters as they would be mailed, and publishes, sends and records nothing.
- Sends and deliveries shows each email's subject and who it went to, by name and shortened address. It can be searched by name or subject over 90 days, and a person's page links to the emails sent to them. Emails sent before this release show their kind only.

### Changed

- The CSV export of Sends and deliveries has a Subject and an Address column.
- Email subjects and recipients are kept for two years and then removed. The text of an email and the whole address are not kept, and the record that it was sent stays.
- The letter PDF on an announcement's page has the same letters as the mailing itself: a home with an owner reached by email gets none.

### Security

- Microsoft Clarity is no longer sent page titles, the address of the previous page, a fingerprint of what is typed, the address behind a tapped email or phone link, or more than the site's name of a tapped link to another site, such as an online meeting. Its own masking leaves these out.
- Microsoft Clarity never loads where a code, password, passkey or recovery code is entered or shown, nor on the account pages of board members, staff or anyone who held such a role in the last 30 days until they reach the setup steps.
- The list of sent email shows no subject for messages about someone's own sign-in, and withholds emails about an item the reader may not open or is recused from. The auditor sees fewer subjects than the board. Searches and exports follow the same rule.

## 0.170.0 — 2026-12-23

Corrections to the books, budgets, the cash-flow forecast, former owners' statements and investments.

### Changed

- The cash-flow forecast opens with the books today, so money that moved since the last closed month is in it. Every other page keeps the figure of the last closed month.
- A former owner's notice about an unpaid balance needs a mailing address. The email is a copy and no longer counts as the notice; My items asks for the address.
- A former owner's statement email that fails is sent on paper when they gave a mailing address, or tried again at the next run.
- Money taken out of an investment must have been held on the day entered and every day since.
- The last entry recorded for an investment is the one that can be reversed, whatever its date, and its bank line can then be used for the corrected entry.

### Fixed

- Budget preparation takes its actual figures from the books, and from invoices and charges only for the time before the books start. Nothing counts twice, balances carried over are not income, and spending on an account without a budget line gets one.
- Budget lines that share an account share its actual figure, and a line removed or a budget adopted in the meantime is never written over.
- The forecast takes an unpaid invoice from the fund that pays it, less what was paid, and counts a contract period that was already invoiced once.
- A month is checked and closed in one step. A reopening asked for before a later month was closed is not approved after it.
- An Accounting setup page opened earlier no longer undoes a books' start or opening balance recorded since, and the page now says why a save was refused.
- Merging an account into one of its own sub-accounts keeps every account in the chart.
- A bank account's place in the chart of accounts stays once a month is closed.
- An installment posted after a sale stays with the owner it fell due on. A carried-over collection stage follows the owners it was recorded for.
- A charge or payment dated in a closed month is refused instead of being called already posted.
- A correction moves a past figure to its own month, never into or out of a closed one.
- Loans between funds and petty cash follow the date and the order in which they were recorded. One transfer from operating pays the reserve once.
- What the association owes vendors on an earlier day includes bills voided or approved later as they stood that day.
- The reserve activity and the president's letter show what was brought in when the books started.
- Opening statements to another recipient are another run, and a run that stopped early starts again.
- A courtesy reminder the mail service refused is tried again, and is not counted as sent.
- On the day a home is sold, architectural requests stay with whoever made them.

### Security

- Phone numbers from abroad and account numbers written in groups are kept out of AI letter drafts.
- The server's update log hides secret values inside quoted text and in very long lines.
- The backup lock check no longer takes a missing right to delete for a lock.
- A change in the books and its entry in the activity log are saved together or not at all.

### Maintenance

- The walkthrough report links its pictures to the run they came from, and a new layout rule never stops a release.

## 0.169.0 — 2026-12-22

Fixes to refunds, yearly automatic payments, collections after a sale, voting emails and vendor spending, and server scripts that leave a working portal when a step fails.

- Action needed: After installing, if expense categories for rent are listed for Form 1099-MISC in the Community setup wizard (Books and close), move them to the new list for box 1 (rents). The older list is now box 3 (other income) only.

### Added

- Form 1099-MISC has a list of its own for rents (box 1), apart from other income (box 3). Every 1099 export keeps the two boxes apart.

### Changed

- A home whose voting link could not be emailed after three tries gets the voting letter by paper mail instead. This covers votes, elections and amendment ballots.
- Once an estimate is approved, its work order stays with the vendor who quoted it. An estimate is approved only for that vendor.
- An invoice over the budget, or over its work order's estimate by more than the percentage set in Community settings, is no longer approved in advance by its contract. It goes to the board.
- A collection case stays with the owners it was opened for. After the home is sold, the referral packet shows the former owners' account, address and notices, never the buyers'.
- The disbursement register is signed for exactly the list on the page. A payment recorded meanwhile is shown first.

### Fixed

- A refund that failed can be made again, and its share of the card surcharge goes back into the books on the day it failed.
- A yearly automatic payment that the bank returned no longer covers any month, and the board's review also applies to part payments.
- A yearly payment approved before the owner changed its month is not charged on its own. The months until the new one are charged monthly.
- The dates shown for yearly automatic payments follow the board's answer.
- A refused payment service key alerts the board and no longer counts as the payer's declined payment.
- A bank deposit is matched to the payment already recorded and is never credited twice.
- No statement goes to an owner whose home was sold while statements were being sent.
- No collection notice is made for a case that has moved on, or for a home that keeps to its payment plan.
- No voting link is sent once the vote it opens is closed.

### Security

- Changed database passwords, tunnel tokens and off-site backup keys go back to the old ones when a later step fails, and the settings file is never replaced by a copy that could not be written whole.
- An update installs exactly the release that was checked, never one published while the update starts.

### Maintenance

- An update counts as installed only when the web site, the background worker and the database all run. Otherwise it is recorded as failed, and the next run finishes it.
- A restore that does not start is undone from the safety backup, also after the time limit.
- A second disaster recovery test leaves the running one's copy alone, and two backups never share a folder.
- Refreshing the test system keeps its own keys safe when the refresh is interrupted.

## 0.168.0 — 2026-12-22

Fixes to account recovery, the board agenda and its minutes, vendor checks, vendor onboarding and the day a home is sold. Links to System administration open the right page directly.

### Changed

- When the figures behind a proposed motion have changed since it was written, the motion takes the new figures and the sender is asked to check it. A motion in the board's own words is kept as written, and the sender is asked once to check it first.
- The alert that an account recovery has started is tried again for several hours when email fails, and the recovery can be completed only after both the person and the board could be told.
- How long a vendor's W-9 is kept is counted from the day the board approves the next one, not from the day the next one was uploaded.
- Links to System administration open the page itself: the dashboard for a sysadmin, Task history for the board.
- A health alert whose email could not be sent is sent again at the next check.

### Fixed

- Board agenda: an item that was decided, withdrawn or put on a meeting by someone else in the meantime is no longer changed, and votes sent twice are recorded once.
- An item can't be withdrawn while its vote is open at a live meeting. Accepting or declining an owner's topic, and a vote on the same item at a live meeting, take turns.
- Vendor checks: a check is not recorded for another amount than the one printed, a check cleared on a reconciled statement can't be voided, and one bank line clears one check only.
- Vendor onboarding: an invitation whose email failed is sent at the next try, and a disposed document that the file store kept is removed the next day.
- The terms box on the vendor form counts only for the terms the page showed.
- Paper amendment ballots mailed on the same day are checked in the order they were mailed. A scanned email with ballots of two homes, or with a file that could not be read, stays in the inbox for a person to look at.
- On the day a home is sold, the morning stays the seller's: a letter about that morning names the seller, and a former owner of a home sold again does not see what was their own seller's.
- Replacing the server's key for saved keys no longer stops on a key that can't be read, and no new key is saved while it runs. It does not start while the message hold keeps messages, and says to release or discard them first.
- Setting up a portal address at Cloudflare keeps or puts back the working records when a step fails, keeps other managed rule sets, lists the rules it removes, and puts the address before a wildcard that would take its visitors. A rollback changes nothing unless every item can be read first.

### Security

- A board member recused from a private item sees only its title in the draft minutes, can't read or replace the executive session notes or read them in the live minutes, and can't be given or finish an action item about their own matter.
- A lock set with the break-glass command stays after a suspension of the same login is lifted. A step that waited while its own actor was suspended does nothing.
- Adding and removing sign-in methods of one login take turns, so two steps at once can't leave it without one.
- The activity log's list of names leaves out people whose events are withheld from the reader.

## 0.167.0 — 2026-12-22

Email sent through Amazon no longer has its links rewritten to follow clicks. Fixes to sign-in methods, phone alerts, scanned documents, online meetings and the weekly server updates.

- Action needed: After installing, a sysadmin adds the permission `ses:ApplyTrackingConfigurationOverrides` to the portal's mail user in Amazon (the policy is in the system administrator's guide, Amazon SES, step 4), then presses Test for Amazon SES on Keys and connections. Until then email goes out as before, Amazon may still rewrite its links, and System administration, Email names the missing permission.

### Added

- The weekly update of the server's own software can be paused on the server. System administration shows it as paused until it is started again.

### Changed

- Every email sent through Amazon SES asks Amazon not to rewrite its links and not to track whether it was opened.
- The email, text, page and My items entry about a new sign-in method say the wait the board set, or that it works at once when there is none. My items gives the time the first one starts to work.
- The setting for remembered devices says that a device is forgotten once it has not been used to sign in with an emailed code for that many days.
- When the tunnel connector is out of date, System administration says what brings the newer one: a restart, the release on offer, or a release still to come. Restarting the portal starts a newer connector that is already installed.
- When a line check is refused by the phone code service as a whole, it is not asked again that way for a few minutes, so sending a code takes less time.

### Fixed

- Joining an online meeting in a browser that blocks pop-ups keeps the page open and shows the link to press.
- Phone and browser alerts: a browser that two people share shows each person their own setting, an alert queued before the board switched alerts off is not sent, and alerts can be turned on again after the portal's alert key changes.
- Scanned documents: a later reading finds the searchable copy already filed, Read again never uses up the automatic tries, a line checked while a new reading is being saved is not lost, and a reading that is not kept leaves no files behind.
- A board letter that is refused for signing leaves no file behind. When the malware scanner does not answer, the page says that nothing was sent.
- Finish setting up counts only the steps that are not optional.
- A Docker update is no longer undone when the server can't reach Cloudflare; the result says that the tunnel could not be checked. A weekly update that has never run is reported as late.
- When a meeting's votes are entered on the Record votes form, a member who was present but did not vote counts for the quorum only, as in the guided meeting and as the printed rule says. Before, a motion could be recorded as failed for that reason.
- A dispute of a vote recorded by phone is either in the PDF record of the decision or noted after it.
- Figures in a board letter's facts are no longer taken for phone numbers.
- A wrong clock on the server no longer stops the page Updates and restarts from opening.

### Security

- Removing passwords while the message hold is on keeps the password of anyone whose only other way in is an emailed code that the hold keeps back.
- Reports of canceled passkey sign-ins have a daily limit for everyone together, besides the one for each address.
- Opening the check page of a scanned document, or one of its page pictures, is recorded in the audit log and shows in the document's access history.
- An approval by a sole board member on their own matter is recorded only when the step goes ahead, for payout checks and for matching an owner's deposit.

### Maintenance

- The prepared test database is built apart from pull requests' files, and a pull request's own copy is used only on the kind of machine that made it.
- A review that ends after a newer change was pushed no longer cancels that change's checks.
- Tests that start in the last half hour of the day, and very large changed test files, run in the right order.

## 0.166.0 — 2026-12-22

Fixes needed before the first monthly charge through the portal: what is held until then, yearly automatic payments, refunds of payments that moved to another account, and homes with a sale recorded ahead. Board votes are described as a majority of the directors present and voting.

### Changed

- The help text on board decisions says that at a meeting the board acts by a majority of the directors present and voting, once a quorum is present.
- Until the first portal charge day, balances carried over from before are held: no reminder, collection notice, late fee or interest. Collections says until which day, and why.
- No late fee is charged for an amount that fell late before the portal took payments.
- Reminders and collection notices, to owners and former owners, ask only for the part of the balance that is not held. The referral packet for counsel names the held part apart.
- When a monthly amount of nothing is followed by a later scheduled amount, the resale certificate says from which transfer date the capital contribution is due again, and how much it is.

### Fixed

- A yearly automatic payment that was declined and will be tried again holds its months when the owner changes the payment method or the board is reviewing it, so the months are not charged as well. When it can't be tried again, it goes back to monthly payments and the owners are told once by email.
- No date for a second try is shown once the amount has been paid by hand, while a yearly payment covers the month, or when the board has to approve the amount first.
- Changing the automatic payment day to an earlier one no longer drops a second try.
- A payment moved to another account of the home is refunded from the account it is on now. A refund request is not approved if the payment has moved since it was asked for.
- A dispute settled by reversing the payment is no longer reported to the board as a failed refund.
- A bank payment returned just as it is moved to another account is reversed there.
- A sale recorded for a later day leaves the sellers' household members, roster row, bookings and directory listing in place until that day, and no bank account is saved for automatic use meanwhile.
- The check of an opening balances file warns when no owner account covers the as-of day, and the page says how to correct a home that has two entries.
- A board member whose vote is on a closed live vote can no longer be marked not present, and a decision that needs a new sign-in check is recorded once.
- Community guide: an import and a change made at the same moment no longer overwrite each other, and questions past their keeping time are not offered to the board.
- The Budget vs actual by month PDF takes its summary from the same figures as its table.
- The Server updates card names only the part that failed, and says when Ubuntu's own updates have never run.
- Restoring files never replaces a file that was stored while the restore was running.

### Security

- Whoever made an online payment can't ask for or approve its refund, nor can anyone whose own account the payment is or was on.
- The people now on an account that a payment moved to are told of a refund without the earlier owner's payment or receipt number, and the refund receipt leaves out the same details.
- An owner on a remembered device who becomes a board member or staff is signed out on the next page and signs in again with both steps.
- Closing a home's older payment pages, when a newer one is started with a pay code, is recorded in the audit log.
- Verify by code never names a document of an executive session.
- More ways of writing a house or lot number in words are taken out of a question before it goes to the AI.

### Maintenance

- The Cloudflare plan knows the rules for the Claude connector and leaves them alone outside a production run, and it adds the public Verify page to the sign-in limits.
- A masked copy of the data still knows which homes have an opening balance, and a value kept through a reset counts from its last change.
- The private terms check reads the lines of files marked as binary, but not the bytes of a picture.

## 0.165.0 — 2026-12-22

The portal can draft an agenda item's motion or full resolution with the AI, and it prints an emergency access sheet that says how to get back in when nobody can sign in. My profile no longer leaves an empty space beside open contact details.

- Action needed: After installing, a sysadmin opens System administration, Backups and recovery, Emergency sheet, and prints it. Fill in by hand where each login is kept, seal it in an envelope that a second board member can reach, and confirm on the page that it is there.

### Added

- Draft a motion and Draft a full resolution, under the motion box of an agenda item, for the board and the manager. The draft comes from the item's title, description and the words in the box, in plain English, and can be edited or undone. Nothing is saved or sent until a person does it.
- The portal checks each draft for numbers, dates and named laws or governing documents the item did not give, and leaves a blank to fill in there. A person still reads the draft before it is used.
- Emergency sheet: one printed sheet, both sides, with the steps and commands for getting back into the portal and lines to write where each login is kept. It never holds a password.
- The portal says when the printed sheet no longer matches: on System administration, in My items and by email, naming what changed, until a new sheet is confirmed in the envelope. Every six months it asks for a check of the handwritten part.

### Changed

- The motion box on an agenda item uses the full width of the form, and the topic tags sit in columns.
- Word it as a motion is offered on the live meeting page only; agenda items have the two draft buttons instead.
- My profile shows contact details in a card of their own across the page.

### Fixed

- The Privacy policy link under the sign-in card is white, so it can be read on the background picture.
- An owner's topic that is out for written consent can no longer be put on a meeting as well, and when it is declined, withdrawn or answered, the written consent ends with it. A topic whose written consent failed or lapsed can be voted on at the meeting it is put on.

### Security

- A motion with a blank still to fill in can't be sent for written consent, put on a meeting or voted on.
- Names, addresses, emails and phone numbers on the register are taken out before an item goes to the AI. For a private item only the words in the motion box are sent.
- When the whole board is locked out, a one-time sign-in link can be made from the server's console without two board members. It is logged, and the whole board is emailed.

## 0.164.0 — 2026-12-22

Letters and notices are not mailed twice after an unclear answer from the mail service, not shown as sent when they were not, and not addressed to the wrong owner. Printed letters say the day online payment starts.

- Action needed: After installing, and before the first live mailing, open Paper mail and any signed board letter not yet mailed. If a page names a letter that PostGrid or another mail service may still have, look for it on that service's dashboard, cancel it there, and confirm on the page that the dashboard was checked.
- Action needed: Before installing an older version again, settle every such letter first, and wait until no owner notice is still trying its emails: older versions do not know about either and could mail a letter or email a notice twice.

### Added

- A mailing or board letter whose send failed names each letter the mail service may still print. The mailing can't be marked as not sent until someone who may send it confirms having checked the service's dashboard, and nobody confirms that about their own matter.
- The home list of an owner notice says which owners are not emailed yet while the portal is still trying.

### Changed

- An owner notice the email service does not take is tried again for about five hours and then goes on paper. An owner who went back to mail after the approval gets it on paper at once.
- A notice that DocuPost could not send to every owner stays open until each missed letter is dealt with.
- A DocuPost letter held before launch waits on Paper mail for its price to be confirmed; opening mail to the community does not send it.
- A board letter that says it goes by certified mail can't be sent by First-Class Mail only.
- The sign-up letter, the welcome letter, payment slips and Help name the day online payment starts while the first charge on the portal is still ahead.
- Nobody marks a letter about their own matter as mailed.

### Fixed

- After a home is sold, a delinquency letter keeps the account it is about, and a collection case of the seller no longer prints, mails or emails a notice to the buyers.
- Pressing Send letters by mail on the Invitations page twice no longer sends a home a second sign-up letter, which would have stopped the code in the first. The page also records the letter as mailed when it goes out from Paper mail.
- A mailing cost on a collection notice is charged once, also when the portal stopped right after the notice was sent.
- A paper copy sent because an email did not arrive goes to that owner's own address, and co-owners who relied on that email get theirs.
- Statements and board summaries are not counted as sent when no service took them.
- A sign-up letter asked for again after an unclear answer keeps the same code, so a copy already printing still works.
- The letter's closing stays on the page with the first signatures, and a signature is placed correctly on a cropped page.
- Inbox: a storage failure stops the read and the email is read again later, and one email makes one item.
- Canceling special assessment installments that is refused as out of date leaves no approval record.

### Security

- The limits on sign-in tries and on public links count an IPv6 connection as one client, and wrong guesses on the public Verify page can't fill the audit log.

## 0.163.0 — 2026-12-22

Live Stripe keys can be saved before live payments are allowed, clearer counts on the Invitations page, and fixes to volunteering, inspections, the weather page and voting emails.

- Action needed: If the portal already takes live payments because the server's own settings hold `PAYMENTS_LIVE_ALLOWED=true`, it stops taking and recording them once this version is installed. After installing, a sysadmin switches on Allow live payments on Keys and connections. Nothing to do if live payments have never been used.

### Added

- A live Stripe key can be tested and saved on Keys and connections at any time on the production portal, during setup mode too. No payment can be taken with it until Allow live payments is on, which still needs setup mode to have ended. The board is emailed when the key is saved and again when live payments are switched on.
- The Invitations page counts pending invitations of board members and others with no home on record apart from the homeowner numbers.

### Changed

- Only Allow live payments on Keys and connections lets live payments run. The server's own setting can hold them back but no longer allows them.
- The switch page and an email to the board say what still happens after live payments are switched off: a payment page an owner already opened can be paid for up to 24 hours.
- During a setup mode that two board members reopened, a new live Stripe key is refused.
- The weather page shades night from each day's sunrise and sunset, calls a tiny amount a trace, starts the next hour from now, and says when the weather is not set up.
- System administration area pages load only what they show, and a long two-person warning is folded.

### Fixed

- Volunteering: a turn marked done keeps its holder, trades asked for at the same moment no longer block each other, and an offer ends when its turn changes hands and can't be accepted while sign-up is closed.
- Inspection reminders are never sent twice or held back twice after a worker stops.
- The inspection records PDF notes schedule changes in the period and says that costs follow the current contract.
- Voting extension emails wait for letters that are still being tried, and one address gets one email.
- The rain watch counts whole days correctly when the clocks change.
- A confirmed budget line in the base calendar keeps its day and its warning.

### Maintenance

- Expired sign-in limit and lockout counts are removed every night.
- The nightly walk no longer reports hidden headings or a button beside taller text.

## 0.162.0 — 2026-12-22

A written consent shows its approval count first, owners choose which text messages they get, and the portal has a public privacy policy.

- Action needed: After installing, open the Privacy policy from the foot of the sign-in page and read it: it is public at once. A board member can change the wording with Edit this policy.
- Action needed: Before texts are switched on, register the sending number with Twilio, giving the portal's address followed by `/texting/` as the privacy policy and terms.

### Added

- My profile has a switch for each type of text message: urgent notices, reminders before the monthly charge is due, and payment messages. Everything is off until the owner turns it on, and official notices still come by email or mail.
- Reminders and payment messages go out between 9 AM and 8 PM and never show an amount. The board sets how many days ahead the reminder goes, and sees how many texts of each type went out this month.
- My profile and Help show the number the texts come from, with a contact card to save on a phone.
- A public page at `/texting/` with the texting terms and privacy promise.
- A public privacy policy at `/privacy/`. The board can rewrite it, every version is kept, and the services and keeping periods in use today are read from the settings.

### Changed

- A board item out for written consent opens with the approval count, how many more approvals are needed and by when, and who has signed and who has not. The motion is shown once.
- The Board agenda list and Decisions waiting for you show the approval count of each written consent.
- My profile is shorter, without the empty space beside the neighbor directory card.
- Download my data is described as what the file holds: contact details, homes, account entries and event answers.

### Fixed

- A board member who can no longer sign a written consent, or whose own matter it has become, is not offered the buttons or reminded.
- A former owner's photo and directory choices are cleared with the rest of their listing.
- After a sale, an automatic payment that did not go through is told to the person whose payment method it was, also when automatic payments have ended since.

### Security

- Microsoft Clarity is told to store nothing for advertising.

## 0.161.0 — 2026-12-22

What must be right before owners sign up and before the first portal charge: a home's account periods, yearly automatic payments, sales recorded ahead, and pay codes in statement emails.

### Added

- Statement emails to a home where no owner has a login carry a pay code and a Pay online button when Pay codes on statements is on, with a Set up my account button that leads to the sign-up page. The feature stays off until the board turns it on.
- A board member can cancel a home's pay codes on the home's account page. The next statement brings a new code.

### Changed

- Pay codes stop working when an owner of the home signs up, when an owner or contact leaves the home's account, and when the board changes an email address that may have received one.
- A sale recorded ahead leaves the seller's monthly automatic payments running until the day of the sale. No yearly payment is taken, and the payer is told.
- Before the first portal charge, pages, statements, their cover letters and emails say from which day to pay online instead of offering a payment that the portal does not take yet.
- Months before the first portal charge are no longer offered when posting monthly charges.
- When a member changes the phone number for sign-in codes, the code to the new number goes out as soon as the first code is confirmed, without the one-minute wait.

### Fixed

- A home's account closes on the day its last owner leaves, in whatever order the dates are recorded. A planned sale that falls through gives the sellers their account back.
- A contact removed while a transfer is being recorded stays removed.
- Closing owner sign-ups and agreeing to open them at the same moment no longer block each other.
- Yearly automatic payments: a failed or unsent try, a changed payment method, a board pause and a late first charge day no longer charge a month twice or skip one.
- An automatic payment stays with the set-up it was made under when the due day changes.
- A returned yearly bank payment no longer counts its months as paid, and a seller is not charged for a special assessment installment due after the sale.
- A sale dated before a later sale that is already recorded is refused, instead of putting two sets of owners on one account.
- Before a planned sale, the seller's statement shows the seller's account number, not the buyer's.
- Opening balances match the full address, and files checked in two tabs are kept apart.
- When a sign-in check becomes too old midway through a change, the page asks for it again and keeps the change.
- An invitation is no longer offered from a pay code to an address that bounces.

### Security

- An action from an executive session on a public item is withheld from the board member recused from that item.
- Sign-in insights read a visitor's country only from the trusted proxy.

### Maintenance

- The server's restore drill reports a failure when its result cannot be recorded on the running portal.

## 0.160.0 — 2026-12-22

A PDF record of an adopted board decision that can be checked against the portal, and a clearer way to change a phone number.

### Added

- An adopted board agenda item has Download the vote record (PDF) for the board and the manager: the resolution, how it was decided, and each member's name, office, vote and time. Approvals given by written consent print as typed electronic signatures.
- The Verify page confirms a vote record by its file or its code. The record of a private decision is for the board only and is never confirmed on the public page.

### Changed

- Changing the phone number for sign-in codes: the first code goes at once to the current phone, the next page has the box for it, and the new number is never typed twice. The page names the current number by its last four digits and says what to do without that phone.
- Text alerts on My profile show the code box and the answer right where the number was entered, and the number can be changed without turning texts off.

### Fixed

- While mail is held before go-live, the first invitation to a board member or sysadmin who has no login yet goes out.
- No page says a code was sent when it was held, dropped or refused by the phone company; it says why instead.
- A board or staff login with an older sign-in number no longer gets a Change number button that leads nowhere.

### Maintenance

- Test runs that overlap on the same PC no longer reach each other's database, and either runner can pick up a release's last full run.
- The prepared test database is refreshed after each merge, so most release checks no longer rebuild it.

## 0.159.0 — 2026-12-22

The third set of fixes from the review of the whole code base: statement pay codes, refunds and returned payments, capital contributions at a sale, reports, owner sign-up and the help assistant.

- Action needed: After installing, and before switching on statement pay codes, apply the updated Cloudflare plan, so the pay-code pages get the same visitor check and request limit as sign-in.

### Changed

- An account statement leaves out "What this amount is made of" when it would only repeat the account activity below it.
- "Make my account" on the pay-code page lists owners by first name and last initial.
- The transfer form and the resale certificate say which transfer date a capital contribution counted in months is for, and the certificate gives the amount after the next scheduled change.
- The budget spread report lists activity that has no budget line and tells apart two lines with the same name.
- While the AI service is unavailable, a carried conversation no longer offers questions that only the AI can answer.
- The Community guide accepts an import file of up to 1 MB, and an export includes the answers of topics that are switched off.

### Fixed

- A capital contribution counted in months follows the monthly amount in effect on the transfer date, on the form, the review, the charge and the resale certificate; the transfer stops for another look when the amount changed after the review, and a month with no monthly amount charges none.
- A pay-code payment asks for the amount due at that moment and shows a changed amount before anything is paid; starting a new payment closes the home's earlier unpaid payment page.
- The home's owners are emailed when a bank payment made with a pay code fails or is returned.
- A partial refund of a payment that moved to another account is recorded on the account the payment is on now, and a returned bank payment reverses it there.
- An online payment that moved to another account is no longer listed as money to deposit, and its refund receipt opens for the account the refund is on, without the card digits.
- A refund that failed after it was recorded always reaches the board, and never because of a payment that was only moved.
- Paying online and setting up automatic payments use the account open today when a sale is recorded ahead of its date; automatic payments cannot be set up on an account with a recorded sale.
- The open invoices report counts only payments made by the date chosen.
- An operating investment over the approval amount follows the setting beside that amount when one member may finish it alone.
- A retried notice to the board goes only to current board members, and each address gets one copy.
- A practice run of the owner setup steps never saves an answer as the board member's own.
- The help assistant keeps an outright "no" as a no, and choosing the mode already showing keeps the conversation.
- A malformed letterhead drawing is refused instead of holding up the page.

### Security

- Neither person who entered one of two matching invoices can dismiss the duplicate warning.
- Only the copy of a statement that goes in the mail makes a live pay code, never a preview, an estimate or a page count, and the record names the mailing.
- The limits on pay-code payments and sign-ups hold when several requests arrive at the same moment.
- An owner cannot start the sign-up of a co-owner who holds a board seat, an office or a staff role; the board invites that person itself.
- An attempt to invite an address that already has a login is recorded without the address, and that address is told at most twice a day.
- The help assistant removes house addresses with punctuated street names, or with the number written in words, before a question leaves the portal.
- A board member cannot settle an alert about a payment that was moved to their own account.
- The pay-code pages are in the Cloudflare visitor check and request limit.

### Maintenance

- Tests for every fix above, and their catalogue entries.

## 0.158.0 — 2026-12-22

The second set of fixes from the review of the whole code base: automatic payments, the books, backups, letters sent through the print-and-mail service, and security notices while owner sign-ups are open.

### Changed

- The confirmation shown before recording a violation notice says that the owner gets nothing until the letter is sent.
- A reservation's purpose is shown only to the home, the board and the manager, and the form says so.

### Fixed

- An automatic payment that never reached the payment service is told to the payer and tried again on their new payment method; one from before an owner turned automatic payments off is never charged to a later set-up.
- Automatic payments set up between the due day and the first portal charge day keep their second try.
- A letter the print-and-mail service may still mail is never sent twice: a piece it has not confirmed canceling is named on the page and holds any other send until it is settled or the letter is marked as mailed.
- When the print-and-mail service gives no clear answer to a send, the page says that it may have taken the letter and to check its dashboard before sending again.
- Re-recording the same household, for example to add a spouse, keeps its authorized contacts and tenants.
- A sale recorded ahead of its date leaves statements, and the statement pay code, with the seller's account until that date.
- A credit proposed for an empty home never goes to a later owner.
- The books export uses the association's official basis and keeps both files when two vendors use the same invoice number; a bank account can sit only on an asset account; amount fields refuse a misplaced comma.
- A failed or refused backup no longer stands in for the day's scheduled one, and a cut-off archive never replaces a stored file.
- A recovery kit made before a key change shows as out of date, and a restore drill that leaves out a check counts as failed.
- The sender of the annual board letter is offered Approve when the approval rules let one member finish it alone.
- A vote described as a capital improvement under the spending limit is no longer refused as one over it.
- An empty setting for strict secure connections gets the one-year default instead of stopping the portal from starting.

### Security

- Security notices about a changed sign-in, password, suspension or contact detail reach owners at once while sign-ups are open during the pre-launch message hold.
- Someone who leaves the deed keeps no access through an earlier record as an authorized contact, also when a planned end is brought forward.
- A full architectural approval given at a board meeting needs the township permit on file, as every other approval does.
- A board member never cancels the installments of a special assessment levied on their own home and only some others, and a buyer who sits on the board counts as a recipient of a credit that stays with the home.
- A second approver of a charge-back passes a fresh sign-in check when the approval rules ask for it.
- The database role check also refuses a role that owns a schema, may run programs on the server or was switched to from another role; the role's rights are set in one step.
- File exports can be read only by the account that made them, and a file import that stops part way is recorded.
- The off-site lock test no longer takes a network failure for a lock, and update logs hide secrets whose names are in quotes.

### Maintenance

- The privacy check on code changes reads quoted file names and unusual line endings.
- Tests for every fix above, and their catalogue entries.

## 0.157.0 — 2026-12-22

Security and privacy fixes across sign-in, account recovery, suspensions, meetings, documents, payments and payouts, from a review of the whole code base.

### Fixed

- Restoring the portal from a backup, and the restore drill from the off-site copy, work again: they were refused for every backup made since 0.101.0 because a signed file was left behind. A large backup is also read to its end before it is accepted. No backup was changed or lost.
- A sale recorded ahead of its date keeps the home's contacts and their access until that date; a removed co-owner keeps their end date after the others sell.
- Bounce polling records each failure, and the bounce check turns red once polling has been failing for a while.
- Emailed replies to the inbox have quoted text and signatures trimmed, and automatic replies are filed without adding a message to the thread.
- The inbox page says why an email was not checked.
- A meeting's published decision is its own, never a later meeting's, and approved executive-session minutes go into the minutes document already attached instead of a second copy.
- A malformed "I'm here" code is refused as a bad request instead of an error page.
- A capped activity log export says that rows are missing.
- The walk and the System administration guide follow the System administration page's current names.

### Security

- Home sign-up never makes a login that holds a role or is another home's contact from a typed address, never offers an owner who holds a role, and checks a co-owner link again when it is accepted.
- Phone sign-in: board and staff can never enroll, the line check refuses before any code is sent, every privileged role is held back, and a removed passkey no longer lifts the guard.
- Account recovery resets and shortened recoveries are proposed and approved only by board members, never for their own household, with the check and reason required; a used replacement code never brings back an older locked one.
- Suspensions: only the board and the sysadmin suspend, only the board confirms, lifts and removes, and a board member whose only sign-in method is still waiting does not count.
- The keep-logins export carries scheduled role ends and holds only the owners' file; the break-glass enrollment counts only board members who can sign in now.
- Activity logs withhold private items from the auditor and the sysadmin log, and a topic request follows its agenda item's privacy.
- Executive-session actions on a public agenda item stay in the board-only part of the minutes, live minutes cannot be published around the board's approval, and the chair's "Not present" wins over a device check-in until the member votes on their own device.
- A buyer never reads the seller's topic requests, earlier violation notice messages or late account entries; a notice sent after a sale is the buyer's.
- Amendment ballot copies: a co-owner who joins later never sees how the home voted, and a recovered copy belongs to the owner who made it.
- The president's letter pages are closed to owners and the manager, and phone numbers written with spaces or brackets are caught.
- A signed copy keeps its source document's per-member restrictions; a new version of a listed document open to owners cannot be uploaded as board only.
- Uploads refuse office files that can run or fetch code, encoded relationships and parts too large to check; stored file names always end in the checked extension; CSV cells never start a formula.
- Invoice approvals ask for the approval rules' fresh check when it is on; switching the help assistant on asks for it too.
- A board member never confirms a deposit match on their own account, and a board member a vendor names never prints, clears or voids that vendor's checks; claim receipt downloads are audited.
- A payer who loses access to a home during automatic payment set-up does not replace the home's automatic payment.
- A saved worker-only secret is never sent to a new host; the test phone number is set only by a sysadmin, and a key export refuses when saved keys cannot be read.
- The help assistant keeps no unknown name for the board and never puts board-only text into an owner-visible document.
- Inbox: another owner's code links only the real sender, and the generic agree checks the address approval permission; bounce headers are read in linear time.
- Masked copies mask board-written FAQ answers and event titles; approval rules are changed only by those allowed, and a sysadmin's amount change applies.

### Maintenance

- Tests for every fix above, and their catalogue entries.

## 0.156.0 — 2026-12-22

A maintenance release: the automatic checks before each release take less time, with every test still run in full every week. Nothing changes on the portal's pages.

### Maintenance

- The tests a change affects run first inside the one full test run, and the longest tests start first, so the test suite is no longer collected twice.
- A release's correction, after a full run on the same release, reruns the earlier failures, the tests it affects and the guards; a change to anything shared, or any doubt, runs every test.
- A pull request that is not a release checks a sample of pages for menu mode, lot-number wording and the waiting strip, always with the pages of the areas it changes and any that failed last time; releases and the weekly run check every page.
- The tests that rebuild the whole demo community run on a pull request only when demo code changes, and always in the weekly run.

## 0.155.0 — 2026-12-22

Owners can sign up and set up their payments before the portal takes any money: the board can open sign-ups while other mail is still held, nothing is due or charged before the first portal charge day, opening balances can be loaded, and every automatic payment can be paused at once.

### Added

- The Pre-launch message hold page has Open sign-ups: one board member asks with a fresh check and a different board member agrees; sign-in codes, invitations, account set-up messages, recovery links and phone codes then reach owners while statements, notices and announcements stay held.
- With sign-ups open, home sign-up letters go out through the print-and-mail service; no other letter passes the hold.
- A board member or a sysadmin can close sign-ups at once; holding mail again closes them too, and the board is emailed when sign-ups open or close.
- A new cited rule sets the first portal charge day; before it no monthly charge is posted for an earlier month, automatic payments charge nothing and no payment of any kind is taken.
- Owners read that nothing is due yet, with the date of their first payment through the portal, on My account, on the dashboard and on the setup wizard's payment step.
- Finance has Opening balances: a spreadsheet file is checked in a dry run, sent by one board member with a citation and posted by a different board member as charges and credits dated the as-of day; a home is never loaded twice and neither board member posts their own home.
- Online payments has Pause all automatic payments: one board member pauses with a reason and a fresh check, a different board member resumes, and owners on automatic payments see a line on My account.

### Fixed

- Sign-in and security, and the pages opened from it, use the normal page width; they stay narrow only as first-time setup steps.
- The question about adding a passkey on this device no longer shows on Sign-in and security, and a login that already has a passkey is told it may be on another device.
- The month's comparison with the print-and-mail service's bill now counts board letters mailed through the service, so their postage is never entered twice.

### Security

- Sign-in codes by phone work while the phone company service has not yet approved the SIM swap and reassigned number checks for the account: those two checks are skipped, named in the audit log and on Keys and connections, and used by themselves once approved; internet phone numbers are always refused.

## 0.154.0 — 2026-12-22

Signers can add a picture of their signature, the board writes, agrees, signs and mails letters to outside people and companies in the portal, and anyone holding a signed PDF can check it on a Verify page without signing in.

### Added

- My profile has a My signature page where a signer saves a signature picture: their name in one of four handwriting styles, or a signature drawn with a finger or the mouse.
- The signing page offers the saved signature, a handwriting style, a drawing for this document only, or the typed name only; the picture goes on the certificate page and in the signer's spot on the document.
- For an uploaded document, the sender chooses whether signatures go on the certificate page only or also at the bottom left or right of the last page.
- Association, Board letters lets the board write a letter with a recipient, address, subject, body and up to six signers, named by office or by board member.
- Board members comment on a letter, and another board member agrees the newest version; a change makes a new version that needs agreeing again, and only agreed wording goes for signing.
- A signed board letter is mailed First-Class, certified, or certified with return receipt through the mail service, or downloaded to print and marked mailed by hand.
- A public Verify page checks a signed PDF or the code printed on its certificate page without signing in, and answers only whether it is genuine; for a genuine file it shows the title, the signers' names and offices and the date.

### Changed

- The consent to sign electronically now says the signer types their full name while signed in to their own account, which is what happens; signatures already given keep the wording they agreed to, and the certificate page prints each wording its signers agreed to.
- Signature pictures are drawn at the size of a pen signature on letters, documents and the certificate page completed from now on.
- Board letters place the signature blocks side by side, as many to a row as fit, in signer order; a block never splits across a page.

### Security

- The Verify page reads an uploaded file in memory only, checks its size and the visitor's rate before reading it, and shows no personal details beyond the signers' names and offices.
- A drawn signature is sent as numbers only and redrawn by the server, so no image from the browser is opened.

### Maintenance

- The dependency audit ignores one image-library advisory that has no fixed version and does not affect the portal, until January 15, 2027.

## 0.153.0 — 2026-12-22

Scanned governing documents are now read by the portal and checked by the board, any meeting can be run live, amendment ballots are easier to draft and to read, and joining an online meeting opens the video link.

### Added

- Scanned governing documents are read twice in the background, once by text recognition and once by the AI service, and compared word by word; the board checks each line where the two readings disagree against a picture of the page, and only agreed or checked text is used by the help assistant, search and the amendment tools.
- A scanned document gets a searchable copy as its next version, with the text added over the unchanged page pictures.
- The Governing documents step shows each scan's reading, the lines left to check, and Read the scanned pages again when a reading was incomplete.
- Owners' (annual and special) and committee meetings can be run on the live page, with their typed agenda, attendance, notes, the owners' quorum of homes and the meeting's votes, elections and amendment ballots; the board takes no motions and holds no executive session there.
- Word it as a motion asks the AI service to phrase a typed topic as a formal motion in the box for the board to edit, with names and addresses left out and amounts and dates kept.
- Download the booklet on an amendment ballot gives a color booklet with a cover, At a glance and one amendment per page; mailed ballots carry a black-and-white edition.
- Each amendment may carry a one-line summary, used on the booklet, the ballot page and the voting page.
- The chair can bring forward several agenda items at once, up to 20; either all are brought forward or none.

### Changed

- The amendment form asks first what the change does (change, rewrite, strike, add or move) and then shows only the boxes that kind of change needs; a move goes to the other document and may also reword the section.
- A section moved and reworded says so plainly on the owners' page, the booklet, the paper ballot, the cover letter and the signed copy; a section moved without changes says it moves word for word.
- The voting page follows the booklet's layout, with At a glance links and large For and Against buttons.
- When the portal has no sections of a governing document, the amendment ballot says exactly why, with a link to fix it, and for a scan says where the portal's reading of it stands.
- Before the meeting's notice is sent, and while there is still time, opening an amendment ballot shows the date the notice must go out as a step to do rather than an error.
- The vote form no longer has a separate box for amending the Bylaws; the vote type Amend the Bylaws carries those rules.
- Minutes of an owners' or committee meeting are titled with the meeting's kind, and only board meetings table items.

### Fixed

- Join online opens the meeting's video link in a new tab instead of a blank page.
- Marked changes in an amendment keep the spaces between words.
- The booklet keeps paragraph and clause breaks and wraps long headings.

### Security

- The text recognition tools run only on board-uploaded files that passed the malware scan, in the background worker, with fixed arguments, time limits and no shell; page pictures are served privately to the board only.

### Maintenance

- The server image adds the text recognition tools.
- Tests for scanned documents, live owners' and committee meetings, the amendment form, the booklet and motion wording, and person-only checks for each.

## 0.152.0 — 2026-12-21

Signing in takes fewer steps: nobody is asked for a password at sign-up, owners stay signed in longer and may remember a device, setup reminders wait for a later visit, and sysadmins can see why sign-ins fail and who still has a password.

### Added

- System administration has a Sign-in insights page for sysadmins: failed sign-ins by reason, per day, by network and country, with a verdict of likely friction or likely attack, and counts only for homeowners.
- Sign-in insights lists board and staff who still have a password, with their other ways in, and homeowners as a count; Remove password and Remove all passwords remove a password only where another way in remains, after a fresh check, emailing each person and recording it in the audit log.
- After signing in without a passkey on a device that can make one, the page asks once whether to add a passkey on this device; Not now is remembered on that browser.
- My profile, Sign-in and security, has Add a passkey as its first button; board members and staff with only one passkey or app see Add a backup way to sign in.
- Owners may tick Remember this device for 90 days after an emailed code and their app or text code; on that browser the emailed code alone then signs them in.
- Two new board rules set how long owners stay signed in and how long a device is remembered, each 90 days by default.
- Whoever runs the server can make a one-time sign-in link from the server console for a sysadmin who has lost every sign-in method; the person and the board are emailed and it is recorded in the audit log.
- Every kind of failed sign-in step is recorded with the country, including unknown email addresses, wrong emailed codes, wrong app codes and refused or canceled passkeys.

### Changed

- Nobody is offered a password at sign-up, the first sysadmin included; sign-up adds a passkey, an authenticator app or, for owners where the board allows it, text codes, and the first sysadmin's setup asks for a second method as a backup. Passwords set earlier keep working.
- Owners stay signed in for 90 days from their last visit; board members and staff are unchanged.
- An emailed sign-in code lasts 15 minutes and allows 5 tries; 10 wrong passwords for one email from one connection lock it out for 15 minutes.
- Set up payments is a dashboard to-do from the start and on every visit while automatic payments can be set up for an owner's home and are not on; it cannot be snoozed or hidden, it leads the helper's welcome, and the last owner setup screen has a Set up payments button when the step was skipped.
- New owners see no other setup reminder right after the owner setup steps; from a visit about eight hours later the dashboard shows one item, Finish setting up with the number of steps left, naming up to three of them, with Not now (30 days) and Don't show again.
- Owners get no separate to-do about a backup sign-in; a passkey or authenticator app stays an optional setup step.
- The helper's welcome points to Finish setting up after Set up payments.
- The statement email's automatic payment line goes only to homes without automatic payments.
- A skipped payment step shows no check mark on the owner setup done page.
- The helper's welcome card is full width, and Other sign-in options on the sign-in page is lighter, with the site's chevron.

### Security

- Any change to a login's passkeys, apps, recovery codes, password or phone codes forgets every remembered device, and a passkey or app added from a remembered or phone-code session starts working after 24 hours, with an email.
- Board members and staff are never remembered on a device and never get the longer owner session; a new board or staff role shortens a long session to the usual 12 hours within 15 minutes.

### Maintenance

- Tests for passwordless sign-up, remembered devices, sign-in insights, password removal, the console sign-in link and the Finish setting up item, with person-only checks for the passkey prompt and the console link.
- The administrator guide, server runbook and installer say to press Continue without a password and add a second sign-in method.

## 0.151.0 — 2026-12-21

The weather page gains a radar map and the dashboard weather card flags weather alerts, each statement carries one QR code with an email note worded for the home, and the server keeps its tunnel connector and other software up to date with automatic recovery.

### Added

- The weather page shows a radar loop of the last hour, drawn by the portal over a plain map of county lines, main roads and towns with the community marked, in the page's light or dark look; the browser loads it only from the portal.
- An active National Weather Service alert turns the dashboard weather card amber with a small warning sign that opens the alert on the weather page.
- The weather page adds the chance of rain or snow now and wildfire smoke once it is noticeable.
- System administration, Updates and restarts, shows a Tunnel connector card and a Server software panel with each component's version, last change and status, and two health checks, Tunnel software and Server updates, for sysadmins.
- A weekly guarded update of Docker Engine, Compose, containerd, Buildx and Falco runs on Sunday night and goes back to the previous versions if the portal does not come back healthy.

### Changed

- The tunnel connector has a health check; a new version that does not connect is held back and the last working version is put back, and the malware scanner is handled the same way.
- Each statement carries one QR code: a home where an owner has signed up scans to sign in and pay; a home where nobody has scans to the pay page, with the home's pay code on the final mailed print.
- The email box on a statement adds no second QR code; for a home with no account it asks the owner to send an email address to the board, and other homes see both ways to switch to email. It names the board, not the management office.
- An emailed statement to a home with no account sends questions to the board's contact.
- The dashboard weather card keeps its usual size and lines; an arrow shows it opens the forecast and radar, and the help link sits beside the weather page's title.

### Fixed

- After midnight the weather page no longer shows yesterday's forecast row as today's.

### Maintenance

- Each continuous integration test run starts its database on a free port, so two test runners can share one machine, with an optional shared folder for the kept test database template.
- Tests for the radar, alerts, statement QR codes, tunnel guard and server updates, and person-only checks for each.

## 0.150.0 — 2026-12-21

Helper insights now lead with the questions the helper could not answer, the helper's welcome prompts payment set-up, the sign-in pages are shorter, and every release note follows one formal layout.

### Added

- Helper insights opens with Questions it couldn't answer: how many of the period's questions were not answered and, for a sysadmin who is also on the board, the kept questions grouped by meaning, each with Answer it. A saved answer goes straight into the Community guide's board questions and answers with every wording of the question; a question that reads like a rule gets no answer box. A sysadmin who is not on the board sees counts by topic only.
- The helper's welcome card offers Set up payments first, and says so, until the getting-started payment step is done or skipped.
- My profile offers Set a password or Change password under Sign-in and security.

### Changed

- What people ask on Helper insights lists every question type, the ones it could not answer first, each with an answered and not-answered bar.
- On the helper's welcome card, Ask me anything sits on the line of suggestions and Hide me sits at the top right beside the heading; the suggestions are shortened (Getting around, Approvals) so they fit one line on a desktop.
- The sign-in page shows the passkey first and one short line under Email me a sign-in code; the password, Forgot your password? and account recovery fold under Other sign-in options. The invitation entry reads From your board letter.
- The sign-in code page says a code was emailed if the address has an account, puts the cursor in the code box and lets a phone fill in the code.
- Owners signing up from an invitation are never asked for a password; board, office and staff invitees may still choose one.
- The invitation code page and the pay page use fewer words and show the board's email in a highlighted box.
- My profile shows Appearance and Weather units in one box.
- Every release note, past and future, follows one layout: a summary, any Action needed lines, then Added, Changed, Removed, Fixed, Security and Maintenance. Older Action needed lines now show highlighted on the update review page.

### Fixed

- The password box's eye no longer keeps a hover background on touch screens.

### Security

- Sign-in codes and password resets are never emailed to an address with no account; the page reads the same either way.
- A new password needs lower case, upper case, a digit and a symbol, as well as at least 12 characters.

### Maintenance

- A recorded reason for the pay-code check of whether a home has a login, and one false positive allowed by commit in the secret scan.
- A test keeps every new release note in the formal layout.

## 0.149.0 — 2026-12-20

A tidier sign-in page and pay codes only for homes without a login.

### Changed

- Sign in with a passkey has no line of text under it.
- The sign-in page asks for the email once; Email me a sign-in code and the folded Use a password instead both use it. Pressing Enter signs in once a password is typed.
- The sign-in and invitation (Rather use a password?) password boxes have an eye at the right end that shows or hides the password, in place of the Show password checkbox.
- A mailed statement carries a pay code only when no owner of the home has signed up (a passkey, app or working phone codes); a home with one gets the usual Pay online code (sign in, My account).
- The pay page and the statement say "The code only lets you pay your home's amount due".
- Pay by code leaves the sign-in page: the pay page stays at its own address, /pay/, which the statement prints; the sign-in page keeps only a small "Have a statement code? Pay here" link at its foot.

## 0.148.0 — 2026-12-20

One System administration page in place of four, and Helper insights inside it.

### Added

- Server > System administration replaces System status, Server tasks, Incidents and Error reports. It opens with Needs action, then what is running, six figures, 30-day graphs (disk and database, memory, email per day, errors and failed jobs, nightly backups, AI spend) and twelve area pages: Health checks, Backups and recovery, Updates and restarts, Host security, Server secrets, Files and storage, Email and AI usage, Errors and jobs, Incidents, Test site and demo, Access, and Task history. Each area holds its part of the old pages, its own tasks and their last runs. Who may see or run what is unchanged: the board still reads Backups, Updates, Secrets, Test site and Task history without Run buttons. The old addresses go to the new pages. Keys and connections, Approval rules and Site settings keep their own menu entries.
- System administration > Helper insights, for sysadmins. It shows counts only: which helper people use and the first-use answers, the top topics from a fixed word list, how questions were answered, hours, phone or computer, the page asked from, and the AI model and monthly cost against the cap. Groups of one or two people show as "fewer than 3". Counts are kept two years, even when the board keeps no questions. Example questions are shown only to sysadmins who are also on the board, since reading questions is the board's job (What people asked).

### Fixed

- A count that fails never costs someone their answer, rating or request to the board; Needs action shows its count and lists a failed disaster recovery test or a waiting task once; saving email limits, queueing scans and testing providers return to their area; Repair and the update review link to the area that holds the task.

## 0.147.0 — 2026-12-19

The weather: one Pirate Weather lookup for the rain watch and the helpers, a weather card on the dashboard, a weather page, and units on My profile.

- Action needed: After installing, get a free Pirate Weather key and enter it on Keys and connections (service "Weather (Pirate Weather)"), then set the community's location ("latitude, longitude") in the setup wizard. Until both are there, the rain watch reads no rain and the weather card, page and helper remark stay hidden.

### Added

- A weather remark from the helpers for snow, storms or very strong wind: the helper's first message can carry one short fixed line about the weather, in its own voice. It is read from the background reading only, so it never slows the assistant, and the weather is never sent to the AI. Setting "assistant.weather" (on).
- A weather card at the top right of the desktop dashboard: temperature, sky and wind, amber for storms and very strong wind, hidden on phones and when there's no recent reading. No branding on the card: a "?" opens About the weather, which carries the credit. Each login picks °F or °C and mph or km/h separately on My profile (US by default). Settings "weather.dashboard" (on) and "weather.read_minutes" (15, from 15 to 360; about 2,900 reads a month of the free 10,000).
- Clicking the card opens the weather page: National Weather Service alerts, current details, the next hour by minute, 48 hours, 8 days, sun and moon, and a Change units link. The board also sees the rain watch there.

### Changed

- The rain watch reads yesterday's hourly rain and today's rain so far from Pirate Weather at the community's location, in place of the NWS airport station (`inspection.rain_station` retired). Only the location, rounded to about a kilometer (two decimal places), leaves the portal. The key is used by the background worker only and is sent in a header, never in an address.

### Fixed

- The weather page's rain watch shows only while Inspections & upkeep is on; a reading stays shown until the worker reads again at any interval setting; About the weather offers units only while the card is shown; a wrongly shaped answer from the weather service is refused cleanly.

## 0.146.0 — 2026-12-19

Pay codes on paper statements, fixes from testing the owner setup wizard, and four smaller changes: Acorn says approval is needed instead of yes, the volunteering season strip with a names setting, Duncan and Lilly speaking in the first person, and the Community guide's export.

### Added

- Every printed statement carries a pay code and QR code; scanning or typing it opens a page with only the street address and the amount due, three ways to pay and no supplier name, with no sign-in; Make my account lists the home's owners on record without a login who have an email on file and emails them the usual invitation (an owner with no email asks the board for a sign-up letter). Only the copy printed to mail carries a code. "Just want to pay?" on the sign-in page. Rate limited and audited with ids only. Feature "Pay codes on paper statements", off by default and in the setup wizard.
- The season strip on the owner's activity page and the committee view, one block per turn, readable in black and white, naming nobody.
- "Show volunteers' names to neighbors" on each activity (on by default); off, neighbors see "Taken" and "A neighbor".
- Export the answers beside Import (board only, audited) downloads the guide in the import's format; import errors name the topic, the field and its length.

### Changed

- A plainer note under "Email me a sign-in code"; "Try the owner setup steps" practises as a new owner in a picked situation (nothing saved) or runs the real steps as yourself; the wizard and pay-code pages show the sign-in pictures; the "You're all set!" helper art sits in sized portraits, and the walk's new `overdraw` rule checks a drawing never covers a heading.
- Acorn and the helpers never answer yes or no over an approval: they say what approval is needed and from whom, with a playful "not my call" line, a Start an ARC button and the person's own open ARCs. A quote no longer runs on into a PART or CHAPTER heading.

### Fixed

- The dog on duty is the same for the page and every answer that day, speaks in the first person, and answers about the other dog when asked; a carried conversation is dropped when the helper or dog changes.

## 0.145.0 — 2026-12-19

A maintenance release: the issues found by code reviews and the nightly walk since 0.138.0. No new features; one behavior change chosen by the board.

### Changed

- While the AI can't be used, Acorn stays and gives the answers the portal gives alone (balance, statement, payment method, my home), saying so.

### Fixed

- Board notices are kept in an outbox until they have gone, sent outside the transaction one address at a time and retried only to the addresses that failed; the voting extension email to owners without a login is sent after commit and retried until it goes, holding a home whose opening notice is still being tried; after-commit sends that email people run outside the attempt's transaction.
- A mailed paper ballot keeps the moment it was added beside the teller's stated day, both audited, and the board's paper counts say how many counted only by the teller's date; a buyer's signed ballot copy counts the seller's answers as answered; "This wasn't me" tells the board once per link; multi-home owners are left off shared home letters.
- The owner setup wizard's return from the payment page matches the exact set-up it started, and a printed invitation letter is addressed to its home.
- Base calendar moves a passed annual or budget meeting to the first day that still gives notice, and a confirmed budget meeting stays the year's budget meeting when the rules change; a written consent that can no longer pass says so and a board member who isn't a party can close it and take it to a meeting.

### Security

- Acorn's scrub removes lot and house numbers written as words before a question goes to the AI, keeping everyday phrases; Acorn's carried conversation is dropped when the board switches vendor reviews or the owners' budget, or the person flips the Homeowner/Board Mode switch; sign-up, invitation-code, Keys and connections, e-signing, home picker, ballot photo and vendor onboarding limits count through one fixed-window limiter (`core.rate_limit`), so an hourly limit lasts the hour; every co-owner invite try counts, an address that already has a login gets the same answer as a sent invitation and the board is told with the address masked; "Tell the board" checks permission in the service and is limited to 3 a day; a setup-again link accepted without a password makes the earlier password unusable.

### Maintenance

- The nightly walk keeps the last complete crawl and its retry works for the statements mail and base calendar flows; the pull request review check excuses a later change only in a file a fixed finding names; the Community guide's edit icon comes from the sprite and its Cancel links are full-size buttons on phones.

## 0.144.0 — 2026-12-19

Inspections and upkeep for the stormwater basin, a note when autopay won't clear what's owed, and the 2026-12-17 walk's layout fixes.

### Added

- Inspections and upkeep for the stormwater basin, with pictures and costs: Property & vendors > Inspections & upkeep, built to Declaration § 4.2 and Exhibit C. Plans with a schedule (Mar 1, Jun 1, Sep 1, Dec 1 or every N months), a checklist, places and who records (board, manager, and a Facilities committee seat that records only). Inspections are recorded on a phone with photos (location and camera details removed); a filed inspection is an append-only record, corrections are notes. Problems become work orders, and a finding closes only when its work is completed or a board member gives a reason. The rain watch reads the National Weather Service station in the setup wizard (KPIT by default) twice a day and opens an after-storm inspection when a day's rain passes the plan's amount; "Log a storm" does it by hand. Costs by place and contract, the township records PDF, reminders, a short upkeep status for owners on Our community (full records stay board-only), and "An owner caused it" starts a § 3.3 violation through the usual process.
- A note when autopay won't clear what is owed (autopay pays each month's charge, never an open balance): My account shows "Autopay won't clear this" under the autopay line, with Pay $X now and, for installments, Include in monthly payment; the Dashboard's You owe card shows an amber warning. What autopay charges is unchanged.

### Changed

- The independent pull request review now runs two passes side by side, a security pass and a line-level logic pass, and warns when a pull request changes more than 100 files.

### Fixed

- The home's neighbors table gives each address picker room, a waiting workflow step's long name wraps inside its card, and the setup step's default note and its box no longer overlap.
- An after-storm inspection due on a round's day no longer counts as that round; every-N-months plans started on the 31st come back to the 31st; the rain watch and reminders rest while Inspections & upkeep is off; rain is read in the unit the weather service names; a new checklist item never takes a removed or emptied item's key; the rain watch never reopens a storm draft the board discarded; the township PDF no longer calls a cancelled work order open.

## 0.143.0 — 2026-12-19

Volunteering, a receipt for every online refund, and playful answers from Acorn and the helpers.

### Added

- Volunteering, an optional feature that is off by default (Features step and its own setup step). A committee writes and runs an activity (title, subtitle, what the job is, places, season, turn length); owners, household members and tenants with a login accept the volunteer terms (version 1 seeded) and take turns, back out until 48 hours before, ask to swap until 24 hours before, join the backup list and mark a turn done with photos (location removed). The committee covers what stays open. Neighbors see first name and initial only; an announcement can link to an activity. Owners: Community > Volunteer; committee and board: Property & vendors > Volunteering.
- Each online refund line on My account has a receipt icon like payment lines; the PDF shows the amount, date, the payment it gives back, where the money went (kind and last four digits) and its status (Pending, Completed, Did not go through). A recorded refund that later fails opens a "Refund did not go through" board item.
- About twenty kinds of daft question get a playful line in the helper's own voice, with no AI and no question used; Duncan and Lilly joke about where the other one is; many more "can't answer" lines, never the same one twice in a row; money and legal questions and days of remembrance stay plain.

### Fixed

- Marking a turn done checks the holder before reading photos; a trade can't be accepted after sign-up closes; crossed trades no longer deadlock; one refund-status error no longer stops later refunds being seen.

## 0.142.0 — 2026-12-19

The owner setup wizard with passwordless sign-up, a signed copy of each online amendment ballot, 0 meaning no per-person question limit, and an independent review of every pull request.

### Added

- Owners sign up with no password (a passkey, an app or, for owners only, a text code; the password is folded below), and sign in with a passkey or an emailed sign-in code (never a second factor). One printed letter and code per home leads to "Which owner are you?"; co-owners are invited by email only; every new login gets "Your account was set up" with "This wasn't me". The owner setup wizard (Your home, How we reach you, Paying, Your helper, All set; every step skippable) and, on Invitations, the board's Owner setup table (steps done, never choices) and "Try the owner setup steps yourself". One reminder a week after an owner stops.
- Each online amendment ballot submission makes a filled-in ballot form, sealed with the association's seal when one is set up, kept append-only for the home's owners only and emailed to the owner who voted; a failed copy never stops the vote and the owner can make it from the ballot page.

### Changed

- A per-person daily or monthly question limit of 0 means no limit for that period (the portal-wide monthly AI limit still stops questions); the ceilings are 1,000 a day and 10,000 a month.

### Fixed

- On Community setup the default note no longer overlaps its "Use the default" tick box on any step.

### Maintenance

- An independent pull request review replaces the previous automated review service; the merge check needs a recorded review of the branch with an outcome for every medium and higher finding, and release pull requests also get an automated review alongside CI.

## 0.141.0 — 2026-12-19

Amendment voting: the owners vote on changes to the governing documents, one question per amendment, online and on paper, and the passed amendments are recorded and read as amended.

### Added

- Amendment ballots under Votes. The board picks sections of the Declaration or the Bylaws and, for each, changes the wording, rewrites it in full, strikes it, adds a new section or moves it to the other document, with the reason and the impact. Each amendment is its own question with its document's majority; the ballot is voted at a noticed owners' meeting, and mail and online ballots are absentee ballots that close when the meeting starts. A change that needs every affected owner and the Declarant (68 Pa.C.S. § 5219(d)) is flagged and won't open. The redline never relies on color: removed words struck and in [brackets], added words bold and underlined.
- Homes without a login get a cover letter, a black-and-white booklet and a coded paper ballot; owners who chose email get them as a PDF. The QR code opens one public page that only takes a photo of the signed ballot for that home. An independent teller, an owner who is not on the board, checks paper ballots in the order received (the first ballot from a home counts; later ones are kept, not counted) and certifies the count; until then the board sees turnout only.
- Recording and the documents as amended: a passed Declaration amendment gets its recording instrument (with every home and its record owners for indexing), then the recording facts and the stamped copy; it takes effect once recorded, a Bylaws amendment once the count is certified. Each governing document has an "as amended" page, the next ballot starts from the amended text, and the help assistant answers from it.

## 0.140.0 — 2026-12-19

Choosable helpers, the Community guide, tunable AI checks, actions at the top of every page and the email follow-ups.

### Added

- Ten helpers for the help assistant: Acorn, Marina, Oakley, Benny, Rusty, Hazel, Duncan and Lilly (one dog visits at a time and says where the other is), Mittens, Porch and a plain Help bubble. The board picks the community's default in Community setup (`assistant.helper`); each login picks their own on My profile, and the first welcome asks "Would you like a different friend?". Every helper wears Acorn's look for the day. Answers never change with the helper.
- The Community guide under Help (trash day, utilities, the township): 128 ready-made topics in 14 sections plus a Pennsylvania pack that the board fills in, its own questions and answers when Acorn sees a trend, a Needs the board list of questions Acorn could not answer, check-again dates, and a paste-in import. Acorn answers from it and names the topic and when it was checked. Facts only; rules stay in the governing documents.
- Four Help assistant settings for the AI service check: how often (15 minutes), when (around the clock), how often while it is down (2 minutes) and the longest a failure hides Acorn (15 minutes). A passing check brings Acorn back at once, and the check tries the busy fallback models before calling the service down.

### Changed

- Sections that need the board now come first on a home's account, Write-offs, Reporting basis, Close the history, Start from the history, Records retention, Server tasks, Governing documents and Online payments; a guard test keeps them there.
- Online payments lists Recent online transactions: refunds, disputes and bank returns beside the payments, each naming its payment's receipt and showing To record until it is on the home's account.

### Fixed

- An email sent after a save is kept as a record until it is done and retried if the worker stops; the statement mailed after a failed email is that account's; general notices never use a switched-off login's email; the one-off statement email and the voting deadline extension reach owners without a login.

### Maintenance

- A test that fails in the whole run runs once more alone, and a walk flow that fails only from timing no longer stops the gate; both are named in one warning and recorded as a `flaky` GitHub issue, which is scheduled for a fix if it fails a second time. Real portal errors and security findings still block.
- The merge check fails while an automated review conversation is unanswered, and re-checks when a comment changes; every deferred finding opens a GitHub issue.

## 0.139.0 — 2026-12-18

Record scoping, receipts on each payment line, a go-live grace period that holds every charge, a pre-launch send and an AI busy fallback chain.

### Added

- Each online payment line on My account has a small receipt icon that downloads its receipt; the separate Online payments list is gone. Only the account's own people see it; after a sale the buyer never sees the seller's receipts.
- An optional go-live period with no late fees (between the grace period's two dates): board rule `golive.grace_all_charges` lets the go-live grace period also hold charges made during it: no late fee, interest, reminder or notice letter while it runs, and owners see "No late fees until <date>". Needs the board resolution as its citation; off by default.
- While the pre-launch message hold is on, the board may send one announcement past it. It goes only after two board members other than its writer approve it, each with a fresh passkey or app check (approval rule `owner_comms.prelaunch`, fixed at two); it emails every owner with an address on file, without a sign-in link, and mails the rest. Everything else stays held.
- When Acorn's AI model stays busy it tries Gemini 3.1 Flash-Lite, then Gemini 2.5 Flash-Lite, each with its own thinking setting; 3.1 Flash-Lite priced at $0.25 / $1.50 per million tokens.

### Changed

- Acorn's Christmas Santa hat is fluffier, with a fur brim and a pom-pom, and stays inside his circle.

### Fixed

- Acorn's word learning counts only questions still inside the keeping time; member expense claims are named as owed to board or committee members (vendor statement, year-end package Type column, approval trail), not as vendor bills.

### Security

- The last 28 records that belong to a home or a person (meeting attendance, check-ins, ballots, live and phone votes, election turnout and candidates, written consents, board votes and others) are scoped like every other owner record, so a read that forgets to scope is refused instead of showing another home's data. A guard test fails for any new unscoped home or person record. A system administrator without "see every home" now sees these records' audit details withheld.
- A passkey or authenticator app added from a session that used no trusted one, while the login still has an unconfirmed method, inherits the "not confirmed" mark; homeowners see no change.

### Maintenance

- The made-up test street is "Fictional Court".

## 0.138.0 — 2026-12-18

Acorn improvements and smaller fixes: Acorn opens at once, knows the page he is opened on, welcomes people new to the portal and answers owners' common questions; the Ask Acorn button never covers a page's buttons; security lows.

### Added

- Acorn's panel comes with the page, so it opens at once; the old fetch stays only as a fallback.
- An About Acorn page in Help (and "More about me" at the end of his welcome) says what he reads, what goes to the AI, that he can be wrong and never acts, and how long questions are kept; the "deleted after 30 days" line left his welcome.
- "When is my next payment?" gives what is owed and by when, the next charge and when autopay takes it, saying so when credit covers it or autopay is paused or off.
- Send to the board opens inside Acorn's panel with the conversation ticked, normal-size Send and Cancel, and "Sent!" with a link to the request.
- On a phone Acorn is a tab in the bottom bar; the floating button stays on desktop. The question box hint is "Ask a question…".
- On Home change requests, Fees and fines and Voting, Acorn's welcome speaks to the page with two or three questions to tap; only the page's address name is used, nothing more goes to the AI. His subtitle rotates.
- Acorn's conversation follows you from page to page (your own sign-in only, the last six exchanges, none when the board keeps no questions, gone on sign-out or after a sale), and on a wide screen he stays open as you move between pages.
- Acorn writes American English (his fixed lines, pages, the guides he reads, and the AI is told to).
- For anyone whose login is less than 30 days old, a "Welcome aboard" card on the Dashboard with places to start and "Hide this"; in the first week Acorn holds a WELCOME banner.
- Acorn answers owners' common questions; the question set (`regression/assistant/questions.yaml`, 149 entries) is the test. Help's How it works pages are in his library for people who may open them; "Who is on the board?" is answered at once from Board and committees; a question the documents don't cover ("Can I keep chickens?") is said plainly with Send to the board. New owners' guide sections.

### Fixed

- Declaration §§ 8.10 to 8.14 and 3.10 were quoted as 8.9 and 3.9 (a bare "8.10" was skipped as a possible amount); the library is rebuilt.
- The floating Ask Acorn button never covers a page's buttons; it lifts above sticky Save and Back bars and every page ends with room for it.
- The email and paper-mail icons are redrawn, the email header has a gap between the logo and the name, the vendor review form and its moderation are laid out with the shared form styles.
- A board meeting created between two scheduled ones takes the right previous minutes; a canceled meeting gives its minutes item back; a cancel and a live step can no longer cross.

### Security

- Production refuses the `.env.example` key values (now read from the shipped file, no hashes in the code); the vendor form's rate limit counts parallel hits; executive-session records stay off the auditor's Activity log; an ended sign-in says "sign in again"; keeping no questions is honoured on the send page and the about-me answer; names the library never uses are kept from the AI; a phone-code number counts as working only once a code to it was approved.

## 0.137.0 — 2026-12-18

Refund requests for online payments, an everyday name for the monthly charge, a quicker Acorn, and CI images through Google's Docker Hub mirror.

### Added

- On a home's account, an online payment's Actions has Refund this payment: a board member asks for an amount (at most what is left of the payment and the account's credit) with a reason, and a different board member approves (approval rule `payments.refund_request`, permission `payments.refund_approve`); nobody acts on their own home. Payments over 170 days old are refunded by check.
- The approved request shows the Stripe Dashboard steps for that exact payment; the portal's key still cannot refund. A refund of exactly the approved amount is recorded by itself and the owners are emailed (never naming the supplier, nothing posted); another amount is flagged for the board; an approved refund not made in 3 days is emailed to the board once, and any board member may cancel it with a reason.
- Refunds and disputes made at Stripe show in the portal within about 15 minutes (two read-only list calls in the 15-minute task); the nightly sweep stays as the safety net. Accounting unchanged and now tested: $40 owed, $400 paid, $360 refunded leaves $0; Stripe's fee stays a processing-fee expense. Append-only refund requests and steps.
- An everyday name for the monthly charge (Community settings and the setup guide, optional, no citation, e.g. "Dues"), which owners read on every page, statement, email and Acorn's balance answer, also for charges posted before the change. The Declaration's official title stays in the books, on delinquency notices, payment plans and resale records. Blank keeps the official title everywhere.
- Acorn is quicker. A plain question about the person's own records ("What's my balance?", payment method, statement, my lot, my ARC request, next meeting) is answered by the portal at once with no AI call and no question used, with "See more from the governing documents" to ask the documents; the board's Help assistant setting says how hard the AI thinks (quickest by default).

### Fixed

- A multi-word charge name reads all lower case mid-sentence ("monthly common facility assessments").

### Security

- An online refund request and a check refund can no longer both take the same credit; after a sale the refund email goes to the seller's account, never the buyers; only refunds the payment service reports as completed are recorded; after a refund of a different amount nothing more on that request is recorded by itself; approval rechecks the online refund window; an unexpected error while recording still leaves the board its item.

### Maintenance

- The walk database, the image build and the infrastructure scan read Docker Hub images through Google's free mirror (same digests), falling back to Docker Hub.

## 0.136.0 — 2026-12-18

Acorn's personal touch: a personal welcome, answers that fit the question and his own voice.

### Added

- Acorn's first message greets the person by first name and carries the careful words (check the documents, how long questions are kept), with the wording rotating so it never reads the same twice; nothing sits under the Ask box any more. The first name is built into the page and never sent to the AI; days of remembrance stay plain.
- Answers fit the question. "What is my balance?" opens with "Here's what I found on your account:", the figures and "I got this from your account records", with the documents folded behind "See more from the governing documents". "Tell me about assessments" leads with the documents, then what the budget sets, then a folded "See what you currently owe".
- Acorn answers "What's my payment method?" (autopay and any saved method, kind and last four only), "Do I get statements by email?" and "What's my lot number?"; when he can't look something up he says so plainly.
- Quotes read word for word (the library keeps the documents as written and removes names and numbers only from what goes to the AI), so no "[removed]" inside a Declaration quote.
- Acorn's thinking lines and source lines are in his own first-person voice and rotate.

### Fixed

- On an iPhone the keyboard no longer pushes the Acorn panel off the screen.

### Security

- A bank another payer of the home saved is never called "your bank account" (worded as the Pay panel does), and the autopay line names "the card on file"; the budget card shows the next dues change whatever month it starts.

## 0.135.0 — 2026-12-18

Startup costs: what board and committee members paid themselves before the association had a bank account is owed to them until repaid.

### Added

- Claim an expense has a Startup cost box, ticked by default while the books have no bank account, and an optional period (first month and 1 to 60 months) for a cost such as an insurance premium or a year's web address, spread over its months as a prepaid cost.
- An approved claim is the expense in its month, owed to the member under the new fixed chart account 2150 Due to board and committee members, kept apart from 2100 Accounts payable; paying the member back clears 2150 with no second expense. Older approved claims keep 2100, so closed months never move.
- Reimbursements shows what the association owes each board and committee member (approved claims not yet paid, with their startup part) and the startup costs in all, paid back and still owed, with a Startup costs only filter; a member sees only their own.

### Changed

- Repayment only for now; giving up a repayment as a donation awaits the accountant's advice.

### Fixed

- A claim approved before the books had a start date and still owed on the start now enters 2150 the day after the start, so paying it back never lands as the expense; the payables aging and month-end package no longer list members' claims as vendor bills.

## 0.134.0 — 2026-12-18

Email for owners who chose email but have no portal login, and the board records an owner's request for email or mail.

### Added

- An owner who chose email gets monthly statements, generated letters and ARC decision notices at the email on file, with or without a login. Without a login the statement email has no My account, pay or profile links and says how to ask for an invitation.
- Owners without a login who chose email get the voting notice by email, with how to sign up, get help or give a proxy, and their home is left out of the paper voting batch. Voting itself still needs a login.
- Asked for email or mail on an owner's person page records the owner's request (date, how they asked, a note) and switches them to email or back to mail. One board member at Medium and Low security; a different board member at High, waiting in My items. Never for one's own household or someone with a login; the owner is emailed a confirmation. Records are append-only.
- Known limitation: the one-off statement send still links My account for owners without a login; the vote deadline-extension email still reaches only logins.

### Security

- A board member changing an owner's Email on record while that owner (no login) chose email puts them back on mail and tells the earlier address, so moving them to email at the new address is a new request under the approval rule; approving a request refuses when the email on record changed after it was recorded, and the waiting request shows the address. The voting notice email is no longer sent silently: a home none of whose addresses took it gets the letter in a Paper mail batch of its own; an address with a hard bounce gets the letter instead; the notice is emailed once per opening.
- A generated letter is emailed to an owner without a login only when they chose email; the sole board member's own-household request is recorded as their own step; a recused board member is not offered Approve.
- The earlier email address hears of every change to the email on record, and the board member who set it in the last 30 days can't also move the owner to email there alone; the voting letters' batch is made before the emails and a mail outage sends every emailed home a letter; a waiting request leaves My items once the owner signs up; an email filled in by the register import or a merge never inherits an email choice.
- A statement email that fails for an owner without a login sends the statement by mail at once; a co-owner without a login who chose email gets the voting notice even when another owner has a login; preparing a vote's notices is locked per opening; a delivery request is checked again under the lock (a login linked or address changed meanwhile is refused); any failure after the notice email is sent falls back to letters. The mailed fallback is the failed month's statement; a choice is never reset for someone who just signed up; resets are audited.

## 0.133.0 — 2026-12-18

Meetings are easier to run: one agenda numbered the same everywhere, a big Next button for the chair, and opening the live page is enough to vote.

### Added

- One agenda. The live page, screen share, owners' page, workspace, packets and minutes number the items the same way; private items are grouped at the end as E1, E2 (board only; owners and the screen share see one executive session line). Up and Down move an item within its group. Lines typed in a board meeting's Agenda box become items (no motion); scheduled meetings' typed lines are turned into items once.
- Every new board meeting starts with 1. Call to order and, when the previous board meeting's minutes are not approved yet, 2. Approve the minutes of that meeting, voted live; adopting it approves the version attached when the vote opened and publishes it.
- The chair's big Next button takes the next item, then offers to start the executive session, end it, and end the meeting. Tapping a private item during the open session offers "Start the executive session and take this item".

### Changed

- Opening the live page is enough to vote; no "I'm here" tap, and the chair never checks people in. When a member's sign-in won't last to the planned end plus an hour, the page asks Confirm it's you as soon as they open it, before the start, never in the middle of the meeting.
- Votes open at the time in the notice; started early, the vote button is grey and says when votes open.

### Fixed

- An owner vote sent from a meeting reads "Sent to an owner vote" on every screen and in the minutes, never "Adopted (Resolution)"; the minutes keep tabled items under their number.

### Security

- Minutes changed during the vote are not approved by it; a check-in after a fresh check ends at most 6 hours after the check; tabled private items keep recusal in the old minutes; the previous minutes can't be voted before that meeting is held.
- Minutes written at a live meeting are approved only by the board's live vote, never by one member recording everyone's votes; a tabled private item made public later stays private in that meeting's minutes and rebuilt packets; the workspace lists agenda rows only for who may see the agenda; a typed motion can't pose as an owner vote; only typed lines that are a standard item are left out; minutes left on a canceled meeting move to the next one, and a meeting with a vote open can't be canceled; the previous minutes can't go by written consent; the owner packet no longer points to draft minutes.

## 0.132.0 — 2026-12-18

Acorn dresses for the day: a night cap late at night, holiday, season and community event looks, and he explains his look when asked; fixes from the whole-codebase security review.

### Added

- From 10 PM to 6 AM community time Acorn wears a night cap; in the day he wears the look for the holiday or season (Christmas, New Year, MLK Day, Groundhog Day, Valentine's, Presidents' Day, St Patrick's, Easter, Earth Day, Arbor Day, Mother's and Father's Day, Memorial Day, Juneteenth, July 4, back to school, Labor Day, Halloween, Veterans Day, Thanksgiving, and the four seasons). Several looks for one day: one at random per visit, kept for the day. Every look stays inside the cream circle and keeps his hello, thinking and happy moves; reduced motion still stops everything. Answers never change; only the panel's greeting and his busy line do, and days of remembrance keep his usual words.
- The board can give a members' calendar event Acorn's look for its day (cook-out, yard sale, clean-up, National Night Out) on the New event form, seen only by people who may see the calendar; never on board or committee events. The annual owners' meeting day has his bow tie, and a new owner sees a welcome look in their first week.
- "Why do you look like that?" and the like are answered from today's look in his own words before any AI call, without using a question.
- The board turns the looks or the night cap off on the Features step (both on by default).

### Changed

- An AI busy retry shares one overall deadline (one try's timeout plus 10 seconds).

### Security

- A board, staff or sysadmin login re-confirms with a working passkey or authenticator app before adding or removing one, and every passkey or app added or removed is emailed to every address on file; Acorn's privacy filter also removes amounts without "$", lot numbers and account numbers before any AI request.
- Making new recovery codes now asks the same fresh passkey or app check and emails every address; a passkey or app added from a phone-code session that no second board member confirmed never counts for these checks (and with only such methods, adding is refused); a trusted app counts when the only passkey is unconfirmed. More lot-number forms scrubbed ("lot-12", "unit 7b", "lots 12-14"), section lists and rule numbers kept in questions and passages, "why does the tie go to the president under your bylaws?" goes to the documents instead of Acorn's look answer, no send-to-board link on a question about his look, and the welcome look only for a first home.

## 0.131.0 — 2026-12-18

Acorn: the help assistant gets a name and a face, a panel that scrolls with the question box pinned, friendly lines when it can't answer, a way to send a question to the board, and retries when the AI is busy.

### Added

- The help assistant is Acorn, a small acorn in round glasses holding a book, with an oak leaf on his cap. "Ask Acorn" on the floating button, the Help tile and its page; "Hi, I'm Acorn" in the panel; Acorn beside every answer. He waves hello when the panel opens, thinks while an answer is looked up and bounces once when it arrives; he never moves at rest and stays still with reduced motion. The answers, rules and "not legal advice or a board decision" note are unchanged.
- Friendly rotating lines when Acorn is busy, finds nothing, is asked something off topic or reaches the day's or month's limit, each ending with the next step; never about money owed, fines or legal matters.
- The owners' guide has an About Acorn section (his glasses, book and oak leaf, and the outfits he wears for seasons and holidays), so Acorn answers questions about himself.
- "Send this question to the board" under each answer: the person edits the question, may include the conversation with Acorn (unticked, shown first) and sends it as their own Ask the board request; audited without the text.

### Changed

- The conversation scrolls between the panel's header and the pinned question box; a new answer shows from its question, Latest returns to the newest after scrolling up, and the welcome card shrinks once the chat starts. A corner panel at most 70% tall on a computer; full screen on a phone, above the keyboard.
- A busy AI reply (429, 500, 503) is tried twice more, and for a -latest model once more on the pinned gemini-2.5-flash-lite (letter drafting is not retried); a busy failure hides Ask Acorn for 2 minutes instead of 15; every failed AI call keeps a reason code (no text) and System status shows the last failure; answers get a 4,096-token allowance.

### Fixed

- Documents are cut at Article headings too, so the last item of an Article no longer runs into the next Article's heading; every library is rebuilt once.

### Security

- Ended sessions (which hold the send-to-board conversation) are deleted daily; a blocked, cut-off or unreadable answer no longer hides Acorn for everyone; a titled Article heading no longer swallows the Section heading after it; an odd answer shape is a failure, not a crash; "try again in a minute" only when the AI is briefly down; plain words, never a playful line, for money, fine and legal questions; the send message is limited on the server.

### Maintenance

- The private-terms check on `main` denies only exact real values; terms that behave like formats are left out with a warning naming only their number.
- The help assistant's scrub test uses made-up values only, so the private-terms check on `main` passes again (0.130.0's tag was made by hand).

## 0.130.0 — 2026-12-18

An AI help assistant that answers from the portal's own guides and governing documents and from the person's own records, never acting for them; AI usage counted with a monthly limit; closing checks exempt from the check fee.

### Added

- Ask a question (a floating button on every page, the Help page tile and its own page) answers "how do I" and "can I" questions only from the Help guides the person may read and the adopted governing documents, quoting the section word for word and linking to where the person acts. Every adopted document is searched whichever one the question names, and the newest amendment of a section wins. Never the internet: no tools and no search grounding; the portal copies the quotes from stored text and drops a summary the passages don't support. Off by default; switching it on needs a second board member.
- "my home" questions (balance, latest statement, my ARC requests, open requests, the next meeting): the AI only names the kind of question and the portal fills the answer from the person's own current account and their own ARC requests from their own ownership, with a link to the page. "Send me my statement" shows a download button the person taps themselves. Board members also get settings, approval rules (not the manager), ARC requests in progress (recused requests left out) and items waiting. Neighbor ratings come from published vendor reviews only, never as the association's recommendation. The assistant never performs an action.
- Nothing identifiable goes to the AI provider: emails, phone numbers, amounts, community addresses, lot numbers and register names are removed before every request. Questions are kept without who asked, to the day only, for the board's "What people asked", and deleted after 30 days.
- The assistant learns the documents' words for everyday words once a day from unanswered questions, keeping only words found in the library; the board can stop any learned word.
- Every AI request in the portal is counted (tokens and estimated cost, no text) on System status, with 10 questions a day and 60 a month per person and a $5 monthly limit on all AI; the board is emailed at 80% and 100%, and at 100% the assistant hides and the other AI features fall back to the manual way. Gemini is tested every 30 minutes from 7 a.m. to 10 p.m. only, skipped when a real request just worked; the button hides whenever the AI can't be used.

### Changed

- Closing checks are exempt from the check payment fee: a check recorded on a former owner's closed account carries none, and a check the board moves onto one has its fee taken back.

### Security

- Shorter forms of names, addresses and numbers removed; questions not tied to their asker (the per-person limit is now one counter a day, no time of day); approval rules kept from the manager; the library rebuilt when a document's scan finishes; amendments kept with their section; no synonym learning while the assistant is off and no capitalised word ever sent for it; tried words deleted with the questions; scans reserved by the page, not by their bytes; a check moved onto a former owner's account and back gets its fee back, and a check fee not charged for a closing check shows on the Activity log.
- Only a former owner's account closed by a sale makes a check a closing check (a future buyer's account still pays the fee); a long PDF reserves every page and every AI reader sends its output cap, so the monthly AI limit covers the whole call; a word goes to the AI for synonyms only when two or more kept questions use it.
- Each AI request reserves its likely cost under one lock before it is sent, the library is rebuilt when the register changes, names that are everyday words are removed when written as names, labels and settings are scrubbed, switching the assistant off ends a waiting turn-on, no Gemini test once the month's allowance is used, and What people asked shows only the kept days.

## 0.129.0 — 2026-12-17

Fees and fines in one place, each fee booked to its own account, and an optional convenience fee for paying by check.

### Added

- Fees and fines (Budget and money, Finance overview) lists every charge an owner can be asked to pay besides the assessment: late fee, interest, returned check fee, mailing cost of collection notices, collection costs, resale certificate fee, credit card surcharge, check payment fee, paper statement fee, capital contribution, charge-backs and fines. Each row is read from the setting where it lives, with its amount, when it applies, who pays, its citation and whether it is charged now (and why not). Finance roles also see its income account, fund and budget line; board members who change rules get a link to the setting. Owners see the same schedule without the booking details. The portal never charges a fine (68 Pa.C.S. § 5302(a)(11)). A new resale certificate's item 3 (other fees payable by unit owners, § 5407(a)(3)) starts from the fees charged today.
- An optional check payment fee the board may set with its resolution (Online payments). While checks are accepted it is charged once for each check payment a person records, owners are told wherever they are told how to pay by check and on My account, and it is taken back if the bank returns the check.

### Changed

- The returned check fee has its own income account (4120 Returned check fees), the check payment fee 4130 Check payment fees and the paper statement fee 4920 Paper statement fees (they were other owner charges in 4910); months already closed keep the old account. Each fee may have its own budget income line, read before Other income; before the books start, Other income now also counts interest and collection costs. Interest on fees and on interest needs its citation to be switched on.

### Fixed

- The schedule and certificate item 3 show a fee as charged only when it really is (its citation recorded, a card cost above zero, the paper fee's first day reached); Help and My items name the check fee wherever they explain paying by check; a budget prepared from a historic one keeps each fee's own line; moving a check payment to another account moves its fee.

### Security

- A fee's own budget line never takes the charge-backs of closed months, fees and payments moved to another account by a sale keep their own account and a returned check still takes its fee back, reversing a check payment takes its fee back, a payment and its check fee are saved together, and taking back a fee from a month closed before its account moved books to the old account.

## 0.128.0 — 2026-12-17

The paper statement fee, collection letters by email to every owner, and phone-code homeowners no longer flagged as unable to sign in.

### Added

- The board may set a paper statement fee (Setup guide, Statements and notices; amount and first day each cite a board resolution; off until set). Only an owner on paper who asks on My profile for "a statement every month, even when I owe nothing" pays it, once per statement recorded mailed; a statement mailed because a home owes, to an owner who did not ask, is free. Notices, letters, announcements, voting notices and the annual board letter never carry a fee. Each charged statement says how to avoid it (statements by email); a fee with a future first day shows owners who asked a dismissable dashboard warning until it starts. Posted as an other charge for now; the fees and fines release gives it its own income account.

### Changed

- Every collection letter is also emailed to every owner email on file for the home, whether or not the owner has a login or chose email notices; the paper (and certified) letter stays the official one.

### Fixed

- Homeowners who sign in with phone codes are no longer listed as "can't sign in yet" on My items, show "MFA: codes by phone" on their person page, count as signed up on Invitations and the onboarding list, and are left out of the weekly "haven't signed up" nudge, only while phone codes are on, Twilio Verify is connected, their number works now and the pre-launch hold does not hold their codes. Board and staff logins still need a passkey or app.

### Security

- The fee goes on the account the statement was printed for and is never charged after a sale closes it, nobody pays for the monthly choice while the board mails every paper home, failed or test pieces and letters printed before the first day are never charged, and the collection email copy no longer says the owner chose email.

## 0.127.0 — 2026-12-17

Board pages draw in under a second.

### Changed

- A board member's pages took about 2.8 seconds to draw on the 44-home demo against 0.14 for owners, almost all of it in the menu's "waiting for you" counts. Invoices waiting for approval now share one reading of the year's budget and books, an income statement reads the journal once and splits it by month, the ARC reviewer check reads the reviewers once, and the dashboard's visit note no longer makes the page read its figures twice. A board member's My items drops from about 1,900 reads and 2.7 s to about 500 and 0.7 s; the treasurer's dashboard from 2.7 s to 0.9 s. The counts and items are unchanged, each person still sees only what they may see, and a count still drops the moment its step is taken.

## 0.126.0 — 2026-12-17

A maintenance release: polish and the low-severity findings from reviews, the full check and the first weekly scan.

### Added

- Every button that sends a form greys out, shows a spinner and takes one press; after 2.5 seconds it says it is still working; download buttons come back by themselves.
- Every HTML email uses the new bold theme: the brand header with the association's name from the community settings (the short name on a phone), facts lined up label beside value, one main button, a footer saying why the person got it; the plain text is unchanged.

### Fixed

- The invoice page's "Spent so far" note wraps inside the Before you approve card.
- Weekly scan: static files no longer allow any site to read them, and pages and files say they are for this site only (Cross-Origin-Resource-Policy; Cross-Origin-Embedder-Policy on pages without Clarity).
- A refused budget restatement shown again no longer makes expense categories; board-typed project-type names are escaped in the ARC permits help; the recovery-shortening notice says a second board member must agree only when the Approval rules ask for one; a test no longer fails on a local database whose password equals its user name.
- An agreed note on a closed month's difference is not asked again at every later close while the same difference stands (the same accounts moved by the same amounts); the closed-months check writes nothing when the close page is viewed and reads the books once per page; the outside heartbeat ping resolves its host once and connects only to a checked public address.

### Maintenance

- Dependabot no longer proposes Python minor or major jumps for the image base (it stays on 3.13 until the Django 6.2 LTS upgrade; digests and patches still arrive).
- A change to the walk's own tools runs every flow; CI pulls the Postgres image through Google's free Docker Hub mirror (Docker Hub when the mirror has no copy); the weekly run posts its failing tests as one notice; flaky flows stay on the morning list; a repository variable (`PINS_ON_PC`) can send this repository's own workflow-changing pull requests to the build machine while GitHub's runners are blocked; every server script passes shellcheck 0.12 (SC2337: no `| grep -q` under pipefail; a command that fails still never counts as a match).

## 0.125.1 — 2026-12-17

The weekly full check runs to the end again, and the overdue one is logged.

### Fixed

- Opening a file attached to an email in the association inbox is now in the audit log, like every other private file, and the file is sent private, never cached and sandboxed.
- The hourly record chain seal reads every table's keys and columns in three queries instead of three per table, and skips tables with nothing new since the last seal. The same tables are sealed with the same chain; an hourly seal with nothing new drops from about 2.8 seconds to under 0.1. The 18-month simulation, which runs the hourly seal 24 times a simulated day, no longer runs out of time.

### Maintenance

- Full check logged on 0.121.0; its findings go in the next releases.
- A full check is due again 14 days after the last one (it was 21 for one night while an overdue full check was logged).
- The weekly full check removes the walk's made-up upload files (flow-files) before it saves its results, so the results are kept; they are kept three days instead of one, and the simulation stage may run five hours. GitHub often starts the Sunday run many hours late, so its results are reviewed the next morning.
- The simulation's check that a resale certificate for a home in collections states its balance reads the certificate's own wording (assessments due, other charges due beside them, any account credit); it still looked for wording changed in 0.89.0. The certificate itself was right.
- The weekly security scan (ZAP and Nuclei, new in 0.124.0) runs its scanners from script files with plain arguments, and ZAP gets a home folder it can write, so Sunday's scan completes (a run by hand on the fix is green).

## 0.125.0 — 2026-12-17

The tax worksheet says which federal return the association files.

### Added

- The Tax worksheet opens with "Files Form 1120-H" and whether this year's tests allow it. The form is a setting (Settings, Books and close: "Federal tax return the association files"), Form 1120-H unless the board records Form 1120; the board's recorded choice shows its minute beside it. A warning appears only when a test fails, saying to file Form 1120 that year.
- The 85% test (at least 85% of the lots are for homes, Treas. Reg. § 1.528-4(c)) beside the 60% and 90% tests, on the page, the PDF and CSV, and the year-close checks. Every lot counts as a home unless listed in "Lots not for residences".
- Every worksheet figure names its box or line on the 2026 Form 1120-H (Box A to D, lines 2 to 22), on the page, the PDF and CSV, with a link to the IRS's fillable form, so the figures can be copied straight onto it.

### Changed

- The Form 1120 comparison is a fold-out under the worksheet, open only in a year when a test fails.

### Security

- "Lots not for residences" takes only lot numbers (a stray character could stop the worksheet loading; ranges were silently ignored), a share just under 85% no longer reads "85%", the heading names no form in a year a test fails, a board that files Form 1120 gets no Form 1120-H items at year close, and the CSV carries the form link. A value of only commas or spaces in "Lots not for residences" is refused, and a board that records Form 1120 sees Form 1120 on the worksheet downloads, the governance calendar and the Finance overview. Known limitation: an earlier year's worksheet reads today's form choice.

## 0.124.0 — 2026-12-17

Free security tools.

### Fixed

- The setup wizard's capital contribution help examples cite Declaration § 8.7 ($200.00, collected from each buyer at settlement to start the reserve) instead of § 8.12, which is Interest and Charges.

### Security

- SECURITY.md tells people how to report a security problem privately.

### Maintenance

- Zizmor checks the repository's GitHub workflows for security mistakes on every pull request (in the lint job, under a second) and in the local checks.
- A weekly outside scan on Sundays after the night's walk: OWASP ZAP's baseline scan (signed out and signed in as a board member) and Nuclei against a throwaway copy of the portal with the demo community, on the walk's runner. Nothing touches the test site, production or Cloudflare. The run's summary lists findings by risk with page paths only; it turns red on a high or critical finding.
- Zizmor's first run: the private-terms check gets only the one secret it reads instead of every secret; the page crawl and the weekly full check install the browser package from the committed lock file; Dependabot waits 7 days after a new version is published before proposing it (security updates still come at once).

## 0.123.0 — 2026-12-17

Meeting attendance by home, the attendance log, and joining online through the portal.

### Added

- The check-in and live pages show each attendee's name, the first line of their address in small text, and "X of Y homes represented"; lists keep their own scroll with a name filter. Owners see only their own status, I'm leaving and the homes count; the screen share shows counts only.
- An append-only attendance log (joined and left, how, in the room or online, phone or computer, role and homes on the day; never IP addresses, browser or location), read by the board and manager as a PDF or spreadsheet beside the minutes.
- Meetings say In person, Online or Both and pick a saved meeting place (a street address entered once). Notices, paper notices, calendar files and pages carry the portal's "Join the online meeting" page, never the video link: it signs the person in, logs them and opens the video link in a new window.

### Changed

- Having the live meeting's page open counts as present (a page quiet for 10 minutes is logged as left); presence by any route counts toward the quorum and still counts after leaving; the chair's Not present takes someone out.
- The QR code shows only on the screen share ("Check in") and checks in by itself after sign-in; the chair's page is now Attendance. "I'm in the room" shows only for a meeting with a place.

### Fixed

- The walk's reimbursement flow dates its claim and check in the community's time zone (after 7 PM Eastern, today in UTC is tomorrow there and was refused); the Board agenda's query budget counts the Forms 1099 topic that comes due from December 17.

## 0.122.0 — 2026-12-17

Finance fix 2: closed months never change, the statements show each fund, and refunds, the allowance and owner balances follow standard practice.

### Added

- An optional year-end allowance for uncollectible assessments: the close of the year's last month and the year close suggest the balances more than 90 days old, and a board member proposes the adjusting entry for another to approve.

### Changed

- A closed month's figures are kept when it closes, and the next close is blocked if they would read differently. Changing which account an income or expense line posts to applies from the first open day; a balance sheet account can't change once a month is closed. Renaming an account in the chart is not a change.
- Financial statements show revenues, expenses and changes in fund balances with Operating fund, Reserve fund and Total columns, "Excess (deficiency) of revenues over expenses", transfers between funds and each fund's balance at the beginning and end of the period; the PDF and CSV match.
- Accounting setup's groups put credits and recovered bad debt with income and bad debt with costs; 3100 is "Surplus credited to owners".
- A refund from a vendor is coded back to the expense it refunds, chosen each time (never by a rule), not booked as income; coding a line to Adjustments needs a note.

### Fixed

- Homes owing are counted per ownership account, not per home; investments bought before the books started open as an asset in their fund.

## 0.121.0 — 2026-12-16

Finance fix 1: the chart of accounts and the budget use one list, and money one fund owes the other is shown as owed, not as fund balance.

### Changed

- A budget line's Category list is the chart of accounts' expense accounts, by number, under their headings (5000 Operating expenses, 6000 Fees, taxes and adjustments); picking an account with no expense line yet makes one. Income lines name the account they read.
- The reserve contribution is a transfer between funds (3900), never an expense. 1960 Due from the operating fund, 2960 Due to the reserve fund, 1970 Due from the reserve fund and 2970 Due to the operating fund are standard accounts on every chart. A one-time update retires the old "RESERVE Reserve contribution" expense line (it no longer shows under Needs a number) and moves draft budgets' lines on it to the one reserve contribution line.
- When one fund holds the other's money (a reserve special assessment collected into operating, the contribution held until the annual transfer), the books show it as due to / due from in each fund. The balance sheet adds an All funds table whose totals leave those amounts out.
- The reserve is reported as its fund balance, with the cash in its own accounts beneath, on the Finance overview, the resale certificate and percent funded.
- The November sweep measures the operating fund balance: cash plus what homes owe, less bills approved but not yet paid and prepayments. It moves reserve money operating holds to the reserve, whatever the target, as far as cash allows.
- One budget versus actual from the books everywhere: each account counted once, the reserve contribution line's actual is the contribution set aside (other transfers on their own row), every income account maps to a budget source, and interest the reserve earns stays out of operating's other income.

### Fixed

- Accounts with a job of their own (the books' own, loans between funds) can no longer be merged into another account.
- The books read the association's bank accounts once per statement instead of once per line, so pages that build statements (the resale certificate, Finance overview) are several times faster.

## 0.120.2 — 2026-12-16

Releases are no longer held up by cosmetic findings.

### Maintenance

- Expected time: nothing added to a clean walk; about 5 to 15 minutes saved on every release from the shorter walk, about 1 to 1.5 hours saved whenever a cosmetic finding would have meant another full CI round, and 35 to 60 minutes per flaky flow.
- In a pull request's walk, a problem with how a page looks (cut-off text, spacing, alignment, wrapping, sizes, label wording) is a low finding. It no longer fails the merge check; the run lists it in a notice, the next morning's list keeps it until it is fixed, and the next release fixes it. Anything about what a page or flow does (errors, downloads, who sees what, a flow that does not finish) still stops the merge.
- A release's walk no longer crawls pages; it runs only the multi-person flows its changes touch (and the guide checks). Every page is still crawled every night on main, and what that finds goes on the morning list. Measured: the release walk drops from 30-58 minutes to about 10.
- A multi-person flow that fails in the walk is tried once more on its own before it counts (at most three flows; more failures than that is not a flake). One that passes the second time is listed as flaky and stays on the morning list until its cause is fixed; one that fails again stops the merge as before.
- The weekly full CI run on main (Sundays) gets a script that lists its failing tests in one notice for the next release check, so they are fixed in the next release. It had been red since 2026-11-29 on one test that read the weekly run's own simulation setting; that test is fixed.
- Release process: releases no longer wait for a screenshot review. Screenshots accompany meaningful visual changes only.
- Release process: automated review comments on a release are fixed in one push before the full CI run; after the first round only a real security issue or a medium-or-higher weakness holds the merge, and lower findings are deferred.

## 0.120.1 — 2026-12-16

Test fix only: the test suite no longer fails when a run crosses midnight in the community's time zone. Nothing on screen changes and nothing needs doing.

### Maintenance

- A test that starts in the last half hour before midnight now runs on that day throughout (it read one day before midnight and another after).
- The persona world and the demo seed are built on one day, and their tests run on that day after midnight (the sale "30 days ago" and a check issued "today" moved by a day).
- The co-owner deed test reads its date once.

## 0.120.0 — 2026-12-16

A single board member can do all of setup alone.

### Changed

- Five steps that needed another board member even in setup mode can now be done alone, after a passkey or app check, in initial setup mode or by the only board member: approving the Annual Board Letter you sent, a committee's sender name you proposed, counting petty cash as its custodian, deciding an owner or contacts change you asked for (for the only board member, also one that removes or renames them; a request that adds them still goes to another board member), and correcting an opening balance with no 24-hour notice. Each is recorded and shown to the next board member, as before.
- Still unchanged: setup mode refuses anything that moves real money (live payment keys, a live bank connection, real automatic charges and checks). Also unchanged: an owner's account recovery wait, the owners' vote on a special assessment (Declaration § 8.6), no board seat for oneself, and two people to reopen setup mode after it ends.

### Fixed

- The only board member's own home in Import homes and owners. Before, it was imported only if their passkey or app check was still fresh when they opened the check page; once the check had lapsed, the home was quietly marked "Lists you: left for another board member" and skipped. Now it is always planned like any other home (its owners, collection stage and emails), shown as "Your home: you confirm it's you when you import", and Import asks for the passkey or app first, then records it as approved alone. With a second board member, one's own home is still left for them.

## 0.119.1 — 2026-12-16

A fix to 0.119.0's release checks only.

### Maintenance

- A made-up test address in the heartbeat tests looked like a private value to the repository's privacy check, which held back the 0.119.0 release. It is now a plain made-up address. Nothing in the portal changes; 0.119.0's notes below apply.

## 0.119.0 — 2026-12-16

The portal on oakcreekhoa.com: the edge plan, a guided address change and the passkey buttons.

- Action needed: After installing, and only if your portal moved address: passkeys belong to the address they were made on, so sign in once with your authenticator app or a recovery code and add a new passkey under Sign-in and security.

### Added

- A guided way to change the web address of an installed portal. It asks for the new address and whether the old one keeps working, changes only the address settings, recreates the web server and the worker, and checks the site answers at the new address and the worker stays up, putting the old settings back if not. The setup guide's server step shows the address emailed links use.
- Outside heartbeat on Keys and connections (sysadmins): paste a Checkly heartbeat URL and the portal pings it every 5 minutes, so Checkly emails you if the server or its background worker stops. Last ping on the same page shows whether pings get through. Set the Checkly monitor to a period of 5 minutes and a grace of 10 minutes.

### Changed

- Production moved from prod.oakcreekhoa.com to oakcreekhoa.com (www and the old address send visitors there with a permanent redirect, keeping the page). The repository's Cloudflare plan now describes the zone as it runs: SSL Full (strict) by default, probes for any `.php` page refused, a one-click browser check for a sign-in whose password is in known leaks (Cloudflare's leaked-password detection), AI crawlers blocked, continuous script monitoring on (report-only: it lists the scripts the pages load and never blocks one), the country check on every portal host, and an old address answered with a redirect. `apply.py --check` finds no drift.

### Fixed

- The Cloudflare token list in the sysadmin guide now names Page Shield: Edit and Bot Management: Edit, and an apply run with any line it could not read ends with a warning instead of success.
- On Passkeys, Edit and Remove are two separate buttons instead of one underlined line that read as a single link; Add a passkey is a button too. Other sign-in pages built on the same parts (confirm it's you, its alternative options) show buttons set apart the same way.

### Security

- The address change rolls back on a failed restart too, removes its copy of the server settings on every exit and checks the new address reaches the portal through Cloudflare first; the AI crawler setting leaves every other bot setting as it was. Known limitation: while the old address is still allowed, only Cloudflare's redirect keeps the operations area there behind its extra sign-in, so run the address change again without the old address once the redirect works; the production run gives the test site the country check only.

## 0.118.0 — 2026-12-16

Fixes for the security scan's verified logic findings. None was reachable by an outsider.

### Fixed

- An agenda item's description shows as paragraphs again (since 0.111 it showed "<p>" as text). Turning on official notices for another email asks a phone-code login to confirm it's them, then comes back.

### Security

- A code check Twilio refuses counts toward the wrong-code limit; per-person and per-address locks on phone code checks; each sign-in number keeps its own verified date; a Stripe charge the books never recorded is tied to its checkout's home; the update refuses a release tag that moved; record merges, rule edits, demo approvals, key decisions, interfund transfers, check clearing, legal holds and sole-board records re-check under their locks.
- A board member can no longer edit, withdraw, remove, sign or send their own matter's agenda item; when the office named for approving a reversal, an owner credit or a charge reversal is recused or hasn't acted, the board permissions' fallback lets the rest of the board finish it, so the request is never stranded (a member still can't approve one on their own home). A written consent and a meeting vote on the same item can't both be open.
- The Inbox re-checks a message under its lock before adding it to a thread, and "Email checked" now also needs the sender's authentication. The participant list no longer names homeowners added while a thread was anonymous. Members held back by the elevation guard no longer get role mail (action items, test-system copies).
- E-signature envelopes follow the document library's rules for recused members; Sends hides owner notices and their letters about a member's own home, and fails closed.
- A paper statement prepared before a sale keeps the account it was made for, and never prints the buyer's account to the seller. A neighbor acknowledgment made on the closing day belongs to the owner of that moment, not the whole day; ballots the same.
- Phone sign-in codes are refused unless every line check (line type, SIM change, number reassigned) answers; the Keys and connections test names each check. A board-only governing document stops a resale certificate. Changing the automatic payment schedule or taking installments out is locked after a recovery, like cancelling; the recovery lock may now be set up to 30 days. Neighbors never see township permit papers. A held letter for a home sold meanwhile is re-addressed to the new owners if it is a notice, and left out otherwise. A surplus distribution approved by a recipient who proposed it needs a second approver, even when the rule is set to one. Minutes settled as "corrected" after a disputed phone vote wait for the chair's correction; "approve at the next meeting" is approved only once a later board meeting has been held or run live. The conflict-of-interest item names members without a login. The letter privacy check also catches one-word and legal names. A member whose own matter an item is sees only its title in the live meeting and in the minutes under review, and the draft and executive-session minutes filed in the library are withheld from them.

## 0.117.0 — 2026-12-16

Security fixes from an automated code scan. Nothing on screen changes.

### Changed

- HSTS is also sent by Cloudflare's edge (a year, no subdomains), so its own sign-in and redirect answers carry it; the edge plan (`infra/cloudflare`) now expects it on.
- The edge plan's country check (`--country-allow US`) is now a one-click browser check on the sign-in, reset, recovery, invitation and registration pages and the vendor form only, never a block and never other pages.

### Security

- Dependency upgrades: cryptography 51.0.1, pyhanko-certvalidator 0.33.1, pypdf 7.4.0.
- Forgot password: the passkey or authenticator step after the emailed link now allows 5 tries an hour per login (20 per client); over that it waits and the attempt is audited.
- The Dependabot auto-merge job runs only for a pull request from Dependabot's own branch in this repository, never a fork's run (the repository is public). No CI time change.
- The regression tools pass the authenticator command its secret as an argument, never through a shell.

## 0.116.0 — 2026-12-15

The board may choose not to send a year's Annual Board Letter.

### Added

- **Not sending a letter this year?** on the Annual Board Letter page, and on a started letter's page: a board member picks the year and gives a reason (seen by the board only). The letter is the board's choice; neither the Declaration nor the Act requires it. My items and Decisions waiting for you then stop asking anyone to write, approve or sign that year's letter. A letter already started keeps its work but can't change or be signed; **Send it after all** brings it back where it was. A published letter can't be skipped. The choice is kept as a record and audited without the reason.

### Security

- A skip and a step on the letter (drafting, sending, approving, signing) (and every other edit to it) now check each other under the letter's lock, so a skip that lands mid-step stops it; a skipped letter's page shows "Not sending this year" instead of a next step.

## 0.115.0 — 2026-12-15

Three features: the budget proposes the monthly assessment (changed only by a board resolution), auto-pay cost cards, and charges from before a home's owners.

### Added

- **Monthly assessment** card at the top of the budget page: the amount in effect, changes already scheduled (cancel them there too), what an adopted budget set, and on a draft **Propose assessment amount**, the monthly amount per home the draft is modeled on (today's amount by default when it covers the costs; never below what operating costs need). It replaces the "Keep today's amount" box.
- **Restate budget** opens every line as the draft's editor does (a year spread evenly, or month by month). Months that have begun are locked as budgeted, with each month's actual beside them, and a restatement takes effect next month or later. **Monthly assessment per home** and **Homes expected to pay** set the assessment income from the effective month (amount x homes, never typed); a new amount is charged to owners from that month; the reserve contribution is the rest, so the budget still balances. The restatement's resolution and the yearly cap apply.
- The draft's Monthly assessment card has **Homes expected to pay** (every home by default); the assessment income is the amount x those homes x 12 months.

### Changed

- A budget has **one reserve contribution line**, the rest of the assessment (income less operating expenses). It is never typed and moves only with the proposed amount; Start next year's budget turns a reserve plan contribution into a proposed amount that covers it.
- **Send for board approval** proposes the budget and the amount together: the motion names it ("and sets the monthly assessment at $67.00 per home from January 2028 (now $45.00)", or "and keeps ..."). Adopting schedules it as before.
- **The monthly amount changes only by a board resolution adopting or restating a budget**, since it changes the budget's income and reserve contribution too. Community settings shows the amount and its schedule with a link to Restate budget, but no longer changes or cancels it; the first amount in setup is the only one typed there.
- A change typed on Community settings before this release, for a month still to come, is **held** and never applies; the board cancels it to clear it.
- Auto-pay set-up (monthly and annual) shows three cost cards like One-time payment: Bank account, Debit card and Credit card, each with the amount, any surcharge, the HOA's processing cost (when shown to payers), one Cheapest badge and its own Set up button; side by side on a wide screen, one above another on a phone. The radio buttons and Continue to Stripe are gone. Debit and credit both open Stripe's card page; the surcharge follows the card Stripe reports, as before.
- One-time payment's first step: one line says where the account stands (balance due, or the credit and how much can be paid ahead), then a short amount box with one hint, the fee note and "Next: choose how to pay". The saved bank is no longer named on this step (it read as the payment method); the next step still offers it with Remove.
- One-time payment's "Choose how to pay" cards sit side by side too (one above another on a phone), so all three options look the same; HOA costs stand out on their own line in bold; the "Save this bank for future payments" box is gone: a bank payment always remembers the bank (nothing extra on the Bank card), and the next payment offers it with Remove.
- Restart the server: the When choice uses the standard choice rows.

### Fixed

- Pages payers see no longer name the payment provider: "a secure payment page", "the payment provider" (board pages still name it).
- Getting started: "Pay ... automatically" no longer says "(optional)".
- Annual auto-pay cards show the yearly amount for the month selected, the same figure the authorization names; choosing a month whose year differs returns to the cards with that month's amounts before anything is set up.

### Security

- Drafts keep the monthly amount they were drafted on when upgrading; adopting a draft that keeps today's amount schedules exactly that amount, never one rounded up; a held change lapses once its month begins; the audit log names the resolution with each scheduled or cancelled amount; the budget motion says the amount starts in its month or the month after adoption if later; clearing the proposed amount always means today's amount again.

## 0.114.0 — 2026-12-15

Four hard-to-use pages reworked, and Upload a statement on Reconcile.

### Added

- Every long pick-several list (documents on a board agenda item, the library documents on a meeting, the people on a thread) is a search box: type part of a title or name, choose with the mouse or the arrow keys and Enter, and the choices show as chips with a remove button. Agenda documents are listed newest first with their folder and date. Without scripts the ordinary list still works.
- **Upload a statement** on Reconcile and on Find the difference: upload the bank's statement (CSV, Excel, OFX or QFX; PDF when the AI reader is set up), check the preview and come back to the reconciliation. Statement uploads no longer need the Bank feed switch; the Bank feed page and bank connections still do.

### Changed

- A draft survey reads top to bottom in one column: Details, Questions (each question's Up, Down and Remove beside it, its edit panel under it, Add a question in the same card), Documents, then Open the survey last. A draft vote and election show Open voting after the documents. Adding documents is two aligned rows ("Link a library document", "Upload a file"), and the help says "when the survey opens" on a survey.
- What to bring: the requested items and Also bringing share one column grid (Item, Requested, Quantity, Person): one row per item with what is still needed, then one row per person; Change item opens over the row. On a phone each item is two lines, quantities right-aligned beside each name.
- The Annual Board Letter's facts sheet is one table across the page, grouped by section: the fact, its value to edit, Leave out, and where it came from; facts the portal cannot give (not in the imported history, not kept) are muted notes, not boxes. The signer and approval sit above it and Approve, Save and Compute again in one button row under it. A list fact no longer shows template code in its box.

### Security

- A fact the records cannot give can still be typed (Enter it); an upload from Find the difference comes back there, a discarded one too; a PDF statement uploaded with Bank feed off is read by Gemini when its key is set, as the form says (accepted).

### Maintenance

- Walk: four new layout rules from these reports (long pick-several lists are searchable; cards stacked in one column share its width; no text is cut off inside a narrow box; no side column runs far longer than the page beside it), each with its report in the reported-layouts corpus. 33 page-specific spacing rules no page used any more removed. What the new rules found on older pages is fixed: on the Bank feed page the matching lists take the wide column and the accounts and statement import sit beside them (on a phone they still come first), and the name box under the chart of accounts' Needs a number is wide enough for the name.

## 0.113.0 — 2026-12-15

Faster releases: the whole layout walk runs overnight, and a release walks only what it changes.

### Maintenance

- The morning list: after each night's walk, the failing checks grouped by page, new since the night before first, then still failing, then fixed, in the run's summary and as a notice the morning summary reads.
- Expected: pull request CI back to about 40-45 minutes (from 65-95).
- A pull request's walk covers only the pages and flows it changes (the pages of the views and templates it touches, for every role on desktop and phone; the flows that open them; every role's home page when shared styles or parts change; no walk when nothing people see changed). It stops a release only for a problem the release brings: a check that passed in last night's whole walk of main and fails now. Problems already on main go on the morning list instead.
- The whole walk (every role, page, state and flow, about 90 minutes) runs nightly on main on the project's own build machine at 1:30 AM Eastern, no longer during the day: GitHub was starting the scheduled walk hours late, beside the day's releases. CI's weekly run on main no longer walks.

## 0.112.0 — 2026-12-15

Close the imported history in one go.

### Added

- **Close the history**: Month and year close → Imported history → Close the history. The page shows the three steps (import the history, start the books where it ends, close it) and closes every month of the history before the portal's books start, through the month the board picks (the last one by default), and every fiscal year wholly inside that range at once, each as "Closed with the history (outside the portal)", without the month-end checks. The portal's own months still close on Month and year close with their checks. One board member asks and a different board member confirms (approval rule "Close every month and year of the imported history at once", with a fresh check; in initial setup mode one completes it alone); audited, the board emailed, My items for the other board members.
- Closed history is reference only: nothing is posted or backdated into it, a historic import that adds or changes a figure in a closed month or year is refused, a correction there cannot be accepted, and the books' start no longer moves. A month closed with the history shows that, not the checks.
- Historic data links to Close the history; fiscal years closed with the history are listed on Month and year close.

## 0.111.0 — 2026-12-15

The budget's reserve contribution held in operating until the sweep, and a sweep the board may restate at any time.

### Added

- The board may restate the sweep at any time of year (Reserve page → Restate the sweep now). A restatement counts the earlier sweep's transfer still on its way and its owner credit still awaiting approval first, so nothing moves or is credited twice; an earlier sweep not yet adopted is replaced. The reserve target and operating minimum may be put in force at once or from next year.
- The November sweep is a line on the base operational calendar (Calendar → plan the year), with a note that the board may restate it.

### Changed

- The budget's reserve contribution is no longer expected as a monthly transfer. The day after each month ends it is recorded as due to the reserve (operating's "Due to the reserve fund", the reserve's "Due from the operating fund") while the cash stays in the operating account, so unexpected operating bills can still be paid; it counts toward the reserve target only once the sweep's transfer reaches the reserve account. The Reserve page shows what is held and warns when operating is using the reserve's money; the month close checks the month was recorded instead of a transfer; the cash-flow forecast moves it in the sweep month.
- The reserve target caps the sweep. If the reserve has no room, the held contribution is released by the sweep resolution, which says it re-designates money the budget showed as reserve contribution, and is credited to owners with the rest (Declaration § 8.10).
- On a board agenda item the sweep's working (and any description that lists figures) reads as a table of amounts.

### Security

- Only money that left the operating account pays what it owes the reserve; what is due moves before the operating minimum is tested; adoption works the sweep out again on today's money, release included; only a later sweep of the same year still before the board replaces an earlier one.

## 0.110.0 — 2026-12-15

Email and paper mail told apart everywhere, and layout checks for the kinds of problem reported in testing.

### Changed

- Email shows an @ and paper mail a stamped envelope with address lines, portal-wide; messages (Inbox, Ask the board, committee topics) show a speech bubble and sending a notice a paper plane. The old envelope that meant both is gone.
- Buttons and pages say "Send by paper mail" and "Pre-launch message hold" (the hold also stops emails and texts).
- Publish & decide shows one Votes and surveys tile; the separate Surveys tile opened the same list.

### Fixed

- Buttons side by side in a row (committee cards and about 120 other rows) keep a gap between them.
- Every section that opens looks the same: Record a purchase and the other investment forms, Add an account, Retired accounts, Correct this certificate, the paper mail folds and a policy's All the details now show the + box like Add a question; small folds (Why?, Show the schedule, the FAQ) show an arrow again.
- Send for board approval, Acknowledge on a records request, the decision buttons on Decisions waiting for you (no longer out of line), Present by phone in a live meeting and Stop including special assessments keep 16 px above what follows; Print checks and Record as issued sit in one button row under the fields; the ARC neighbor buttons (Send by email, Send by paper mail, Print a paper form) form one tidy row; an invitation's Re-send and Revoke keep a gap; on a phone every link in a waiting strip is a full tap target.
- The Board agenda no longer fails with a server error when it is opened on two screens at once (two page loads added the same waiting item).
- Reports (ARC, collections, open invoices, violations, work orders) and the Activity log's action list show steps and statuses in words, never program names; a capital project's history says what changed in words; Help pages and a person's page offer Ask the board and Send invitation once; buttons at the end of a paragraph or form keep a gap above what follows; the general ledger's account tables and the payables aging tables line up their columns; the bank page's Not matched list no longer squeezes descriptions into a strip; the setup wizard's "Check or correct" stays folded unless a correction failed, so no hole opens beside the fields; the Clarity page's notes read as sentences; a household member reading a resale certificate no longer gets a link to the list that refuses them; the historic budget's note sits under its heading; the vendor review photo description label no longer wraps.

### Maintenance

- The walk checks every page it opens, at desktop and phone width, for twelve problems taken from testing reports: words broken letter by letter in a squeezed column, side-by-side fields whose boxes don't line up, a tinted strip running to one edge only, program names on screen, the same button twice, ragged rows of buttons, labels going two ways in one form, a heading crowding the box above, a table column squeezed into a tall strip, an icon that draws nothing, buttons side by side that touch, and a section that opens without showing a + or arrow. A button now needs 16 px from the next section (was 8 px); like tables line up their columns across the whole page.
- Every reported layout problem has a small reproduction in `regression/tests/test_reported_layouts.py` that must be caught, with its fix that must pass; the multi-person flows run the same layout checks after every step; the walk opens up to 3 different records per page type (last, middle, first), skipping ones that look the same.
- Page-specific spacing in `static/css/site.css` is frozen at its current count and may only shrink; templates carry no inline layout styles (`core/tests/test_layout_one_offs.py`); `docs/claude/ui-review.md` holds the layout checklist used before screenshots are shared.
- A pull request that changes pages, styles or the walk runs the walk on the project's own build machine (the nightly walk's runner) whenever its tests run there, and any layout failure (or a new failure against the baseline) stops the release.
- The walk serves pages from several server workers, crawls desktop and phone together and runs the flows in parallel lanes on copies of the demo database (`WALK_SERVER_WORKERS`, `WALK_CONCURRENCY`, `WALK_FLOW_LANES`).
- The Help guides' pictures are checked on a fresh demo site of their own beside the multi-person flows (on the walk's site the effort pass had approved the pictured invoice and the flows' scene signed board and committee members out); a row of buttons that wraps is judged as the row a person sees, through wrappers drawn as part of it; the lot map and resale certificate flows follow the map on the directory page (0.108) and the corrected certificate (0.107).
- A pull request's walk on the build machine installs its tools into a folder of its own and removes every sign-in file, never touching what the nightly walk uses; a crashed flow lane fails the walk instead of dropping its flows; lane copies are always removed; the dark pass runs after the flows.

## 0.109.0 — 2026-12-14

The November sweep to the reserve target with an owner credit, a full activity log, and every email and letter checked against the service that sent it.

- Action needed: After installing, the board sets the operating minimum with this year's reserve target on the Reserve page.

### Added

- The board sets a reserve target and an operating minimum each year. In November, once October is closed, the portal proposes one board resolution: operating money above the minimum moves to the reserve up to the target, and the rest is credited to owners in proportion to what each paid (Declaration § 8.10), applied to their next assessments. Prepayments owners made are never counted as surplus. The transfer waits for the bank and the credit goes through its own approvals, so the board can make the bank transfer itself.
- Activity log (board, auditor): every recorded action, by a person or by the portal's own background work, filtered by who, area and action, with a CSV; each day's background jobs are kept after the worker clears them (failures and one-off jobs one by one, routine jobs as a daily count).
- Sends and deliveries (board, manager, auditor): every email and letter with who sent it, the service's reference and whether SMTP2Go, SES or the mail service confirmed it; refused emails are now recorded too; a daily check counts what is unconfirmed. An ARC request shows each neighbor acknowledgment email's delivery under that neighbor.

### Changed

- Nothing is ever credited to owners out of the reserve. The year-end "owner credit of reserve above the minimum" step and the settings "surplus from reserve" and "reserve excess margin" are retired; the Reserve page and the Finance overview speak of the reserve target.

### Fixed

- On the day of a sale, a record made for the seller before the transfer was recorded stays the seller's and is not shown to the buyer.

### Security

- The Activity log and Sends hide who did what on a matter you are recused from or a record you may not read; the November sweep runs once a year and adoption re-checks the owner credit against the operating minimum; a plain SMTP batch that stopped part-way reads "Not known", never "refused".

### Maintenance

- Project standard 1.6.4 (reusable workflow pins).

## 0.108.0 — 2026-12-14

Fixes from overnight testing, the passkey fix and low-severity review findings.

### Added

- ARC: the owner marks a project complete; reminders from the day after the planned completion date (or 3 months after approval), then every 3 months; complete by itself after 18 months.
- Documents has "Documents related to my Property", a tile per home leading to everything about it on My home.

### Changed

- ARC: one Send back or Approve pending permit vote returns the request to the owner (rule `arc.return_votes_required`, default 1); while any reviewer voted Deny it waits for the full committee (`arc.deny_and_return`, default wait). The flow shows "Pending Homeowner Update".
- ARC: pending a permit is no longer an approval: no decision or letter; the owner is emailed "Township permit needed", sees only the upload and a blue **Submit all Permits** in the permit box; one committee member checks it, confirming without a citation or returning it with comments; a returned permit step shows no check mark; then "Approved pending Homeowner Acknowledgment". The permit box is the owner's next step in the main column, above the neighbors' acknowledgments. Until a permit is uploaded, Submit all Permits waits in the permit box with the reason; the request's badge reads "Pending Homeowner Update: township permit"; an owner's own step that is not ready no longer shows the board recusal note.
- ARC: votes read in words; Send by mail is on the latest decision only; Download letter, Send by email and Send by mail are one even row of buttons with the notes below; "Ask the neighbors again after the owner's changes" explains itself.
- Neighbor sign-off "Send a reminder" waits 3 days between sends and says when the next one may go.
- Directory: owners on the deed are listed (name and address) unless they check "Hide my details in the Directory (I understand property ownership is public information)."; hidden owners are off the lot map and listing for neighbors, the board, manager and auditor still see them marked; household members and tenants never appear; email, phone and photo stay opt-in. The listing is one card per home: every owner, then household members and tenants who chose "Show me on my home's card" (off by default; view-only contacts never). The Homeowners, Board and Committees tabs sit above the map; no subtitle.
- Resale certificate numbers start with the lot number (117-01).
- My account shows whether a special assessment is in the monthly autopay, with an "Include in monthly payment" link; statement buttons, the deed-change request and paper form fields are spaced and aligned.
- Also bringing is laid out as the What to bring table; Email updates choices show open, the saved one picked, and save as picked; the Board zone's "More: everything waiting for the association, finance at a glance" is gone from the Dashboard.

### Fixed

- A chosen lot on the map shows its heavy border on all four sides.
- Who marked a mailing as mailed is on a certificate's history; citations follow "documents are silent" everywhere and the insurance card without minimums; a live check-in records its basis; very long PDFs are not reworked past 300 pages; a recovery or emailed code never counts for the live window.

### Security

- Removing a passkey or authenticator ends the sign-in it gave at once for fresh checks, the live-meeting 12-hour window and the board-powers guard; a live-meeting check-in already made runs to its end (at most 6 hours; 0.109).
- Any committee member may confirm a submitted permit, including the one who asked for it, but never on their own or a neighboring home (recused); Verify no longer reveals whether a home has a resale request from a made-up title; the permit-needed email never goes to a former owner; a deemed approval pending a permit sends its decision email only.

### Maintenance

- Help guide words, the decision record, the roadmap and the area reference files brought up to date; the guide pictures follow in 0.109.0.

## 0.107.0 — 2026-12-13

Every document on its home's page, and corrected resale certificates with their own history.

### Added

- Documents for this home on the home's page (board) and on My home (owners): library documents filed for the home, ARC plans, photos and decision letters, violation notices and photos, owner request files, resale certificates, recorded deeds, and for the board charge-back files and Paper mail to the home. The board sees every ownership period; an owner sees only their own period (and what goes with the home), never a previous owner's.
- Issue a corrected resale certificate. It supersedes the one issued, says what was corrected and that the buyer's five days under § 5407(d) start again, and is signed, sealed and stored as the next number; the original is kept exactly as issued, still downloadable and marked Superseded; no second fee; the requester is emailed; Verify recognizes a superseded copy and names its replacement.
- A resale certificate's History lists every email, mailing sent, mailing recorded as mailed and download: who, when and which certificate.

### Changed

- When nothing is owed, the owner Dashboard's balance card always offers My account, never Pay now, even when the next payment isn't covered by a credit (paying ahead stays on My account).

## 0.106.0 — 2026-12-13

Portal polish and fixes from testing.

### Added

- Make this a motion on the chair's live screen for an item without one (an item brought forward from the floor keeps its flag in the minutes).

### Changed

- My account is reorganized: amount due and what it is made of, Autopay, the bank payment processing notice, Make a payment (solid primary buttons), How to pay; the statement and the yearly summary sit together below Open charges. A bank payment that covers the whole amount shows "Payment processing" instead of Past due and the buttons turn outlined. The overdue interest policy is a quiet note at the foot of the page, not a box at the top, and only while interest is charging (nothing at 0%).
- The owner Dashboard shows Pay now once (the You owe card; the pay row is gone from For you to do); while a full payment processes the card says so.
- Waiting for you rows carry a small Overdue or Due soon tag instead of a colored band; the "What this page is for" boxes are gone portal-wide.
- Setup wizard rows line up when a label wraps; dollar boxes show thousands separators as you type and accept commas and $ everywhere; citation boxes take any text; when the documents are silent on insurance minimums, the amounts are the board's call and need no citation.
- Insurance is upload-first: Add a policy starts with the declarations page, a policy opens with What's covered (insurer, period, limits, deductibles, premium, the stored page); insurance minimums are optional and advisory ("Below the minimum you noted", never a danger item); the § 5312 lines are one folded What the law says; the § 5312(c) lapse notice to owners stays.
- The owner budget page's Difference column is a plain +/- amount against the budget so far (now its own column), with no status words or colors; money in and money out are teal and amber.
- The Neighbor directory shows the lot map on the page above Owners, Board and Committees; past meetings' Minutes button opens the file directly (same checks and audit).
- While a meeting is live, Join live meeting is the first thing on the Dashboard for the board and owners.
- During a live meeting, check-in and the meeting's own steps accept the session's passkey or app sign-in from the last 12 hours (meeting started under 6 hours ago) instead of a new prompt; every other sensitive action keeps its fresh check.

### Fixed

- Every PDF sent to the print-and-mail service is US letter portrait: a landscape page (a wide table, a plat) is turned a quarter turn on its own sheet, never shrunk, and other sizes are centered; PostGrid refused a resale certificate for mixed page sizes. The resale certificate PDF is made the same way.
- The household approval link lands on the request itself; link targets clear the phone's top bar.

## 0.105.0 — 2026-12-13

Setup mode reopened by two board members, and the typed-matter vote fix.

### Added

- Initial setup mode can be reopened on any portal, the live one included. A board member asks on the Initial setup mode page with a reason; a different board member agrees there or from Decisions waiting. Both confirm with a passkey or app first, nobody agrees to their own request, and no fallback lets one person do it. Both are in the audit log, the board is emailed at each step, any board member may cancel, and a request lapses after 7 days. Reopening starts a new Setup guide run. Only the two who reopened it may approve steps alone, and it ends by itself after 72 hours, or sooner when that run is complete or a board member ends it. While it is reopened, owners' payments (Pay online, automatic payments) keep working; disbursement checks and new live payment keys are refused. A new row on Approval rules (Reopen initial setup mode); only its fresh check is a setting.

### Changed

- A vote whose title or description is about a typed matter (amending the Declaration or Bylaws, ending the community, removing a director, rejecting the budget, a capital improvement) is refused under any other type, not only General, with the type to choose; wording naming two such matters is refused with "hold a separate vote for each", on Votes and surveys and in a live meeting.
- The test system's warning clears once its next update runs the clean-up.

### Fixed

- The disk warning on System status no longer counts an update's image that the clean-up after a later update removed, and Free disk space (run after every update) now also removes the database, scanner and other service images that an image update left behind.

### Security

- A server with setup mode reopened is not a new server, so Restore from a recovery kit stays refused, in the portal and on the server.
- A lapsed request can't be agreed before the worker records it; a request from someone who has left the board does not reopen; one request at a time; agreeing is refused while viewing as someone else and is never in a batch.

## 0.104.0 — 2026-12-12

Setup wizard redesign and the 0.103.0 review's fixes.

### Added

- Use the defaults for this group (a setting the documents govern still needs its citation) and Accept every proposal that matches the documents, on each step.

### Changed

- The Setup guide starts with the seven Needed before opening steps; they are the only steps it asks the board to walk, and the last one goes on to Review. Every other step is listed under Review when ready, working on its defaults until someone gets to it. Initial setup mode still ends only when every step is done, or when a board member ends it.
- Meetings and voting is now four steps (Meetings, Votes and elections, Board decisions, Calendar) and Records, resale and board offices three (Records requests, Resale, Board offices); each step in the lists shows how many settings it holds and how many need checking. Progress recorded on the old steps carries over.
- One row per setting, using the page's width: the value and its default, the citation, and beside them the documents' proposal as one "Use 25% (Bylaws § 3.6)" button with Reject and Check or correct; help, PA law and the example are under About this. A phone shows the row as one column.
- A new formal vote has no type preselected, and a vote whose title or description is about amending the Declaration or the Bylaws, ending the community, removing a director, rejecting the budget or a capital improvement cannot be filed as General, so its own threshold applies.

### Security

- A settings workbook preview can be confirmed once only, and leaves out any setting someone changed after the preview.
- Signing the disbursement register is shown on Board permissions and counted in the two-person coverage; another officer signs as acting Treasurer once a month's register has waited the board's fallback days, so two people can always sign.
- A live meeting's owner vote takes the type its wording names (a Bylaws amendment is refused before the board votes); the wording check no longer matches ordinary wordings; a one-time migration carries each run's progress over to the new steps; the register's wait counts from its newest payment; a confirmed workbook preview is recorded on its audit row.

## 0.103.0 — 2026-12-12

Governing settings with their citations, three Declaration duties and setup wizard fixes.

### Added

- Community settings > Import from a workbook: download every setting as an Excel workbook with a Needs column (settings needing attention first), fill values and citations, upload, check the preview (each change with its citation, loosenings waiting for the approval rules, left-out rows with a reason) and save. Board only; formulas are read as text, never run; large files, zip bombs and macros are refused.
- Vote thresholds per type of vote: a Voting thresholds group sets each type's share and whether it counts ballots cast or all homes (Declaration amendment 75% of all homes, Bylaws 51%, capital improvement 67%, termination 80%, director removal 67% of ballots, budget rejection 51%); a vote keeps its threshold from the moment voting opens.
- Itemized accounting, 9 + 3 (Declaration § 8.8): nine months actual and three budgeted per line, as a page and a PDF, published to every owner in Documents and on the base calendar (55 days by default).
- The Treasurer's monthly disbursement register: Invoices > Disbursement register lists each month's payments out; the Treasurer signs it (another board member when there is none or the Treasurer was paid; nobody signs a month that pays them); signatures are append-only and a later change shows "Changed since it was signed".
- Setup guide > Settings that need attention lists every setting still missing a value or citation, linked from My items and the setup home; the law panel and long intros fold; the save bar has a clear edge.

### Changed

- 31 operational settings are the Board's call under its general powers and need no resolution; three law-based settings carry their statute citation.

### Fixed

- The capital contribution fund's move to reserve in 0.101.0 now shows in the setting's change history with its date.

### Security

- Switching a vote type from all homes to ballots cast now waits like lowering its share; an acting Treasurer paid in a month cannot sign that month's register; the itemized accounting reaches owners only after its nine actual months; a workbook upload keeps notes when the Notes cell is blank; a sheet's long run of empty rows ends the read.

## 0.102.0 — 2026-12-12

One page width everywhere.

### Changed

- Every signed-in page uses one width, up to 1440 px, so the frame no longer jumps between pages; the five item pages lose their own wide setting. Long running text stops at about 90 characters a line; tables, forms and grids use the full width. Phones are unchanged.
- The desktop menu is 290 px wide and its section headings read Publish & decide, Property & vendors and Votes & meetings; no menu item or heading wraps on a desktop.
- The Help guides' menu pictures pick up the new headings at the next weekly refresh.

### Maintenance

- A guard test keeps one page width; the walkthrough fails a menu item or heading that wraps (`walk_rules.js` `navWraps`).

## 0.101.0 — 2026-12-12

Fixes and requested changes in one release.

### Added

- Every letter the portal makes can go through the print-and-mail service, not only download. The ARC decision letter fits one page and names no approver; ARC reviewers can mail ARC decision letters, straight to the service, without seeing owners' addresses.
- Paper mail can combine ticked mailings into one envelope per home, with the postage saving shown first. Certified, collection and delinquency mail is never combined.
- Every "missing" item (resale certificate, print and mail, System status, warnings) links to the exact place it is set; resale items 3, 5, 8, 11 and 14 are answered on each certificate.
- Financial statements add cash flow, variance, owner balances by home, vendor payables and commitments, and roll-forwards; each closed month's statements are filed in Documents (board).
- The chair can bring forward an item not on the agenda (waiting, on a later meeting, or suggested) during a live board meeting; the live page and screen-share window carry the community's band.

### Changed

- The owner's ARC acknowledgment comes first on the request page, the button reads "Acknowledge Approval", and only a denial or an approval with conditions can be appealed.
- People shows when each login was last seen (Today, Yesterday, N days ago, then the date) instead of "Active".

### Fixed

- Approving an ARC request pending a township permit has its own box for the permits; the Decisions card no longer says "not sent yet" for owners who chose paper.
- Possible double payments shows one card per home and month with payment chips, names each repeated amount, and no longer counts paying off an old balance as paying twice.
- Approvals waiting on a second person reach the board: proposed write-offs (My items, Decisions, board agenda), opening balance corrections, draft contracts, work order estimates and release previews. The person who started one sees "Waiting for another board member". A guard checks every Approval rules row.
- Buttons keep a gap above the next section on every page; the ARC Decisions card, Year over year, Budget and Approval rules columns line up.
- The budget page, board pack, owner page and notices agree on the monthly assessment, split into operating costs and reserve contribution, with a "Keep today's amount" box (checked by default) and capital contributions going to the reserve. Budget grids switch to quarters on narrow screens again (a stray CSS line had disabled it).
- Live meetings: a QR check-in counts as present, the chair cannot vote for members who checked themselves in, closed votes are read-only, and the QR code lands on the meeting.
- The budget's Keep today's amount box works outside a test transaction; an ARC reviewer's Send by mail never shows the service's reason (it can quote a mailing address), needs a service that carries the letter, and is one locked step so a double press mails once; the letter asking for an email address is not mailed to the same owner twice in 30 days.
- No large empty gaps on Budgets (a lone last year tile spans the row) and on ARC requests for reviewers (the details move under a short conversation again once the plans and photos have loaded).

### Maintenance

- The Help guides' pictures are retaken once a week, not every release; the walkthrough still checks the guides' words every release.

## 0.100.0 — 2026-12-12

Illustrated guides in Help. 1.0.0 stays for go-live with real owners.

### Added

- Illustrated guides in Help for each role (owners and residents, board, manager, ARC reviewers, auditor, sysadmin), printable, with pictures retaken every release.

### Fixed

- An ARC member's menu switch ("Committee work" / "My home") no longer runs its words over each other at the desktop sidebar's width; long words wrap inside their segment.

### Maintenance

- Every release retakes the guide pictures (`python3 regression/run.py guide-pictures`) after the version bump.

## 0.99.0 — 2026-12-12

A small cleanup release, plus a count on System status for a release to install.

### Added

- System status shows a **(1)** in the menu when a newer release is ready to install, with a My items entry ("Version X is ready to install") for sysadmins. It goes away once an install is asked for, running or scheduled, and never shows for a release older than the one running.

### Fixed

- Autopay now charges a month that it left to a one-time bank payment, if that payment fails after the week's charge window. It charges once, within a week of the failure, and only while the month is still owed.
- Audit and approval pages (Sysadmin activity and its CSV and Who filter, server tasks, Keys and connections changes, sign-in resets) tell people apart. A name two logins share also shows the login's email; a login with no name on record shows its login number, never any part of its email.
- Automatic installs on a test system count the 15 quiet minutes from when the server first saw the release, not the commit's own time; a test box refresh ignores automatic-install settings saved more than a week ago and shows their date; the autopay walk flow switches Online payments and Automatic payments back off at its end; `docs/claude/security.md` says what the sign-in rate limits keep in the cache.

## 0.98.0 — 2026-12-11

Docs, demo data and walkthrough coverage brought up to date. One change to the portal: the automatic-installs switch now asks for a fresh check.

### Changed

- Turning on **Install new releases automatically** now asks for a fresh passkey or authenticator check, and the board is emailed when it is turned on. It has its own row on Approval rules (one sysadmin; turning it off never asks).

### Fixed

- A demo reseed that keeps the board's settings no longer stops part-way where the Bylaws forbid recordings, and keeps the board's own lot map street names; the walk's Stripe stand-in also covers seeding and the flow scenes; the baseline reports a check that got worse; automatic installs record the release the install actually went for.

### Maintenance

- Documentation: the owners' guide covers the Act 115 meeting rules; the manager's guide covers the base calendar, recordings and what stays the board's; the demo test guide, `regression/README.md` and `development.md` cover the new demo states and walk features.
- Demo data: a contested election with a candidate's session request, an election with its session scheduled, a recorded owners' meeting, a draft Bylaws amendment vote with its reviewer, two meetings in a row without a quorum and the adjourned meeting's fallback card, and the lot map's street names (fictional).
- Walkthrough: five new multi-person flows (Act 115 meeting rules, base calendar, special assessments in autopay, lot map, a board with no manager), and the board vote's director and the first ARC reviewer now act on a phone. A Stripe stand-in that never connects. A stored walk baseline: the walk ends with "baseline: no new failures" (a warning, never a failure).
- Full walk on this release (all 11 roles, desktop and phone, every flow, dark mode): 25,448 checks pass, 0 fail; against 0.95.0, 0 new failures and 92 fixed (the live meeting timeout and the old page findings fixed in 0.96.0).

## 0.97.0 — 2026-12-11

Test systems can install each new release by themselves.

- Action needed: On the test system, turn on Install new releases automatically on System status once 0.97.0 is installed.

### Added

- Test systems only: **Install new releases automatically** on System status (Version) and Server tasks (Portal update), a sysadmin's switch, audited. When the update check finds a newer release on main, the test system installs it the same way as Install now: the same result, timeline entry and email to the sysadmins, which says it was automatic. The switch stays on until a sysadmin turns it off, through installs, failures and a refresh of the test box.
- Never on the live site: the switch isn't shown on the production stage and is refused there (audited); a value carried over counts as off; and the server's own agent turns it off and cancels any automatic install still waiting anywhere but a test system.
- A release that fails, or that the test-box soak rule or branch rule refuses, is not tried again by itself. It stays visible until someone acts, and the next release is tried.

### Fixed

- A release is asked for only once it has been out for 15 minutes, so releases tagged closer together install as one, the newest; a newer release that the install went for and that failed is recorded as tried; switching the switch off cancels an automatic install still waiting; a test box refresh that stops part-way keeps the switch for its re-run.

## 0.96.0 — 2026-12-11

Walkthrough fixes and three small fixes from earlier reviews.

### Fixed

- On a phone, the Waiting for you strip's links, the Inbox subject and one-word buttons in their own small form are 44 px tap targets; My profile's Appearance choices and Print and mail service's test-mode note no longer spill out of their boxes; the setup step's Committees link and My requests' All requests link go straight where they land.
- Later To do rows on the owner home are lighter by font weight instead of fading (the faded rows failed contrast in dark and light); Edit contact details keeps button colors; the letters logo preview shows the name in dark ink on white.
- A login with no person record (one made on the server) is shown as "Account holder (no name on record)", never any part of its email address.
- A Pay now bank payment still on its way to the charges an automatic payment collects counts like credit, so monthly or yearly automatic payment doesn't charge them again. A payment the owner chose for a fine or an older charge doesn't lower the automatic payment.
- The live meeting page sends one refresh at a time from each screen, and gives up a refresh that gets no answer in 15 seconds; before, a slow server could get a growing queue of refreshes from every screen in the meeting.
- The walkthrough's fresh-check list leaves out a key change's page and the extra tunnel connectors and adds Make this the production site and Use preview, checked against the task list; emails to a login with no name on record leave the name out instead of printing the label.

### Maintenance

- The walkthrough now knows exactly which pages ask for a fresh passkey or authenticator check when they open, and a test keeps that list in step with the pages; opening the mail hold now must ask.

## 0.95.0 — 2026-12-11

Four meeting rules from the current Uniform Planned Community Act (Act 115 of 2022) and 15 Pa.C.S. § 5756, built from the official text.

### Added

- Meet-the-candidates session (§ 5308(d)). A standing candidate asks on the election page, or the board records a written request. When candidates outnumber the seats, the board schedules a special owners' meeting where each candidate gets equal time, and voting can't open until 7 days after it. A withdrawn candidate's request lapses; a board member standing in the election doesn't schedule it.
- Owners' meeting recordings (§ 5308(e)). After an owners' meeting starts, the board (or the manager, entering it) adds an https link and confirms the chair announced the recording; owners open it from the meeting page, and it stays at least six months. Rule Recordings allowed (on by default) turns it off where the Bylaws forbid recording. Uploading audio or video is not built.
- Bylaws amendment votes (§ 5306(a)(6)(ii)). A vote marked "amends the Bylaws" needs an owners' meeting with at least 14 days' notice; online (absentee) ballots close when the meeting starts; the board names an independent reviewer before voting opens (never a board member or the manager), who certifies the absentee count once.
- Quorum fallback (§ 5309(a)(2), § 5756(b)). The board records an owners' meeting adjourned for lack of a quorum; after two in a row, the next meeting's quorum card shows the fallback, and the notice says so. Rule Quorum fallback (on by default) turns it off. The quorum count itself never changes.
- Open questions for counsel: that "the election" is counted from the day voting opens; that § 5308(e) covers owners' meetings only and a working link counts as "maintained"; that online ballots are the absentee ballots; that "two subsequent meetings" means two in a row. Not built: the § 5306(a)(6)(i) 51% threshold.

### Fixed

- The quorum-fallback sentence is promised only for a notice not yet drafted, and the page says the notice said so only once it went out; a candidate can't cancel the meet-the-candidates session and nobody can once voting is set; a meeting with an open Bylaws amendment vote isn't cancelled under it; only the board records a meeting without a quorum, never a cancelled one; the independent reviewer is a current owner, still independent when certifying, and a board member records a paper certificate only for a reviewer without a portal login.

## 0.94.0 — 2026-12-11

A base operational calendar for the board.

- Action needed: After installing, the board checks the timings on Settings → Governing rules → Operational calendar against the Bylaws and adds citations, then confirms the year on Calendar → Base calendar.

### Added

- A base operational calendar for the board. The board sets its timing once (Settings → Governing rules, group Operational calendar, also on the setup wizard's Meetings and voting step): how often it meets and when, the annual meeting's month, how many days before the fiscal year the budget is adopted, when owners get the proposed budget (30 days by default; 0 turns it off) and how soon they get the adopted one. Calendar → Base calendar then proposes this fiscal year or the next: the regular board meetings, the budget adoption meeting, the annual owners' meeting, the proposed and adopted budget to owners (§ 5303(b)), the annual meeting notice in its 10 to 60 day window (§ 5308(a)), the end of the owners' 30-day window to reject the budget and last year's financial statements (§ 5316(b)). A board member ticks lines, may move a meeting and confirms: meetings go on the calendar, publications and deadlines become reminders on Tasks and deadlines, and nothing is sent to owners. Running it again adds only what is missing; a meeting or deadline already there is linked, not duplicated. Bylaws timings with no citation say "Confirm with your governing documents". The manager can read the plan; only the board confirms.
- Each confirmed line is an append-only record (model, database trigger and grants); the audit records counts only.

### Fixed

- The meeting that adopts the budget stays before the deadline when moved; the notice and budget reminders follow the meeting actually scheduled; the notice window is held to 10 to 60 days; a moved meeting stays inside the fiscal year, never on the same day as another, in local time.

### Maintenance

- The history scan for leaked secrets no longer flags RFC 6238's published TOTP test key, written out in two 0.91.0 test commits (an exact value, never a pattern).

## 0.93.0 — 2026-12-11

Three changes, reviewed one by one and released together.

### Added

- Open questions for counsel and the board: whether § 5312 applies given the community's creation date; whether to send the (c) notice when required coverage was never bought (the Notify all owners task still opens only after a lapse); how § 5314(c) and the Declaration allocate a deductible (the portal levies nothing).

### Changed

- The insurance checks now follow the official text of 68 Pa.C.S. § 5312 (Act 189 of 2004), saved in the repository. Property insurance is measured after deductibles, against the actual cash value of the common and controlled facilities: Met when what is left after the largest recorded deductible reaches 80%, "Confirm with your agent" when only the limit does, Not met when the limit itself is short (replaces 0.91.0's "always confirm" rule). A percentage deductible, such as wind or hail, is not counted and the check says so. General liability is named "comprehensive (commercial) general liability"; the (d) conditions carry the Act's full wording; information lines cover (a), (f), (g) certificates and cancellation notices, and (j) deductibles under § 5314(c).
- A required coverage with none in force now says § 5312(c) calls for notice to every owner. The lapse letter says the Act "calls for the association to notify every owner promptly".
- No large empty gaps beside a short column. The board agenda item, vendor detail, site use, item pages and profile continue the wide column instead of leaving blank space; nothing moves while someone reads, and phone layouts are unchanged. The ARC reviewer's vote form now sits in the wide column under the description, with the decision panel linking to it; long voter names wrap. The walkthrough checks every page for large empty gaps.
- Pages show who did something by their community name, never their login email (imports, retention runs, recovery kit, sysadmin activity and its CSV, contributions, write-offs, payment plans, contracts, server tasks, key changes, books imports, reserve components, lot reversals, ARC paper-form checks, agenda comments, letter settings, report PDFs). A guard test stops new email labels. Who can see each page is unchanged.

### Fixed

- The Insurance claims law note and the second-approval guide said proceeds go to repair "unless the Declaration provides otherwise"; they now cite § 5312(e), (h) and (j).
- An unknown property check keeps its reason when a deductible is recorded; a liability-only package's deductible no longer counts against property; a refused vote and the vote reminder go straight to the vote form; the Issue checks form shows the two-signature rule's citation as plain text; tests confirm a recused reviewer and the manager get no ARC vote form.

## 0.92.1 — 2026-12-11

Faster test runs; test code only, nothing in the portal changes and no test is skipped or weakened.

### Maintenance

- The URL matrix builds its test world once per module instead of once per test (about 18% of all test time); the demo community is seeded once per test run and copied to each module; the waiting-strip sweep runs one test per persona and mode; a pull request's test database restores main's kept template and migrates forward only the branch's new migrations. The readiness run still seeds and migrates from scratch.
- The kept seed is off when Postgres would cut a derived database name, its files live in the CI job's own temp folder (or a private one), and its clean-up quotes the names it drops.

## 0.92.0 — 2026-12-11

Three features, built and reviewed one by one and released together.

- Action needed: After installing, a board member opens Settings → Lot map, types the five street names and checks that each drawn lot shows the right home (the page warns if they don't line up).

### Added

- A lot map on the Neighbor directory. The **Lot map** button opens a drawing of the community's site plan; point at a lot, or tap it, to see its address, lot number and current owners' names, with your own home outlined. Every current owner is named on the map; email and phone show only for owners listed in the directory, as they chose there; former owners never. On a phone the map scrolls sideways so each lot can be tapped. Optional feature Lot map, on by default; the directory page now says the map names every current owner.
- Settings → Lot map (also on the setup wizard's Homes and owners step): a board member names the map's streets; each save is kept and audited. The page warns when the homes don't match the drawing one for one.
- Monthly auto-pay can include special assessments. On Make a payment > Monthly auto-pay, **Include special assessments in my monthly payment** (tick the authorization) makes each monthly payment also pay the installments due by the end of that month, in one debit; an installment due later in the month is paid early and held as credit until it posts. **Stop including special assessments** takes them out. Only the person whose card or bank the auto-pay uses can include them; a new payment method, a new set-up or the yearly schedule asks again. Yearly auto-pay pays the monthly charges only. A payment above the review amount still waits for a board member.
- Faster sign-in page: the background picture now also comes as smaller AVIF and WebP copies at four widths (720 to 2560 px, never enlarged), so each browser downloads only what its screen needs; the JPEG stays for older browsers. Copies are made on upload, and within the hour for a picture uploaded before this release. Browsers keep the picture for a year (each upload has a new address) and check it with an ETag; a shared cache keeps it a day, so a removed picture stops being served there within a day.

### Changed

- Where My account or the dashboard says an installment is not paid by autopay, it now says how: a **Pay now** link and, on monthly auto-pay, a link to include special assessments (was "so pay this yourself").

### Fixed

- Autopay installments only by the method's holder, never carried to a new method or through a yearly schedule, never paid early for an installment that will not post, unchangeable while a charge waits for the board's review, and named on the bank or card statement and the board's review item; renditions decode only the stored JPEG under the upload pixel cap; the lot map's settings preview follows the directory switch.

## 0.91.2 — 2026-12-11

Updates recover from a server left on an old branch, and update status is reported plainly.

### Fixed

- A server left on a pre-release branch (for example one deleted on GitHub after it merged) now checks for releases as if it were on main, and Install now takes it back to the newest release; before, the check stopped silently and Install was refused.
- When the update check can't reach GitHub, System status and the Portal update card say so and read Needs attention, instead of leaving "Last checked" to go stale without a reason.
- An old "Last update failed" clears once the server runs exactly the newest release, including after an update run on the server itself; a failure already emailed is not emailed again.
- A server running code newer than the newest release says so ("Newer than the release") instead of offering the release as an update; installing it goes back, and the newer version's database changes stay, so take a backup first.
- Coming back from another branch, Install puts on exactly the release it shows, never an older unreleased build left on the server; the next release is then offered as usual, so the server can always be brought up to date.

### Security

- A failed update is never cleared while the server runs a commit that is not the release; the older release is labelled as going back; System status no longer says "Up to date" beside a failed check; Install installs exactly the release it shows.

## 0.91.1 — 2026-12-10

Faster release checks. Nothing in the portal changes.

### Maintenance

- Faster releases. CI's full test run no longer repeats the tests that already passed in its own "Affected tests first" step on the same commit; every test still runs once, and a skipped test never counts as passed.
- A manual CI run on a release branch now uses the project's own build machine unless the branch changes a pinned dependency or workflow file; a new **readiness** choice runs the whole suite in a new shuffled order with every test database migrated from zero, replacing the 1.5-hour readiness run on the build machine.
- When tests must run on GitHub's runners they use four shards instead of two.
- The readiness run never leaves a test out of its shuffled order; the each-test-once rule applies only to unsplit runs on the project's build machine; a moved, renamed, unusually named or older pinned file keeps a manual run on GitHub's runners.
- `WALK_ROLES` limits a walkthrough to the roles a change touches, for a quick walk before a change is handed over.
- Releases run as small trains (up to three features, scope frozen at the start); each feature gets its own security review and walk before it merges; the full gate runs once on the final head.

## 0.91.0 — 2026-12-10

Yearly summaries, insurance policies with real fields, more agenda sources and bulk actions for low-risk board items.

- Action needed: Optional, after installing: if the board has adopted insurance minimums, record them in Community settings → Insurance requirements; otherwise answer None (the Declaration is silent). The board should also set its general liability amount (§ 5312(a)(2)) by resolution, and may enter the common facilities' insurable value (improvements only, not land) for the 80% check.

### Added

- A home's yearly summary: "Yearly summary" on My account, My history and the home's page, for a chosen year (last year by default): balances, billing with its citations, payments, credits, refunds, payment plans, ARC, violations and documents, as a page and a letterhead PDF. A sale in the year splits it: each owner sees only their own time; the board, manager and auditor see the whole year with each owner's time marked. The board can send the current owners' part through Send statement, by each owner's chosen way.
- More agenda sources: violations the owner answered or with a hearing set, invoices and disbursements waiting for approval, approval-rule notices and resale certificates are suggested for the next board meeting and have "Put on the board agenda" on their own pages; each brings its own section to the board packet (private ones in the sealed executive section); the meeting's vote records the outcome on the record, and a two-person approval keeps its two people.
- Insurance policies with real fields: Record a policy keeps what a declarations page shows (insurer, policy type including package, term, named insured, agency, premium and billing, terrorism, additional insureds and waiver of subrogation, mortgagees, forms) and each coverage part and line (limit or as printed, deductible, coinsurance, valuation, location), read by AI from the page and checked before saving. Policies are checked against the Act's § 5312 requirements and any the Declaration, Bylaws, a board resolution or a lender add; a gap shows on My items and in the meeting packet, a lapse of required coverage asks the board to notify all owners with a draft letter in Paper mail (never sent by itself), and the resale certificate fills its insurance item from the fields.
- Bulk actions for low-risk board items: check several homes due a reminder on Collections, several Inbox emails ("Assign the selected to me") or several resolutions ("Mark the selected read"), see the count, confirm what will happen and get a result listing anything skipped and why. Each item goes through its own single action (permissions, own matters and audit as one by one); reminders go out on the worker's email queue; decisions, approvals, money and anything on the Approval rules page are never offered in bulk.

### Fixed

- The check-in QR code fits its box, long minutes wrap, a reimbursement shows its stage and names, an owner's topic request is answered when the board adopts it, the sticky bar leaves room on a phone, and a sysadmin is never offered for nomination; the vendor form's steps send the same-site referrer policy every other page sends, so its posts pass the browser's origin check; the yearly summary table stacks on a phone.

### Security

- A yearly summary sent by the board carries only what the current owners' own pages show; Inbox bulk assignment takes every email of a checked conversation, and nobody else can re-run another person's batch; package policies without separate liability lines are read by their main limit, and coverage the page does not show is Unknown, never a lapse; a lapse notice goes to every owner; a meeting vote records the outcome only and never counts as one of a two-person approval's people; the proposer of an approval-rule notice is recused from it; Put on the board agenda checks before it adds; the conflict-marker and catalogue guards are tighter.
- A new scoping-allowlist reason must say more than the code's own label; today's label-only reasons are frozen and that list only shrinks.

### Maintenance

- A new guard fails on merge-conflict markers left in any tracked file; three left since 0.88.0 in the finance and owners manuals and the navigation notes are resolved, and the finance manual again says how the statement email follows the one choice for notices, statements and letters and that statements print compact on both sides.
- The nightly walk runs every multi-person flow end to end: fifteen flows (ARC to decision, board and owner votes, the live meeting, home transfer, household member, Inbox, records request, resale certificate, reimbursement, statements by mail, upload retry, vendor onboarding, approval rules, insurance declarations) with each person signed in, against fake outside services; and a dark-mode pass on a phone that lists low-contrast text. A failed flow turns the night red with the step, person, reason and screenshots.

## 0.90.0 — 2026-12-10

The chair's live meeting, QR check-in, fuller meeting packets, insurance pages read by AI and release previews on test systems.

- Action needed: After installing, in Community settings → Meetings, check "Days before a meeting the board packet is ready" (default 7; 0 turns the notice off) and record where it comes from.

### Added

- The chair's live meeting: per item the chair records the motion and notes (saved as they type), asks the board to approve, puts an item to an owner vote, tables it or adds one from the floor, and times the executive session; board members vote on their own device (the count shows, never the choices); action items go to the assignee's My items and the next packet. Minutes are assembled from the record, each board member approves on their own device, and at a majority they publish to owners in Documents, by email or Paper mail (the executive part stays with the board).
- QR check-in at meetings: the screen-share window shows a signed code that changes every minute; scanning leads to sign-in and I'm here, recorded once per person and counted for an owners' meeting's quorum; refused once the meeting ends; the chair can add a walk-in.
- Record a policy takes the insurance declarations page; with the AI key on, a page that passed the malware scan is read by AI and fills in the form, each filled field marked to check and nothing saved until Record policy; the page is filed with the policy. With AI off the page is attached and the form stays manual.
- The meeting packet carries one section per agenda item with its details, a contents page with page numbers, and the minutes of the previous meeting for approval; executive-session items are in a sealed section of the board packet only; a recused member gets their own copy without their matter; the board can publish an owner packet with each board packet; the board is told once when the packet is ready; suggested agenda items (owners' topics, ARC requests near their deadline) can be added; ARC plans and an item's documents are bundled in a .zip after a clean scan.
- Use preview on System status (test systems only, never production): a sysadmin with a fresh check can install the next release's combined code from a published preview, the board is emailed, and Back to the release returns to the newest release; a new Approval rules row starts at one sysadmin. A preview's database changes stay after going back, so take a backup first.

### Changed

- Live meeting pages never lose what you are typing when they update.
- Owner letters no longer say "It is your choice." or "Until you do, your letters keep coming."
- Paper mail's batch page shows the summary and send choice first, the mail service before printing yourself, and the homes list collapsed with a filter; the "Save the association money" box now follows the letter's signature; a background job's finished card links to its result.
- The Inbox has one row of views (Needs reply, Mine, Owners, Vendors, Unknown senders, Records requests, with More for the rest), one toolbar to search, sort and show, and one list whose rows name the sender's role and home; counts show what waits; old Inbox addresses still open the matching view; the hold for unknown senders is called Not yet sorted.

### Fixed

- A refused upload shows its error in place on the same page, and buttons, panels and confirmations keep working after it; a retry saves and opens the saved page.
- In dark mode, tapped rows, tiles and buttons no longer stay lit white on phones; hard-coded light colors now follow the color scheme.

### Security

- A board member who approved someone's two-step sign-in reset can't change that person's email, phone or mailing address until the code is used, canceled or expires; another board member can.
- Vendor reviews, agenda topic homes and requests, offline items and the roster now read through the portal's per-person scoping; owners see only their own.
- A preview installs only on a server whose settings name it a test install (exactly one stage line, read the same way by every server script), and a server running a preview can't be made the production site until it goes back to the release.
- A recused member's packet copy and the board-only part of draft minutes are never shown to the auditor or owners; executive-session notes and action items stay in the board-only minutes; committee meetings belong to their committee, so another committee's chair can't take one over; the chair can mark a QR check-in Not present (kept on record, left out of the count and the minutes); ending a meeting and publishing minutes either finish completely or change nothing.

### Maintenance

- New guards list every read that skips scoping and every piece of unescaped HTML with its reason; a dark-mode color guard; `run.py gate --guards` runs only the whole-project guards (about two minutes); the gate never puts environment values on a command line.

## 0.89.0 — 2026-12-10

A complete resale certificate, signed and sealed; documents that go with the home; emails for claims, vendors and refunds; and tidier community pages.

- Action needed: After installing, check "Goes with the home" on any home documents the next owner should see.
- Action needed: Before the first resale certificate, answer the resale setup questions, record the association's insurance under Renewals, and give each governing document its amended-through date and recording reference.

### Added

- An expense claim paid by check on Vendor checks now emails the claimant that it was paid, with the check number (never bank details); a refused check emails nobody.
- A vendor is emailed once its onboarding (or an update of its documents) is approved and it is active, at the address its onboarding link went to.
- A refund check to a former owner now emails them if they chose email for notices; every refund check's memo and stub say "Refund of your account credit, <home>" (no account or bank number).
- Approval rules has a rule for a sign-in reset by a board member who changed that person's email or contact details in the last 7 days. It starts at one board member (recorded, the board and the person told) and can be tightened to a different board member, with the number of days adjustable.
- Board and committees shows each board member's office and photo (otherwise initials). Contact details appear only as that member shares them in the Neighbor directory, and only to people who may open it.
- The resale certificate answers items 1-17 of 68 Pa.C.S. § 5407(a), with the accompanying documents, special assessments in full and a notice to the purchaser; Issue is refused until every answer is given.
- Issuing a resale certificate signs it as the issuer (name, office and authority) and seals it with the document seal; Verify a signed document checks a copy.
- Governing documents record their amended-through date and recording reference.
- Every page whose menu entry or tile shows a count opens with a "Waiting for you" strip saying what the number counts and what to do first.

### Changed

- Our community and About the community are one page: /community-info/ forwards to Our community, and Board and committees and the Neighbor directory are cards on it.
- The Board and committees card lists the Board, then each committee, as links, with one short line each and no member list or message button.
- Owner directory is now called Neighbor directory.
- The certificate's attachments are the owner's own account statement and the board's financial reports, insurance and governing documents, each with the letterhead; legal documents use the association's legal name.
- Settings > Features opens a page headed Features.
- Send by email and Send by mail sit on one row, with the mail class beside its own button, on every send-a-PDF page.

### Fixed

- A Paper mail mailing's page no longer slows down with more homes (its letters' addresses are read at once); the Paper mail query budgets are lowered.
- After Start a new records integrity run (or a restore), System status and the health check show the new run's result straight away instead of the old mismatch; the board and sysadmins are still told.
- Privacy: after a home is sold, the new owner no longer sees documents the board shared with the previous owner; a new "Goes with the home" setting passes property records on, chosen at a sale on the transfer pages or reviewed in Documents with This home only.
- Links you cannot open are no longer shown: Approval rules on the Security page (manager, auditor), My requests on Change name (sysadmin, former owner), Accounting setup on the books pages (auditor), deed files on account changes (manager); a request's breadcrumb leads only where you may go.
- On phones in dark mode, a tapped table row no longer turns white.
- Coming up and This week no longer list a meeting once it has been held; the Calendar still shows it, labeled Held.
- Status chips (Expired, Referred to counsel, No login yet, Waiting for the manager) stay on one line on phones and desktop.
- The homeowner banner's payment slip link is easier to tap on a phone.
- Links go straight to their page: Features, the Setup guide, a committee discussion's breadcrumb; a meeting offers Prepare paper notices only when the notice is still prepared by hand.
- The server's disk clean-up caps Docker's build cache with the right option for the installed Docker version; the docs say the cache trim is server-wide.
- The disk clean-up explains a refused build-cache trim in plain words, and reads the cache option from Docker's help text safely.

### Security

- "Goes with the home" is a board decision, never on one's own home, and the sale-time list changes only the documents it showed; a former owner keeps a home's documents up to the day the sale was recorded and downloads only a version from their own time; a new records integrity run never checked fails the health check after the stale window, and the card keeps the earlier mismatch in view; a claim paid by check or transfer states the amount that payment carried; the sign-in reset rule falls back like the other two-person rules.
- A resale certificate always uses the requesting owner's own account and cannot be issued after the home changes hands; unscanned governing documents are never included; Attachment A shows only what is due, without the account number or history.

### Maintenance

- `pytest --shuffle-seed N|random` runs the suite in a reproducible shuffled order (works with xdist and --shard). `run.py readiness` runs CI's two shards and one shuffled run with a printed seed.
- The local gate also runs the whole-project guards that failed late in 0.86.0 to 0.88.0 (US English, email inventory, catalogue, rules, keep_config, masked copies, query budgets), plus a new frozen-dates guard, on up to three workers, and prints its time.
- Date-dependent tests run on a fixed day (the `fixed_day` fixture). A guard lists any helper called without a date.
- Query budgets no longer depend on test order: each page is measured from a fixed start.
- The nightly walkthrough's log shows progress as it runs (each role's start, every 10 pages, each role's end) and the stage's total time.
- Nightly walkthrough reports are kept for 2 days when green and 7 when red (was 7 for all; about 240 MB each); identical screenshots are stored once.
- The nightly walkthrough shows red when any check fails (the report is still attached), and a walk that crashes is retried the next night.
- The nightly walkthrough starts at 12:15 AM Eastern (was 2:31 AM).
- The nightly walkthrough's red walk stays red on later nights for the same commit and its report is kept 7 days (green: 2); the walked-commit marker stores the verdict.
- Walkthrough reports record an error's name, not its text.
- Order-dependent tests: id sequences reset by the keep_config and keep_logins imports are now put back after each test, the cash-flow warning cache is cleared between tests, the rows a committed test's flush removed come back with their id sequences moved past them, and nothing is restored after a process's last test.
- The install-progress tests check the heartbeat threshold instead of the machine's speed.
- The walkthrough counts a page that asks for a fresh check, and a link that sends a file, as passes.

## 0.88.1 — 2026-12-09

The nightly walkthrough's first run stopped while setting up Python.

### Maintenance

- The nightly walkthrough no longer asks for a pip cache inside its container (the runner's home cache folder is not writable there, so setting up Python failed before the walk began). Packages still go into a fresh folder of their own for each run.

## 0.88.0 — 2026-12-09

ARC reviewer shortages go to the board first, neighbors are asked properly when the ARC sends by email or mail, a sale can be reported from My home, a redesigned My profile with an optional photo, everything by mail for owners who have not chosen email, resale certificate requests on the to-do list, and the manager's work going to the board when there is no manager.

- Action needed: Optional, after installing: to have the nightly walkthrough, install a second GitHub runner on the build machine with the label hoa-walk and set the repository variable NIGHTLY_WALK to on, as in the sysadmin manual's "A second runner for the nightly walkthrough"; then use Run workflow once.
- Action needed: After installing, on sites that installed 0.86.0 or later, run Server tasks → Start a new records integrity run, reason 'schema change in 0.86.0'. 0.86.0 removed two old statement-choice columns from contact history, which the nightly records check reports as a mismatch. No records were changed.

### Added

- The ARC decision panel lists who can vote, who has, who cannot and why, with a Remind button (an email, at most once a day per person). Everyone who may vote sees "Your vote is needed" in My items.
- An owner can remove a wrong plan or photo from a draft ARC request (the file is kept on record but no longer shown or sent). A refused upload's error now shows beside the upload that failed.
- Request a transfer to a new owner on My home (expected closing date, the buyers if known, optionally the resale certificate). It tells the board; the board's Start the transfer records the sale as before and closes the request. Ask to change the owners on the deed now says it is for corrections and adding or removing a co-owner.
- A profile photo (JPEG or PNG up to 5 MB, checked, scanned and stored without location data). Other owners see it in the owner directory only if you tick Also show my photo.
- My account lists every charge due in the next 90 days, and the special assessment card shows how many payments are made, how often they fall due and the next one, with the full schedule behind Show the schedule.
- Owners' requests for a topic at a meeting now wait in the board's My items.
- The person who asked is emailed the board's decision on an account change (with the board's note), an expense claim's approval, decline and payment, and whoever sent a vendor the onboarding link learns when the vendor is active.
- Disk space on the server. Every update now removes what earlier updates left behind (older copies of the portal's program, keeping the one running and the one before it, and build cache beyond 2 GB; never data), and Server tasks → Free disk space does the same on demand and says how much it freed. The disk-full estimate leaves out days when an update or a clean-up freed space, so a dev server's "Disk full in about 27 days" settles; growth on update days still counts.
- Server tasks → Start a new records integrity run (sysadmins, with a reason). System status says when a records check mismatch is a known schema change, and a test now stops any future migration that would change sealed history without saying so.

### Changed

- When too few ARC reviewers can vote, the board is first asked to appoint another reviewer (My items says so, with the day it would go to the board). The request goes on the next board meeting's agenda only if it is still short a set number of business days before the review deadline (new setting, 5 by default, with its citation); appointing a reviewer before then cancels that. A committee may set approvals required to 1 for very small committees (the setting warns that one member then decides alone).
- An ARC approval no longer needs a governing citation; a denial still cites the section it rests on.
- Change my name moved to My profile; each owner on the deed asks only for their own name, and a board member other than them approves it. Typing someone else's name asks whether the home is being sold.
- My home lists everyone on the account in one list with their role.
- My profile is redesigned: a header with your photo or initials, six cards (About me, How we reach you, Email updates, Sign-in and security, Words and data) and Appearance with the color schemes as round swatches. Install the app is gone from the page (browsers can still install it).
- Without email consent, everything goes by mail, statements included. Owners on the deed who chose mail or never answered get the paper statement; only people who chose email get the statement email (household members and contacts too). Paper statements are always on: the setting now chooses only monthly or quarterly, and a stored "off" became monthly.
- With no manager, the manager's work goes to every board member: My items, emails and the "Next:" lines say "The board", and a new ARC application's completeness check goes to the board (the committee when every board member is recused).
- A records request shows the board and the manager who asked and the homes they own; its steps (Acknowledge, Mark fulfilled, Deny) sit in one row, and only Deny, or fulfilling with nothing shared, asks for words. The board can share documents from the portal with the request (only documents the requester can already open); the requester sees them on the request and in the email. The requester is emailed when the request is acknowledged, fulfilled or denied, and the board and manager when one arrives.
- Recording a board seat no longer asks for a seat type, and granting an ARC, auditor or manager role no longer asks who appointed them; the declarant is no longer a factor.
- The menu's title is the community's short name, without "portal"; every menu group starts open and remembers if you fold it.
- On an event's bring list, "I'll bring something else" is listed at once with no approval, and lines with the same name combine with how many homes are bringing it; other owners never see which homes.
- The invitation to a new owner or someone with no home is a warm welcome that says what the portal is for and why they got it; no invitation tells people to ignore it.
- Invitations end with one short safety line ("To be safe, you can also open the portal by typing <address> into your browser."), and a household member or tenant reads that they were added to the portal for their home.

### Fixed

- An ARC reviewer who was the only one left to vote had their vote refused and was asked for board meeting minutes; the request was sent to the board meeting halfway. A committee member who is not recused now always votes, with no minutes reference, and a refused vote changes nothing.
- Send by email on an ARC request emailed the form to the applicant instead of asking the neighbors. It now emails each waiting neighbor their review link; Send by mail mails them the paper form; a home added after the neighbors were asked is asked at once. Every neighbor gets the same clearer email.
- A resale certificate request did not appear on anyone's to-do list. The board and the manager now see it in My items with its legal deadline (red when overdue), it counts on the Finance overview, and they are emailed when one arrives; a board member selling their own home never handles it.
- Radio buttons stay round on phones, status chips never break over two lines, Coming up event titles are not underlined until you point at them, and the account statement has more room under its title.
- On an event's bring list, only the committee and the board see who added or changed someone's line.
- A records request's "documents shared with you" email lists only documents the person can still open.
- A delivery report from Amazon SES dated more than five minutes in the future is dropped instead of waiting in the queue.
- With "Dispose of records past retention" set to one board member, a proposer who confirms the disposal themselves after the notice is asked for a fresh passkey or app check, and it is recorded by name and emailed to the board, as for the other one-person steps.

### Security

- An ARC appeal short of reviewers goes to the board meeting when filed; a removed draft file is never served or counted; a mailed neighbor form counts as asked only once it is mailed; profile photos from phone cameras are accepted and very large pictures refused before decoding; photos stay private while the owner directory is off; the paper statements item appears only when the batch would hold a letter; the nightly walkthrough runs only main on the project's build machine.

### Maintenance

- The PC runner set-up in the sysadmin manual now keeps systemd on in the runner's WSL distribution (`[boot] systemd = true`, which `svc.sh install` needs), keeps each distribution running with a windowless scheduled task (one per distribution, not stopped on battery or after a time limit), and no longer assumes CI's runner has already moved to its own distribution.
- A nightly walkthrough on the project's build machine: every role and page on desktop and phone, turned into one report (report.html with screenshots) attached to the run, opened by double-click. It runs on its own runner, so pull requests never wait for it, only once per commit, and only while the repository variable NIGHTLY_WALK is on.

## 0.87.0 — 2026-12-09

The board can now set, action by action, who must approve anything that needs a second person, a notice or a wait; the portal can send its email through Amazon SES and counts how much email goes out; sign-in is faster; and CI finds a failing change sooner.

### Added

- Approval rules (Settings, Approval rules for the board; Server, Approval rules for the sysadmin). Every action that needs a second person, a notice or a wait has its own setting: who approves (one board member, one who did not start it, or two), any money amount, any wait or notice, the fallbacks when not enough people can approve, and whether a fresh passkey or app check is asked. Each row says what it guards against and warns when a value is looser than the rule that applied before. A stricter value takes effect at once; a looser one needs one board member and a 7-day notice any board member may cancel (a sysadmin's proposal also needs a board member). Nobody ever approves their own matter.
- Amazon SES as a third way to send the portal's email, beside an SMTP server and SMTP2Go (still the default, unchanged). A sysadmin enters the AWS region, access key, configuration set and report queue on Keys and connections; they are tested without sending anything. Email looks exactly the same. Delivery, bounce and complaint reports are read back every five minutes, so bouncing addresses show on the person page and My profile as with SMTP2Go. System status, the health check and the setup guide show SES, including whether the account is still in SES's sandbox and its daily quota. The sysadmin manual has the full SES set-up.
- Switching between SMTP2Go and Amazon SES keeps the delivery reports: the previous provider's reports are still read for a week, and its Keys and connections page says until when to keep its keys.
- An email usage counter for every provider. System status shows how many emails went today and this month against a daily and a monthly limit (by default the provider's own: SMTP2Go 200 a day and 1,000 a month, SES its quota). At 80% and at 100% the board is emailed once and sysadmins see an Email usage warning. Nothing is ever stopped or delayed. A board member or a sysadmin changes the limits on System status or in Community setup, Server warnings.

### Changed

- The rules start at the chosen starting values. At the Medium and Low security levels several steps now need one board member with a fresh passkey or app check instead of two: resetting someone's two-step sign-in, shortening a recovery, merging a person, key changes for Stripe and the bank connection (and for other services, after a 24-hour notice any board member may refuse), moving a pinned payment account or bank login (its 72-hour wait kept), server tasks that set secrets, and starting the books from history. At High these keep two people, as before. Every step done by one person this way is recorded by name and emailed to the board ("Done by one person").
- Reopening a closed month, an opening-balance correction and a loan between funds (a 24-hour notice), and removing a login, changing the reporting basis, keeping fewer backups and lowering the security level (a 7-day notice): the board is emailed when it starts, any other board member may decide or decline meanwhile, and the person who started it may finish it alone once the notice ends.
- Capital projects, change orders and insurance settlements are approved by a board member other than the one who started them; turning off a thread's Anonymous mode, and agreeing to it, asks for a fresh check; raising an approval amount on Community settings follows the same 7-day loosening rule.

### Fixed

- The Committees card on Our community lists each committee's purpose and its members on their own lines.
- Wording: 0.86.0's note on codes by phone said committee members could not use them. Only ARC reviewers cannot (with board members, officers, the manager, the auditor and the sysadmins); other committee members can.
- Faster sign-in: signing in no longer builds the whole menu behind the scenes (about half the database work per sign-in).

### Security

- Approval rules: a shorter notice is always a loosening; "one board member" needs a board member (a sysadmin off the board never completes a key change, a pin move or a guarded server task alone); every one-person step asks a fresh check, is recorded by name and emailed to the board.

### Maintenance

- The last features without a persona walk (Import home neighbors, the sole board member, the welcome-letter invitation), codes by phone by role and the color schemes are now walked as every role.
- CI runs the tests a change affects first (the last run's failures, the changed tests, and the tests that import a changed module or name a changed page, address or text) and stops there when one fails; otherwise the whole suite runs as before. On the project's build machine the previous run's failures also run first inside the full run, and a line says within minutes whether they failed again.
- The manuals and the glossary describe everything up to 0.86.0 (the one Inbox, private owner questions, one delivery choice, compact letters, color schemes, the production switch, the sole board member and welcome-letter invitations) and this release's Approval rules, Amazon SES and email limits, with every page and button name checked against the portal.

## 0.86.0 — 2026-12-08

Owners' questions and the association's email now share one Inbox and owners' questions are private to whoever asked, letters use far less paper, everyone can pick a color scheme and dark mode, one choice of email or mail covers everything the association sends, more people can sign in with a code by phone, and outgoing messages read more warmly.

### Added

- One Inbox for the board and the manager. Owners' questions from the portal and email to the association are in one list, each marked "Portal form" or "Email", with the filters Needs reply, Mine, Owners, Vendors and other, Unmatched senders and Records requests (each with its legal deadline). The email folders sit below the filters as before. It replaces the separate "Owner questions and problems" and "Inbox" entries; old links and bookmarks still work.
- "Turn into an owner question" on an email from an owner the portal recognizes, in one step. The board's reply then reaches the owner on the portal and their usual way.
- Household members and contacts make the same choice; it decides whether they get the statement email. The board's person page and the register download show each person's choice; an upload never changes it.
- Changing a co-owner's name to one that looks like a different person asks "Are you trying to change ownership?" and can start the deed-change request for that home; otherwise the board sees the request marked "Name looks like a different person".
- Color schemes. Everyone can choose Light, Dark or their device's setting, and one of seven color schemes (Oak Green, Creek Blue, Slate, Teal, Walnut, Rose, High contrast) on My profile, Appearance; the leaf logo and tab icon follow. Each site has a default scheme: the live portal Oak Green, the development site and the test box Creek Blue, so they are easy to tell apart. Printed letters and emails keep the usual green letterhead.
- When codes by phone are not offered to someone, the board sees why on the person's page and on Invitations (switched off, not connected, a board or staff role in the last 30 days, or the pre-launch mail hold). Before go-live, the option reads "available after go-live" and sends nothing.
- The test phone for texts and sign-in codes on a test system can be set on Server tasks, Testers (sysadmin only; shown only as its last four digits). It is never used on the live portal.

### Changed

- Owner questions are now private to the person who asked, like email. Joint owners and household members see one only when its sender checks the new "Share with my household" box (off by default). Questions sent by email, and every question asked before this release, are private to their sender, who can share or stop sharing any of them from the question's page. The board can choose whether board members and staff who live at a home see that home's private questions.
- When a board member, the manager or a reviewer replies to a thread email, the reply is posted on the thread for everyone on it to see, but only when the mail server confirms it came from their own sign-in address. Anything else waits in their My items for them alone to post or disown. Thread emails to the board say so, and internal notes are written only in the portal.
- An owner question has one place for messages, its conversation. The first reply from the board moves it to In progress by itself, "Mark as resolved" needs no note, and "Ask the owner for more" is gone. The board sees who asked, and each email greets its reader by name.
- Email to a topic address from an unknown sender now stays in Other email; the board or the manager can move it to that topic's tab in one click (only to an address it was sent to), and it then reaches that address's usual readers.
- One choice for notices, statements and letters. Each person picks email or mail once on My profile, and everything the association sends follows it. The separate statement email and "Also mail me a paper statement" boxes are gone; existing choices were moved over, keeping paper wherever someone had chosen paper.
- Until the association mails statements, choosing mail keeps your statement coming by email. Becoming an owner asks your delivery choice again: a choice made as a household member or contact does not carry over.
- Letters and statements are compact: smaller margins and type (never below readable sizes), so most statements fit on fewer pages. Tables line up on one grid, long descriptions wrap instead of being cut off, and payment slips print six to a sheet.
- A letter that goes through a print-and-mail service is laid out plainly behind the service's own address sheet, and emailed or downloaded copies leave no gap for an envelope window.
- "Print on both sides" is now on by default for paper mail. Settings someone already saved keep their choice, and it can be switched off for one mailing.
- Anyone without a board, office, manager, committee, auditor or sysadmin role can now choose sign-in codes by phone, including someone invited before their home is recorded. Board and staff still cannot.
- The colored bar at the top of the development site and the test box is gone; their browser tab is still tinted, and the test box keeps its red banner.
- Emails, texts and push messages are reworded to be warmer and plainer, without the portal's internal terms. When checks are the only way to pay, letters and emails now say "To pay, mail a check." Legal and official notices (votes, elections, meetings, budgets, statements, collection, transfer and violation notices) are reworded in tone only; every fact, deadline, amount and right is unchanged.
- Approve and decline buttons sit on one aligned row with the reason box, the same size, on the home page's "Changes requested by the owners" card and the capital contribution, payment plan, write-off, reimbursement, Stripe difference and reversal cards; an owner's reason shows once.
- "Kind" is "Type" everywhere you read it (labels, filters, columns, emails, PDFs and the manuals), for example "Project type" and "Work type".
- On Server tasks, "Start…" is "Set up" and "Start" is "Run", both the same size; buttons lose their trailing "…".

### Fixed

- My profile's "Same as my home's address" now offers each of your homes when you own more than one, and post goes to the one you pick.
- Long choices (the homes to ask, how to mail a collections letter) no longer widen the page on a phone, and date fields are easier to tap.

### Maintenance

- The migrated test database is kept between runs on the project's build machine and rebuilt only when a migration or package changes; the slowest single tests are split per page or made smaller with the same checks; demo and persona worlds are built once and shared.

## 0.85.0 — 2026-12-08

The portal can be switched to production from the browser, with held mail reviewed before it goes out; every role is now tested against every feature; and owners' own matters and executive sessions are guarded more tightly.

### Added

- Server tasks → Make this the production site (a sysadmin, after a fresh passkey or app check, types PRODUCTION). It checks first for demo data and test keys, keeps the pre-launch mail hold on, and emails the board before and after. If the portal does not come back healthy, the earlier settings are put back.
- Opening mail to the community now shows what the mail hold kept back (grouped, with recipient, age and subject). A board member ticks what to send after a fresh check; the rest is discarded. Sign-in codes and links are never kept, because they expire. The board gets a summary by count.

### Changed

- The auditor no longer sees executive-session meeting pages, minutes, packets or resolutions; other board records stay visible to them.
- People from a home the committee or the board put on an ARC request's acknowledgement list, including one they added by hand, step back from reviewing that request. Board and staff can't add their own home to the list.
- An ARC reviewer's printed blank application is truly blank. Only the board and the manager can print one with the owner's name.
- Refusing someone a step on their own home is now recorded in the audit log in two more places: signing a written consent, and adding their home to an ARC request's Affected homes.

### Fixed

- The board could not save the offices' duties, the 1099 categories or the tax accounts that don't count toward exempt income (a check meant for charge names refused them). The duties link on Who can do what now opens the right Setup guide step.
- With Work orders switched off, sending a work order and its PDF and files still worked. They are now off too.
- A sale recorded by the portal itself (demo data, an import) failed when a capital contribution rule was set.
- Rotating the server's secret key now puts the old key back if the portal does not start.

### Security

- A home the applicant adds to their own ARC acknowledgement list is still asked, but no longer takes a reviewer or board member off the request (only homes the committee or the board add do). An applicant can add at most 20 homes, and can't remove one the committee or the board added.
- A sole board member's step is refused if a second member was seated a moment before. A board seat ended by merging duplicate people is now recorded like any other seat end. Phone-code setup finishes only with a usable second check.
- The auditor no longer reaches the private part of an open meeting either (its executive-session minutes, private items' attachments, and a board packet copy without them); a sole board member's solo steps are recorded only when a step is actually taken; opening held mail refuses if more arrived after the review ("review again"); an ARC reviewer's blank form shows neighbors by address only; free-text rules refuse invisible and line-breaking characters; the portal itself cannot record an exemption from a capital contribution.
- Messages the mail hold keeps are discarded automatically after 60 days, so personal details in them aren't kept for months; opening mail shows how old the oldest waiting message is.

### Maintenance

- The test database now runs in memory, and every test run lists its 25 slowest tests.
- A fictional community of 33 people in every role and household shape now walks nearly every feature in the test suite, about 6,000 scenarios. Deliberately breaking a rule makes them fail, which shows they really check it.

## 0.84.0 — 2026-12-08

A board of one can do everything, invitations are now a warm welcome, homes' neighbors can be uploaded, and the sign-up pages are fixed.

### Added

- When there is only one board member, they can complete every board step alone, including steps about their own home and steps that normally need a second board member. Each one needs a fresh passkey or app check, is recorded, and is listed for the next board member, who confirms they have read the list. A banner reminds the sole member. Removing a colleague's seat does not make you the sole member for 90 days.
- Invitations are the welcome letter. An owner gets the board's welcome letter with their home and dues and a "Create your Account" button; household members and tenants get a new "Welcome letter for household members" (no dues), which the board can edit on Letters and certificates; anyone without a home gets a short, friendly invitation from the board. Every invitation and reminder says how to check it is real.
- Import home neighbors from a spreadsheet (left, right and also-affected homes), with a check page, differences shown side by side, and a download of the current list in the same format.
- Whenever the board approves a sign-in reset, the person whose sign-in it is gets an email straight away (no code in it), so a reset they didn't ask for never goes unnoticed.

### Changed

- The board menu runs work sections, then Community, Settings and Server; it is more compact on a computer, and "Manage" is gone from the Publish and decide labels.

### Fixed

- During sign-up the logo and background were missing; the second step is now "Add a second check" and fits on the screen; setting up codes by phone ended on an error page instead of finishing; its button now says "Confirm the code".
- A sole board member can only add themselves to a home with no owner (or their own home from the register) and only become a contact on a home they own; ending a colleague's seat with a future date no longer shortens the 90-day wait.
- Meeting notices read "notice of the annual owners' meeting" (was "a annual").

## 0.83.0 — 2026-12-07

One approval for every owner communication, with email and paper as delivery methods; a pre-launch mail hold for the live portal; a homes and owners upload that handles real registers; and a Setup guide in a logical order.

### Added

- Owner communications (meeting, budget and special assessment notices, and announcements also mailed to paper homes) are one record with one approval by a board member other than the writer. Email and paper letters go out from the same record with the same facts, each home's delivery shows on the communication's page, and a bounced email queues a paper copy. Letters not marked mailed bring reminders on day 3, then every 3 days (at most 3), and stay in My items. The manager can draft and print but no longer sends meeting notices alone.
- Every printed letter has a clear box on page 1 asking owners to switch to email to save the association money, with a QR code.
- Monthly paper statements are prepared for paper homes with a balance owed (a Setup guide option mails them to every paper home); sending them through the print-and-mail service stays a board click.
- A mailed announcement's email carries the full text and a link, and the portal offers it as a PDF download (never attached).
- An optional governing rule, off by default: "A notice emailed to one owner of a home counts for every owner of that home". When on, the other owners get no letter; a bounce still sends one.
- A pre-launch mail hold on the live portal. Until a board member opens mail to the community, only board members and sysadmins receive email, texts and sign-in codes; everything else is held, counted and never sent later, and live paper mail is blocked. A banner shows it to the board.
- Import homes and owners accepts homes without owners and lots still being built (no address yet), and is forgiving with joint owners: a shared email goes to the first owner listed, small address spelling differences (Lane/Ln) are the same address, and repeated rows are skipped with a note.
- Uploading the register again fills in missing emails, and every difference from the portal is shown side by side with "Keep the portal's" chosen by default; addresses, phones, mailing addresses and emails of owners not yet signed up can take the file's value. A change of owners is never applied from a file (record it as a sale). Download the current register gives the same spreadsheet format to edit and upload again.
- An "Email on record" box on a person's page, for the board, before the person signs up (with the passkey or app check); it cancels invitation links sent to the old address.
- Homes without an owner owe no dues and do not count toward quorum or vote totals. A home's first owner pays the first month by the day ("Prorated: 11 of 30 days"); sales between owners stay whole months (a Setup guide option, on by default). Owners whose deed predates the portal's first charges are charged normally.

### Changed

- The Setup guide is in seven plain sections, Your community first, with a new Homes and owners step; "Optional, later" is gone and seven steps are marked "Needed before opening".
- "Authorized contact" is now called "Household member", and the President's letter is now the "Annual Board Letter".
- The installer shows what it is doing and a "Still working" line every 30 seconds, so a long step no longer looks stuck.

### Fixed

- The virus scanner now loads new signature downloads without a restart (it could miss an update for up to 12 hours after the server restarted).
- Adding emails from a re-uploaded register now asks for the passkey or app check, and skips the importer's own household; an election's eligible homes are locked once nominations close; the scanner check reports a problem if new definitions never load; the installer stops cleanly when interrupted; the register download reads back exactly.

## 0.82.0 — 2026-12-07

Special assessments reach paper homes and show in My account; household RSVPs include everyone at the home; committees can ask a home to bring something; the board can see how people sign in; and the sysadmin can export recent errors.

### Added

- My account's Upcoming charges lists every special assessment installment not yet posted, with its due date and amount, marks which charges automatic payments pay (installments never are), and draws any credit down in date order. The home page's next payment includes an installment due with the monthly charge and says what autopay covers.
- A committee running an event can ask a home to bring an item. The home is emailed, sees it in My items and on What to bring, and can accept, change or decline it (a decline emails the committee).
- People shows each person's sign-in methods (passkey, authenticator app, text message), and the board can download the list as a spreadsheet file. No phone numbers or secrets are shown.
- An optional "Encourage stronger sign-in" feature (off until the board turns it on). Homeowners who sign in with text-message codes are invited to add a passkey or authenticator app; nothing is blocked and codes stay as a backup.
- Server → Error reports for the sysadmin: recent problems and failed background jobs, grouped, with an export to send for faster fixes. It keeps no names, addresses or other personal details, and entries older than 7 days are removed every day.

### Changed

- The Calendar's event cards no longer have "Cancel this event"; cancel it from the event's own page.
- The Cloudflare set-up tool no longer tries to turn on Bot Fight Mode for the live site; it reports the setting instead. The set-up guide adds a go-live step to remove the pre-launch redirect to the Facebook group.

### Fixed

- Sending a special assessment's owner notice now also prepares the paper copy on Paper mail for every owner who gets notices on paper (once, even if the send is retried), linked from the assessment and waiting in My items. Before, the emails went out and no mailing was queued.
- RSVP for your household lists everyone on the home's record, whatever the ownership type (sole, joint, trust or company) and the account's authorized contacts, with or without a portal login. The board's page for a home warns when the recorded ownership types disagree (a warning only).
- Error reports keep only event names, never a log message's wording; an ask to bring something is emailed only to people who can see the event, and can't be answered by someone who sold the home; the household RSVP no longer says a login is suspended; the stronger sign-in counts include people who also removed phone codes; a special assessment notice interrupted part way still reaches everyone, once.

### Maintenance

- The update-log task test now starts its helper the same way as the other server-agent tests, so it also passes on the project's build machine (it had only ever run on GitHub's machines).

## 0.81.1 — 2026-12-07

Maintenance only: project standard 1.6.2. Nothing in the portal changes.

### Maintenance

- The project's build checks follow version 1.6.2 of the project standard (was 1.5.3): the shared checks it borrows are pinned to that version, and its shared regression tooling is updated.
- A full check before a release is now due when the newest one is more than 14 days old (was 7), as the standard now says; the other rules are unchanged.

## 0.81.0 — 2026-12-07

An Our community page for everyone in the neighborhood, and a "Sometimes needed" choice for township permits.

### Added

- An "Our community" button on the homeowner home (beside Update my phone and email) and an Our community page in the Community menu. One page shows what's coming up (with RSVP and What to bring), votes and surveys open now, the committees with their purpose and members, how many neighbors share their details in the owner directory (a count, never names), places to book, community projects and the latest announcements. Each card appears only for people who may open its page and only when its feature is on.
- The homeowner home's task buttons always sit two to a row with no half-empty row.
- Township permit rules for ARC project types have a fourth choice, "Sometimes needed: check with the township for your project". It is advice only: owners are told to check with the township for their specific project (with the board's note), the committee sees "Permit sometimes needed (advice shown to the owner)", and it never holds up an approval. The committee can still approve pending a township permit when a project needs one.

### Maintenance

- The full test suite runs on the project's build machine again for releases. Every release's security review note matched none of the CI path groups, which counted as a dependency change and sent the whole suite (about 50 runner-minutes) plus the page crawl to GitHub's runners on every release.
- Project rule: every new feature updates the persona tests and the manuals in the same release.

## 0.80.0 — 2026-12-06

Show the last update log from Server tasks, and installs that say why they stopped.

### Added

- Server tasks → Show the last update log. When an install says "Not installed", a sysadmin can fetch what the server wrote during the latest update and read it (or copy it) in the portal; email addresses, keys and passwords are hidden before it leaves the server, and the text is cleared after 7 days. System status links to it after a failed install. The board can read it too.

### Changed

- When an install does not happen, System status now says why in plain words (for example the server could not reach GitHub, or the server's copy has local changes) instead of one general message.
- On the payment page, "Change what to pay" now reads "Choose a different amount to pay".

### Fixed

- An install could stop after a few seconds with "Not installed: ... still running" because the update wrongly decided only documentation had changed and skipped the rebuild. It now always rebuilds when program files changed.
- An update on a server running a test version newer than the release no longer stops without restarting when that test version had not finished starting.
- On an iPad the menu now reaches the bottom of the screen while you scroll, and the Server heading's arrow lines up with the other sections' arrows.
- A release install never builds a commit made on the server itself (it stops and says the server's copy has changes); the update log hides more kinds of keys and passwords and also IP addresses, and the portal checks it again with the same rules; a program file moved into the documentation folder still counts as a program change.

## 0.79.0 — 2026-12-06

A Masking choice for Microsoft Clarity, and readable Clarity recordings of the test portal.

### Added

- Microsoft Clarity has a Masking choice: Strict (everything masked, as before) or Show the portal's own wording, which lets recordings show the menus, headings, buttons and form labels while names, addresses, amounts and everything typed stay masked. A board member or the sysadmin changes it; the board is emailed.
- The test portal's styling files can be let past Cloudflare Access (a sysadmin edge option), so Clarity recordings of the test portal show the real page layout. Pages, sign-in and records stay behind Access.

### Fixed

- A form label changed on the page itself stays masked; the wording choice holds for the whole page; the edge tool refuses the live portal's address as a test host or exception.

## 0.78.0 — 2026-12-05

Clearer menus (Settings, Server, Committees, My committees, Setup guide) and a Search section on Site use.

### Added

- The board's "Admin" menu heading is now "Settings": one link straight to the Settings page, which groups its pages under seven headings (Setup; Home requests (ARC); Letters and mail; Places and bookings; Records and privacy; Look and features; Board rules and backup). The manager and auditor find Community settings under Settings.
- The sysadmin's "Admin" menu heading is now "Server" (System status, Server tasks, Keys and connections, Incidents, Site settings).
- Sysadmin activity is now the "Sysadmin activity log", on the Association overview beside What happened.
- New Association > Committees for the board: create committees, change their settings, decide proposed sender names, appoint and end members, retire them. A committee's own page keeps its work (discussions, events, tasks, surveys, documents) without the board's setup buttons.
- New "My committees" in the Community menu for people on a committee, opening each committee's page.
- The Community setup wizard is now called the "Setup guide".
- The board's menu reads Manage announcements, Manage calendar, Manage documents and Manage resolutions and policies, so they are not confused with the owners' pages of the same name.
- Site use has a Search section for the board: how many searches are made each day by role and on phones or computers, how many find nothing, how often a result is opened and which type (home, person, document, request and so on), and the words people search for.
- Search words are kept lower-cased with numbers, email addresses and phone numbers removed before anything is saved, are shown only when 3 or more searches used the same word, never record who searched, and are deleted after 90 days; search counts are kept 13 months like the rest of Site use.
- Search words are listed only when 3 or more searches on at least 2 different days used them, and words containing any kind of numeral are dropped. Search words are never copied to the test system.

## 0.77.1 — 2026-12-05

Quantities on "I'll bring something else".

### Changed

- What to bring: "I'll bring something else" now asks how many, and the line reads "Tents ×3 · Test User" on one line, like the sign-up list. You can change how many with Change, and the printed "Who's bringing what" shows the number.

## 0.77.0 — 2026-12-05

Saved bank first on My account, household RSVPs and a "What to bring" table with printouts, phishing warnings and type-ahead filing in the inbox, and Site use with optional Microsoft Clarity.

### Added

- My account: when you have a saved bank, the one-time payment shows only "Pay from <your bank>"; "Choose other payment methods" shows a new bank account, debit card or credit card. "Remove saved bank" is now in that card, and the separate "Saved bank … (saved by you)" line is gone.
- My account: automatic payments now read "Autopay: Monthly" or "Autopay: Yearly" (green) or "Autopay: Off" (red) instead of "On".
- Dashboard: the balance card says "Pay now" only when something is due or your next payment isn't covered by your credit; otherwise it says "My account".
- RSVP for your household: answer Going, Maybe or Not going for yourself and the other adults in your home who have a portal login, on one line each, and add how many others are coming (adults and teens, kids 5–12, under 5; numbers only). Either adult can change both answers; the other gets an email, and the page shows who changed it last. Tenants' households work the same way.
- Event totals now count people ("Going: 7 people (4 adults and teens, 2 kids 5–12, 1 under 5)"), and an event's limit counts everyone coming.
- The committee running an event and the board see a head count per household and can print it.
- "What to bring" is now a sign-up table: each item with how many are requested, who is bringing how many, and what is still needed, with "I'll bring" for the rest; it fixes the board view where the item's text was squeezed to one letter per line.
- "Print list" gives the committee and the board a "Who's bringing what" sheet in the community's style, with an Arrived tick box for the day.
- The sign-up sheet is now its own step on the event's page ("Add a sign-up sheet", then "Add item"); the event form no longer has an "Items to bring" box or a guests box.
- The large "Spending goes to the board" banner is gone from the event and committee pages (a committee still cannot approve spending).
- A committee's settings panel, and every other form in a side card, is one tidy column with shorter help.
- Inbox: File under now finds items as you type (home, person, title or number), on the Inbox list's "File the selected…" and on an email's "Add to an item"; the Find buttons still work without JavaScript.
- Inbox: emails that look like phishing show "Possible phishing" with the reasons in plain words (a look-alike of the association's or a known contact's domain, a board member's or the association's name from an outside address, a link that shows one site but goes to another, payment or bank-change wording, urgent wording, a failed or missing sender check). It is a warning only: nothing is deleted or blocked.
- Inbox: the mail server sender check now uses the Public Suffix List to decide which names belong to the provider.
- Inbox: saving an emailed address onto another owner is refused when that address already belongs to you or your household.
- Microsoft Clarity can be switched on by a board member or the sysadmin under Settings, Microsoft Clarity: enter the Clarity project ID and tick the box. It is off until then; all text and typing are masked, and it never runs before sign-in or on sign-in, payment, voting, document, inbox, Keys and connections or system pages. The board is emailed at each change, and the Help page says so while it is on.
- New Site use page for the board (Settings, Site use): which pages people open, where they go next, first pages and quick exits, dead ends, phone versus computer, pages not found or refused and forms sent back, with dates, role and device filters and a CSV download. Counts only, never who; any number under 3 reads "fewer than 3"; kept 13 months.
- The Help page explains how the portal counts its use.
- The Community setup wizard has a new optional step, Site use and Microsoft Clarity.

### Security

- A home's new owners or tenants start with a fresh RSVP (never the last household's counts or name); Clarity never runs on a search or on pages that name people; a hostile email cannot slow the phishing check; Site use hides any number that could be worked out from the others.

## 0.76.1 — 2026-12-05

Payment cards stacked; Save this bank ticked by default, and the payer is told when it is saved.

### Changed

- The ways to pay on Make a Payment now sit one above another on every screen, never in two columns, with the Cheapest one at the top; the others keep their usual order.
- "Save this bank for future payments" starts ticked on the Bank account card. Payers can untick it; Stripe still asks them to agree to the standing debit authorization before anything is saved.
- Saving a bank now tells you so. Payment status says "Saved for future payments: <bank>", or, while a bank payment is still clearing, that the bank will be saved once it clears; you also get an email when it is saved. A bank is only kept once its first payment clears, which is why it can take a few days.

### Security

- While a sign-in recovery lock lasts the save box is not offered (it would have refused the payment); a second payment saving the same bank says saved; an old payment's page says a removed bank is no longer saved; the email skips inactive accounts and can never stop the bank-payment check.

## 0.76.0 — 2026-12-04

Pay from a saved bank, the HOA's processing costs with a Cheapest badge, and Hostinger email checks.

- Action needed: Before saved banks are used, the Stripe restricted key needs Mandates: Read for saved banks. Customers, PaymentMethods and PaymentIntents need Write, as for automatic payments.

### Added

- Pay from a saved bank account. On a one-time bank payment, ticking "Save this bank for future payments" keeps the bank, once that payment is paid and Stripe's bank authorization checks out. Later payments offer "Pay $X from <bank> ••1234": a confirm step, then the debit, with no Stripe page and no new bank verification. Only the bank name and last four digits are kept. Remove it any time on My account. Only the person who saved it can pay from it.
- If a debit from the saved bank fails or is returned, the bank is removed at once, you are emailed, and nothing is retried. A sale of the home removes it, and the buyer never sees it.
- One-time payment: under each Pay button, "HOA costs: $X" shows what that way of paying costs the association to process. It is set per method in Community settings and on the setup wizard's payments step (percent plus fixed fee, optional cap; defaults: cards 2.9% + $0.30, bank 0.8% up to $5.00). It is shown only when "Show HOA costs to payers" is on, which is off by default.
- A "Cheapest" badge marks the single cheapest way to pay (lowest total, then lowest HOA cost), whether or not the costs are shown. A saved bank's card shows its HOA cost as a bank payment and takes the badge on a tie with a new bank payment.
- Bank and debit card payments stay free, and the HOA costs shown are never added to a charge.

### Changed

- Credit card surcharge: never more than the association's cost of accepting the card for that payment (it was a flat 3%, which on payments over about $2,300 could exceed the cost). Payments up to about $2,300 are unchanged; for example, $5,000.00 now carries $149.64 instead of $150.00. If the board lowers the credit card cost, the surcharge follows, and a cost of 0 means no surcharge.

### Fixed

- Inbox emails from Hostinger showed "Not checked" even when Hostinger had checked them. Its servers sign their check under hostinger.io, which is now trusted. The daily connection test no longer briefly forgets what it learned about the mail provider.

### Maintenance

- No time limit under 3 hours on any automated check or test run.

## 0.75.0 — 2026-12-04

Committee events with a sign-up sheet, type chips on the calendar, and a clearer ARC process: township permit rules, the approval wording owners acknowledge, and reminders.

### Added

- Committee events: a committee has one way to add an event, with the full event form (title, times, place, join link, description, who sees it, RSVPs and items to bring). Committee members can change every detail of their committee's events until they start.
- Sign-up sheet: committee members list what an event needs and how many (for example "Chairs x10"); owners sign up for an item and a quantity from the event page, never more than is wanted, and can change or remove only their own line. A committee member can add a sign-up for an owner.
- Calendar type chips: every calendar row and event page shows what kind of event it is (Social, Board meeting, Annual meeting, Special meeting, Executive session, Committee meeting, a committee's name, Community), always in words as well as color.
- ARC application form: the kinds of project and where on the property are shown as tiles that are easy to tap on a phone.
- Township permit rules: on ARC request types the board sets, for each kind of project, whether a township permit is never needed, always needed, or needed above a size.
- A township permit the board requires is needed for full approval: owners read this in plain words on the form and on their request, and can upload their permits at any stage, kept apart from plans and photos. Until the permit is on file the committee can approve only pending the permit; a request that runs out of review time is approved pending the permit, never fully.
- The size of the project, where a rule depends on it, is shown to reviewers, in the export and on the decision letter. Owners can give or correct it until the committee decides; reviewers see every change.
- Every ARC approval carries "About this approval", wording the board sets on ARC approval wording; each approval keeps the wording it was sent with.
- The approval email now has the decision letter attached as a PDF, for owners who chose email for official notices. Owners who chose paper get the letter by mail instead.
- Owners acknowledge the approval on the request page ("I have read and understand this"). One owner's acknowledgment covers the home, and it also covers the full approval after a permit when the wording is the same. It does not hold anything up.
- Reminders: owners who have not acknowledged are reminded by email every 3 days, then weekly after 30 days. Reminders pause during an appeal and stop on acknowledgment, withdrawal, completion or sale.
- After 30 days without an acknowledgment, or at once when nobody at the home gets email, the board sees it on My items and can stop the reminders.

### Changed

- ARC request pages: acknowledging the approval and uploading or checking a permit sit at the top with the next step when they are yours to do; otherwise they are with the details beside the conversation.

### Maintenance

- The page crawl that runs before each release may take up to 30 minutes (it had grown past 15).

## 0.74.0 — 2026-12-04

A faster Inbox: one-click filing, board filing rules, saved replies, who is handling what, conversations, snooze and reminders, age colors and a daily Inbox email.

### Added

- Inbox, one-click item: when the sender has exactly one open item, the subject names one of their items, or a board filing rule suggests one, the email shows a single "Add to <item>" button. Nothing is added until someone presses it.
- Inbox filing rules (Community settings, Association inbox): the board can say that mail from an address or a domain, or with certain words in the subject, gets a tag checked in advance (or just suggested) and a request, ARC request, notice or work order suggested. A rule never files anything by itself. Rules are switched off, never deleted.
- Saved replies: the board keeps text for common answers. Staff pick one in the message box of a request, ARC request or notice. The person's name, their home and the board's name are filled in, and the text is edited before Send. Nothing is ever sent from a saved reply by itself, and owners never see the list.
- "Jane is handling this": a board member or the manager can say they are handling an Inbox email and the rest of that sender's waiting emails. The list, the email page and the Inbox count show who has what. Someone else can take it over only with a note, and the person who had it is told.
- Conversations: the Inbox shows one row per conversation with a count, one sender per row, so a neighbor's "Reply all" stays on its own row. Choosing the row files all of them. The email page still lists the other replies in the conversation.
- Snooze and reminders: the board and the manager can snooze a waiting email until a date. It leaves the list and the count, then comes back for everyone and in My items for whoever snoozed it. Anyone who sorts the Inbox, ARC reviewers included, can set a follow-up reminder for themselves. Notes on a snooze or reminder are seen only by the person who wrote them.
- Age colors: waiting email is listed oldest first, and each row says how long it has waited ("answer soon", "past the 30-day response time") in words as well as color, against the records response time.
- A daily Inbox email to each board member: how many emails are waiting, how old they are, who is handling them, and links to the oldest. It never includes a subject, a sender or any message text. Each board member can turn it off for their own login on the Inbox page. On the test system it goes to testers only.

### Changed

- Filing several Inbox emails at once refuses any email from your own household (another board member or the manager files it) and files the rest.
- The association name at the top of the menu now wraps onto a second line instead of being cut off with "…".

### Fixed

- Inbox: after "Find items" or making a tag in "File the selected…", the tabs (Held replies and the others), filters, pages and search box gave a "405" error page. They now go back to the Inbox.

## 0.73.0 — 2026-12-04

Easier item pages and Inbox filing, and replies to several people on one conversation.

### Added

- Item pages use the whole screen: the conversation is the main column, with the status, next step and details beside it on a wide screen. On a phone everything is one column, with the status and next step first.
- Messages look like a chat: yours on the right, everyone else's on the left, with the name and time shown once for quick messages from the same writer. Internal notes look different and are never shown to owners. Bubbles keep their light colors in dark mode so the text stays easy to read.
- Inbox, Link and Add to an item: "Add to an item" lists the sender's and their homes' items (open first, closed under "Show closed"), with a search for any other item. "Link to a person" only shows when the sender is not known, and "Not this person?" fixes a wrong match.
- Inbox, file several at once: tick several emails (or all on the page) and "File under…" one item of any kind. Mail the server could not check is always filed as the board's own note, never as the owner's words.
- Inbox tags: the board keeps a list of tags (for example Maintenance or Snow removal), every filed email gets at least one, tags can be changed later with the history kept, and Filed can be counted and filtered by tag.
- Inbox count: the Inbox menu entry, its tile and the phone tab show how many emails are waiting, for the people who read the Inbox.
- Replies to several people: the board or the manager can send a reply on a request, ARC request, notice or work order to more people. Portal members get the usual notice to read it in the portal; anyone else gets the text by email with their own reply address, so their answer comes back to the same conversation, marked "From outside". On ARC requests and notices only a board member adds people.
- An outside person's reply address stops working 180 days after the last email sent to it, when the board takes them off, or when they reply STOP (each email to them says how).
- Anonymous mode: the board can turn it on for a conversation so homeowners see each other as "Another Homeowner", on the page and in emails. The board still sees names. At the High security level, turning it off needs a second board member.
- Owners are told who was added to their conversation ("<name> was added to this conversation"), respecting Anonymous mode.
- A message from an outside person or an added person can be discarded as spam or phishing, with the option to block the sender. It is hidden from everyone off the board side and kept for the record.

## 0.72.1 — 2026-12-04

Four reported fixes: a clearer Portal update card, open incidents at the top of System status, a more honest "New since" count and a committee's proposed sender name in My items.

### Added

- A committee's proposed sender name now appears in board members' My items under Committees ("Sender name proposed for the Social committee: ..."), with Accept or decline on the committee's settings. The member who proposed it never sees it as their own to decide.

### Changed

- The Portal update card on Server tasks now matches Backups and shows what is running (the version, with the build in small print), the newest release (or "Same as running"), when the portal last checked for updates and how the last update went, with an OK, Update available or Needs attention label. A check older than a day, or a server agent that is not answering, is shown as out of date instead of "Up to date".
- From the card, a sysadmin can Check now, Install now or Install tonight (both open the release notes first, as on System status) and cancel tonight's update. Each returns to Server tasks. Board members see the facts only.
- Open incidents now lead System status instead of sitting in the middle of the folded sections. With none open, the Incidents and timeline card says so and links to declaring one.
- The dashboard's "New since" counts only owner requests and architectural review submissions that still need the association's action.

## 0.72.0 — 2026-12-04

A social committee: its own events, announcements, bring lists and bookings, with spending still decided by the board.

### Added

- Social events: members of a social committee create, change and cancel their own events, set limits on RSVPs, guests and volunteer slots, and see who answered, without board sign-off. Other committees and non-members cannot.
- The committee's own announcements go out without board sign-off. Each email shows the committee's sender name with the association's usual address.
- Bring list for each event: owners sign themselves up, and a committee member can add a line for a current owner. Each line shows "Added by" and, after the person edits it, "Changed by".
- Committee bookings of common areas for events do not count against any member's home's monthly limit and show as booked for the committee. Only members of an active social committee can book this way, and each booking is tied to one of the committee's upcoming events.
- Budget line view: the committee page and the spending page show the committee's budget line. Spending still goes to the board; a committee holds no spending approval.
- A sender name for each committee, set by the board (a committee member may propose one; the board decides). It uses the same address, and replies land on that person's conversation with the committee in the association inbox.

### Security

- Committee roles, bring-list lines in another person's name, sender-name look-alikes, committee replies and booking limits are tightened.

## 0.71.0 — 2026-12-04

Documents you can send, a guided board meeting, paper ARC forms by email, and a round of inbox and phone fixes.

### Added

- Send PDFs through the print-and-mail service with progress: the page shows "Sending letter N of M" while the background worker sends, keeps going after a restart, and never sends the same letter twice. Owner documents (violation notices, collection letters, ARC decision letters, resale certificates, payment plan agreements, ARC neighbor sign-off forms) can be sent by email or mail from their own pages.
- Guided meeting: the chair starts the meeting, board members check in with "I'm here", the chair moves item by item, and each member votes on their own device. A member on the phone can be marked present by phone and confirm their recorded votes later. A read-only screen-share window is ready for Teams or Zoom.
- ARC paper forms through the association inbox: a form emailed to the ARC address becomes a request the board can review, with the paper form attached.
- ARC requests can have more than one project type and location, with multi-select that works on a phone, a progress bar while large files upload, and a printed form.
- No page waits on a slow job: long work (notices, statements, books packages, bank imports) runs in the background and the page shows its progress.
- Letters carry what they say is enclosed (the statement with a delinquency notice), and welcome and statement letters now say to pay online first.
- Association inbox first connection: one sysadmin with a fresh check connects it, and it is live once its test passes; the board is told.
- Inbox: delete or block filed junk, and save an email address for a person with one board member.
- Inbox sender check for Google and Microsoft 365 mailboxes.
- Test-system inbox mail: the inbox test email reaches its mailbox on a test system.

### Fixed

- System status "Online payments" opens the Stripe differences.
- The setup step is titled "Association inbox".
- The Board Mode switch link is readable in dark mode.
- "Make it a new item" explains plainly when a request is for your own home.
- Long status labels and web addresses no longer run off the screen on phones.

## 0.70.0 — 2026-12-04

The association's shared email inbox, so email from owners lands in the portal instead of a personal mailbox.

### Added

- Association inbox (off until the board switches it on in Features): the portal reads one association mailbox, and email to the board or to a topic address (for example ARC or records) is matched to the right owner and conversation. Nothing is ever deleted from the mailbox; the portal moves what it has read to a "Portal imported" folder.
- Replying by email: an owner can answer a portal email, and the reply is added to the same conversation. An email can only add words; it never approves, votes, pays or changes anyone's details. A reply that cannot be checked as really from that owner waits in the Inbox until a board member or the manager confirms it.
- Board replies go out as one voice, "the board", from a reply address that works, so the owner can answer.
- The Inbox page (Association menu) for the board and the manager, with a tab for each topic address, Held replies, Other email and Filed. An email can be added to an item, turned into a new request, linked to a person, or filed. Junk in Other email can be blocked (a sender or a domain) or deleted. Authorized ARC reviewers see only the ARC tab.
- A person's Communication page shows what was sent to them and what they sent back.
- Community settings, Association inbox: the management company name, how long to keep emails, topic addresses, the block list and a purge of old originals (a fresh check, and a second board member at the High security level). The Community setup wizard has an optional "Association inbox" step.
- Owners see the association's topic addresses on Help, on My requests and in the welcome letter.
- Online payments: each difference with Stripe can be explained and closed; a board member writes the reason and a second board member confirms; closed ones stay listed.
- A fresh start of the test data closes, in Stripe test mode only, the differences left from before it.

### Changed

- Saving a new email address for a person from the Inbox needs a second board member with a fresh check.

### Fixed

- ARC neighbor reminders: the page says who was emailed, who was not because they were emailed in the last day, and who has no portal login (it said "Reminders sent" even when nothing went).
- Paper statements sent through a print service (PostGrid, Click2Mail): each home now gets its statement with the covering letter; before, only the letter was sent.
- President's Letter: the fact sheet now includes years from the imported history (marked as such, with the accounting basis), and a year that straddles the start of the books counts each part once.

### Security

- Association inbox: an email with an impossibly long sender address no longer stops the inbox from being read or fills the server's disk; it waits in the Inbox as from an unknown sender, and any one email that cannot be imported is skipped and left in the mailbox instead of being read again every two minutes.
- Association inbox: a staff member can no longer put words or a new request in an owner's name just by linking an email to them; unless the email is confirmed as that owner's, it goes on as the staff member's own note, or a request marked "filed by staff", after a confirmation step.
- Association inbox: the mail server's check of the sender counts only when it names the sender's own domain, and notes inside that check can no longer be mistaken for a pass.
- Association inbox: old original emails are removed by when the portal received them, not by the date the sender wrote on them, so a backdated email is removed on time and the page no longer says one was removed when it was not.
- Association inbox: at the High security level a purge of original emails now goes to the board like other two-person changes: every board member is told, it waits in a second board member's My items, the proposer cannot approve it, and it lapses after 7 days if nobody agrees.

### Maintenance

- The inbox spec in the documentation now describes what was built.

## 0.69.0 — 2026-12-04

Changes to dashboards, menus, meetings and setup.

### Added

- Meeting workspace: in Board Mode a meeting is one page with the steps Notice, Agenda, Packet, Meeting and Minutes, showing what is done and opening the next step. The notice, the board agenda and the packet builder live there; their old addresses lead to their step. "See the page owners see" shows the public page (with the owner packet only).
- A formal vote whose quorum or pass rule has no value or no real citation warns the board, with a "Fix this rule" link, at Open voting and on the vote. The vote still opens; owners and the manager do not see the warning.
- The auditor starts on a read-only page with Audit export, Reports and General ledger.

### Changed

- One dashboard per mode: the dashboard shows only the mode you are in, and the switch moves between them. On board pages the mode banner is a one-line chip with the switch.
- A committee member who owns a home opens on committee work when reviews wait, with any balance owed as one line first.
- Menus are shorter and their labels match the page headings; Roll-out, Sign-ups and Invitations are one Invitations page; Welcome is part of Getting started.
- Community setup has two parts, "Before opening" and "Optional, later", each with its own count, a one-line note on what skipping a step means, and long steps split in two.
- A typed meeting agenda and the board agenda's items number as one list, on the page and in packets.

### Fixed

- "Record the board's votes" is offered only to who may decide (not the manager).
- "Send a new setup link" from Invitations returns to the list at one valid place on the page.

## 0.68.1 — 2026-12-04

Paper statements through a print service no longer stop on one unreadable address, and a home's statement can be sent from its account page.

### Changed

- Paper statements through a print service: one statement whose address cannot be read no longer holds up the rest. The service takes every statement it can read; the others are listed on the mailing's page with the address it tried and where to fix it, "Print the letters not sent" prints just those, and the home's account page says "Not sent" instead of "Mailed". A notice every owner must get (a meeting, vote or budget notice, a collection letter, certified mail) still goes to all owners together or not at all, so its mailed record stays true. An unreadable return address still stops any mailing.
- A home's account page: the "Statement for…" box also sends the statement (a calendar year, a fiscal year or a date range) by email or mail, through the same confirm page as Send statement. Sending covers the current owners; a former owners' statement is still downloaded.

### Fixed

- Paper mail through a print service: a return address or mailing address with the town on one line and "PA 16055" on the next now reads as a US address.
- The print service's address warning shows the address it could not read, and says when a letter keeps the address it was made with (an address-change letter or a seller's forwarding address), so changing the owner's page does not change it.

## 0.68.0 — 2026-12-03

Fixes from the walkthrough of 0.67.0: knowing where you are in a process, long pages that lead with what to do, plain words for each person, and one-step board decisions. Also the disaster recovery test's row count and paper mail addresses.

### Changed

- Where you are: each process shows its stage strip, who it is waiting on and "Skipped: not needed" for a step left out. The ARC review queue opens on Needs action with a Waiting on column. A budget moves Draft → Board approval → Adopted → Owners notified. A homeowner's request says "We have your request" and has a small Withdraw link. The completeness check of a home change request is one role's to-do (the manager, else the committee, else the board), and it passes to the next role when everyone in the first is recused on that request.
- Long pages lead with what to do: My requests, Votes and surveys (a short "Can't attend? Give a proxy" link), Finance overview ("To decide in <month>" first, sections folded on a phone), System status and Server tasks ("Do these first"), My profile (three parts with jump links), My account ("Selling your home?" under How to pay), Who can do what and Board permissions (your own role first).
- Words: a tenant's menu, dashboard and profile name only what a tenant has; a formal vote's rules read as one sentence; a proxy is explained once; a one-seat ballot says "Choose one person"; "Home change requests (ARC)" and "Owner questions and problems" are the names everywhere; Finance overview headings carry (receivables) and (payables).
- Decisions waiting for you: each row shows the amount, who asked and when it is due, with the choice and a note in the row; Submit stays in view.
- Workflow steps: one "What do you want to do?" form with one note; each button says what it sends the owner; violations read "Uphold the notice (board)" and "Withdraw the notice (board)".
- ARC: a decision panel shows your opinion, the votes so far and who voted; the rest folds away.
- Managing votes and surveys: one filter row, one set of status words, turnout and the next board action on each row.
- Invoices: "Approve $X" with Reject beside it, the facts in one box near the top; books details and Void under More. Checks: a voided check says what to do next; the date is asked once.
- Access review: the list first, four columns, only real problems flagged, each with an action.
- "Fewer than two people with two-step sign-in can act" is an Association health card on the board dashboard, no longer a to-do.
- Contract renewals: an overdue renewal can be snoozed for 30, 60 or 90 days or marked handled with a note (recorded and audited).
- A full event says Full and does not offer Going.

### Fixed

- Disaster recovery test: the row counts are taken before the files are restored, so restoring no longer adds an audit row that made one table "differ" from the backup; a difference now names the table and both counts.
- Paper mail through a print service: an owner's address typed on one line, with a lower-case state, or as the home's street alone now reads as a US address (the home's street gets the homes' town line); the return address falls back to the remit-to address when the letterhead has no "City, ST 12345" line.
- Confirmation questions on step buttons were never shown; they now ask before anything is saved.

### Security

- Snoozing a contract renewal is the board's, as marking it handled is, and a running snooze cannot be extended, so a notice-to-cancel deadline cannot pass unseen; the snooze address is switched off with Renewals; a vote's rules sentence says a tie passes nothing ("and more than any other").

## 0.67.0 — 2026-12-03

Fixes from the fresh-eyes walkthrough of 0.66.1: money, phone layout, who can vote and counts, and the board's own pages.

### Changed

- Paying: the dashboard's pay card says "pay by check" when online payment is off, with the payee, mailing address and payment slip; view-only contacts see a home's balance for their information with no Pay button; the amount owed shows once.
- My account puts the amount due and how to pay first; the statement lists the newest line first and shows about three months, with the rest behind Show full year; interest and late fee lines read "Late interest on the <date> charge" with a Why? link.
- A former owner's history shows its balance in three plain lines and offers "Ask about my past account".
- No page shows a phone number to call; questions go through the portal.
- Budget and money: the tiles, the plain-words sentences and the spending bars give the same figures as the budget table.
- Votes and elections: contacts and others who can see a vote but not cast it are told so in a sentence, are not told to vote, and those votes are not counted in what waits for them. Who may vote is unchanged.
- "Waiting for you" means one thing: the menu badge, the dashboard and My items agree for every role. The committee member's switch names its two sides with their own counts.
- Month close: when the books aren't set up, one "Set up the books first" banner replaces the list of checks that cannot run; late fees read as one summary with Post all and a fold for each home.
- When the server's update agent is silent, Server tasks, Back up now and the disaster recovery test say why their buttons are off and offer the one fix that fits; the dashboard's failing checks each give one sentence and one button.
- Security level and Keys and connections speak plain words: internal code names and decision numbers are gone from every page, the email method in use has one status, and "Confirm it's you" pages name the change being confirmed.
- A meeting's page keeps the mode a board member arrived in.

### Fixed

- Phone: neighbor acknowledgment cards and the sign-in reset card no longer squeeze to one word or letter per line (every list row on a phone keeps room for its text); Record payments' buttons sit under the last check instead of covering it, and the amount fields say "Amount"; Dismiss, See all steps and the dotted finance words are at least 40 px to tap.
- Decisions waiting for you: the page title no longer carries a stray copy of a section; "identity checked: in person".

### Security

- A late interest line names its charges by today's grace period only when that rule has not changed since the line was posted, otherwise it reads "Late interest on overdue charges" with the posted calculation under Why?; only the newest interest lines are worked out on each page, so a long history stays fast; the reserve transfer stays out of the operating expenses' subtotal on Budget and money.

### Maintenance

- `scripts/dev_cleanup.py` removes old worktrees and test databases after each release, so the build machine's disk and Postgres recovery stay small. It drops only plainly named local databases, saves uncommitted work as binary-safe patches that never overwrite each other, and leaves any worktree changed in the last half hour alone.

## 0.66.1 — 2026-12-03

A phone layout fix on Homes and owners.

### Fixed

- Homes and owners on a phone: the People tab no longer falls onto a line of its own; it follows Sign-ups on the same row.

## 0.66.0 — 2026-12-03

The configuration file also carries the books' structure.

### Added

- The configuration file now also holds the books' structure (file format 2): the chart of accounts (numbers, names, types, funds and which account sits under which, retired accounts and expense lines), the funds, the owner-account mapping, the books categories, the coding rules in use, and the bank and cash accounts in the books (name, bank name, last four digits, fund, chart account, primary). Balances, opening balances, the books' start date, entries, bank lines, statements, reconciliations, budgets and every bank connection or its key never travel: an imported bank account is a statement-file account, and a bank connection is set up again by hand with its second board member.
- Import lays the file's chart over the standard one a new portal makes for itself, only while nothing uses or has changed it (checked on the page, on every request and again inside the import): accounts with the same number are changed, new ones added, standard accounts the file doesn't have are retired (never deleted). Everything goes through the books' own services in the one transaction, and every field is checked (unique numbers, known types and funds, parents in the file and no loops, categories and rules pointing only at what the file holds). The result page and the board's notice give the counts.
- A file exported by 0.65 (format 1) still imports, without books; a file of a newer format is refused.

### Changed

- The homeowner home's "For you to do" card puts money owed first, always: when money is owed, the yellow top step is the payment with Pay now, and every other step follows as a row.

### Fixed

- Every account name the portal's own pages can make (an expense line or Accounting setup line with a colon or '#', or a long name) now exports and imports back; so do a bank account kept in another fund than its chart account and an active category on a retired account. An export the import would refuse is refused instead, naming the account to change.
- A file without the books (exported by 0.65, or by a login that does not see the books) imports again once the books here are in use; only a file carrying the books needs untouched books, and the import page says so.

### Security

- The books' structure goes in the configuration file only when the person exporting may view the books (the board, as before). A sysadmin without a board seat exports without it, and the export page says so: the sysadmin role does not see the chart, the bank accounts or the coding rules anywhere else. The export page and the board's notice now say that coding rules keep the words they look for on bank lines, which can include a payer's or vendor's name.
- Two imports at the same time can no longer both run: an import takes a lock first and checks again that the portal is blank before writing anything.

### Maintenance

- The demo chart test puts back the categories a migration makes before it runs, so a test that wiped the database earlier on the same test worker can no longer make it fail.

## 0.65.1 — 2026-12-03

A fix to the Cloudflare edge tool's test-site settings.

### Fixed

- The Cloudflare edge tool's known test-site application now names the test site's whole-site Access application. It had named the existing `/healthz` bypass, so its dry run refused the bypass instead of reporting it already in place.

## 0.65.0 — 2026-12-03

Suspend and remove a login, an outside site watcher, configuration export and import, sealed records, and a tidier Community setup.

### Added

- Suspend and remove a login. On a person's page the board has a Login card with Suspend login, Lift suspension and Remove login; a new Suspended logins page (from People, and from System status for the sysadmin) lists suspended logins, removals waiting and removed logins. Suspending signs the login out everywhere at once and blocks sign-in until a board member lifts it; the sign-in page answers as for a wrong password and never says why. A board or staff login's suspension (board seat or office, manager, ARC reviewer, auditor, sysadmin) is an emergency one: one board member or the sysadmin, at once, every board member and sysadmin and the person emailed straight away, and it lifts by itself after 24 hours unless a second board member confirms it. The sysadmin suspends board and staff logins only. Removing a login for good needs a second board member (at every security level; alone only in initial setup mode) and lapses after 7 days; the person's record, homes and history stay. Every step asks for a fresh passkey or app check; nobody acts on their own login or household, and a lasting step that would leave fewer than two board members able to approve things is refused. My items asks the second board member; People shows "Switched off" for such a login. Every step is recorded (append-only) and audited with ids only.
- An outside watcher: every 10 minutes GitHub checks that the site answers. After about 25 minutes of failures it opens one "Site down" issue, which GitHub emails to the repository's watchers, and closes it by itself when the site is back. The hosts it watches are a repository setting (the test site for now; the live addresses are added at go-live).
- Export configuration and start from it. Settings -> Export configuration saves the community's settings (community details, letter settings, every governing rule with its citation, the features, the security level, letter and welcome wording and the board's help text) in a file locked with a passphrase (at least 16 characters or 5 words); the sysadmin may also include the email, texting, printing and document-reading keys, which are only ever ciphertext in the file. One person exports, a board member or the sysadmin, after a fresh passkey or app check; it is audited and the board is told. A new, empty portal offers "Start from an exported configuration" beside starting setup from scratch: the file is checked field by field, saved through the same pages' rules, audited and the board told, and the wizard then walks through each step to review. A portal that is not empty, a wrong passphrase, a changed file, a file from a newer version or anything unknown in it is refused in plain words. No people, homes, records, payment or bank keys ever travel.

### Changed

- The first start after the update adds the file store's setup key to `.env` and turns versioning on; the first hourly run marks the existing records and the next one seals them. Community setup's steps are in a new order (Features right after Branding); answers already given are kept.
- Community setup: each setting is on exactly one step. Late fees shows only the late-fee settings; Collections takes the notice and courtesy-reminder days; the 1099 threshold and 1099-MISC categories moved to Vendors and the invoice approval limit to Books and close beside the check limit. New order: community details, governing documents, branding, Features, server and email, people, security, recovery, the money steps, community operations, the optional sysadmin step and Review. Progress and answers are kept.
- Community setup: a part switched off on the Features step leaves its step and settings out of setup (not shown, counted or flagged); switched on later, the step is back as to do. Examples are placeholders only; a default is recorded only with "Use the default". Help is one line with "More"; every step lists all steps.
- Community setup: operational settings (reminder timing, anomaly windows and the like) no longer ask for or get flagged for a citation; governing ones still do (a recorded citation is kept).
- Community setup Review: a printable summary in step order, "Needs attention" first with one line per step, label and value side by side (stacked on a phone), and Print or save as PDF.
- The access review no longer names a server command for switching off a login; it points to Suspend login and Suspended logins.

### Fixed

- A suspension carried over a demo reseed keeps who made it when that login is kept, so they still can't confirm their own emergency suspension; when that person isn't kept, two board members confirm it (and at the High level two lift it).
- Records integrity: the first sealing run no longer seals up to the newest record at once; like every later run it waits until records have settled, so a record still being saved is never reported later as added among sealed ones.
- Outside watcher: two sites down at once are now checked together in one 25-minute window, so both get their "Site down" issue in the same run instead of the second being cut off by the job's time limit.
- A demo reseed keeps a suspended login suspended in a way the pages understand: one new record by the portal ("Carried over from before the demo reset") restores the suspension with its reason, an unconfirmed emergency suspension keeps its time to lift by itself, and a removed login stays removed, so Lift is offered and the 24-hour rule still works.
- Updates: an update that stopped halfway could leave the new code on the server while the portal still ran the old version, and the next try said there was nothing to do while System status showed "Update installed". Updates now go by the version the portal is actually running, check it after the restart, and report "Not installed" in plain words when the new version did not start. System status offers the update again in that case.
- My profile: "Same as my home's address" now shows the whole address, with the town, state and ZIP the board set for the homes: the address letters to the home already go to.

### Security

- Records integrity: the money, vote, decision and audit records (every append-only table) are sealed every hour into tamper-evident hash chains; every night the worker checks every record against its seals and the daily anchors, and writes the anchor to the off-site backup bucket under its lock only when everything matches. A changed, removed or inserted record (even one made directly in the database by its owner or with root on the server) is audited, put on the incident timeline, emailed to the board and the sysadmins and shown on System status (new Records integrity card and health check); nothing is repaired automatically. On demand: `verify_record_chain`. A restore from a backup starts a new chain run, announced to the board.
- File store: on the local store web and worker now hold a key that can only read, write and list files in their own bucket; a separate setup key creates the bucket and turns versioning on (replaced or deleted files are kept 30 days). The Cloudflare R2 file key test refuses a key that can manage buckets.
- Containers: every app container, the worker included, names its unprivileged user, keeps /tmp without set-uid files or devices, and the worker has a process limit.
- Cloudflare: a production-only run turns Bot Fight Mode on and rate-limits every sign-in and code page; the test site's /healthz can be let past Access (dry run by default).
- Recorded: no Postgres row-level security per home (accepted risk) and the worker as the highest-value container by design.
- Suspending a login: a login already switched off on the server can't be suspended any more (its Login card says "Switched off" with no Suspend button), and lifting a suspension, by a board member or by itself after 24 hours, switches on only a login that suspension switched off; before, suspending and lifting could switch a server-locked login back on. An emergency suspension is refused if no other board member with a passkey or app would be left to confirm or lift it, so one sysadmin or board member can't lock the whole board out; and for 7 days after an emergency suspension ends the same person can't emergency-suspend that login again (another board member can). Refusals are audited.
- Configuration import: each service key from the file is tested with its provider first, like a key typed on Keys and connections; a key that fails or can't be tested is not saved and the result names it to enter by hand. The security notes now say plainly that the passphrase-locked configuration export is the one export that can hold service keys, and only the sysadmin's.

### Maintenance

- A reseed now replaces only the community's data. Saved service keys (exactly as stored, with their pins), the Testers list, community and letter settings, governing rules (except the monthly charge), feature switches, security level and setup mode, server settings and the books' structure (chart of accounts, bank accounts with their funds, categories and coding rules, expense lines, reporting basis) are kept; opening balances and the books' start come with the new data. A key change still waiting for approval or a notice period is dropped (propose it again); the audit event counts it and names only the kept groups. The confirmation page and Server tasks say what is kept and what is reset.
- Every sign-in hold on a kept login stays (passkey and app holds, the phone-code wait, the lock after a recovery, sign-in lockouts and rate limits).
- A demo dataset's bank connection is marked as demo and never reads a bank; it is never kept. A kept bank account comes back as a statement-file account until a board member links it again.
- The security review's architecture page now says only the worker and keys-rewrap hold `CREDENTIALS_KEK` (web holds its narrower key and the public key). Stale residual risks (malware scanning off on the POC, images not pinned) are marked superseded.
- The security notes no longer say casting a vote needs a fresh sign-in check (the sign-in with a second factor is the check).

## 0.64.2 — 2026-12-03

A simpler homeowner home page.

### Changed

- Homeowner home: one "For you to do" card sits above the task buttons and only appears when something is waiting. The most important thing is on top with when it is due, about how long it takes and one button; the next few follow as lighter rows with "Open", then "See all". Nothing waiting: no card at all.
- Homeowner home: the "More" fold is gone. Its Your home card repeated the balance card (open requests now show on the balance card) and its quick actions repeated the task buttons; the president's letter now sits above Coming up.

### Fixed

- Getting started: the payment options on the auto-pay step and the tiles on the tour step now open through the guided steps, so the page shows "You are setting up your account" and Back to setting up. Only the options offered on that step open; anything else is not found.

## 0.64.1 — 2026-12-03

Letters mailed through a print-and-mail service read the homes' town, state and ZIP.

- Action needed: After installing, in Community settings (or the setup wizard's first step), type the town, state and ZIP the homes share, e.g. "Anytown, PA 17000", before mailing letters to homes through a print-and-mail service.

### Changed

- Test-system emails: the subject now just starts "[TEST]"; the banner at the top still says who the email was meant for.

### Fixed

- Letters mailed to a home through PostGrid, DocuPost or Click2Mail were refused for every home ("does not read as a US address"): a home's address is only its street. A new setting, "Town, state and ZIP for the homes", in Community settings and the setup wizard is added under the street on letters, envelopes and the mail barcode. Screens still show the street alone; an owner's own mailing address is used as before, and a former owner is still never mailed at the home they left. Only the board changes it; the change is recorded.
- When a home's address still cannot be read, Print and mail now says to add the town line in Community settings (there was no "home's page" to fix it on); for an owner's own address it points to the owner's page.
- A home address kept on one line with its town ("12 Example Ct, Anytown, PA 17000", as some register imports keep it) is now split into street and town for mailing.
- The test server's anonymized copy gives the homes' town line a fictional town and ZIP.

### Maintenance

- Both demo communities set the homes' town line (Exampletown, PA 00000).

## 0.64.0 — 2026-12-02

A board dashboard for occasional visitors, What happened, a new homeowner home, finance words explained, Send statement and Merge duplicate people.

### Added

- Board dashboard for people who sign in now and then: "Welcome back" with when you last signed in, three tiles (Need you, Waiting on someone else, New since your last visit), and a card for each thing that needs you with a deadline, about how long it takes, what it is, why it needs you and one button straight to it. The time total shows only when it is under about two hours; otherwise it says where to start.
- What happened: a board-wide activity page (money, requests, ARC, violations, governance, documents, people) since your last sign-in, last 30 days or all; each person sees only what they may open. Linked from the dashboard.
- Homeowner home: the balance first as an amount ("$0.00: nothing due", a credit, or what is owed and when), at most one thing for you with about how long it takes, five large buttons (See my balance, Ask to change my home (ARC), Read board decisions, Update my phone and email, Get help), then Coming up and Latest news. My account shows How to pay when online payments are off.
- Finance words explained: dotted words on finance pages (and owners' balance pages) show a plain definition on hover, tap or keyboard; every finance page starts with "What this page is for". "Explain finance words" at the bottom turns them off for your login on every device.
- Send statement: the board (or manager) sends one home its statement now, by email, by mail or as each owner chose; mail goes through the print-and-mail service or waits in Paper mail. Each send is recorded on the home's page. Never on one's own home.
- Merge duplicate people: a duplicate with no login and no history merges at once; otherwise one board member proposes and another approves; never one's own record; refused when both have a login; history stays on record; a merge can be undone exactly.

### Changed

- Board members see the new "Welcome back" dashboard; owners see the new home page. Each person can turn finance word explanations off at the bottom of a finance page.
- ARC: "Ask someone outside the community" is removed; earlier outside acknowledgments still show and print.

### Fixed

- Merge duplicate people: a board member can no longer propose, approve or undo a merge of a record that shares their home as an authorized or view-only contact, a tenant or a former co-owner on their account, as the duplicate or the record kept.
- Homeowner home: each home's balance card shows its own due date when one address is part of another ("12 Oak" and "112 Oak").
- A mailed statement printed after the home is sold names the owners as at the send, not the new owners.

## 0.63.0 — 2026-12-02

Safer bank matching and the Ubuntu Pro token handed only to the server agent's own key.

### Changed

- Menus: a page has one place in the menu. Vendors is under Property and vendors only, no longer also a card on the Finance overview.

### Fixed

- Bank matching: the nightly automatic match no longer takes a vendor check for a bank line on the amount alone. A check is matched only to a line that carries its check number (a person can still match it by hand). Before, a transfer between the association's own accounts for the same amount as a check written days later could be booked as that check, leaving the transfer half recorded (found by the 18-month simulation).
- Signed neighbor acknowledgment forms uploaded before this version stay hidden from other neighbors after the US English spelling change.
- Bank matching: the automatic match now takes a vendor payment only for a bank line on the account bills are paid from (the main operating account, never the reserve), and leaves a check recorded without its number for a person to match. Before, such a check or an ACH payment could still be booked against a reserve transfer of the same amount.
- Bank matching: the automatic match now weighs every possible item for a line, not just the three shown on the page, so it no longer picks a payment that also fits another line and no longer misses a check the line names.
- Server: replacing the server agent's key while a Livepatch request is being handed over no longer raises a false "agent key changed" alert; the replacement waits for it, and the worker checks again for about 10 seconds before it reports a difference.
- Server: the folder for the agent's public key is one fixed place in every server script and the worker's setup.
- Stripe sync no longer retries payments it already copied (log noise only; nothing was counted twice).

### Security

- The saved Ubuntu Pro token is handed to the server only for the server agent's own key: the agent now also writes its key on the server where only the background worker can read it, and the worker refuses (nothing handed over, the sysadmins emailed, the audit log and incident timeline told) when the key in the database is a different one. The web server can no longer change that key in the database at all.

### Maintenance

- A homeowner on the Testers list now gets only the mail, texts and notifications addressed to them; what their own clicks send to the board or staff goes to those people's testers or the fallback inbox. Only board and staff testers receive what their clicks cause.
- The sysadmin's Testers page no longer shows the email address or mobile number of someone the board added from People; it shows their name and "added from People by the board", and they can still be removed.

## 0.62.0 — 2026-12-02

ARC affected homes asked at once, and a new printed ARC form.

- Action needed: To see the demo neighbors, reseed the demo data from Server tasks after installing. On a request already in review, save its Affected homes card once to ask homes added before this version.

### Added

- ARC: adding a home on a request's Affected homes card also puts it on the acknowledgement list and asks its owners at once (email, or the printed form when they have no login). The review carries on; nobody is asked twice; removing an affected home stops asking it (an answer it already gave stays on record).

### Changed

- The printed ARC form has a new layout: fields in a two-column table, tick-box options in columns that never split, readable answers, sections kept together across pages, nothing past the margin.
- Neighbors only sign the printed form to show they have been told; there is no "I object" box. An objection is made in the portal or by contacting the board, so a paper or scanned answer records an acknowledgement only, and an objection ticked on an older form is flagged for a person.
- ARC "Ask someone outside the community": the fields sit one above the other with an explanation.

### Fixed

- Neighbors asked on the printed form now count as asked: their deadline and paper reminders run, and once they sign in the acknowledgement is on their My items and dashboard. View as a person shows it too, read-only.
- History lists (a request's History card and its whole history) use the full width: titles no longer wrap word by word and long file names break only when they run out of room.
- A downloaded tool file that went into 0.61.0 by mistake is removed (it never ran on the server).
- A signed paper or scanned ARC form is recorded as "acknowledged on paper", no longer as "no objection", is counted on its own, and the neighbor can still object (or say no objection) in the portal afterwards; a form with an old "I object" tick stays flagged for the committee.
- Changing a request's affected homes is saved, asked and logged together or not at all, and a reviewer who would be recused by adding a home they are part of is refused with nothing changed.
- Removing a home from a request's affected homes withdraws its waiting acknowledgement: no more reminders, and the neighbor no longer sees the plans.

### Maintenance

- A board member can add someone from People as a tester with "Add as tester" on their page; their email and texting number come from their profile (the sysadmin's Testers page still takes a typed address).
- Every home's left and right neighbors are the houses either side on the same road (120 has 118 and 122), in both the Oak Creek and the fresh start demo.
- HSTS is one year (was one day) unless set otherwise.

## 0.61.0 — 2026-12-02

Fewer keys on the web server, clearer menus and phone layout fixes.

- Action needed: After installing, run "Rotate the key-encryption key" once (Keys and connections), then download a fresh recovery kit (System status); check that the virus scanner shows healthy on ClamAV 1.5.5.

### Added

- Anomaly check: one expense split into several reimbursement claims under the approval limit (by the same claimant or paid to the same shop).
- ARC: the board is warned (My items, Setup) when an open request has fewer eligible reviewers than the decisions it needs, for example when the applicant is a reviewer and the other is a neighbour.
- Add a person warns when someone with the same email or name is already recorded, with links to them; "Add anyway" adds a different person of the same name.

### Changed

- Menus: the voting pages are "Votes and surveys" for everyone and "Manage votes and surveys" for the board; a board menu section's heading opens its overview (the "… overview" rows are gone); owners have one "My requests" page with filters for requests, ARC requests and violations, and "More" is "Community"; the owner dashboard shows the top three to-dos with "See all", and open votes and surveys as one row.
- Phone layout from the 0.60.0 walkthrough: dashboard and Finance overview links and Hide/Dismiss are full-size tap targets; Board permissions folds each area on a phone (about 2,700 px instead of 20,000); the roll-out email preview wraps and the Send button comes first; links to pages only the system administrator can open show only to them.
- Vendor requirements stacks as cards on a phone.
- ClamAV 1.5.5 (from 1.4.7).
- The person page's Change name sits with the other page buttons.

### Fixed

- The tenant's "Requests" tour tile is "My requests", like the page.
- The backup sign-in reminder's "Don't remind me" is only on Sign-in and security (the reminder's Fix button opens it), no longer on the dashboard and My items rows.
- System status: an update whose result was not recorded (the 0.60.0 agent's clean-up) shows as a warning with the version now running, not a red "Last update failed"; no double full stop.
- Release notes before an update: an "Action needed" paragraph that runs over several lines is highlighted as one item (only its first line was).
- Space under the Previous/Next pager, so it no longer touches the card below.
- The one-time key re-wrap runs with production settings on the server.
- The split expense-claims check judges each claim by the approvals fixed on it.
- An update that stopped without a result says that whether it finished is not known (page and email alike), instead of "Installed".

### Security

- Known limitation, fixed in 0.63.0: a narrow path by which code inside web could have the worker seal the Ubuntu Pro token to a key of its own.
- The web server holds fewer keys: it can no longer open the key-encryption key or the USPS, bounce mailbox, push and off-site backup secrets, which only the background worker opens. Saving on Keys and connections still works from the browser. The install adds the web server's own key and re-wraps the saved keys by itself. By the board's decision the bank feed (SimpleFIN and Stripe financial accounts) and Ubuntu Pro keys are worker-only too: Refresh and Sync on the bank feed run in the background ("Syncing…", the result within a minute), and Turn on Livepatch shows "Being handed to the server" for a moment.
- The push private key set in the server's .env no longer reaches the web container (worker only, like the other worker-only keys); a test checks every worker-only name.
- My requests: ARC requests waiting for a township permit count as open; an auditor who also owns a home sees only their own requests there.

### Maintenance

- Simulation and CI runs started by hand use the project's build machine only for main; other branches go to GitHub's machines (they may carry changed dependencies).
- The manual Simulation workflow runs on the project's build machine, like the pull-request tests; the LOCAL_RUNNER repository variable set to "off" sends it back to GitHub's runners.
- The simulation crawls its newest snapshot on every run and judges job health on simulated time; the fraud battery's two "raised limit" attempts now check for the waiting proposal (the portal was right) and one setup-mode attempt was added.

## 0.60.1 — 2026-12-02

The update agent records its result again.

- Action needed: Install this release before any later one. If System status says an update is still running after you install it, wait a minute: the next agent run clears it and says which version is running.

### Fixed

- The update agent recorded no result after a successful update (0.60.0 lost one line), so System status stayed on "running" and refused every later install. Each path now records its result, and a status left at "running" by an earlier run is cleared with the version now running.
- Board permissions: closing or reopening an insurance claim and cancelling a capital project now follow a narrowing of their permission, like the other single steps.
- Setup wizard, governing documents: confirming a value that loosens a control is no longer shown as "Saved" while nothing took effect; it stays waiting, with a note to change it on Community settings (where another board member agrees or the board gets notice).
- Rejecting an invoice follows a narrowing of invoice approval; closing, reopening and cancelling also get the waited-days fallback.
- In initial setup mode, a loosening confirmed from the governing-documents step by one board member with a fresh check is saved (recorded as approved alone), as on Community settings.
- Two sessions saving a first sign-in phone at the same moment: the second is treated as a change and needs the fresh check.

### Maintenance

- The security reference now says a first sign-in phone needs no extra check.

## 0.60.0 — 2026-12-02

Board permissions by office, Click2Mail, nominations and voting notices, daily resolution summaries and a dashboard redesign.

- Action needed: After installing, (1) review Board permissions (Settings) if the board wants any action limited to certain offices; every box starts ticked, so nothing changes until the board narrows something; (2) to send letters through Click2Mail, enter its keys on Keys and connections and choose it on Print and mail service.

### Added

- Board permissions: the board may narrow its own actions to offices (never widen them). Saving needs at least two serving board members with two-step sign-in able to act; a change is proposed by one board member and agreed by another, each with a fresh check; if an action waits more than 3 days, or every chosen office is vacant or recused, any board member may act.
- Click2Mail as a third print-and-mail service; the Print and mail service page compares all three side by side.
- Nominations: the nominee is emailed and gets a My items entry to accept or decline; the nominator is told; the board is warned and reminded about unanswered nominations; elections can set a date when nominations close. A nominee who declined or withdrew is no longer held back from the election's timing steps.
- Voting: homes without a login get a printed voting notice; co-owners are warned that one ballot counts for the home and are emailed when the home has voted (never the choice).
- Resolutions: new ones show as unread with Mark as read; one daily summary email lists every decision passed that day (meetings, written consent, board approvals), plus minutes and packets, with a link to each, and catches up after downtime; paper copies for owners without email are on by default; the board sees an "Owners told" line. Board Mode's menu links to Resolutions and policies.
- Seller's notice after a transfer: email and/or post per seller, sent through the mailing service when one is set up, with the statement in the same envelope; the forwarding address is kept, and former owners still owing get monthly statements and collection notices there.
- Mailed letters carry a "Prefer to get these by email?" box with a short link and QR code to the portal's /email page, and name the owner portal's address.
- Announcements on the dashboard, with an optional end date, dismissable per login.
- Owners can correct their own name (a co-owner's name by request; the board with a reason and a fresh check).
- A change you were saving when a passkey or app check was asked is kept and finished after the check; keys and secrets are never kept and must be typed again.
- Anomaly check: a new vendor paid without a W-9 on file.
- The nominee email says acceptance is open until the board opens voting.

### Changed

- Dashboard redesign: counts match the rows shown, setup as a row, Coming up shown once, fixed-width tags, one solid button per list, a Pay button, In the bank grouped by fund, the year's surplus as a two-column sum; Finance overview uses the same numbers.
- Budget page: one view with history, falling back to the ledger.
- Work order PDF: a request for quote before approval, the authorized work order after, printing the quote reference.
- Loosening a control threshold or lengthening the confirm window past the preset goes the same way as lowering the security level; tightening stays immediate.
- Saving a first phone for sign-in codes asks for no extra check; the number is prefilled from your contact details. On the test site, codes go to testers' own numbers.
- Every email names the item, what happened, what to do and links to it.
- Person pickers show names and homes; invitations show the person; Homes and owners has a People tab.
- Keys and connections overview shows status only; System status says "Development site" on the test site; the update message names the version tag.
- Community settings page redesigned; the one-time payment panel opens in place.
- The backup sign-in reminder can be dismissed by homeowners with one method.

### Fixed

- No "405" page after signing in or a fresh check returned to a button's address.
- The reserve-surplus prompt respects the reserve minimum and an empty reserve plan.
- Unstyled buttons on Incidents, recovery codes Print and ARC.

### Security

- Board permissions: a narrowed approval is enforced in every place the decision is taken (voiding an approved invoice, contracts, work-order estimates, declining refunds and reimbursements, change orders, vendor onboarding returns, declines and conflict removals), not only the main approve step.
- Control thresholds: lowering the check-gap limit and setting the round-amount check to 0 (off) now count as loosening; proposing a loosening asks a fresh check, and so does agreeing at High.
- Keeping a seller's forwarding address at Transfer to new owner now asks a fresh passkey or app check, like any other staff change to someone's mailing address; the Confirm is kept through it.

### Maintenance

- Adversarial finance simulation in the regression suite: fraud and control-bypass attempts at the page and database level, each of which must be refused, recorded or flagged.

## 0.59.0 — 2026-12-01

Go-live tools: carried-over collection stages, opening statements and possible double payments.

- Action needed: (1) before go-live, enter each home's collection stage carried over from the previous manager (Collections, or the new columns in the register import); (2) at go-live, preview and send the opening statements from Finance overview.

### Added

- Collection stage carried over from the previous manager: per home on Collections or in the register import, with a citation and the last notice date; letters and the timeline continue from that stage, homes with the attorney get no letters.
- Opening statements: one statement per home at go-live (balance or credit, the next charge, how to pay), emailed to owners who accepted email notice and printed as one Paper mail batch for the rest; a preview first, and a second run sends nothing.
- Possible double payments: in the first 60 days after the books start, months paid twice (through the portal and outside it, or the same amount twice) are listed for the treasurer with Refund and Mark checked; nothing is refunded automatically.

### Changed

- A fresh passkey or authenticator check is asked again only for destructive or security-root steps (keys and server secrets, the recovery kit, restoring a backup, disposals, lowering the security level, granting roles and seats, resetting someone's sign-in), on one clock set by the security level. Votes, autopay, invoice approvals, e-signing, written consents and routine server tasks no longer ask. The full list is on Who can do what.
- A board member or staff changing someone else's email or phone needs a fresh check, and the person is told by email (and text when texts are set up), without the address or number.
- The sellers' notice from Transfer to new owner is an official notice, one message per address.

### Maintenance

- The Board/Owner switch test runs per page (faster on more workers).

## 0.58.0 — 2026-12-01

Transfer to new owner as a guided flow, one house style for every PDF, and a warmer welcome letter.

- Action needed: After installing, (1) read the new default welcome letter (Letters and certificates, now full width); a wording you saved earlier is kept; (2) print one invitation letter and check the address sits in your envelope window (Paper mail settings set the position).

### Added

- Transfer to new owner: a guided flow on the home's page that records the transfer, invites the buyers (email, or a printed letter), sends a buyer who already has a login the welcome letter, and tells the previous owners: access and autopay ending, final balance, a settlement statement PDF and a thank-you; copies to the board and, only when ticked, the closing agent.
- Every PDF on one house style: letterhead, footer with page numbers, 11 pt paragraphs, a closing with the signature, and the address where the envelope window is for every mailed letter.
- The welcome letter's new warm default; the printed invitation is two pages: the letter, then "Getting started with the owner portal" with the sign-up code and how to pay.
- An "Edit the welcome letter" link on Roll-out and a "Review the welcome letter" setup step.

### Changed

- Letters and certificates: the welcome letter and the statement and notice wording are full-width editors.
- Notice dates are written in full; the ARC decision letter names the home instead of "To:".
- The Board / Owner switch lands in the mode you pick on every page, in both directions, including your own matters and other people's (ARC requests, collection cases, homes, requests, violations, payment plans, write-offs); a test switches on every page.
- The collection case page: history and letters laid out in full-width rows.

### Security

- A violation notice is addressed to the owners of record on its date, never later owners; ARC decision letters show the home's address, the applicant's mailing address only to the applicant and the board; the sellers' notice is never mailed to the sold home (a forwarding address is asked for); every envelope-window position Paper mail allows prints correctly; a double-click on Confirm records a transfer once; future-dated and co-owner transfers word the notice correctly; where the closing agent's copy went is recorded without the address.

## 0.57.0 — 2026-12-01

The dashboard as a work hub, payments by check as a setting, a go-live grace period and owner phone sign-in codes.

- Action needed: After installing, (1) on Settings, decide whether to accept payments by check (Automatic, Yes or No) and, if you want one, set the go-live grace period's two dates with the board resolution as citation; (2) owner phone sign-in codes are off until the board turns them on in the setup wizard (People and access), and need a Twilio Verify key on Keys and connections; (3) on the dev site, add testers on Server tasks -> Testers, or test-site mail goes only to the fallback inbox.

### Added

- The dashboard is the guided work hub: the board's next steps, this week and money at a glance; for owners what to do, their home and what is coming up; one count everywhere.
- Payments by check as a setting: when checks are off, check instructions and the tear-off slip leave My account, statements, letters, payment slips and help.
- A go-live grace period: no late fees, interest or new notices on balances that existed on its first day; owners see the date on My account and statements.
- Owner help: "Switching to the portal", with the steps to stop old automatic payments.
- Owner-only phone sign-in codes by text or voice call (Twilio Verify), off by default, with send limits, line checks and a 24-hour wait on new numbers; anyone appointed to a role while using them has none of its powers, and gets no role mail, until they sign in with a passkey or authenticator app.
- On the dev site, every email, text and notification goes only to the tester who caused it, or who created the item, or the fallback inbox; a Testers page for the sysadmin.

### Changed

- Cloudflare plan check reports access rules that let in more than the named people; the test-box key check proves backups can be neither read nor written; host security values not reported for 10 minutes show as stale; the welcome letter is replaced by the default wording in the test-box copy.
- Grace-period notices show the full past-due amount; at a referred ARC appeal every board member who is not recused votes.

### Security

- A passkey or app added from a phone-code session works only after 24 hours, with notices and a cancel link, and lifts a role's powers only once a second board member confirms; changing the sign-in phone or email needs a fresh code; switching phone codes on or off needs a fresh check and tells the board; dependency changes are always tested on GitHub's machines; test-site sign-in mail never goes to the tester who caused it.

### Maintenance

- Tests run in parallel; CI's test job runs on the project's build machine for this repository's own branches, with LOCAL_RUNNER=off to send it back to GitHub.
- The weekly full check is computed by GitHub every Sunday and reviewed by a scheduled session.

## 0.56.0 — 2026-12-01

ARC decisions by two matching votes, Send back for changes, a formal welcome letter and the Cloudflare edge plan.

- Action needed: After installing, note that (1) ARC requests now need 2 matching committee votes, and appeals 2 board members not involved: check the two new rules (ARC approvals required, appeal approvals required) in Community settings; (2) record each board office's duties from the Bylaws (setup wizard, Governance step) if you want them shown on Who can do what; (3) read and, if you like, reword the welcome letter (Letters and certificates).

### Added

- ARC: a request is decided when 2 committee members who are not recused vote the same way; appeals by 2 board members who took no part; too few eligible goes to the board agenda.
- ARC: Send back for changes, with comments; the owner revises the same request and sends it again; the review clock restarts by default; withdrawn if not sent again in 90 days.
- A formal welcome letter written in the portal: the body of every printed invitation, on the owner's Welcome page after sign-up, and optionally emailed to a new owner after a sale. Invitation emails stay impersonal: they point to the Welcome page.
- Who can do what lists each board office's duties from the Bylaws; powers stay equal.
- View as a person (test systems only) shows the person's own requests.
- Cloudflare edge plan and deploy tool: dry run, apply, check, apex and www, and a DNS cutover with a rollback file.

### Changed

- Faster pages: fewer database queries per page, with lower query budgets in the tests.

### Fixed

- The role map is one page, Who can do what; one Kernel live patching row on Host security, which now waits for the server's next report instead of flashing a warning; the Board / Owner switch stays in the phone's slide-out menu; Keys and connections and Incidents in a sysadmin's menu.

### Maintenance

- The required check (ci-result) now runs on a draft and fails there; a skipped required check counted as passed, which let this release's first merge go through without its tests running.
- A full check weekly; between them, a release that changes security or money code gets a security review.
- A made-up tunnel ID in a test changed to one the privacy check does not mistake for private data.

## 0.55.0 — 2026-11-30

One source for the association's money, several bank connections, financial controls, investments, write-offs, vendor tax forms, print-and-mail services and owner roll-out.

- Action needed: After installing, (1) check that next month's monthly assessment is the amount you expect (the current amount is carried over as the first entry of the new schedule); (2) an existing SimpleFIN login becomes the first named bank connection on Keys and connections, nothing to re-enter; (3) if the Declaration caps yearly increases, set the cap with its citation (Community settings, Budget preparation), and set the amount above which checks need two signatures (Books and close).

### Added

- One money source: every page that says how much money the association has reads the books (or, before the books start, the typed figures, labelled so), investments included; bank statements are reconciled per bank account in the books.
- Several bank connections at once, and Stripe financial accounts as a read-only feed.
- The monthly assessment follows the adopted budget from its first month, effective-dated, cancellable before it starts; Upcoming charges show special assessment and payment plan installments.
- Invoice approval checks the budget line, the contract total and the work order's approved estimate; a file is required; missing invoices and contract totals are My items.
- Financial controls: bank signers register by resolution, two signatures on checks above a set amount, the Declaration's cap on yearly assessment increases (above it only with the owners' vote, for adoption, typed changes and restatements alike), and a duties view of who can do what.
- Investments (CDs, Treasuries, money market): holdings by fund, two-person reserve purchases, books postings and maturity reminders.
- Bad-debt write-offs with recovery; what the association owes by age.
- Capital contribution on a sale, kept with the transfer; the seller's credit links to their refund.
- Collections: the policy's timeline per home; a returned check as one action.
- Vendor tax forms: W-9 with TIN kind and last four digits, missing-W-9 warnings, 1099 list and filing file, January checklist.
- Finance extras: insurance claim proceeds in the books, loans between funds, petty cash, payment slips, reserve study import, Form 1120-H comparison.
- Paper statements by post, and owner statements for any period or year.
- Roll-out: invite owners in batches with a daily cap, reminders, and optional printed letters with a one-time code (off by default).
- Masked copy of production for the test box; the test box keeps its own keys and only the SimpleFIN demo bridge.
- Print and mail: PostGrid or DocuPost can print and post letters for you (off by default; the board compares and chooses). Mailing costs go into the books; a collection notice's mailing cost goes on the owner's account only where the collection policy allows it; PostGrid's monthly bill is compared with the estimates, and a lower bill prepares an adjusting journal entry for approval.
- Collection notices: a copy is also emailed to owners who accepted email notice; the mailed letter stays the official notice.
- Chart of accounts: merge one account into another, and add the standard expense headings.
- Work orders: Send Work Order to Vendor, a PDF by email, with every send kept.
- Board agenda: schedule a board meeting with the ticked items in one step.
- View as a person: on a test system, the board and manager see one person's side of the portal, read-only. Preview as owner on production is unchanged.
- Elections: nominate named owners with their home, one row per co-owner.
- New mailing: Preview makes a PDF of the letters to check before printing.

### Changed

- Finance usability: one "Post all late fees" button at month close, unticked deposits with a running total, "Charge 2026-0142" names, plain interest wording, a balance column on the home account, what the amount due is made of on My account.
- System status: a compact strip of provider test results.
- Reconcile a bank statement opens the books' reconciliation for each bank account (the one the month close uses); the older single-total reconciliation page is gone.
- Finance overview: one band per section with equal figure rows; In the bank shows every bank account, newest figure first.
- Menus and pages: My account under My home; BM and ARC tags beside owners on Homes and owners; month and time boxes look like the other fields; a lighter keyboard focus ring; a slim Board / Owner switch; Preview as owner says where the owner's payment panel would be; spacing on Settings.
- Setup mode on a test system: written consents count only board members who have logins.
- The auditor can read Reconcile (read-only).

### Fixed

- "Who can do what" is one name for staff and owners; nobody is offered a link to Keys and connections unless they can open it; each waiting count says what it counts; the chart of accounts folds by type on a phone with Add an account at the top.
- The assessment cap is measured over a rolling year, so several smaller increases can't add up past it; a mid-year restated budget over the cap goes ahead only with the owners' approving vote.
- A returned-check email states the balance of the account the payment was on (not a later owner's).
- The budget's cap check uses the amount adoption actually schedules.
- The collection timeline never counts a seller's letters against the buyer.
- Correcting a PostGrid monthly true-up needs its invoice or journal entry withdrawn first; the month can then be entered again.
- A reversed investment rollover can be rolled over again; a write-off recovery can't be dated before the write-off.

### Security

- A sign-up from a printed letter tells the whole board and is recorded with who printed the letter.
- The test box refuses live mail-service keys and sends nothing through DocuPost; its backup-bucket key must not reach production's backups.
- A work order sent to a typed address records a protected fingerprint of that address.
- The printed-letter sign-up page answers the same way whether or not an address already has a login.

### Maintenance

- A pack for an outside penetration tester.
- The masked-copy tests use made-up phone numbers only.
- The full check's unit lanes have no tight time limit any more (one 4-hour limit for a stuck job).

## 0.54.0 — 2026-11-30

An editable chart of accounts, adjusting entries, charge-backs and a board menu by section.

- Action needed: After installing, (1) open Finance → Accounting → Chart of accounts and give any account listed under "Needs a number" its number (for example Insurance 5400, Administration 5300); (2) the board's menu is now grouped by section, each with an overview page; rare tasks (President's letter, Paper mail, Signatures, Renewals) are on the overview pages.

### Added

- Chart of accounts: one editable chart, accounts nested under parents, no two accounts with the same number; renumber, rename or retire with history following. General ledger page with filters, running balances and CSV. Next year's budget can start from an imported (historic) budget.
- Adjusting journal entries: one person enters a balanced entry with a reason, another board member approves; corrections are reversing entries.
- Charge-backs: charge a cost to one owner's account, citing the rule; a second board member approves; the owner is emailed with the citation and how to dispute it.
- Finance overview in plain words: In the bank, What owners owe us, What we owe, How the year is going.
- Board menu by section (Association; Publish and decide; Property and vendors; Finance; Admin), each with an overview page; the phone's bottom bar depends on the role.
- Owners: one "Budget and money" page; Help is the one place for guidance, with a guided Getting started for new users.
- Reversing an owner's charge: the manager proposes, a board member approves; the manager may still correct their own entry the same day.
- Anomaly checks add up credits and invoices split under a threshold.

### Changed

- Pages make about 30% fewer database queries. Long phone pages fold or page (anomaly checks, People, My items, interest, reserves, role map).
- Sysadmins see no links to community pages they can't open; server tasks name the task when asking you to confirm it's you; "Site settings", "ARC review queue", "Votes and results" (staff non-voters).
- Wording: keys are entered on Keys and connections; pages use their current names.

### Fixed

- Negative Stripe payouts (Stripe taking money from the bank) are matched to the bank withdrawal; no more daily false alert.
- Refused server tasks no longer keep sealed input or block the agent's key rotation; kits without key ids are flagged; public agenda items can't go on an executive session; imported budgets keep reserve lines apart; paying ahead counts bank payments still processing; the owners' fund figures don't jump at the first close.

### Maintenance

- Fraud and control simulation and seven new simulation scenarios (weekly).
- CI prints the failing tests at the end of the log and on the run summary.

## 0.53.0 — 2026-11-30

Bank balances per account, historic budgets, ACH payment status and setup-mode safeguards.

- Action needed: After installing, (1) fill in "Where owners mail checks" in Community setup, Community details, so statements print the address; (2) after a historic import, look at Budgets, Historic budgets and at Finance insights for each year. Recovery kits made from now on state their key ids; older kits still open.

### Added

- Finance overview: a tile per bank account with the bank's balance (feed or last statement), the books' balance today and any difference to reconcile, plus a total per fund.
- Budgets: imported years show as read-only historic budgets; Finance insights has a year selector, the operating result shows its working, and income and spending are grouped by fund.
- Owners: a year selector on Where our money stands and Budget and reserves; the Budget page shows actual so far against the budget for each line.
- Budget lines: choose Type, then one Category from the matching list; a restatement can add lines.
- People: each person's homes and roles, with roles other than homeowner highlighted.
- Bank categories can be edited from their page.
- Bank (ACH) payments: My account shows a payment still processing and warns before paying twice; the payer is emailed if a bank payment fails or is returned; processing payments are checked every 15 minutes.
- Requests: the board and manager have one Requests entry with tabs for questions and records requests; the owner menu is regrouped.
- The phone header shows the community's short name beside the logo.

### Changed

- Owners see online payments as "Online payment (credit card)" and receipts as "OP-00012" instead of Stripe's codes; the board's pages keep the Stripe reference.
- My account on a phone: clear sections, aligned balance and rows, card surcharge shown separately.
- Community settings: on/off settings are a drop-down, never typed.
- Agenda items for open meetings are offered board meetings only, with a clearer message when none is upcoming.
- "Kind" is "Type" on the budget pages and report; "Community info" is "About the community".

### Fixed

- Books details can no longer change once an invoice approval is recorded; server-task notices to the board are urgent; an owner who hides their name in the directory is hidden at once.
- The base image is pinned by digest. Phone fixes: review photos fit the screen, long codes wrap, dashboard links are larger, decisions waiting show first on the board dashboard.

### Security

- Initial setup mode is read directly everywhere; server tasks done alone need a fresh second factor and are recorded as approved alone; one-time checkout refuses real money in setup mode.
- A recovery kit restores only on a new server, is handed to the database without appearing in the process list, and the server agent's key is replaced after each use.
- Paying ahead is limited to what is due or a year less any credit.

## 0.52.0 — 2026-11-30

Make a Payment with pay-ahead, starting the books where the history ends, Back up now, and fixes to pages that failed on 0.51.0.

- Action needed: After installing, (1) if a historic import, a signature, a refund, a month close or a reimbursement gave an error page on 0.51.0, do it again now; nothing was saved then. (2) Import the history, then Finance → Historic data → "Start the books where the history ends" (a second board member confirms; alone in setup mode). (3) In the Stripe Dashboard, turn on Cards and ACH Direct Debit, and leave Stripe's own email receipts off (the portal sends its own). (4) Download a new recovery kit if you saved the off-site read-only key.

### Added

- My account: a Make a Payment section with three buttons (one-time payment, monthly auto-pay, annual auto-pay). Pay up to a year of assessments ahead; the extra is credit for future charges. The automatic-payment status shows on the account with the exact next amount (surcharge shown).
- "Start the books where the history ends": the books start the day after the last imported month, with the imported closing balances (two board members; alone in setup mode).
- Budget page without sideways scrolling (months, quarters on narrower screens, cards on phones); seasonal lines show what is left to place and can spread the rest over the empty months.
- Reserve plan: archive, restore and remove components; year-end steps say when they are proposed.
- Back up now (sysadmin, fresh check, BACKUP typed); the backup schedule form laid out properly, with community and server times.

### Changed

- New installs post other owner charges to 4910 (an existing choice is kept).
- PDFs: the logo sharp, beside the association's name on one line.
- The AI model can be changed without re-entering the AI key.
- Menu: the account block is just My profile and Sign out; one purple line in Board Mode; Help page spacing; the email logo without a white frame; System status lists only key changes still waiting.

### Fixed

- Saving an import, signing, refunds, month close and reopen, reimbursements, deposit batches, bank import reversals, e-signature, document disposal and publishing the President's letter gave an error page on the live server: they locked permanent (append-only) records in a way the portal's database login may not. They now use a lock that needs no change rights; a guard test and a test run as the live login keep it that way.
- Continue to Stripe and Pay now did nothing: the browser's security policy blocked the redirect to Stripe. The portal now opens Stripe's page by an ordinary link; the policy is unchanged.
- Sysadmin activity no longer fails on records with an "items" detail.
- New mailing: Preview lands on the preview and says when it was made; buttons in one row.
- A signing link that isn't yours says so and lists your own waiting signatures.
- "Where our money stands" no longer shows how many homes are paid up (the board's page keeps it).

### Security

- Signing asks for your passkey or authenticator app before showing the document.

### Maintenance

- Project standard 1.5.3. Simulations never gate a release. Test shards get 45 minutes.
- The portal manual (docs/manual): sysadmin setup and every feature.

## 0.51.0 — 2026-11-29

Accrual reporting, historic credits and reversals, vendor reviews and a short name for the portal.

- Action needed: After installing, check Finance → Statements → Reporting basis shows accrual for this fiscal year; mark reserve-fund invoices as "Reserve fund" when entering them (the form hints when a reserve category is used). If you use vendor reviews, turn them on in the setup wizard.

### Added

- Accrual is the official reporting basis: approved invoices are owed to vendors (accounts payable per fund) until paid; prepaid costs (an invoice covering months) are spread over them; every statement shows its basis and modified cash stays as a labelled supplementary view; the basis for a fiscal year changes only from the next year, by two board members. Voiding an approved, unpaid invoice: one board member, never their own matter, the board told.
- Historic import: credits and reversals as negative amounts on their own income or expense category, listed on the preview; the Historic data card on the Finance overview.
- Vendor reviews: residents review businesses they've used, with up to 4 photos (location removed, resized); the board approves before anything shows; duplicate businesses merge; a disclaimer that reviews are residents' own opinions.
- A short name for the portal (Community details), used in the menu, tab titles and email subjects.

### Changed

- Dashboard: one even inset and gap in each zone, one heading, equal Latest news and Coming up.

### Fixed

- Keys and connections: Livepatch shows as set up when the server has it on; the Django secret key row no longer says Missing; a failed test email says why.

### Maintenance

- The gate checks migrations with the test settings and runs as CI does; the secrets scanner's allowance holds three exact published values only.
- Released without a full check, by recorded waiver; the full check follows now, with its fixes in 0.51.1.

## 0.50.0 — 2026-11-29

Historic import format 2, recovery kits that reach the off-site backups, a quarterly disaster recovery test and a release notes review before installing.

- Action needed: After installing, wait for the next nightly backup before the first disaster recovery test (it needs a backup made by this version); to keep a recovery kit that can reach the off-site backups, save the read-only key on Keys and connections → Off-site backups: read-only key, then download a new recovery kit.

### Added

- Historic data import, format version 2: the package states its basis (accrual); a reconciling file explains each month's difference between the books and the bank (each row the month's change; the opening is the previous month's bank balance; the first month is not checked); the board can note a remaining difference (for example rounding) without changing a figure; the summary reads "N months differ before explanations, M after, K noted". Every imported month carries its basis, and insights never mix bases silently.
- Recovery kit: carries a read-only key to the off-site backups (tested: it must not be able to write or delete), so a new server can restore from the kit alone.
- Quarterly disaster recovery test: on the first Sunday of January, April, July and October the server restores the newest off-site backup into a throwaway copy, checks row counts, files and the append-only protections, times it against the 2-hour target and removes the copy; a failure is urgent. A sysadmin can also start one from Server tasks.
- Review the release notes before installing: Install now and Install tonight open a page with the notes of every version being installed and an "Action needed" box; tick to confirm. (Shown from the next update after this one.)

### Changed

- Signatures record who they were given as: ARC acknowledgements show the neighbour and the street line of the home ("Owner of 12 Example Lane"; one acknowledgement per home); e-signatures, written consents and payment-plan agreements show the office or capacity.
- Phone: the top bar is the menu icon, the logo and the Homeowner/Board chip; Help and search are in the menu; your name and account buttons are at the bottom of the menu.

### Fixed

- Off-site backup clean-up skips backups still inside Cloudflare R2's bucket lock instead of failing (R2 answers "ObjectLockedByBucketPolicy").

### Maintenance

- Builder gate: every change passes the cross-cutting checks, a secrets scan and the tests as CI runs them before it is merged.
- Released without a full check, by recorded waiver; 0.51.0 follows, then one full check.

## 0.49.0 — 2026-11-29

Decisions waiting for you, the board digest, a more helpful dashboard, an AI-drafted President's Letter and server set-up from the browser.

- Action needed: After installing, download a recovery kit from Server tasks and keep it, with its passphrase as a separate item, in your password manager. Off-site backup settings already on the server keep working; entering them on Keys and connections → Off-site backups is optional (download a new kit afterwards).

### Added

- Decisions waiting for you: every decision waiting on a board member on one page, grouped by kind; one passkey or app check for a batch; sign-in resets with their own button; your own matters shown as Recused. The dashboard, My items and the Homeowner/Board switch all count the same list.
- Board digest: each board or staff member chooses board email now, daily or weekly; urgent mail (security, keys, incidents, anything due within 2 days) still arrives at once.
- A more helpful dashboard: "This week" (the five things that need you, each with why, when and one Start button), since your last visit, coming up, the money line; owners see what they owe and what needs them first.
- President's Letter: an AI draft from the period's figures for the board to edit and approve (on Decisions waiting for you), published to owners in What's happening.
- Stripe: first keys and switching live payments on by one sysadmin, the board told; changing existing keys emails every board member at once and goes live when another board member confirms in person; moving to another Stripe account still needs two board members and 72 hours.
- Server set-up from the browser: off-site backups, Cloudflare R2 file store, push keys, text messages and the server's own secrets (Django key, database passwords, the master encryption key) as Server tasks; a recovery kit to keep in your password manager; the Repair page names no commands.

### Maintenance

- A board-effort pass counts the clicks for six common board tasks.
- Released without a full check, by recorded waiver; one full check follows 0.50.0.

## 0.48.0 — 2026-11-29

Board agenda, budgets, banking, security levels, document-reading setup, e-signatures and Board Mode.

### Added

- Board agenda: items arrive by themselves (budgets, reserve changes, contracts, collections at final notice, owner topic requests and 14 yearly governance topics); "Send for board approval" decides without a meeting by default (unanimous unless the Bylaws allow a majority), moving to the next meeting if it lapses; "Decisions waiting for you" takes one passkey or app check for a whole batch, including invoices, disbursements, reimbursements, payment plans, vendor activations and capital projects. Private (executive-session) items show owners one unchanging line; agendas, minutes and resolutions are published as PDFs and a searchable archive. Owners can request a meeting topic.
- Budgets: expense lines in accounting setup, monthly amounts with a total line, one tile per year, Balance to Zero (a budget must balance to be adopted), adoption of exactly the figures the board approved, restatement by resolution. Reserve: a board-adopted minimum without components; year end as three resolutions (new minimum, sweep to reserve above an operating cash floor, owner credits proposed when the reserve is more than 10% over the minimum and nothing planned would take it below).
- Banking: SimpleFIN replaces Teller; statement import from CSV, Excel, OFX/QFX and PDF (read by Gemini) with a preview, per-month totals, duplicate and wrong-month checks, reversal of a whole import, and upload on the Reconcile page; Find the difference; deposit suggestions; opening balances locked once transactions exist.
- Audit export for any period, unusual-payment detection, PDF versions of every report, owner balances shown as amounts.
- Security level High / Medium (default) / Low with a configurable confirmation time, delayed-with-notice changes, and an "always two people" list; initial setup mode (one person can approve while setting up; no real money moves).
- The setup wizard reads the governing documents and proposes settings with their source and quote for the board to confirm.
- Board-shortened account recovery (two board members, identity checked).
- Email method chosen explicitly (SMTP or SMTP2Go API); phone numbers checked and formatted; backups on a schedule with retention floors; provider health tests; incidents; records retention with "keep everything forever".
- E-signatures (DocuSign-style) with a sealed PDF and a verification page.
- Board Mode and Homeowner Mode, a role map ("who can do what"), committee surveys, branded HTML email with the leaf logo, the community time zone used everywhere, ARC conditional approval pending a township permit, neighbour acknowledgement deadlines and reminders, documents attached to votes, activity history pages, Server tasks easier to find, and no server commands on any page or email.

### Fixed

- Voided bank lines kept out of matching and exports, SimpleFIN dates near midnight, invoice-number matching, statement files read only after a clean scan, cached icons, SimpleFIN pinned to the connection, existing installs keep their approval thresholds on upgrade.

### Maintenance

- Project standard 1.3.0: Dependabot updates merge only after the portal's own checks have passed on that exact commit (the old auto-merge could merge before checks finished where branch protection lagged).
- Project standard 1.4.0: `run.py full-check-due [--maintenance]` says whether a release needs a full check first, from the portal's own rule; dependency-only maintenance releases skip the weekly and every-5-releases triggers.

## 0.47.2 — 2026-11-29

A fix to Re-apply host security's outbound firewall step.

### Fixed

- Re-apply host security no longer stops at the outbound firewall step ("unexpected bridge name"): a Docker network without a custom bridge name is read correctly.
- Phone: the Menu button keeps its width beside a long association name.

## 0.47.1 — 2026-11-29

Filing deadlines link to official forms, and a fix to Re-apply host security's file-integrity step.

### Added

- Tax worksheet → Filing deadlines: each filing links to its official form, instructions and where to file (IRS, IRIS, PA Department of State) and to the figures on the page.

### Fixed

- Re-apply host security no longer stops at the file-integrity (AIDE) step: its two helper scripts are written from a temporary file instead of `/dev/stdin`, which a server task can't open.
- Finance overview cards no longer say "Shortcut: also in the menu under …".
- Form buttons keep their normal height: in two-column forms the buttons sit on their own row instead of stretching beside a tall field (e.g. "Levy for the board").

## 0.47.0 — 2026-11-28

An 18-month simulation of the portal on fictional data.

### Security

- Adding the starter compliance items, event RSVPs and volunteer sign-ups are now recorded in the audit log (counts and ids only, no names).

### Maintenance

- An 18-month simulation: `python3 regression/run.py --stage simulation` (or the manual "Simulation" workflow on GitHub) runs the portal through 18 months in about an hour on fictional data, with a moving clock, every scheduled job, fake Stripe, bank, mail and scanner, and the day-by-day checks: books balance, accounts match their ledgers, records stay append-only, months and the year close, statements and reminders go out. Snapshots at months 6, 12 and 18 can be crawled. Never part of a normal run.
- The simulation cannot reach the network (any outside call fails the run), refuses to drop any database but its own, limits months to 1-24 and watches every append-only table; live mail and the bounce mailbox try each checked public address in turn; a non-ASCII digit in a port or id field gives a form error, not a server error; the CI and simulation workflows pin the same Postgres image as the server; on a phone, System status tiles wrap instead of widening the page.

## 0.46.0 — 2026-11-28

Progress strips on every workflow item, menus and dashboards that fit, and an outbound firewall.

### Added

- Progress on every workflow item: a stage strip at the top of ARC requests, owner and records requests, violations, collection cases, resale certificates, work orders, invoices, contracts, reimbursements, disbursements, votes, elections, payment plans, special assessments, insurance claims, capital projects, key changes, account recovery, sign-in resets and vendor onboarding: stages done, the current one, what is next and by when; "Step 3 of 5" on phones. Driven by each workflow's own definition.
- A menu and dashboard that fit: board and staff menu sections start closed with their counts (the current page's section open); a per-role phone tab bar; the board dashboard summarises My items instead of repeating it; My items folds by group with an Overdue filter; Interest, Collections, ledgers and month/year close are paged or folded on long pages; "My ARC requests".

### Security

- Outbound firewall: the portal's containers may reach only HTTPS, the mail relay and bounce-mailbox ports (and the tunnel), never private or internal addresses; applied by the install and by Re-apply host security, with a health check on System status.
- The firewall's rules are saved and loaded at boot before Docker starts, and new networks (first start, full restart, restore drill) are filtered before their containers start; live mail sending and bounce polling connect only to the public address they checked; mail port 25 is refused with a clear message (use 587, 465 or 2525); a home's ledger opens on its newest entries; a stage passed on a side branch shows "Earlier", not as still ahead.

## 0.45.0 — 2026-11-28

Homes picked by address, demo mode, and restore from a backup.

### Added

- Homes by address: every "pick a home" field (Home neighbors, ARC affected homes, violations, ownerships, resale, payment rows, documents, paper mail, proxies) takes a street address with one type-ahead; lot numbers still work but are never needed. Homes and their owners are public within the community.
- Demo mode: on the demo POC a board member or sysadmin can view the portal as any demo persona and switch back; every rule still applies, real logins are never targets, and switches are audited.
- Restore from a backup: pick a backup point, confirm with a fresh passkey or authenticator and type RESTORE; a safety backup is taken first and put back on any failure; the board is emailed. Every server task emails its result. Reseeding no longer fails with "out of shared memory", failed tasks show the real error, and a new Blank dataset gives an empty portal.

### Security

- In demo mode every operations, server and keys page is refused by default, sysadmin-only actions are refused and the fresh second-factor check refuses while switched; personas never touch real people or approve the real user's own proposals; a restore keeps who asked for it; mail-server tests connect only to the address that was checked; a bigger tap target on Records retention; searching a single-digit lot number works.

### Maintenance

- Full checks are due weekly, every 5 releases, before material security or accounting changes and before major releases.

## 0.44.0 — 2026-11-28

Third-party keys entered in the browser on Keys and connections, and a one-command install.

### Added

- Keys and connections: third-party keys are set up in the browser on System status → Keys and connections instead of on the server: email (SMTP2Go or an SMTP server), Stripe, the bank feed (Teller), USPS, the bounce mailbox, the AI key and the vendor documents key. Keys are tested before they are saved, stored encrypted, never shown again (only the last four characters), audited and emailed to the board. System administrators only, with a fresh passkey or authenticator check each time. Stripe and bank keys need a second board member's approval, and the Stripe account is locked: moving it needs two board members and 72 hours. Changes apply without a restart; the server scripts remain as a fallback. "Settings → Features (board)" replaces the wrong "Admin → Features" in the help and scripts.
- One-command install: a fresh server is installed with one command that asks only for the Cloudflare tunnel token (and, optionally, the first officer's name and email for their sign-in link). It generates every server secret, hardens the host, starts the portal, checks it and is safe to run again.

### Fixed

- Expense claims are board and committee work: owners no longer claim, and "Claim an expense" and "My reimbursements" are no longer on My account; switching a feature off now says it is hidden from the menu.

### Security

- Email and AI key changes also need a second board member, and every warning about a key change goes out through the settings in force before it; a changed mail server needs its password typed again and only public mail servers are accepted; removing keys needs the same approval; a waiting key change can be refused or cancelled until it takes effect; the vendor documents key can't be removed while vendor files need it; a seller's payment plan no longer stops the buyer's late fees or interest; SMTP2Go delivery records are kept when one message in a batch fails.

## 0.43.0 — 2026-11-27

Email through SMTP2Go with delivery reports, server fixes, a shorter menu and setup wizard polish.

### Added

- Email through SMTP2Go: send through SMTP2Go's API (or keep plain SMTP); every 5 minutes the portal reads SMTP2Go's delivery reports, so bounces, spam complaints and unsubscribes mark the address without a bounce mailbox. ARC decisions now email the applicant, and the board sees Delivered / Bounced / Pending on each decision. System status has an Email card. `set-smtp2go.sh` sets it up; every set-up script now changes only its own lines in `.env` and puts back only those if its check fails.

### Changed

- Server: `docker compose` on the server always uses both compose files, cloudflared stays on its own network (updates repair it), a Tunnel network health check, and Restart on System status (system administrator, fresh sign-in check, audited). A minor release now needs the regression and walkthrough logs to be no more than one release behind.
- A shorter menu: "My violations" replaces "Notices about my home"; records requests are part of My requests; My reimbursements moved off My home to Finance overview, committee pages and My account.
- Setup wizard and screens: percentages entered and shown with %, including the card surcharge; example text in every wizard box instead of "DEMO - Replace"; common areas can be taken out of use and the step saves with none; Getting started spacing; the "+ File in a folder" box lines up; bigger checkboxes on phones; board dashboards show their work before Getting started; one bank status on the Finance overview; clearer names.

### Security

- Forged bounce reports can no longer mark another owner's address; an approved expense claim can't be paid through the general invoice Pay button; a special assessment needs a vote that passed on it; collection costs and payment plans stay with the seller after a sale; special-assessment late fees respect a kept payment plan; buyers don't see the seller's instalments; nobody removes their own vendor conflict link; a seller on the board takes no step on their former account's refunds; stricter database-role and help-link checks; the receipt page error.

### Maintenance

- Project standard 1.2.2: secret scan by pinned image with its allowlist read from main; findings with a clear fix go in the next release without asking.

## 0.42.0 — 2026-11-27

The Finance overview, and the project standard's release process.

### Added

- Finance overview: the first page of Finance, one card per part of the money side (money in, money out, books, planning, year end and tax), each with its status, its own waiting count and a link, and the funds' cash at the last closed month on top. It replaces "More finance"; every hub tile now shows its own count, so the menu bubble always matches what the page shows.

### Fixed

- Board cues on board panels of Community pages (one Board actions panel on a meeting); My items split into Board work and Your home; the dashboard says when it shows part of the board queue; tab strips wrap on phones; Sysadmin activity, Reserve plan, Home neighbors and Owner accounts are shorter and clearer; breadcrumbs back from hub pages; no more duplicate settings tiles or sign-up filters; buttons no longer sit on the tiles below them.

### Maintenance

- Project standard 1.1.0: one required CI check (ci-result), releases tagged and published from a merged version bump, the server installs the latest release tag, weekly Dependabot with auto-merge of small updates, weekly CodeQL, a privacy guard, and the standard regression commands. The project's instructions for Claude are split into short topic files.

## 0.41.0 — 2026-11-27

Security fixes from the full check.

### Fixed

- A co-owner removed from a deed no longer sees checks written after they left.
- Rebuilding payment matching after "Move to account" now gives the same balances.

### Security

- A board member who sold their home, or a co-owner removed from a deed, can no longer post, move, reverse or refund money on the account they were on.
- Architectural review recusal now covers tenants and contacts of the neighbouring homes a request affects, and whoever owned them at the time.
- A candidate cannot open, extend or close their own election.
- Account recovery: "still waiting" emails at most once a day; statement and digest emails cannot be switched off during the lock afterwards.
- Online payments accept only a restricted Stripe key (rk_...): if the POC uses a full key, run set-stripe-key.sh again with a restricted one.
- The server refuses a database role with superuser rights; text messages refuse redirects; the sign-in picture is malware-scanned; the USPS password reaches only the worker; key scripts remove their .env backup copies.

## 0.40.0 — 2026-11-27

The portal becomes the association's books.

### Added

- Books and automatic close: operating and reserve funds across the association's bank accounts, bank lines coded by rules (interest, fees, insurance, transfers...), and months that close themselves when everything balances; anything that does not becomes an exception for the treasurer on My items. Closed months are locked; reopening takes two board members. The year closes itself too, with financial statements, the annual accounting figure, a Form 1120-H worksheet, 1099 files (no tax ID numbers stored), PA filing deadlines and a signed year-end package with a treasurer handover sheet. Optional QuickBooks Online export.
- Special assessments, payment plans with schedules, expense reimbursements, vendor check printing and next year's budget pre-filled from this year.
- Optional features, all off until the board switches them on: interest on overdue balances, a 12-month cash-flow forecast, liens and legal steps in collections, capital projects, an owners' operating-vs-reserve and budget-vs-actual summary, insurance claims.
- Vendor onboarding: a single-use link where a vendor fills in their details, W-9 and insurance certificate (encrypted in the portal; key set on the server with set-vendor-key.sh), reviewed by two board members before any invoice can be paid.

## 0.39.0 — 2026-11-27

Renewals, records retention, monitoring of background jobs and payments, and owner help.

### Added

- Renewals: the association's insurance policies, vendors' insurance certificates and contracts' renewal and cancellation-notice deadlines, with My items and one board email per reminder; the board decides contract renewals. The resale certificate reads the current liability policy.
- Records retention: keeping periods by document category, records past their period listed for the board, removed only when two board members agree and never under a legal hold; the record of what was disposed of stays. Each document shows who opened or downloaded it. Plain-text versions can be compared side by side.
- Monitoring: System status now warns about failed or stuck background jobs, payment processing failures (and the board gets a to-do when an automatic payment fails), and the server's disk and database growth with a "disk full in N days" estimate; an incident timeline lists what happened. Optional: bounced emails read from a bounce mailbox (set up with `set-bounce-mailbox.sh`); a bounced official notice asks the board to send a paper copy.
- Owner help: a getting-started checklist that follows what each owner has actually done, a welcome page after first sign-in, "How it works" pages for paying, architectural review, violations, voting and requests that show your current rules, help in portal search, and "Ask the board" on every page.

## 0.38.0 — 2026-11-27

A demo community with records in every state.

### Fixed

- An owner with more than four to-dos saw a "See all in My items" link on a phone that led to a refused page; owners now see all their to-dos on the dashboard.

### Maintenance

- The demo community now has records in every state of every section, with something waiting at each next step, and a test login for every role (including a board member with their own matters and a recused ARC reviewer). docs/demo-test-guide.md says what is seeded, where to find it and what to try, including what should be refused. Reseed from Settings → Demo data to get it on the POC.

## 0.37.0 — 2026-11-27

Secret ballots sealed until they are mixed.

### Added

- Secret ballots are sealed while they wait to be mixed. A secret vote's, election's or anonymous survey's choice is encrypted, padded to one size, before it is stored, and opened only when it is shuffled into the results. Someone with the database, a backup or the server's logs, but not the server's secret key, can no longer link a home to how it voted. Votes still count once per home and none is lost on an error.
- The server's secret key now also protects open secret ballots: keep `.env` apart from backups, and rotate the key only with the old one listed in `DJANGO_SECRET_KEY_FALLBACKS` until open secret votes close (runbook).

## 0.36.0 — 2026-11-27

Surplus distributions that follow the Declaration.

### Added

- Surplus distributions follow the Declaration. A surplus is split in proportion to the assessments paid in its fiscal year (or equally per home, as a setting) and posted as statement credits that pay the next assessments until used up.
- The credit stays with the home by default: what a seller paid towards goes to the home's account, so the buyer receives it. A setting makes it follow the owner who paid instead (a seller's share then waits on their old account to be refunded).
- Paying a surplus by check is off unless the board switches it on.
- Community setup has a new "Surplus and refunds" step with these choices and what the law says.

## 0.35.0 — 2026-11-27

Refund checks to the right people, and payments to board members processed by another board member.

### Added

- Refund checks are made out to the right people: today's owners while the home is still theirs, or the owners at the sale once it is sold. A co-owner taken off the deed is no longer named on the check or used as its address.
- Payments to board members are processed by another board member. Nobody prints, writes, voids or clears a check to an account they are or were on the deed of, sellers included, and the manager never processes a check to a board member. "Mark as issued" writes the checks you may write and names the ones left for another board member.
- The start-up exception for board seats is one-time: once two seats have been recorded, a new seat always needs a second board member, even if seats later end. An owners' election can still seat its winners on a board of one.

### Fixed

- A board member who no longer owns a home here shows on the board's My items as "End <name>'s board seat": board members selling their home resign first.

## 0.34.0 — 2026-11-27

Board members' own homes handled by another board member.

### Added

- Board members' own homes are handled by another board member. Your requests, architectural requests, notices, bookings, account, collection case, resale certificate and refunds are homeowners' matters like anyone else's: every board member can read them, but you can't take the board's steps on your own (assign, start, decide, close, waive, post a charge or credit, record a payment, write a letter, approve a booking or a change to your account...). The page shows it as your home's page, without the Board label: "This is your own home's request: another board member handles it." You still reply, withdraw, respond, add photos, cancel or pay as the homeowner. Internal staff notes on your own matter are hidden from you, as for an ARC reviewer who is recused. Your own matters leave your board work in My items; if no other board member or the manager (with two-step sign-in) can act on one, My items says "Only you can act on … and it's your own — another board member is needed". Refused attempts are in the audit log.

## 0.33.0 — 2026-11-27

Acting for the board made visible, Settings opening on Community setup, and a shorter board menu.

### Added

- Acting for the board is now easy to see. Pages in the board's sections carry a "Board" label beside their heading and a coloured strip at the top; in the menu, Association, Maintenance, Finance and Admin sit under one "Board" heading in the same colour. Decision buttons say who is acting ("Approve for the board") and their confirmation ends "You're acting for the association."; where a decision is about your own home or your own request, the page says another board member must decide before you click. Board members with a home see their dashboard in two parts, "Board work" (first when something waits there) and "Your home". Board and staff notification emails start with "[Board]"; statements, notices and receipts don't. Same login, same menu, no extra sign-in.
- Settings opens on Community setup: where setup stands and every step, then "Change one thing" links. Features is one page (the setup step), and My items has one banner for setup and the rules still missing a citation.

### Changed

- Shorter board menu: Reserve plan, Online payments, Disbursements and Resale certificates moved to More finance; only the busiest board section starts open. Server task history is on Sysadmin activity for the board. Committees open from Board and committees.
- Clearer names: the setup step for recovery waiting times is "Account recovery rules" ("Sign-in and security" is your own page); "Record payments received" (owners' payments) and "Write checks" (the association's checks); the My items group "Owner requests", with one line of links instead of count tiles; a former owner's menu section is "My history". The manager's Settings and the auditor's Community settings link straight to the page.

## 0.32.0 — 2026-11-27

Walkthrough fixes and phone layout.

### Fixed

- The dashboard and Community settings no longer print a developer note. Board, executive and committee meetings no longer offer owners a proxy or show an owners' quorum (owners may attend and speak; they do not vote there), and the portal refuses such a proxy. The meeting packet .zip downloads for everyone again: a file that cannot be read is left out and listed in NOT-INCLUDED.txt. Delinquency notices are no longer offered on Paper mail for every home: the collection case's letter has "Also prepare a paper copy" for that one home. Voting's Open list no longer shows drafts; the board has a Drafts filter. Community setup shows each law once per step, with the law panel closed on phones.
- Phones: every table reads as cards, "Unsaved changes" stays hidden until something changes, amounts on the dashboard never break over two lines, Save bars sit above the tab bar, Community settings has "Jump to section", Sysadmin activity counts repeats on one row (100 rows a page), Record payments starts with three rows and adds rows without losing what was typed, the surplus form keeps the homes to pay by check in a closed panel, a home's account has one small Actions menu per entry, Calendar's New event and New meeting open in place, Home neighbors has one Save all, and People has a find box and sign-up filters.

## 0.31.0 — 2026-11-26

One "Can't sign in?" help link.

### Changed

- Can't sign in? The sign-in page now has one help link instead of two. It asks what's wrong and takes you to the right step: forgot your password (the emailed reset, as before); lost your phone, passkey or app (type a recovery code or use another device, otherwise recover your sign-in after the waiting period); setup link expired or never finished (ask the board for a new setup link, which shows on the board's My items); no access to your email (the board helps, with who to contact); locked out (how long to wait, from the settings in effect, then Try again). None of these pages says whether an account exists. Old links to the password reset and account recovery still work.

## 0.30.0 — 2026-11-26

Timeboxed votes and elections with live turnout.

### Added

- Votes and elections are timeboxed: opening one needs an opening and a closing time, at least the shortest voting period apart (a Community setting, 7 days by default). Voting closes by itself at the deadline and the results are counted then, secret ballots included. The board can extend a deadline once, with a reason, before it passes (owners are told), never shorten it, and close early only if Community settings allow it. Owners who have not voted get a reminder with their personal link 48 hours before the close, and everyone is told of an extension, straight away even if they chose the weekly summary. The deadline shows on the Voting list, the page, the email and My items ("Vote by ...").
- Turnout while voting is open: the board and the manager see "N of M homes have voted", the quorum needed and whether it is reached so far, a progress bar and which homes have voted (addresses only, with a CSV download); surveys show how many people have responded. Nobody sees how the votes are going until voting closes, for votes, elections and surveys alike. Owners see whether their own home has voted, and the turnout only if Community settings allow it. My items tells the board "Vote closes in 30 hours: 61% turnout, quorum met".
- Community setup: the voting period, early close and owner turnout settings are in the meetings and voting step; the server step now shows where uploaded files are kept; a check keeps every setting, feature and server script in the wizard as they are added.

## 0.29.0 — 2026-11-26

USPS tracking for paper mail.

### Added

- USPS tracking for paper mail (optional, Admin → Features → USPS tracking): once a sysadmin enters the association's USPS Business Customer Gateway login on the server (`sudo bash infra/poc/set-usps.sh`), the portal reads USPS Informed Visibility scans of barcoded letters every 4 hours for 30 days after mailing. The mailing page shows each letter's status (Mailed, Processed, Sorted for delivery on a date, No scans after 5 days) and the last scan; the meeting page says how many paper notices were sorted for delivery. Letters with no scan after 5 days go on My items to check the address. Paper mail settings shows whether tracking is connected; System status has a "USPS tracking" check, and the Server step of Community setup shows whether it is set up.

## 0.28.0 — 2026-11-26

Self-service password reset and sign-in recovery, and backup sign-in reminders.

### Added

- Forgot your password? The sign-in page links straight to it. The emailed link (valid an hour, works once) still asks for your passkey, authenticator app or a recovery code before you choose a new password, never signs you in by itself, and every address on file is told "Your password was changed".
- Fewer lockouts: My items asks you to add a backup sign-in method (a second passkey, or a passkey and an app) and to make new recovery codes when two or fewer are left. Recovery codes are shown once, with a printable page and a text-file download.
- Lost your phone and your recovery codes? Homeowners, account contacts and tenants can recover their sign-in themselves from Sign-in help: a 48-hour wait, alerts to every email address on file, your phone (if you get texts) and the board, Cancel for you and the board (signing in normally cancels it too), then a new passkey or app. For 48 hours afterwards votes, proxies, contact details, notice and text choices, automatic payments and account change requests are locked, with a banner saying until when. Board members, officers and staff keep the two-board-member reset.
- The waiting period and the lock are Community settings ("Sign-in and security", also a step of Community setup): at least 48 and 24 hours, at most 14 days.
- A board "new setup link" is refused for a login with any account recovery on record; that person needs the two-board-member reset.

## 0.27.0 — 2026-11-26

Recovery for people who accepted an invitation without adding a passkey or app.

### Added

- Someone who accepted their invitation but closed the browser before adding a passkey or app is no longer stuck. The board sees them on Sign-ups as "Signed in, no passkey or app yet" and in My items after a week, and can send a new setup link to the address on record. Anyone who ever had a passkey or app still needs the two-board-member sign-in reset.
- The "Your setup link expired" page says what happened and what to do next.

### Security

- Being signed out for having no passkey or app is recorded in the audit log. New tests check that every page in the portal sends a login without a passkey or app to setup.
- An invitation link stops working as soon as the person's email on record changes.

## 0.26.0 — 2026-11-26

Hardening after an external review.

### Added

- Files waiting for a malware scan: System status lists each one (where it belongs, when it was uploaded, how long it has waited, size, scan attempts and what the last attempt said, and "Stuck" after 15 minutes), never its name or whose it is. "Scan waiting files now" queues them. Files the scanner could not check at upload are now retried by themselves, two minutes later and every 10 minutes while the scanner answers; before, they stayed blocked until someone ran a command. A health check fails when a file has waited more than 30 minutes.
- Backups health: in production, a missing or day-and-a-half-old off-site copy, or no passed restore drill in 90 days, is a failure; restore drills record themselves and Server tasks shows the last one. The POC says plainly when it is not production-ready.

### Fixed

- The meeting packet page's crumb goes straight to the meetings list.

### Security

- Production refuses to start without ClamAV and clean-scan-only downloads (the POC too), with mail redirected to one inbox, or with HSTS under a year.
- Django-allauth 65.23.0 (security release for rate limits).
- Infrastructure images (cloudflared, ClamAV, Postgres, SeaweedFS, Mailpit) are pinned and updated through tested Dependabot pull requests; the VM no longer pulls the newest cloudflared every day.

### Maintenance

- Secret scanning (gitleaks), a vulnerability scan of the image (Trivy), CodeQL, and the page crawl of every role.
- Documentation: README, late fees, the security review's scope, and a go-live checklist in the runbook.

## 0.25.0 — 2026-11-26

Secret ballots that cannot be matched to who cast them.

### Security

- Secret ballots, election ballots and anonymous survey answers can no longer be matched to who cast them, even by someone reading the database afterwards. The choice waits in a mixing pool with no name on it and is written later, shuffled with others, in a separate step. While a vote is open the board's results say how many ballots are still "waiting to be mixed"; closing the vote, election or survey counts every one of them.
- Votes cast before this release keep the old layout (demo data only): run real secret votes only on this release or later.

## 0.24.0 — 2026-11-26

Paper mail for owners who get notices by post.

### Added

- Paper mail (Association → Paper mail, board and manager): letters for owners who get official notices by post, one per home and mailing address, from a meeting notice, a budget notice, the Letters and certificates wording or a blank letter, with placeholders and a preview. One PDF of letters laid out for #10 window envelopes (single or double window, positions adjustable with a test page), #10 envelopes, or a sheet of 30 address labels. "Mark as mailed" is recorded and shown on the meeting page; My items reminds until then.
- Optional USPS tracking barcode (Intelligent Mail) on window letters and envelopes, once a Mailer ID is entered on Paper mail settings.

## 0.23.0 — 2026-11-26

Import homes and owners from a spreadsheet.

### Added

- Import homes and owners (Homes and owners → Import homes and owners, also from Community setup): download an Excel or CSV template, fill in the homes, addresses and owners, upload it, see what would change and any rows to fix, then import. The file is checked for malware, kept privately for the board and deleted after the import or after 30 days. Homes that already have owners are left alone and importing the same file twice adds nothing. The server command `import_register` now reads Excel files too.

## 0.22.0 — 2026-11-26

A second demo dataset and demo reseeding on test portals.

### Added

- A second demo dataset, "Fresh start": a community the declarant has just handed over (44 homes and owners, a declarant-appointed board of three, a sysadmin, a placeholder Declaration, nothing else yet). `seed_demo --dataset fresh_start`; the full Oak Creek demo stays the default.
- Demo and test portals only: Settings → Demo data lets a sysadmin replace everything with either dataset (type RESEED to confirm). The server takes a backup first, keeps real logins with their passkeys, app codes and sysadmin role, and is back in about a minute. The page does not exist on a real deployment, and the server refuses it there too. A box (ticked by default) makes the person reseeding a board member and the owner of a demo home in the new data, so one login keeps working as sysadmin, board member and owner.

### Security

- A loud warning (startup check and health check) if demo data loading were ever switched on in production.

## 0.21.0 — 2026-11-26

Disbursements, including surplus distributions.

### Added

- Disbursements (Finance, optional feature, on by default): the board can pay money back to owners. A surplus distribution splits a total equally across every home (the odd cents in address order) as statement credits or checks, under a board resolution; an owner refund pays a former owner's credit by check after a sale (My items says "Refund $X to the former owner of <address>"). A board member other than the one who proposed it approves (two at $500 and over); statement credits post on approval and refunds when the check is recorded. Checks come from a check register (CSV or PDF) for the bank's bill pay, or print on the association's pre-printed check stock with an alignment test; then the board records the check numbers, marks them cleared (suggested from the bank feed) or voids them (the credit comes back). Uncashed checks show up after 90 days. The accounting export, reconciliation and bank feed include them. When reserves are above the adopted plan's target, Disbursements and My items say so.
- Owners see a surplus credit on My account; former owners see their refund check in My history.

## 0.20.0 — 2026-11-26

Community setup, a guided walk through every set-up decision.

### Added

- Community setup (Settings → Community setup): a step-by-step walk through every set-up decision for the board: the community's details and letterhead, what the monthly assessment is called and how much it is, late fees, online and automatic payments, notices, architectural review, violations, common areas, owner requests, meetings and resale, privacy, features, then where people and access and the server stand, and a review that flags anything still at its default or without a citation. Each step shows what Pennsylvania and federal law say about the choice. It saves through the same settings and confirmations as the existing pages, and can be run again at any time; "Finish community setup" is on My items until done.

## 0.19.0 — 2026-11-26

Yearly automatic payments and board review of large automatic payments.

### Added

- Automatic payments can now be once a year: the payer chooses "Once a year" and a month, and on that month's due day the next 12 months' assessments are paid in one payment, less any credit on the account. The money becomes prepaid credit that pays each month's assessment as it is charged. Months before the first yearly payment, or between the end of the prepaid months and the next yearly payment after a change of month, are paid automatically month by month; no month is ever charged twice. The set-up page and Stripe's page say which schedule and roughly what amount; the schedule can be changed on the automatic payments page and takes effect from the next charge.
- Automatic payments above $500 (a new Community setting, surcharge included; it replaces the old percent ceiling) are no longer charged straight away: they wait for the board's review. The board approves or declines from My items or Online payments (never for a home they pay for, and never the manager); a declined or expired (14 days) payment is not charged and the owners are emailed.
- Online payments lists homes by address in the automatic payments table.

## 0.18.0 — 2026-11-26

Phone-friendly pages, in-place filters and main actions first.

### Added

- Find a home by number, address or owner on Homes and owners; Owner accounts can show only homes with a balance; Invitations filter by status.

### Changed

- Phones: every button and link is at least a thumb's size, buttons wrap instead of running off their card, and money tables (My account, home accounts, Invoices, Collections, Invitations and more) become one card per row. A bar at the bottom of the screen opens the Dashboard, My account or My items, Voting or Search, and the Menu.
- Filters and tabs (My requests, Voting, Homes and owners, Invoices, Invitations, Resolutions) change the list in place, without reloading or jumping to the top; Back and Forward work.
- One button per form: "Ask the board a question", "Ask for approval of a project" and the Voting and Resolutions "New ..." buttons open their form where they are and hide while it is open.
- Main actions first: Pay online and the statement under the balance on My account; Record a payment, Post a charge and Post a credit at the top of a home account; the deposit total and Record deposit at the top of Accounting.
- The month to charge is a list of months in words with already-posted months marked. With automatic posting on, the card shows when the month was posted and the next run; if a month is missed, the board is emailed once, it appears in My items and on System status, and the card offers the button for that month.
- File inputs look like the portal's buttons; date fields match the other inputs; committee forms have visible labels; Community settings and ARC request types fold into sections.

### Fixed

- Contacts no longer see a resale certificate link they cannot use, and a refused or missing page keeps the portal's layout with a way home.

## 0.17.0 — 2026-11-26

Clearer names, sign-ups on Homes and owners, and easier navigation.

### Added

- Homes and owners has a Sign-ups view for the board (who has signed up, how homes get official notices, invite everyone, reminders and every invitation); the separate "Invitations and sign-ups" menu entry is gone and its old address leads there. The sysadmin's page is now called Invitations.
- Former owners: My history shows a running balance, a statement PDF for their period, and whom to ask about the balance.
- Sysadmin activity shows 30 days at a time with Older and Newer, by day, with filters and a CSV export (recorded in the audit log).

### Changed

- One name per thing: "My home improvement requests (ARC)" on My home and My history, "Work order #3", "Invoice PP-102 · vendor", My items groups named after the page they open (Voting, Invoices, Second approvals, People...), plainer report names, and a tenant's Voting is called Surveys.
- Community settings: a section index at the top, sections that fold away, the card surcharge typed as a percent (3 or 2.5; still at most 3%), and plain wording for reading neighbor acknowledgements from scanned forms. ARC request types fold to one line each with their citation.
- My account links to the people on the account on My home instead of listing them twice.
- Ways back: breadcrumbs on every Settings page, Access review and Neighbor acknowledgements.
- ARC reviewers choose their position from an empty list (nothing is recorded by accident), and steps they can never take are no longer shown.
- Auditors and sysadmins see their usual pages on the dashboard instead of an always-empty to-do list; Quick actions moved up under the to-dos.
- Documents: "Ask to inspect it" opens the request form; meeting packets are listed under "Meeting packets".
- Phone menu: staff see their work sections open when something waits there, and Sign out is at the top of the drawer.
- Accounting setup has its own tab, grouped under plain headings with a line on what each account is for, the whole account visible, and the opening balance and its date required together; Accounting shows a one-line summary.

## 0.16.0 — 2026-11-26

Meetings on the calendar, with places, join links and Add to calendar.

### Added

- Meeting notices now include the join link itself, and the board can mark a meeting held at any time.
- Meetings say where they are: a place, a link to join online, or both, with an optional end time. The join link is shown only on the portal to people who can open the meeting, never in emails. Events can have a join link too.
- "Add to calendar" on every event and meeting: Google Calendar, Outlook.com, Microsoft 365, or a calendar file for Apple Calendar and Outlook desktop.

### Changed

- Meetings are now part of the Calendar: one menu entry, with All / Meetings / Events and Past meetings (approved minutes are linked there). Board members and the manager schedule meetings with "New meeting" next to "New event". The old Meetings address leads to the calendar's Meetings list. Executive sessions show only in the board's view.
- Clicking an event anywhere (calendar, dashboard, search) opens its page; a meeting opens its meeting page.
- The meeting page shows the board's steps in order and only those that apply now, in one panel that starts closed on phones.

### Security

- Marking a violation cured is now a board decision; the manager can no longer do it.

## 0.15.1 — 2026-11-26

Guided bank feed and Stripe key set-up scripts.

### Added

- Bank feed: a guided one-time script sets up Teller on the server (`sudo bash infra/poc/set-teller.sh`): it checks the certificate and key belong together and have not expired, saves them, creates the token key, restarts and checks the result. The Bank feed page now says this in plain words instead of pointing at a developer document.
- The Stripe key script now checks the key with Stripe after saving it (test or live mode, and whether the read rights are in place).

### Fixed

- Server tasks: "Send a test email" has a Start button.
- Sign-in: the "Use my passkey instead" button is styled like the other buttons (it had no padding or rounded corners).

## 0.15.0 — 2026-11-26

Automatic payments.

### Added

- Automatic payments (optional feature, off by default; needs Online payments): owners and authorized contacts can have each monthly assessment paid on its due day from a bank account (no fee) or a card (credit cards with the surcharge), saved on Stripe's page. Credit on the account is used first; late fees and other charges are never paid automatically. A payment that doesn't go through is emailed and shown as a to-do, soft declines are retried once after three days, and automatic payments pause after a hard decline or a second failure. Turn it off any time on My account; it ends when the home is sold. The board sees statuses and failures on Online payments. Stripe test mode only until the HOA's own Stripe account is set up.

## 0.14.0 — 2026-11-26

Health alert emails that name the errors.

### Added

- The health alert email now says what the server errors were, in plain words: for each of the five most common kinds in the last hour, which page or background job failed, why, whether people saw an error page and what to do, with a "Technical:" line underneath for the portal's maintainer (error type, where in the code, route, release, times in site time), and "and N more kinds" when there were more. System status has a new "Recent server errors" card with every kind from the last 24 hours. The health probe's and the "email unavailable" page's deliberate 503s are named as such. No web addresses, messages, names or IP addresses are recorded; counts and error kinds are kept 30 days.

## 0.13.0 — 2026-11-26

Owners choose how they get official notices, and one "How we reach you" card.

### Added

- Sign-up asks owners how they want official notices: after setting up a passkey or authenticator app, a one-time "Official notices" page offers "Yes, email me official notices" or "No, keep sending them by post", explaining that email saves the association postage and printing. Skipping leaves a My items to-do, which owners who never answered also get. The choice and the wording version are recorded and audited.
- Invitations and sign-ups shows how many homes get notices by email, by paper, or have not answered, and the wording owners agree to.
- My profile has one "How we reach you" card: official notices, emails (with "Also send official notices here"), phones with Mobile/Home/Work, and one mailing address for post ("Same as my home's address" or a different address in separate fields). Addresses typed the old way show as "Address on file (please check)" with a to-do. Letters use the new address first.
- Text alerts are opt-in under Phone: off by default, a texted code still required, unticking stops them at once. Adding a phone never signs you up.
- Routine updates: "One email per update" or "A weekly summary, only sent in weeks when there is something new". The summary skips updates you can no longer open.

## 0.12.0 — 2026-11-26

An easier account statement with a Pay online QR code.

### Added

- When online payments are on, the statement (and the statement attached to delinquency notices) carries a "Pay online" QR code. It holds only the portal's address of the pay page: whoever scans it signs in first and then sees their own home's charges, never anyone else's. The card surcharge is stated from Community settings.

### Changed

- The account statement is easier to read: a box at the top says the amount due and the date to pay by ("Past due since ..." when late), or "You have a credit of $X. Nothing to pay.", or "Nothing to pay. Thank you."; then what the amount is made of (each unpaid charge, partly paid ones marked), months already paid ahead by a credit, how to pay, and the account activity with payments in their own column and a "Balance brought forward" line. The tear-off slip stays at the foot; a long history moves the activity to the next page so the summary and slip fit on page 1.

### Fixed

- The installable-app update check (`/sw.js`) failed with a server error on the live server for every signed-in visitor (it asked for the web address of an empty static file name, which the production file store refuses). That was the cause of the "server errors" health alerts.

## 0.11.0 — 2026-11-26

The monthly charge named as the covenants name it, and statement emails.

### Added

- The monthly charge is called what the covenants call it: "Assessment" by default, or the board's word from Community settings ("What the regular monthly charge is called", with its citation). Pages, emails, letters, rule labels and new charges use it; every new monthly charge reads "Assessment – December 2026". Charges already posted keep their wording.
- A statement by email when the month's assessment is posted: the amount due, the pay-by date (or "nothing to pay" / covered by prepaid credit), links to My account and Pay online, and the statement PDF attached. On by default for owners and authorized or view-only contacts; untick it on My profile to stop. Sent once per account per month, never to tenants or former owners.

## 0.10.0 — 2026-11-26

Owners ask to add people to their account or change the owners on the deed.

### Added

- My home → "Ask to add someone" asks for the person's email, which they sign in with. If they don't use email, a box keeps them on the account as a record only, without a sign-in. When a board member approves, the portal emails them an invitation to sign in. If it cannot (for example, the email already has a login), the approval still stands and the board is told to send the invitation from Invitations and sign-ups. Before approving, the board sees whether an invitation will go out.
- Owners can ask to change the owners on the deed: add an owner (a joint owner, a trust or an entity) or remove one (for example after a death or a quitclaim). They attach the recorded deed and give its date. Only the board and that account's owners can open the deed. A board member who is not the requester, and not the person added or removed, approves. The account must keep at least one owner; a sale is still recorded by the board.

## 0.9.0 — 2026-11-26

Homes named by their address everywhere.

### Added

- The board's My items warns about any home with no address recorded.

### Changed

- Homes are named by their address everywhere, not by lot number: menus, page titles, lists, forms, emails, My items, the dashboard, search results, payments (Stripe line item and receipts) and the Preview as owner banner. "Lots and owners" is now "Homes and owners", a lot's account page is the "Home account", and "Lot neighbors" is "Home neighbors". Lists of homes are in address order.
- A home's title is its address, with the lot number as a small grey line beneath it (My home, My account, Homes and owners, Home account, and the headers of requests, violations, collection cases and resale certificates).
- Formal documents name the home as "165 Imaginary Orchard Way (Lot 30)": resale certificate, statements, delinquency letters, ARC decision letters, violation notices and the printed neighbor acknowledgement form.
- CSV exports start with an "Address" column; the roster, the accounting journal, AR aging, the collections and owner transfer reports keep a "Lot number" column at the end. The board can still search by lot number.

## 0.8.0 — 2026-11-26

Malware scanning and server resources on System status.

### Added

- System status shows malware scanning at a glance: answering or not, ClamAV version, signature age, files scanned, infected and errored in the last 7 days, and files waiting to be scanned.
- A "Server resources" card: memory really in use (without the disk cache), swap and processor load, read by the VM agent once a minute from /proc. A "Server memory" health check emails the sysadmins when less than 10% of memory stays free for 10 minutes.

### Maintenance

- `/walkthrough` (independent walkthrough of every role on desktop and phone) and `/full-check` (regression and walkthrough together).

## 0.7.0 — 2026-11-26

Updates that wait for the night.

### Added

- Updates can wait for the night: System status offers "Install now" or "Install tonight at 4:00 am" (Eastern), with "Cancel tonight's update" until then. At that time the update agent installs the newest version.

## 0.6.2 — 2026-11-26

System status on a phone.

### Changed

- System status on a phone: cards stack in one column and their buttons fit; a health check's button sits below its text. The Backups check points to Server tasks instead of a server script.

## 0.6.1 — 2026-11-26

Faster checks before each update.

### Maintenance

- Faster checks before each update: the automated tests run in four parallel shards, so a pull request is ready in about 3 minutes instead of 8. No change to the portal itself.

## 0.6.0 — 2026-11-26

Server tasks in the portal, and version numbers.

### Added

- Server tasks (Admin → Server tasks): take a backup, restore drills, off-site lock check, re-apply host hardening and health checks, started in the portal and run by the VM agent from a fixed list. "Take a backup now" on System status.
- Version numbers: System status shows the release number and the number of an available update.

## 0.5.1 — 2026-11-26

Moving a payment or credit to another ownership account.

### Added

- The board can move a payment or credit to another ownership account of the lot.

## 0.5.0 — 2026-11-26

Online payments, accounting by ownership account, bank feed, reserve plan and streamlined menus.

### Added

- Online payments through Stripe (test mode), open-item accounting with money kept per ownership account, bank feed (Teller free tier or statement files), reserve plan, portal search, surveys, event RSVPs and volunteer sign-ups, meeting packets.

### Changed

- Streamlined menus and pages: one Voting page, Lots and owners, Invitations and sign-ups, Budget and reserves, Board and committees, meetings on the calendar, the meeting page as the hub.

### Security

- Every finding of the full regression and security audit fixed.

## 0.4.0 — 2026-11-25

Milestone 4.

### Added

- Milestone 4: backups and restore drills, off-site locked backups, health monitoring, email digest, onboarding, annual meeting and elections, budget notices, compliance calendar, written consent, accounting export and reconciliation, collections letters, reservations, installable app, texts, access reviews, retention, host hardening, updates from System status.

## 0.3.0

Milestone 3.

### Added

- Milestone 3: accounts and contacts, owner requests and threads, committees, folders, contracts, roster, FAQ, ARC neighbor acknowledgements.

## 0.2.0

Milestone 2.

### Added

- Milestone 2: community rules, directory, calendar, announcements, documents, meetings, voting, architectural review, violations, vendors and invoices, owner ledger, budgets, collections, resale certificates, reports.

## 0.1.0

Milestone 1.

### Added

- Milestone 1: accounts with mandatory MFA, lots and ownership, role-scoped access, audit log.

# Feature index

Every feature, where it is, its optional-feature switch (Settings → Features, or the wizard's Features step; board only) and who can use it. "Core" features cannot be switched off. Menu paths: **BM** = Board Mode, **HM** = Homeowner Mode (board members see both; owners see only the Homeowner side). In Homeowner Mode owners and contacts see the groups My home, Votes & meetings, Documents and Community (D144; [owners](owners.md#the-menu)); tenants, staff without a home and the paths below marked "Community →" use the plain Community section.

## Optional features

| Switch | Default | Needs a key (Keys and connections) |
|---|---|---|
| Announcements | on | |
| Calendar | on | |
| FAQ | on | |
| Help and getting started | on | |
| Neighbor directory | on | |
| Lot map | on | |
| Committees | on | |
| Votes | on | |
| Elections and proxies | on | |
| Surveys | on | |
| Written consents | on | |
| Records requests | on | |
| Budget for owners | on | |
| Violations | on | |
| Work orders and vendors | on | |
| Inspections & upkeep | on | |
| Contracts | on | |
| Renewals | on | |
| Records retention | on | |
| Resale certificates | on | |
| Compliance calendar | on | |
| Common area reservations | off | |
| Push notifications | off | Push notification keys |
| Urgent text messages | off | Text messages (Twilio) |
| Text the helper | off | Text messages (Twilio); Urgent text messages and Help assistant on |
| Reserve plan | on | |
| Bank feed | off | Bank feed (SimpleFIN Bridge); statement files need none (PDF needs Gemini) |
| Online payments | off | Online payments (Stripe) |
| Disbursements | on | |
| Books and month-end close | on | |
| Financial statements | on | |
| Financial anomaly checks | on | |
| Historic data | on | |
| Finance insights | on | |
| Special assessments | on | |
| Payment plans | on | |
| Expense reimbursements | on | |
| Checks | on | |
| Automatic payments | off | Stripe (and Online payments on) |
| USPS tracking | off | USPS tracking |
| Print and mail service | off | The mail service the board chose (PostGrid, DocuPost or Click2Mail) |
| Bounced email | off | SMTP2Go or Amazon SES, or the Bounce mailbox (IMAP) |
| Association inbox | off | Association inbox (IMAP) |
| Printed invitation letters | off | |
| Pay codes on statements | off | Stripe (and Online payments on) |
| Sign-in codes by phone (not for the board or staff) | off | Sign-in codes by phone (Twilio Verify) |
| Encourage stronger sign-in | off | |
| Interest on overdue balances | off | |
| Cash-flow forecast | off | |
| Liens and legal collection | off | |
| Capital projects | off | |
| Owners' finance summary | off | |
| Insurance claims | off | |
| Petty cash | off | |
| Vendor onboarding | off | Vendor document key |
| Electronic signatures | on | Document seal certificate (optional: unsealed without it) |
| Paper copies of the daily summary | on | |
| Vendor reviews | off | |
| Community guide | on | the board fills in the topics |
| Volunteering | off | |
| Help assistant (AI) | off | Gemini key (Keys and connections); a second board member to switch on |
| The helper's holiday and season looks | on | |
| The helper's night cap | on | |
| Claude connector (AI, board only) | off | One board member switches it on; each board member connects from their own Claude connector page |

A switched-off feature leaves the menu and its pages answer "not found"; its records are kept.

## Every feature

| Feature | Menu path | Switch | Who | Manual |
|---|---|---|---|---|
| Dashboard | Dashboard | core | everyone | [owners](owners.md#the-dashboard), [board](board.md#your-daily-starting-points) |
| My items | My items | core | board, manager, ARC reviewers and committee members; owners find theirs under For you to do on the Dashboard | [board](board.md#your-daily-starting-points) |
| Decisions waiting for you | My items → Decisions waiting for you | core | board | [board](board.md#your-daily-starting-points) |
| Search | menu search box | core | everyone (own scope) | — |
| Help, How it works, Getting started | Help | Help and getting started | community | [owners](owners.md#help) |
| Who can do what / Role map | Help; Board and committees | core | everyone / board, manager, auditor, sysadmin | [security](security.md#who-can-do-what-d113) |
| My home, account changes | HM → My home → My home | core | owners (contacts read) | [owners](owners.md#my-home) |
| My account, statements, receipts (OP numbers) | HM → My home → My account | core | owners, authorized and view-only contacts | [owners](owners.md#my-account-and-paying) |
| Yearly summary per home (0.91.0, D202): one year on screen or as a PDF, the owner's own time only; the whole year with each owner marked for the board | HM → My home → My account → Yearly summary; BM → Finance → Owner accounts → a home → Yearly summary | core | owners, household members, former owners (their own time); board, manager, auditor (whole year) | [owners](owners.md#my-account-and-paying), [finance](finance.md#payments-and-automatic-payments) |
| One-time online payment, bank payments processing | My account → Make a payment → Make a one-time payment | Online payments | owners, household members | [owners](owners.md#my-account-and-paying), [finance](finance.md#payments-and-automatic-payments) |
| Automatic payments | My account → Make a payment → monthly or annual autopay | Automatic payments | owners, household members; board reviews | same |
| Home change requests (ARC) | HM → My home → Home change requests (ARC) | core | owners | [arc](arc.md) |
| Violation notices for my home | HM → My home → Violation notices | Violations | owners, contacts | [owners](owners.md#architectural-requests-and-violations) |
| My requests, Ask the board (private to you unless you check Share with my household), Ask for records, board meeting topics; the conversation is the one place for messages | HM → My home → My requests | core / Records requests | owners, household members, tenants | [owners](owners.md#requests) |
| My history | My history | core | former owners | [owners](owners.md#my-account-and-paying) |
| My profile: How we reach you, one delivery choice ("Notices, statements and letters": email or mail, for everything the association sends), Contact details (emails, phones, mailing address), Text messages (a switch per type, the number they come from, Add to contacts), push, sign-in codes by phone (anyone without a board, office, manager, ARC reviewer, auditor or sysadmin role now or in the last 30 days) | account block → My profile | core / Urgent text messages / Push | everyone | [owners](owners.md#my-profile-and-notices) |
| Sign-in and security | My profile → Sign-in and security | core | everyone | [security](security.md#sign-in-and-security-page) |
| Announcements | HM → Votes & meetings → Announcements; BM → Publish & decide → Announcements | Announcements | community read; board, manager publish | [board](board.md#communications) |
| Calendar, events, RSVPs | HM → Votes & meetings → Calendar; BM → Publish & decide → Calendar | Calendar | community; board, manager manage | [board](board.md#meetings) |
| Meetings, packets, minutes | Calendar → a meeting | core | community read; board, manager | [board](board.md#meetings) |
| Base operational calendar | Calendar → Base calendar | Calendar | board confirms; manager reads | [board](board.md#base-operational-calendar-a-year-of-required-meetings-and-publications-0940) |
| Board meetings archive | HM → Documents → Resolutions and policies → Board meetings | core | community | [board](board.md#meetings) |
| Board agenda, Send for board approval (meeting picker) | BM → Publish & decide → Board agenda | core | board, manager | [board](board.md#board-agenda-and-decisions-d124) |
| Written consents | Board agenda / Resolutions and policies | Written consents | board | [board](board.md#board-agenda-and-decisions-d124) |
| Votes and surveys (votes, elections, surveys) | HM → Votes & meetings → Votes and surveys; BM → Publish & decide → Votes and surveys | Votes, Elections and proxies, Surveys | owners vote; board manages | [board](board.md#votes-elections-and-surveys) |
| 2022 Act meeting rules (candidates' session, recordings, Bylaws amendment votes, quorum fallback) | an election's, an owners' meeting's or a vote's page | Votes, Elections and proxies | board; owners open recordings | [board](board.md#rules-from-the-2022-amendments-to-the-act-0950) |
| Amendment ballots (Declaration and Bylaws: redline, one question per amendment, teller, cover letter, coded paper ballot and booklet, QR photo, teller checks paper, recording, documents as amended) | BM → Publish & decide → Votes and surveys → New amendment ballot; owners: Votes and surveys | Votes, Elections and proxies | board drafts and opens; owners vote; the teller certifies | [board](board.md#rules-from-the-2022-amendments-to-the-act-0950) |
| Committee surveys | Board and committees → a committee | Surveys, Committees | committee members | [board](board.md#votes-elections-and-surveys) |
| Documents | HM → Documents → Documents; BM → Publish & decide → Documents | core | community read; board, manager manage | [board](board.md#meetings) |
| Add a document (says what a paper is, opens its form filled in) | Dashboard → Add a document; BM → Publish & decide → Documents → Add a document | core (reading needs the AI key) | board, manager | [board](board.md#add-a-document-d-add-doc) |
| Resolutions and policies | HM → Documents → Resolutions and policies | core | community read; board records | [board](board.md#resolutions-and-policies) |
| Budget and money (was Budget and reserves and Where our money stands; actual so far, year selector) | HM → Documents → Budget and money | Budget for owners / Reserve plan / Owners' finance summary / Finance insights | owners and contacts | [owners](owners.md#community-pages) |
| Community projects | HM → Community → Community projects | Capital projects | residents | [finance](finance.md#other-finance-features) |
| Our community (coming up, have your say, board and committees, neighbor directory count, places to book, projects, announcements; home button; was also About the community, 0.89.0) | Home → Our community; HM → Community → Our community | core (each card follows its page's feature) | community (cards by each page's permission) | [owners](owners.md#our-community) |
| Board and committees (board members' offices, photos and directory-shared contacts), Neighbor directory (FAQ: a Help tile) | HM → Community → Our community → its cards; Help → Frequently asked questions | FAQ / core / Neighbor directory | community (directory: owners, board, manager) | [owners](owners.md#community-pages) |
| Lot map (our own drawing of the site plan: address, lot number, current owners' names, hidden ones only for the board, manager and auditor; email and phone only for directory-listed owners; street names set by the board, 0.92.0) | Neighbor directory → Lot map; Settings → Lot map; Setup guide → Homes and owners | Lot map | community (directory: owners, board, manager); street names: board | [owners](owners.md#our-community) |
| Common area bookings | HM → Community → Common area bookings | Common area reservations | owners, contacts, tenants book; board, manager manage | [owners](owners.md#community-pages) |
| Vendor reviews | HM → Community → Vendor reviews; BM → Publish & decide → Publish & decide overview → Review moderation | Vendor reviews | residents write; board moderates; manager reads queue | [owners](owners.md#vendor-reviews-d140) |
| Volunteering (take turns at a shared job: pick, back out, swap, mark done with a photo; shifts on a set date; a list to ask when help is needed; the committee runs it; volunteer terms) | HM → Community → Volunteer; BM → Property & vendors → Volunteering | Volunteering | owners, household members, tenants volunteer; the activity's committee and the board run it; manager and auditor read | [owners](owners.md#volunteering-d-volunteer) |
| Inbox: owners' questions and email in one list (D179). Each row is marked Portal form or Email; views Needs reply, Mine, Owners, Vendors, Unknown senders and Records requests (nearest due date), and More (Held replies, Not yet sorted, Filed, Junk, Everything); one toolbar: search, Sort, Show (D200); Turn into an owner question; Other email can be moved to the topic address it was sent to; email replies from the board are posted on the thread or wait in My items to confirm | BM → Association → Inbox | core (email: Association inbox) | board, manager; auditor reads email; ARC reviewer ARC email | [board](board.md#owner-requests-violations-and-tasks) |
| Documents by email (a bill or ARC request in the Inbox is read, and its form opens filled in to check; a switch beside each topic address) | BM → Association → Inbox → an email → Documents; Community settings → Association inbox → Read documents | Association inbox (reading needs the AI key) | board, manager; ARC reviewer ARC requests; auditor reads; switch: board | [board](board.md#add-a-document-d-add-doc) |
| ARC review queue (architectural review) | BM → Association → ARC review queue | core | ARC reviewers decide; board appeals | [arc](arc.md) |
| Violations | BM → Association → Violations | Violations | board decides; manager records | [board](board.md#owner-requests-violations-and-tasks) |
| Requests: records requests | BM → Association → Inbox → Records requests (or Association → Records requests) | Records requests | board, manager | [board](board.md#records-requests) |
| Tasks and deadlines, Recurring deadlines | BM → Association → Tasks and deadlines | core / Compliance calendar | board, manager | [board](board.md#owner-requests-violations-and-tasks) |
| People (homes, roles, role filter), seats, offices, roles | BM → Association → People | core | board | [board](board.md#people-seats-and-roles) |
| Access review | People → Access review | core | board | [security](security.md#access-review) |
| Sign-in methods column, Download sign-in methods (CSV) | BM → Association → People | core | board | [board](board.md#people-seats-and-roles) |
| Encourage stronger sign-in (nudge for phone-code homeowners) | Settings → Features; dashboard note and For you to do for the homeowner | Encourage stronger sign-in | board switches; homeowners on phone codes see it | [security](security.md#signing-in) |
| Homes and owners, Import homes and owners | BM → Association → Homes and owners | core | board (manager, auditor read) | [sysadmin-setup](sysadmin-setup.md#6-load-the-homes-and-owners-and-invite-a-second-board-member) |
| Paper mail | BM → Association → Association overview → Paper mail | core (USPS tracking, Print and mail service optional) | board, manager | [board](board.md#paper-mail-d55) |
| Signatures, Verify a signed document, File a signed document | BM → Publish & decide → Signatures | Electronic signatures | board send; signers sign; anyone verifies | [board](board.md#signatures-d121) |
| Board letters (write or upload, agree the wording, sign, then mail, email or only file; where a mailed one is) | BM → Publish & decide → Board letters | Electronic signatures | board | [board](board.md#board-letters-d-letters) |
| Work orders | BM → Property & vendors → Work orders | Work orders and vendors | board, manager | [manager](manager.md) |
| Inspections & upkeep, Inspection records | BM → Property & vendors → Inspections & upkeep (a facilities volunteer: My committees) | Inspections & upkeep | board, manager record and set up; auditor reads; facilities committee records its plans; board closes findings | [board](board.md#inspections-and-upkeep-d-inspect) |
| Vendors, Vendor onboarding | BM → Property & vendors → Vendors | Work orders and vendors / Vendor onboarding | board, manager; board approves | [finance](finance.md#other-finance-features) |
| Contracts | BM → Property & vendors → Contracts | Contracts | board, manager | [manager](manager.md) |
| Renewals | BM → Property & vendors → Property & vendors overview → Renewals | Renewals | board, manager, auditor | [operations](operations.md#records-retention-and-legal-holds) |
| Capital projects | BM → Property & vendors → Property & vendors overview → Capital projects | Capital projects | board, manager | [finance](finance.md#other-finance-features) |
| Insurance claims | BM → Property & vendors → Property & vendors overview → Insurance claims | Insurance claims | board, manager | [finance](finance.md#other-finance-features) |
| Finance overview, bank balance tiles | BM → Finance → Finance overview | core | board, manager, auditor | [finance](finance.md) |
| Owner accounts, Record payments | BM → Finance → Owner accounts | core | board, manager | [finance](finance.md#owner-accounts-and-the-monthly-charge) |
| Invoices | BM → Finance → Invoices | core | board approves; manager enters | [finance](finance.md#invoices-and-approvals) |
| Collections, payment plans, legal | BM → Finance → Collections | core / Payment plans / Liens and legal collection | board, manager | [finance](finance.md#collections) |
| Accounting, Accounting setup | BM → Finance → Accounting | core | board, manager | [finance](finance.md#accounting-setup) |
| Reports | BM → Finance → Reports | core | board, manager, auditor | [finance](finance.md#statements-reporting-basis-and-year-end) |
| Bank accounts and funds | Finance overview | Books and month-end close | board | [finance](finance.md#bank-accounts-and-funds) |
| Bank categories (editable) and rules | Finance overview | Books and month-end close | board edits categories and makes rules; manager codes | [finance](finance.md#chart-of-accounts) |
| Bank feed | Finance overview → Bank feed | Bank feed | board, manager | [finance](finance.md#bank-feeds-and-statement-imports) |
| Statement import | Reconcile a statement or Find the difference → Upload a statement (and the Bank feed page when on) | none | board, manager | [finance](finance.md#bank-feeds-and-statement-imports) |
| Month and year close | Finance overview → Month and year close | Books and month-end close | board | [finance](finance.md#month-and-year-close-d70-d71) |
| Close the history (every past month and year at once) | Finance overview → Month and year close → Close the history | Books and month-end close | board | [finance](finance.md#historic-data-and-start-the-books-where-the-history-ends) |
| Financial statements, reporting basis, year-end package, audit export, tax worksheet | Finance overview | Financial statements | board, auditor (manager reads statements) | [finance](finance.md#statements-reporting-basis-and-year-end) |
| Budgets (Type and Category, restatement with new lines) | Finance overview → Budgets | core | board adopts and restates; manager drafts | [finance](finance.md#budgets) |
| Historic budgets | Finance overview → Budgets → Historic budgets | Historic data | board, manager, auditor (read-only) | [finance](finance.md#budgets) |
| Reserve plan, reserve target | Finance overview → Reserve plan | Reserve plan | board | [finance](finance.md#reserves) |
| Online payments (board view) | Finance overview → Online payments | Online payments | board | [finance](finance.md#payments-and-automatic-payments) |
| Disbursements | Finance overview → Disbursements | Disbursements | manager proposes; board approves | [finance](finance.md#disbursements-d52-d67) |
| Checks | Finance overview → Checks | Checks | board, manager | [finance](finance.md#checks) |
| Special assessments | Finance overview → Special assessments | Special assessments | board | [finance](finance.md#other-finance-features) |
| Reimbursements | Finance overview → Reimbursements | Expense reimbursements | board and committee members claim | [finance](finance.md#other-finance-features) |
| Interest | Finance overview → Interest on overdue balances | Interest on overdue balances | board | [finance](finance.md#collections) |
| Cash-flow forecast | Finance overview → Cash-flow forecast | Cash-flow forecast | board, manager, auditor | [finance](finance.md#other-finance-features) |
| Anomaly checks | Finance overview → Anomaly checks | Financial anomaly checks | board decides | [finance](finance.md#anomaly-checks-d106) |
| Historic data, start the books where the history ends | Finance overview → Historic data | Historic data | manager uploads; board imports | [finance](finance.md#historic-data-and-start-the-books-where-the-history-ends) |
| Finance insights (year selector, operating working, imported lines) | Finance overview → Finance insights | Finance insights | board, manager, auditor | [finance](finance.md#finance-insights-d130) |
| Annual Board Letter | Board letters → New letter → Annual Board Letter | core | board | [board](board.md#annual-board-letter-d128) |
| Resale certificates | Finance overview → Resale certificates | Resale certificates | board, manager | [board](board.md#owner-requests-violations-and-tasks) |
| System administration | BM → Server → System administration | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#9-system-administration-and-the-health-checks) |
| Site color scheme (what this site shows until people pick their own) | System administration → Site color scheme | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#9-system-administration-and-the-health-checks) |
| Appearance (mode, color scheme and the leaf in it, your own) | My profile → Appearance | core | everyone signed in | [owners](owners.md#my-profile-and-notices) |
| Keys and connections (email, Stripe, SimpleFIN, Gemini key and AI model, off-site backups and read-only key, seal certificate, and the rest) | Keys and connections | core | sysadmins; board approves where the rule says | [sysadmin-setup](sysadmin-setup.md#5-keys-and-connections-service-by-service) |
| Allow live payments | Keys and connections → Allow live payments | core | one sysadmin (production, never in setup mode) | [sysadmin-setup](sysadmin-setup.md#514-allow-live-payments) |
| Updates and release notes | System administration → Check now → Install now / Install tonight | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#88-updates-and-release-notes-d25-d38-d141) |
| Install new releases automatically (test systems only) | System administration → Version → Install new releases automatically | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#install-new-releases-automatically-test-systems-only-d-autoinstall) |
| System administration (buttons: Set up for tasks with their own page, Run for the rest) | BM → Server → System administration | core | sysadmins (board reads history; a second board member approves some) | [sysadmin-setup](sysadmin-setup.md#8-system-administration) |
| Back up now, Backup schedule, Restore drill, Check the off-site lock | System administration | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#81-backups) |
| Restore from a backup | System administration → Restore from a backup… | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#82-restore-from-a-backup-d98) |
| Disaster recovery test | System administration → Disaster recovery test… | core (quarterly run: wizard Server warnings) | sysadmins; board told | [sysadmin-setup](sysadmin-setup.md#83-disaster-recovery-test-d137) |
| Scheduled jobs and restarts (a timeline of every job, Autoschedule, the restart window) | System administration → Scheduled jobs and restarts | core | sysadmins change it; the board reads it | [sysadmin-setup](sysadmin-setup.md#871-scheduled-jobs-and-the-restart-window-d-job-times) |
| Failed work (what the portal could not finish by itself) | My items, or search for Failed work | core | the board and sysadmins run it again or mark it dealt with | [board](board.md#when-something-did-not-finish-d-failed-work) |
| Emergency sheet (the printed way back in) | System administration → Backups and recovery → Emergency sheet | core | sysadmins type in where things are kept and print; sysadmins and the board confirm it is in the envelope | [sysadmin-setup](sysadmin-setup.md#841-emergency-sheet) |
| Recovery kit, Restore from a recovery kit | System administration → Recovery kit | core | sysadmins; a second board member approves | [sysadmin-setup](sysadmin-setup.md#84-recovery-kit) |
| File store move | System administration → File store | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#85-file-store) |
| Make this the production site (sysadmin types PRODUCTION after a fresh check; the message hold stays on, the board is emailed, earlier settings are put back if the portal does not come back healthy) | System administration → Make this the production site | core (development site only) | sysadmins; board told | [sysadmin-setup](sysadmin-setup.md#8-system-administration) |
| Testers (who gets mail on a test system; the test phone, shown by its last four digits) | System administration → Testers | test systems only | sysadmins | [sysadmin-setup](sysadmin-setup.md#8-system-administration) |
| Server secrets (Django key, database passwords, key-encryption key, tunnel token) | System administration | core | sysadmins; a second board member approves | [sysadmin-setup](sysadmin-setup.md#86-the-servers-own-secrets-d136) |
| Repair | System administration → Repair | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#94-repair) |
| Error reports, Export for support (last 7 days) | System administration → Errors and jobs → Error reports | core | sysadmins | [operations](operations.md#error-reports-0820) |
| Incidents, incident timeline | System administration → Incidents; Sysadmin activity log | core | board, sysadmins (auditor reads) | [operations](operations.md#incidents-d108) |
| Sysadmin activity log | BM → Association → Association overview → Sysadmin activity log | core | board, auditor | [security](security.md#the-audit-log) |
| Activity log | BM → Association → Association overview → Activity log | core | board, auditor | [board](board.md#activity-log-and-sends-0109) |
| Sends and deliveries (emails sent: who, what, when) | BM → Association → Association overview → Sends and deliveries | core | board, manager, auditor | [board](board.md#activity-log-and-sends-0109) |
| Invitations (each is the board's welcome letter; owners get their home and dues, household members and tenants the "Welcome letter for household members"; why phone codes are or are not offered shows here) | BM → Association → Invitations; sysadmins: System administration → Invitations | core | board; sysadmins re-send, revoke | [security](security.md#signing-in) |
| Setup guide | BM → Settings → Setup guide | core | board | [sysadmin-setup](sysadmin-setup.md#7-the-setup-guide-step-by-step) |
| Community settings (on/off settings as drop-downs) | Settings → Community settings | core | board (manager, auditor read) | [sysadmin-setup](sysadmin-setup.md#7-the-setup-guide-step-by-step) |
| Security level, initial setup mode (End initial setup mode) | System administration → Security level and setup mode; wizard Security level step | core | board (others read); reopen: one board member asks, a different one agrees (any portal); re-entry: a sysadmin on a test portal | [sysadmin-setup](sysadmin-setup.md#4-initial-setup-mode-and-the-security-level) |
| ARC request types, ARC approval wording, Home neighbors | Settings → ARC request types, ARC approval wording, Home neighbors | core | board | [arc](arc.md#setting-it-up) |
| Import home neighbors (left, right and also-affected homes from a spreadsheet; check page, differences side by side, download of the current list) | Settings → Home neighbors → Import home neighbors | core | board | [arc](arc.md#setting-it-up) |
| Letters and certificates (includes the welcome letters) | Settings → Letters and certificates | core | board | [finance](finance.md#other-finance-features) |
| Pre-launch message hold, Open mail to the community (review the held mail, check what to send after a fresh check; the rest is discarded, and held mail is discarded after 60 days) | Settings → Pre-launch message hold | core | board; sysadmins read | [sysadmin-setup](sysadmin-setup.md#4-initial-setup-mode-and-the-security-level) |
| Owner sign-ups during the message hold (sign-in codes, invitations, account emails and home letters go out; everything else stays held; a second board member agrees) | Settings → Pre-launch message hold → Owner sign-ups | core | board; close: board, sysadmins | [board](board.md#go-live-early-sign-up) |
| First portal charge (before it no monthly charge is posted, due or charged here; opening balances are posted; owners pay earlier months as today) | Settings → Community settings → Go-live grace period | core | board | [board](board.md#go-live-early-sign-up) |
| Opening balances (CSV dry run, a second board member posts) | Finance → Opening balances | core | board | [board](board.md#go-live-early-sign-up) |
| Pause every automatic payment (resume: a second board member) | Finance → Online payments | Automatic payments | board | [board](board.md#go-live-early-sign-up) |
| Done alone by the sole board member (D177: with one board member, every board step is done alone after a fresh check, recorded and listed for the next member) | banner; Settings | core | the sole board member; the next board member confirms | [board](board.md) |
| Paper mail settings | Settings (or Paper mail) | core | board | [board](board.md#paper-mail-d55) |
| Common area booking rules | Settings | Common area reservations | board | [sysadmin-setup](sysadmin-setup.md#step-37-common-areas-and-bookings) |
| Branding (logo, sign-in picture; logo and short name in the phone header) | Settings → Branding | core | board, sysadmins | [sysadmin-setup](sysadmin-setup.md#step-9-branding) |
| Features | Settings → Features | core | board | above |
| Approval rules (who must approve each action that needs more than one person, and the waits) | Settings → Approval rules; sysadmins: Server → Approval rules | core | board, sysadmins | [board](board.md#approval-rules-d181) |
| Automations (what the portal does by itself: each switch, its limits, what it did lately) | Settings → Automations | core | board | [finance](finance.md#automations-bills-that-need-nobody-01850) |
| Board permissions (which offices may take each board action) | Settings → Board permissions | core | board; a second board member agrees | [security](security.md#who-can-do-what-d113) |
| Payoff page (what to pay through which day, for a sale or a refinance) | HM → My home → My account → Request a certificate or payoff page; BM → Finance → Finance overview → Resale certificates | Resale certificates | owners ask; board, manager | [owners](owners.md#my-account-and-paying) |
| Outside service costs | Finance overview → Outside service costs; System administration → Outside service costs | core | board, sysadmins | [operations](operations.md#outside-service-costs) |
| Petty cash | Finance overview → Petty cash | Petty cash | board; manager records receipts | [finance](finance.md#petty-cash-055-feature-petty-cash-off) |
| Site use, Microsoft Clarity | Settings → Site use, Microsoft Clarity | core (Clarity needs its project ID) | board; Clarity: sysadmins too | [sysadmin-setup](sysadmin-setup.md#7-the-setup-guide-step-by-step) |
| Helper insights, Sign-in insights | System administration → Helper insights, Sign-in insights | core | sysadmins | [operations](operations.md#helper-insights) |
| Contact retention | Settings → Contact retention | core | board | [operations](operations.md#contact-retention) |
| Records retention | Settings → Records retention | Records retention | board | [operations](operations.md#records-retention-and-legal-holds) |
| Demo data, demo mode | Settings → Demo data; banner | test portals only | sysadmins; board, sysadmins | [operations](operations.md#demo-mode-and-demo-data-test-portals-only) |
| Preview as owner / View as a person | a home's page; People → the person → View as this person (test systems only) | core | board, manager | [manager](manager.md) |
| Compare portals: what is set differently on another portal, such as the test one | Settings → Compare portals; Keys and connections | core | board, sysadmin | [board](board.md#compare-portals-d-compare) |

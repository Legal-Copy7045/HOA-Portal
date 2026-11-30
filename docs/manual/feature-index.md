# Feature index

Every feature, where it is, its optional-feature switch (Settings → Features, or the wizard's Features step; board only) and who can use it. "Core" features cannot be switched off. Menu paths: **BM** = Board Mode, **HM** = Homeowner Mode (board members see both; owners see only the Homeowner side).

## Optional features

| Switch | Default | Needs a key (Keys and connections) |
|---|---|---|
| Announcements | on | |
| Calendar | on | |
| FAQ | on | |
| Help and getting started | on | |
| Owner directory | on | |
| Committees | on | |
| Votes | on | |
| Elections and proxies | on | |
| Surveys | on | |
| Written consents | on | |
| Records requests | on | |
| Budget for owners | on | |
| Violations | on | |
| Work orders and vendors | on | |
| Contracts | on | |
| Renewals | on | |
| Records retention | on | |
| Resale certificates | on | |
| Compliance calendar | on | |
| Common area reservations | off | |
| Push notifications | off | Push notification keys |
| Urgent text messages | off | Text messages (Twilio) |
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
| Bounced email | off | SMTP2Go, or the Bounce mailbox (IMAP) |
| Interest on overdue balances | off | |
| Cash-flow forecast | off | |
| Liens and legal collection | off | |
| Capital projects | off | |
| Owners' finance summary | off | |
| Insurance claims | off | |
| Vendor onboarding | off | Vendor document key |
| Electronic signatures | on | Document seal certificate (optional: unsealed without it) |
| Vendor reviews | off | |

A switched-off feature leaves the menu and its pages answer "not found"; its records are kept.

## Every feature

| Feature | Menu path | Switch | Who | Manual |
|---|---|---|---|---|
| Dashboard | Dashboard | core | everyone | [owners](owners.md#the-dashboard), [board](board.md#your-daily-starting-points) |
| My items | My items | core | everyone with work | [board](board.md#your-daily-starting-points) |
| Decisions waiting for you | My items → Decisions waiting for you | core | board | [board](board.md#your-daily-starting-points) |
| Search | menu search box | core | everyone (own scope) | — |
| Help, How it works, Getting started | Help | Help and getting started | community | [owners](owners.md#help) |
| Who can do what / Role map | Help; Board and committees | core | everyone / board, manager, auditor, sysadmin | [security](security.md#who-can-do-what-d113) |
| My home, account changes | HM → My home → My home | core | owners (contacts read) | [owners](owners.md#my-home) |
| My account, statements | HM → My home → My account | core | owners, authorized and view-only contacts | [owners](owners.md#my-account-and-paying) |
| Pay online | My account → Pay online | Online payments | owners, authorized contacts | [owners](owners.md#my-account-and-paying), [finance](finance.md#payments-and-automatic-payments) |
| Automatic payments | My account → Pay assessments automatically | Automatic payments | owners, authorized contacts; board reviews | same |
| My ARC requests | HM → My home → My ARC requests | core | owners | [arc](arc.md) |
| My violations | HM → My home → My violations | Violations | owners, contacts | [owners](owners.md#architectural-requests-and-violations) |
| My requests, Ask for records, board meeting topics | HM → My home → My requests | core / Records requests | owners, authorized contacts, tenants | [owners](owners.md#requests) |
| My history | My history | core | former owners | [owners](owners.md#my-account-and-paying) |
| My profile, notices, texts, push | account block → My profile | core / Urgent text messages / Push | everyone | [owners](owners.md#my-profile-and-notices) |
| Sign-in and security | My profile → Sign-in and security | core | everyone | [security](security.md#sign-in-and-security-page) |
| Announcements | Community → Announcements; BM → Board tools → Announcements | Announcements | community read; board, manager publish | [board](board.md#communications) |
| Calendar, events, RSVPs | Community → Calendar; BM → Board tools → Calendar | Calendar | community; board, manager manage | [board](board.md#meetings) |
| Meetings, packets, minutes | Calendar → a meeting | core | community read; board, manager | [board](board.md#meetings) |
| Board meetings archive | Community → Resolutions and policies → Board meetings | core | community | [board](board.md#meetings) |
| Board agenda | BM → Board tools → Board agenda | core | board, manager | [board](board.md#board-agenda-and-decisions-d124) |
| Written consents | Board agenda / Resolutions and policies | Written consents | board | [board](board.md#board-agenda-and-decisions-d124) |
| Voting (votes, elections, surveys) | Community → Voting; BM → Board tools → Manage voting | Votes, Elections and proxies, Surveys | owners vote; board manages | [board](board.md#votes-elections-and-surveys) |
| Committee surveys | Board and committees → a committee | Surveys, Committees | committee members | [board](board.md#votes-elections-and-surveys) |
| Documents | Community → Documents; BM → Board tools → Documents | core | community read; board, manager manage | — |
| Resolutions and policies | Community → Resolutions and policies | core | community read; board records | [board](board.md#resolutions-and-policies) |
| Budget and reserves, Where our money stands | Community → Budget and reserves | Budget for owners / Reserve plan / Owners' finance summary / Finance insights | owners and contacts | [owners](owners.md#community-pages) |
| Community projects | Community → Community projects | Capital projects | residents | [finance](finance.md#other-finance-features) |
| FAQ, Board and committees, Owner directory | More → About the community | FAQ / core / Owner directory | community (directory: owners, board, manager) | [owners](owners.md#community-pages) |
| Common area bookings | Community → Common area bookings | Common area reservations | owners, contacts, tenants book; board, manager manage | [owners](owners.md#community-pages) |
| Vendor reviews | Community → Vendor reviews; BM → Board tools → Review moderation | Vendor reviews | residents write; board moderates; manager reads queue | [owners](owners.md#vendor-reviews-d140) |
| Owner requests | BM → Association → Owner requests | core | board, manager | [board](board.md#owner-requests-violations-and-tasks) |
| Architectural review | BM → Association → Architectural review | core | ARC reviewers decide; board appeals | [arc](arc.md) |
| Violations | BM → Association → Violations | Violations | board decides; manager records | [board](board.md#owner-requests-violations-and-tasks) |
| Records requests | BM → Association → Records requests | Records requests | board, manager | [board](board.md#records-requests) |
| Tasks and deadlines, Recurring deadlines | BM → Association → Tasks and deadlines | core / Compliance calendar | board, manager | [board](board.md#owner-requests-violations-and-tasks) |
| People, seats, offices, roles | BM → Association → People | core | board | [board](board.md#people-seats-and-roles) |
| Access review | People → Access review | core | board | [security](security.md#access-review) |
| Homes and owners, Sign-ups, Import homes and owners | BM → Association → Homes and owners | core | board (manager, auditor read) | [sysadmin-setup](sysadmin-setup.md#5-load-the-homes-and-owners-and-invite-a-second-board-member) |
| Paper mail | BM → Association → Paper mail | core (USPS tracking optional) | board, manager | [board](board.md#paper-mail-d55) |
| Signatures, Verify a signed document | BM → Association → Signatures | Electronic signatures | board send; signers sign; anyone verifies | [board](board.md#signatures-d121) |
| Work orders | BM → Maintenance → Work orders | Work orders and vendors | board, manager | [manager](manager.md) |
| Vendors, Vendor onboarding | BM → Maintenance → Vendors | Work orders and vendors / Vendor onboarding | board, manager; board approves | [finance](finance.md#other-finance-features) |
| Contracts | BM → Maintenance → Contracts | Contracts | board, manager | [manager](manager.md) |
| Renewals | BM → Maintenance → Renewals | Renewals | board, manager, auditor | [operations](operations.md#records-retention-and-legal-holds) |
| Capital projects | BM → Maintenance → Capital projects | Capital projects | board, manager | [finance](finance.md#other-finance-features) |
| Insurance claims | BM → Maintenance → Insurance claims | Insurance claims | board, manager | [finance](finance.md#other-finance-features) |
| Finance overview | BM → Finance → Finance overview | core | board, manager, auditor | [finance](finance.md) |
| Owner accounts, Record payments | BM → Finance → Owner accounts | core | board, manager | [finance](finance.md#owner-accounts-and-the-monthly-charge) |
| Invoices | BM → Finance → Invoices | core | board approves; manager enters | [finance](finance.md#invoices-and-approvals) |
| Collections, payment plans, legal | BM → Finance → Collections | core / Payment plans / Liens and legal collection | board, manager | [finance](finance.md#collections) |
| Accounting, Accounting setup | BM → Finance → Accounting | core | board, manager | [finance](finance.md#accounting-setup) |
| Reports | BM → Finance → Reports | core | board, manager, auditor | [finance](finance.md#statements-reporting-basis-and-year-end) |
| Bank accounts and funds | Finance overview | Books and month-end close | board | [finance](finance.md#bank-accounts-and-funds) |
| Bank categories and rules | Finance overview | Books and month-end close | board rules; manager codes | [finance](finance.md#chart-of-accounts) |
| Bank feed, statement import | Finance overview → Bank feed | Bank feed | board, manager | [finance](finance.md#bank-feeds-and-statement-imports) |
| Month and year close | Finance overview → Month and year close | Books and month-end close | board | [finance](finance.md#month-and-year-close-d70-d71) |
| Financial statements, reporting basis, year-end package, audit export, tax worksheet | Finance overview | Financial statements | board, auditor (manager reads statements) | [finance](finance.md#statements-reporting-basis-and-year-end) |
| Budgets | Finance overview → Budgets | core | board adopts; manager drafts | [finance](finance.md#budgets) |
| Reserve plan, reserve minimum | Finance overview → Reserve plan | Reserve plan | board | [finance](finance.md#reserves) |
| Online payments (board view) | Finance overview → Online payments | Online payments | board | [finance](finance.md#payments-and-automatic-payments) |
| Disbursements | Finance overview → Disbursements | Disbursements | manager proposes; board approves | [finance](finance.md#disbursements-d52-d67) |
| Checks | Finance overview → Checks | Checks | board, manager | [finance](finance.md#checks) |
| Special assessments | Finance overview → Special assessments | Special assessments | board | [finance](finance.md#other-finance-features) |
| Reimbursements | Finance overview → Reimbursements | Expense reimbursements | board and committee members claim | [finance](finance.md#other-finance-features) |
| Interest | Finance overview → Interest on overdue balances | Interest on overdue balances | board | [finance](finance.md#collections) |
| Cash-flow forecast | Finance overview → Cash-flow forecast | Cash-flow forecast | board, manager, auditor | [finance](finance.md#other-finance-features) |
| Anomaly checks | Finance overview → Anomaly checks | Financial anomaly checks | board decides | [finance](finance.md#anomaly-checks-d106) |
| Historic data, start the books where the history ends | Finance overview → Historic data | Historic data | manager uploads; board imports | [finance](finance.md#historic-data-and-start-the-books-where-the-history-ends) |
| Finance insights | Finance overview → Finance insights | Finance insights | board, manager, auditor | [finance](finance.md#finance-insights-d130) |
| President's letter | Finance overview → Year end and tax → President's letter | core | board | [board](board.md#presidents-letter-d128) |
| Resale certificates | Finance overview → Resale certificates | Resale certificates | board, manager | [board](board.md#owner-requests-violations-and-tasks) |
| System status | BM → Admin → System status | core | sysadmins | [sysadmin-setup](sysadmin-setup.md#9-system-status-and-the-health-checks) |
| Keys and connections | System status → Keys and connections | core | sysadmins; board approves | [sysadmin-setup](sysadmin-setup.md#7-keys-and-connections-service-by-service) |
| Server tasks | BM → Admin → Server tasks | core | sysadmins (board reads history) | [sysadmin-setup](sysadmin-setup.md#8-server-tasks) |
| Incidents, incident timeline | System status; Sysadmin activity | core | board, sysadmins (auditor reads) | [operations](operations.md#incidents-d108) |
| Sysadmin activity | BM → Admin → Sysadmin activity | core | board, auditor | [security](security.md#the-audit-log) |
| Invitations | BM → Admin → Invitations | core | sysadmins re-send, revoke | [security](security.md#signing-in) |
| Community setup wizard | BM → Admin → Settings → Community setup | core | board | [sysadmin-setup](sysadmin-setup.md#6-the-community-setup-wizard-step-by-step) |
| Community settings | Settings | core | board (manager, auditor read) | [sysadmin-setup](sysadmin-setup.md#6-the-community-setup-wizard-step-by-step) |
| Security level, initial setup mode | System status; wizard Security level step | core | board (others read) | [sysadmin-setup](sysadmin-setup.md#4-initial-setup-mode-and-the-security-level) |
| ARC request types, Home neighbors | Settings | core | board | [arc](arc.md#setting-it-up) |
| Letters and certificates | Settings | core | board | [finance](finance.md#other-finance-features) |
| Paper mail settings | Settings (or Paper mail) | core | board | [board](board.md#paper-mail-d55) |
| Common area booking rules | Settings | Common area reservations | board | [sysadmin-setup](sysadmin-setup.md#step-17-common-areas-and-bookings-feature-common-area-reservations-off-by-default) |
| Branding | Settings → Branding | core | board, sysadmins | [sysadmin-setup](sysadmin-setup.md#step-3-branding-d126) |
| Features | Settings → Features | core | board | above |
| Contact retention | Settings → Contact retention | core | board | [operations](operations.md#contact-retention) |
| Records retention | Settings → Records retention | Records retention | board | [operations](operations.md#records-retention-and-legal-holds) |
| Demo data, demo mode | Settings → Demo data; banner | test portals only | sysadmins; board, sysadmins | [operations](operations.md#demo-mode-and-demo-data-test-portals-only) |
| Preview as owner | a home's page | core | board, manager | [manager](manager.md) |

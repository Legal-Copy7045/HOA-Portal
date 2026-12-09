# For the manager

The **manager** role is for management-company staff (a dated role the board grants on People). The manager does data entry and workflow steps. **The manager never decides**: never approves invoices, payments, disbursements or vendors, never decides ARC requests, violations or anomaly findings, never changes rules, and never votes as the board (CLAUDE.md, Authorization).

The manager's menu has no homeowner side unless the manager also owns a home; work pages carry the "Staff" badge. Board-only steps show as disabled with the reason.

## What the manager can do

| Area | Where | The manager can | The board decides |
|---|---|---|---|
| Owner requests | Association → Requests → Questions and problems | Respond, assign, attach, resolve, make a work order | — |
| Architectural review | Association → Architectural review | Read, intake steps (completeness, neighbor acknowledgment requests, confirming scanned forms) | Decisions (ARC reviewers), appeals (board) |
| Violations | Association → Violations | Record, send notices, follow up | Decide, mark cured |
| Records requests | Association → Requests → Records requests | Acknowledge, share library documents the owner can already open, mark fulfilled or deny (each emails the owner) | — |
| Resale certificates | Finance overview → Resale certificates; My items | Start preparing, issue the certificate | — |
| Tasks and deadlines | Association → Tasks and deadlines | Create and close tasks; recurring deadlines | — |
| Homes and owners | Association → Homes and owners | Read; add account contacts | Ownership, seats, roles, invitations |
| Paper mail | Association → Paper mail | Prepare, print, mark as mailed | Paper mail settings |
| Board agenda | Board tools → Board agenda | Add and prepare items | Send for approval, decide, publish |
| Announcements, calendar, documents | Board tools → Announcements, Calendar, Documents | Publish news, manage events and meetings, manage documents, build meeting packets | Minutes approval |
| Owner notices (0.83.0) | A meeting's notice step, the budget page, a special assessment, Announcements ("Also mail this to paper homes"); Paper mail → Owner notices | Draft the notice; print and mail its paper letters once approved, mark them mailed | Approve it (a board member other than the drafter): only then do the emails and letters go out |
| Work orders, vendors, contracts | Maintenance | Create and manage; record quotes (estimates); invite vendors to onboarding and review their submissions | Approve vendors, contracts and estimates |
| Renewals, capital projects, insurance claims | Maintenance | Record | Decide |
| Invoices | Finance → Invoices | Enter, submit, record payment | Approve |
| Owner accounts | Finance → Owner accounts | Record payments, charges and credits | Late fees, moves, waivers |
| Collections | Finance → Collections | Send reminders and letters; prepare a payment plan | Refer to counsel, approve plans |
| Bank feed | Finance overview → Bank feed; the bank balance tiles on the Finance overview | Sync, import statements, match, request an import reversal | Connect accounts, reverse imports |
| Books | Finance overview | Code bank lines, explain differences, prepare the close | Coding rules, close, reopen |
| Budgets | Finance overview → Budgets | Draft (Type, then Category), read historic budgets | Adopt, restate |
| Disbursements | Finance overview → Disbursements | Propose, issue checks | Approve, void |
| Checks, reimbursements | Finance overview | Issue checks, pay approved claims | Approve, void |
| Historic data | Finance overview → Historic data | Upload and preview | Map, import, decide |
| Anomaly checks | Finance overview → Anomaly checks | Read and run | Decide each finding |
| Reports and statements | Finance → Reports | Read and export | — |
| Vendor reviews | Board tools → Review moderation | Read the queue | Approve, decline, merge |
| Preview as owner / View as a person | a home's page; People → the person (test systems only) | See the portal as that home's owner sees it (read-only); on a test system, also as any owner, contact, tenant or former owner, sees it: all their homes, read-only, never their board or staff powers; your profile, ballots and messages stay yours | — |

## Daily routine

1. **My items**: everything waiting on you, grouped by area: new resale certificate requests and records requests (with the deadline the law sets) are here, and you are emailed when one arrives.
2. Requests (both tabs: questions and problems, records requests) past their first-response target are flagged.
3. Bank lines: Finance overview → Bank feed → match and code; Month and year close → exceptions.
4. Collections: the stage tracker says "The manager: send the first reminder" (then the second reminder, the final notice).
5. Paper mail: mailings waiting to be printed and marked as mailed; "No scans after 5 days" letters to check.

## Rules that affect the manager

- **When no manager serves** (0.88.0): everything that would wait on the manager waits on every board member instead (My items, emails, the "Next:" line on each page, the architectural review's completeness check). When a manager is added again, it goes back to the manager. The manager still never decides.
- **Own matters**: a manager who owns a home in the community never works their own home's matters.
- A check to a board member's account is printed, written, voided or cleared only by another board member, never the manager (D66).
- W-9s open only for board members.
- The manager reads the role map (Who can do what) and the security level, but cannot change them.

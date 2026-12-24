# For the manager

The **manager** role is for management-company staff (a dated role the board grants on People). The manager does data entry and workflow steps. **The manager never decides**: never approves invoices, payments, disbursements or vendors, never decides ARC requests, violations or anomaly findings, never changes rules, and never votes as the board (CLAUDE.md, Authorization).

The manager's menu has no homeowner side unless the manager also owns a home; work pages carry the "Staff" badge. Board-only steps show as disabled with the reason.

## What the manager can do

| Area | Where | The manager can | The board decides |
|---|---|---|---|
| Owner questions and email | Association → **Inbox** (owners' questions from the portal and email to the association, one list) | Reply, assign, attach, mark as resolved, make a work order; turn an owner's email into an owner question; move mail from an unknown sender to a topic address's tab | — |
| Architectural review | Association → Architectural review | Read, intake steps (completeness, neighbor acknowledgment requests, confirming scanned forms) | Decisions (ARC reviewers), appeals (board) |
| Violations | Association → Violations | Record, send notices, follow up | Decide, mark cured |
| Records requests | Association → Inbox → **Records requests** filter (or Association → Records requests) | Acknowledge, share library documents the owner can already open, mark fulfilled or deny (each emails the owner) | — |
| Resale certificates | Finance overview → Resale certificates; My items | Start preparing, issue the certificate | — |
| Add a document | Dashboard → Add a document, or on Documents | Upload any paper; the portal suggests where it goes and fills in the form ([steps](board.md#add-a-document-d-add-doc)). A bill forwarded to the association's inbox is read there: open it and use Documents | — |
| Tasks and deadlines | Association → Tasks and deadlines | Create and close tasks; recurring deadlines | — |
| Homes and owners | Association → Homes and owners | Read; add account contacts | Ownership, seats, roles, invitations |
| Paper mail | Association → Paper mail | Prepare, print, combine mailings into one envelope per home, mark as mailed | Paper mail settings |
| Board agenda | Publish & decide → Board agenda | Add and prepare items | Send for approval, decide, publish |
| Announcements, calendar, documents | Publish & decide → Announcements, Calendar, Documents | Publish news, manage events and meetings, manage documents, build meeting packets | Minutes approval |
| Owner notices (0.83.0) | A meeting's notice step, the budget page, a special assessment, Announcements ("Also mail this to paper homes"); Paper mail → Owner notices | Draft the notice; print and mail its paper letters once approved, mark them mailed | Approve it (a board member other than the drafter): only then do the emails and letters go out |
| Work orders, vendors, contracts | Property & vendors | Create and manage; record quotes (estimates); invite vendors to onboarding and review their submissions | Approve vendors, contracts and estimates |
| Renewals, capital projects, insurance claims | Property & vendors | Record | Decide |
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
| Vendor reviews | Publish & decide → Review moderation | Read the queue | Approve, decline, merge |
| Preview as owner / View as a person | a home's page; People → the person (test systems only) | See the portal as that home's owner sees it (read-only); on a test system, also as any owner, contact, tenant or former owner, sees it: all their homes, read-only, never their board or staff powers; your profile, ballots and messages stay yours | — |

Links you cannot open are not shown (0.89.0): the Security page names Approval rules without a link (the board and the sysadmin open it), a deed file on an account change shows its name only (the board opens it), and a request's breadcrumb leads to the Inbox's Owners filter. On a meeting's page, Prepare paper notices shows only for a notice sent before 0.83.0; since then the paper letters go out with the approved notice.

## Daily routine

1. **My items**: everything waiting on you, grouped by area: new resale certificate requests and records requests (with the deadline the law sets) are here, and you are emailed when one arrives.
2. **Inbox**: the Needs reply and Records requests filters; questions and records requests past their first-response target are flagged.
3. Bank lines: Finance overview → Bank feed → match and code; Month and year close → exceptions.
4. Collections: the stage tracker says "The manager: send the first reminder" (then the second reminder, the final notice).
5. Paper mail: mailings waiting to be printed and marked as mailed; "No scans after 5 days" letters to check.

## Rules that affect the manager

- **When no manager serves** (0.88.0): everything that would wait on the manager waits on every board member instead (My items, emails, the "Next:" line on each page, the architectural review's completeness check). When a manager is added again, it goes back to the manager. The manager still never decides.
- **Owner questions are private** to the person who asked (unless they checked "Share with my household"). You see who asked, and the message box says "Replying to <name>". Your first reply moves the question to In progress; **Mark as resolved** needs no note. A reply you send by email to a thread email is posted only when the mail server confirms it came from your own sign-in address; otherwise it waits on My items for you to post it or say it is not from you.
- **Own matters**: a manager who owns a home in the community never works their own home's matters.
- A check to a board member's account is printed, written, voided or cleared only by another board member, never the manager (D66).
- W-9s open only for board members.
- The manager reads the role map (Who can do what) and the security level, but cannot change them.

## Recording an insurance policy from its declarations page (0.90.0)

Property & vendors overview → Renewals → **Add a policy: upload its declarations page**. **Upload the declarations page** (PDF or image) comes first on the page. After its malware scan, and when the AI connection is on and a board member has confirmed the paid Google plan, the page is read and the form is filled in for you to check: fields marked "From the declarations page — check this" came from the page, blank fields with a note were not clear on it. Nothing is saved until you press **Record policy**; the file is filed with the policy. Only you see a page you uploaded until the policy is saved. After a reading, **What the declarations page says** lists the insurer, the policy period, each coverage with its limit and deductible and the total premium, so you can compare it with the page at a glance. With AI off, or when the page cannot be read, the file is still kept with the policy and you fill in the short form by hand (type, insurer, policy number, dates, main limit, deductible, premium); everything else is under **Edit details (optional)**. The same works on **Record the next term** and on a policy's correction form (there a value the page does not show keeps what was recorded).

Since 0.91.0 the form has the declarations page's own fields (insurer and group, named insured and c/o, agency, billing, terrorism, additional insureds, waiver of subrogation, mortgagees, forms and endorsements, coverage reduced at renewal, audit type, AM Best rating) and **Coverage parts and lines**: each part with its premium, each line with its limit (an amount or the words printed, such as "Included"), deductible, coinsurance, valuation and location. A package page fills one policy with all its lines. Every value from the page is marked "check this". The form also has the four policy terms the Act asks about (§ 5312(d): owners insured, subrogation waived against owners, no owner's act voids the policy, the association's policy primary): mark each yes or no only as the policy shows it, or leave it Not recorded ("Confirm with your agent"). The policy page opens with **What's covered** (insurer, policy period, each coverage with its limit and deductible, total premium, and a link to the stored declarations page); the full record is under **All the details**. Any minimums the board noted are compared there too, advisory only ("Below the minimum you noted"); the board decides what to do about one (it is on their My items, not yours).

## Meetings and the yearly calendar (0.94.0, 0.95.0)

- **Base calendar** (Calendar → Base calendar): you can read the proposed year of required meetings, owner publications and deadlines, but only a board member confirms it. Once confirmed, the publications and deadlines are on Tasks and deadlines.
- **Recordings of owners' meetings** (§ 5308(e)): after an owners' meeting starts you can add the https link to its recording on the meeting page, as data entry for the board, and confirm the chair announced it. Owners open it there for at least six months.
- **Not yours**: naming the independent reviewer for a Bylaws amendment vote, scheduling the meet-the-candidates session and recording a meeting adjourned for lack of a quorum are the board's. You can record facts on those pages but never decide them.

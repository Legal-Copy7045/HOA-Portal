# Oak Creek Farms HOA Portal: user manual

The portal is a private website for a 44-home Pennsylvania planned community, run under the Pennsylvania Uniform Planned Community Act and the community's recorded Declaration. Owners see their home, their account, documents and news, pay, vote and ask the board for things. The board, the manager and the Architectural Review Committee (ARC) run reviews, records, meetings, votes and the association's books. Sysadmins keep the server and its connections running.

Everyone is invited by the board; there is no open sign-up. Everyone signs in with a passkey, or with a code sent to their email plus an authenticator app; nobody needs a password. Owners, contacts and tenants may use a code by phone in place of the app when the board allows it; board members and staff never. Everything a person does is recorded in an audit log, and money, decisions and votes are never edited or deleted, only corrected by new records.

Everyone chooses how the portal looks (System, Light or Dark, and one of seven color schemes) on **My profile → Appearance**, and how they get notices, statements and letters (email or mail) in one choice on My profile.

This manual is kept up to date with every release. All names, addresses and emails in it are fictional.

## Illustrated guides in Help

Each person also has a short, illustrated how-to in the portal: **Help → Guides** (one per role: owners and residents, board, manager, ARC reviewers, auditor, sysadmin; printable). Their words are in `community/guide_files/` and their pictures are retaken on the demo community once a week (D-GUIDES). This manual is the full reference behind them.

## How to use this manual

| If you are | Start with |
|---|---|
| Setting the portal up (sysadmin or first board officer) | [sysadmin-setup.md](sysadmin-setup.md): install, first sign-in, setup mode, the Setup guide, Keys and connections, System administration, go-live. |
| A board member | [board.md](board.md), then [finance.md](finance.md) and [security.md](security.md). |
| The treasurer | [finance.md](finance.md). |
| On the ARC | [arc.md](arc.md). |
| The manager | [manager.md](manager.md). |
| An owner, contact or tenant | [owners.md](owners.md). |
| Running the portal day to day | [operations.md](operations.md). |
| Looking for one feature | [feature-index.md](feature-index.md): every feature, its menu path, its switch and who may use it. |

Each feature section says what it is for, who can use it, where it is, how to set it up, how to use it, and the rules it enforces. Decision numbers in brackets (for example D65) refer to `docs/decisions.md`, where the reasoning is recorded.

Menu paths are written **Section → Page → Part**, for example **Server → Keys and connections → Off-site backups: read-only key**.

## Who is who

| Role | How someone gets it | What they can do |
|---|---|---|
| **Owner** | An active ownership of a home, recorded by the board (or the register import). | See their home and account, pay, ask for changes to their account, submit architectural requests, respond to violations, make requests, vote, read community pages, write vendor reviews. Only for their own home. |
| **Household member** | Added to an owner's account by the board or manager (an owner may ask). | See the account and pay; raise requests and board meeting topics; read community pages. Cannot vote or change the deed. |
| **View-only contact** | As above. | See the account and notices; read; cannot act. |
| **Tenant** | As above. | Community pages, bookings and their own requests; no balance or votes. |
| **Former owner** | Automatic when an ownership ends. | A read-only **My history** of their own records from their ownership period; nothing after the sale and no current community pages. Their pages give the association's mailing address for a question. |
| **Board member** | An active board seat (with dates). | Every board action: people and roles, rules and settings, approvals, decisions, the books, meetings and votes. Board members are homeowners first: their own home is recorded like anyone's, and they never act on their own matters with board powers (D65). |
| **Officers** (president, vice president, treasurer, secretary) | An office held with an active seat. | Nothing extra yet: every board member can do every board action. The president signs the Annual Board Letter by default. |
| **Committee member** | Membership of an active committee, while they own a home or sit on the board. | Their committee's space, its surveys, and expense claims. No board powers. |
| **Manager** | A dated role the board grants (management-company staff). | Data entry and workflow steps: requests, intake, notices, invoices, payments, bank lines, mailings, drafts and proposals. **Never approves or decides** ([manager.md](manager.md)). |
| **ARC reviewer** | A dated role the board grants (records who appointed them). | Read all architectural requests, check them, record positions and **decide** them; recused from their own and neighboring homes' requests. |
| **Auditor** | A dated role the board grants. | Read the books, statements, reports, the year-end package and audit export, sysadmin activity and incidents. Changes nothing. Never sees an executive session (its meeting page, minutes or packets), nor the executive-session minutes and private items' documents of an open board meeting (their board packet comes without them): the board shares a specific document if an audit needs it. |
| **Sysadmin** | Nominated by one board member, approved by a different one (D4). | Operations only: Keys and connections, System administration, Incidents, Error reports, invitations (re-send, revoke), branding, demo data. No owner data by virtue of the role (D9). Every action audited and visible to the board. |

One person can hold several roles: for example the first officer is an owner, a board member, the president and the first sysadmin. Roles come from dated records and are checked at every request, so ending a seat or a role takes effect at once.

The full permission table is always on **Help → Who can do what** and the **Role map** (D113).

## Homeowner Mode and Board Mode

Board members and staff who also own a home see a switch at the top of the menu with two buttons, **Board** (or **Staff**) and **Owner**, each with its own count of waiting items (D116). An ARC member who isn't on the board sees **Committee work** and **My home**. The line at the top of a board or committee page switches too, in the same words: **Switch to Owner** or **Switch to My home**. This manual calls the two sides Board Mode and Homeowner Mode.

- **Homeowner Mode** shows what an owner sees, grouped by task (D144): **My home** (My home, My account, My requests, Home change requests (ARC), Violation notices, My history), **Votes & meetings** (Votes and surveys, Calendar, Announcements), **Documents** (Documents, Resolutions and policies, Budget and money) and **Community**, collapsed (Our community, My committees, Community projects, Common area bookings, Vendor reviews, Volunteer), with Dashboard and Help on top, and My items for people with board, committee or staff work. Owners without such work find what waits on them under **For you to do** on the Dashboard. Meetings are on the Calendar; a separate Meetings entry shows only while the Calendar is switched off. Tenants see Dashboard, My requests, Help and one Community section; former owners see My history.
- **Board Mode** shows the work sections (Association, Publish & decide, Property & vendors, Finance, then Settings and Server) under a "Board" heading in the accent color, with "Board · " before the page title and a Board chip on the phone's top bar. **Publish & decide** holds the create-and-manage side of community pages: Board agenda, Votes and surveys, Announcements, Board letters, Signatures, Calendar, Documents, Resolutions and policies. Less common pages, such as Review moderation and Paper mail, open from their section's overview page. **Association** starts with the one **Inbox**: owners' portal questions and email to the association in one list.
- The portal remembers your mode. Opening a page that belongs to one side switches to it; your own matter opens in Homeowner Mode, someone else's in Board Mode.
- The two counts add up to My items.
- Staff with no home (for example a manager or sysadmin who does not live there) have no switch: they are always in Board (Staff) Mode.

**The mode is presentation only, never a permission.** What you may do is decided by your roles, whichever mode you are in.

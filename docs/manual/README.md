# Oak Creek Farms HOA Portal: user manual

The portal is a private website for a 44-home Pennsylvania planned community, run under the Pennsylvania Uniform Planned Community Act and the community's recorded Declaration. Owners see their home, their account, documents and news, pay, vote and ask the board for things. The board, the manager and the Architectural Review Committee (ARC) run reviews, records, meetings, votes and the association's books. Sysadmins keep the server and its connections running.

Everyone is invited by the board; there is no open sign-up. Everyone signs in with a passkey, or a password plus an authenticator app or passkey. Everything a person does is recorded in an audit log, and money, decisions and votes are never edited or deleted, only corrected by new records.

This manual matches the code of release 0.52.0. All names, addresses and emails in it are fictional.

## How to use this manual

| If you are | Start with |
|---|---|
| Setting the portal up (sysadmin or first board officer) | [sysadmin-setup.md](sysadmin-setup.md): install, first sign-in, setup mode, the setup wizard, Keys and connections, Server tasks, System status, go-live. |
| A board member | [board.md](board.md), then [finance.md](finance.md) and [security.md](security.md). |
| The treasurer | [finance.md](finance.md). |
| On the ARC | [arc.md](arc.md). |
| The manager | [manager.md](manager.md). |
| An owner, contact or tenant | [owners.md](owners.md). |
| Running the portal day to day | [operations.md](operations.md). |
| Looking for one feature | [feature-index.md](feature-index.md): every feature, its menu path, its switch and who may use it. |

Each feature section says what it is for, who can use it, where it is, how to set it up, how to use it, and the rules it enforces. Decision numbers in brackets (for example D65) refer to `docs/decisions.md`, where the reasoning is recorded.

Menu paths are written **Section → Page → Part**, for example **Admin → System status → Keys and connections → Off-site backups: read-only key**.

## Who is who

| Role | How someone gets it | What they can do |
|---|---|---|
| **Owner** | An active ownership of a home, recorded by the board (or the register import). | See their home and account, pay, ask for changes to their account, submit architectural requests, respond to violations, make requests, vote, read community pages, write vendor reviews. Only for their own home. |
| **Authorized contact** | Added to an owner's account by the board or manager (an owner may ask). | See the account and pay; raise requests and board meeting topics; read community pages. Cannot vote or change the deed. |
| **View-only contact** | As above. | See the account and notices; read; cannot act. |
| **Tenant** | As above. | Community pages, bookings and their own requests; no balance or votes. |
| **Former owner** | Automatic when an ownership ends. | A read-only **My history** of their own records from their ownership period; nothing after the sale and no current community pages. |
| **Board member** | An active board seat (declarant appointed or owner elected, with dates). | Every board action: people and roles, rules and settings, approvals, decisions, the books, meetings and votes. Board members are homeowners first: their own home is recorded like anyone's, and they never act on their own matters with board powers (D65). |
| **Officers** (president, vice president, treasurer, secretary) | An office held with an active seat. | Nothing extra yet: every board member can do every board action. The president signs the President's letter by default. |
| **Committee member** | Membership of an active committee, while they own a home or sit on the board. | Their committee's space, its surveys, and expense claims. No board powers. |
| **Manager** | A dated role the board grants (management-company staff). | Data entry and workflow steps: requests, intake, notices, invoices, payments, bank lines, mailings, drafts and proposals. **Never approves or decides** ([manager.md](manager.md)). |
| **ARC reviewer** | A dated role the board grants (records who appointed them). | Read all architectural requests, check them, record positions and **decide** them; recused from their own and neighboring homes' requests. |
| **Auditor** | A dated role the board grants. | Read the books, statements, reports, the year-end package and audit export, sysadmin activity and incidents. Changes nothing. |
| **Sysadmin** | Nominated by one board member, approved by a different one (D4). | Operations only: System status, Keys and connections, Server tasks, invitations (re-send, revoke), branding, demo data. No owner data by virtue of the role (D9). Every action audited and visible to the board. |

One person can hold several roles: for example the first officer is an owner, a board member, the president and the first sysadmin. Roles come from dated records and are checked at every request, so ending a seat or a role takes effect at once.

The full permission table is always on **Help → Who can do what** and the **Role map** (D113).

## Homeowner Mode and Board Mode

Board members and staff who also own a home see a switch at the top of the menu: **Homeowner** and **Board** (or **Staff**), each with its own count of waiting items (D116).

- **Homeowner Mode** shows what an owner sees: My home, Community, Voting (to see and cast), Help, and the dashboard's "Your home".
- **Board Mode** shows the work sections (Association, Board tools, Maintenance, Finance, Admin) under a "Board" heading in the accent colour, with "Board · " before the page title and a Board chip on the phone's top bar. **Board tools** holds the create-and-manage side of community pages: Board agenda, Manage voting, Announcements, Calendar, Documents, Review moderation.
- The portal remembers your mode. Opening a page that belongs to one side switches to it; your own matter opens in Homeowner Mode, someone else's in Board Mode.
- The two counts add up to My items.
- Staff with no home (for example a manager or sysadmin who does not live there) have no switch: they are always in Board (Staff) Mode.

**The mode is presentation only, never a permission.** What you may do is decided by your roles, whichever mode you are in.

## Notes for the maintainer

Where the code and the documentation disagree, this manual follows the code. Disagreements found while writing it:

1. **Wizard step texts about server keys** (`community/setup.py`): the Server and email step says "backups and the off-site copy stay on the server", but since D136 the off-site bucket and its read-only key are on Keys and connections (`offsite_backup`, `offsite_readonly`). The Online payments step says "Keys are never typed here: a sysadmin puts them on the server"; keys are entered on Keys and connections.
2. **Feature descriptions** (`core/features.py`): Online payments ("needs Stripe keys on the server"), USPS tracking ("needs a USPS login on the server"), Bounced email ("needs the mailbox's login on the server") and Vendor onboarding ("needs the vendor document key on the server") predate Keys and connections.
3. **Allow live payments** (`payments/providers.py`, `Config` problem text and `live_allowed()` docstring): says "a sysadmin proposes, another board member approves", but `core/credentials.py` gives `payments_live` no approval and D135 makes switching live payments on one sysadmin's, the board told.
4. **Wizard Keys card** (`templates/community/setup/step.html`): "a board member approves each change" is not true for every service (Stripe's first keys and the switch to live, the vendor document key, push keys, USPS, the bounce mailbox and the off-site read-only key need no board approval).
5. **Invoice two-approval rule help** (`community/rules.py`, `invoice.dual_approval_cents`): the help says "two approvals at $500 and over", but the value in force without a recorded one is the security level's preset (`rules.default_of`; Medium $2,500).
6. **Settings hub tile for Branding** (`core/navigation.py`): "The sign-in page picture." Branding also holds the logo (D126).
7. **`docs/runbook.md`**: "First-time setup" step 6 lists the old wizard steps; "Granting sysadmin" and "Lost authenticator" send the approver to "Board -> Approvals" (now Decisions waiting for you, D134); "Lost sign-in" names "Community settings, Sign-in and security" (the wizard step is "Account recovery rules"); the Server tasks table lists "Take a backup" (now Back up now, 0.52.0) and says `setup-offsite-backups.sh`, `set-stripe-key.sh` and `move-files-to-r2.sh` stay in the terminal (off-site and Stripe are on Keys and connections; the R2 move script was removed, D136); "ARC neighbor sign-off and Gemini" puts the Gemini key in `.env`; the go-live checklist sets up off-site backups by script; "Bank feed" gives the path Finance -> Accounting -> Bank feed (now from the Finance overview); "Email (Hostinger)" uses a real-looking domain in its example.
8. **`docs/disaster-recovery.md`** B2: "Server tasks → Take a backup now" (now Back up now).
9. **`docs/incident-response.md`** §5: server-only secrets are changed "through the guided scripts ... never in the web app", and key approvals mention "Teller/SimpleFIN"; since D136 they are rotated from Server tasks, and Teller was retired (D123). "A new TUNNEL_TOKEN is install.sh --new-token" is now also Server tasks → Replace the Cloudflare tunnel token.
10. **`infra/poc/README.md`**: step 3 sets up off-site backups by script (now Keys and connections, the script a fallback); "Updating" says the Install update button works only on `main` while the agent installs release tags (D90).
11. **Version labels**: `docs/claude/security.md` and `docs/claude/finance.md` describe the AI model setting and the 4910 Other owner charges account as "0.52.0", but this code is the coming 0.52.0 (`VERSION` still reads 0.51.0 and `CHANGELOG.md` has no 0.52.0 section yet).
12. **`docs/claude/finance.md`** (Board reports): "Not drawn: a logo (the portal has none)", but D126 added the logo and every report PDF now starts with the letterhead.

## Marked "to confirm"

These could not be confirmed from the code and are marked "(to confirm)" in the manual:

- Stripe: where in the Stripe Dashboard to switch off Stripe's own emailed receipts for successful payments (the portal sends its own, `payments/receipts.py`), and whether Stripe's bank debit authorization emails for automatic payments stay on.
- Gemini: restricting the API key to the Generative Language API in Google's console.
- Twilio: whether the association's number needs the A2P 10DLC programme (the runbook says "A2P registration").
- Budgets: a "seasonal remaining amount" figure; the code has monthly phasing ("Year, spread evenly" or each month) and Finance insights' "Budget through the year" (spent so far against budget so far), but no figure by that name was found.

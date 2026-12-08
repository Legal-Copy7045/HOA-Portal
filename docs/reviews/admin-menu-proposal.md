# Admin menu review: proposal for the owner

Prepared 2026-12-05 (Monday 2026-12-07 list, item 4). **Nothing has been changed.** This is a proposal; every merge, move or removal below needs your approval first. Walked with the demo data as board member, officer, manager, auditor, sysadmin, ARC reviewer, committee member and owner, on a desktop (1366 px) and a phone (390 px).

## 1. The short version

- "Admin" means three different things depending on who you are. For a board member it holds *community rules* (Settings) and a *log of what the sysadmin did*. For a sysadmin it holds the *server* (status, tasks, keys, incidents). For a manager it holds one page.
- A board member's Admin has two entries, and one of them is called "Settings". So the path is **Admin > Settings > Settings**.
- **Committees have no menu entry at all.** Everyone, board or not, goes About the community > Board and committees > the committee's name. Setting up a committee (new, settings, appoint, retire) and running it sit on one page.
- The same page names appear on both sides (Announcements, Calendar, Documents, Resolutions and policies). A board member in Board Mode and in Owner Mode sees the same words with different pages behind them.

## 2. Today's menu tree (what each item holds)

Board Mode is what a board member sees first; the Owner side is the homeowner menu. Counts in the live menu are "waiting on you" numbers.

| Role | Top | Sections and entries |
|---|---|---|
| **Board member** (Board Mode) | Dashboard, My items, Help | **Association**: overview (also: What happened, Paper mail, Signatures), Owner questions and problems, ARC review queue, Violations, Tasks and deadlines, Homes and owners, Invitations, People, Records requests. **Publish and decide**: overview, Board agenda, Manage votes and surveys, Announcements, Calendar, Documents, Resolutions and policies. **Property and vendors**: overview, Work orders, Vendors, Contracts. **Finance**: overview, Owner accounts, Invoices, Collections, Accounting, Reports. **Admin**: *Sysadmin activity*, *Settings*. |
| **Board member** (Owner Mode) | same | My home (My home, My account, My requests, Home change requests, Violation notices), Votes and meetings, Documents, Community (About the community, Community projects, Common area bookings, Vendor reviews). |
| **Manager** | same | The Board sections above without the board's decisions, then **Admin: Community settings** (read only), then a **Community** group with the owner pages. |
| **Auditor** | same | Read-only Association, Property, Finance, then **Admin: Sysadmin activity, Community settings**, then Community (includes Board and committees directly). |
| **Sysadmin** | Dashboard, Help | **Admin only**: System status, Server tasks, Keys and connections, Incidents, Site settings (Branding, Demo data). |
| **ARC reviewer** (not on the board) | same | "Committee work": ARC review queue only, plus the owner menu. |
| **Committee member** (not on the board) | same | The plain owner menu. The committee is reached through About the community. |
| **Owner** | same | My home, Votes and meetings, Documents, Community. No board or admin pages. |

What the Admin entries hold:

- **Settings** (board, hub with 15 tiles): Community setup (the wizard), Community settings (every rule), ARC request types, ARC approval wording, Home neighbors, Letters and certificates, Paper mail settings, Common area booking rules, Branding, Features, Contact retention, Board permissions, Records retention, Export configuration, Demo data.
- **Sysadmin activity**: the audit trail of what sysadmins did, plus server task history for a board member.
- **System status** (sysadmin only; a board member gets "no access"): health, backups, restart, Server tasks, Keys and connections, Incidents, Invitations re-send, Suspended logins.
- **Committees page**: Landscaping, Social, Welcome, and the "New committee" form (board only). Its members' pages hold discussions, events, tasks, surveys, documents and (for the board) Change settings, Appoint a member, Retire committee.

Screenshots (`docs/reviews/admin-menu/`): `phone-menu-board.png`, `phone-menu-sysadmin.png`, `desktop-settings-hub-board.png`, `desktop-system-status-sysadmin.png`, `desktop-committee-board.png`, `desktop-committee-member.png`, `desktop-board-and-committees-owner.png`.

## 3. Where people are likely to click wrong, and why

1. **"Admin" for a board member** is the last section and holds only community rules and a sysadmin log, not the "administration" people expect (people, homes, invitations live under Association). Someone looking for a setting often opens Association first, and someone looking for "who changed this" opens Admin or What happened.
2. **Admin > Settings > Settings.** The section and its one real entry share a name. On a phone the section's count badge (the 3 in `phone-menu-board.png`) belongs to Settings, which hides one tap down.
3. **Four near-identical names**: *Settings* (board hub), *Site settings* (the same address for a sysadmin, holding only Branding and Demo data), *Community settings* (the rule list), *Community setup* (the wizard). One word apart, three different jobs.
4. **A flat list of 15 tiles** in Settings with no headings. Branding and Features sit between "Contact retention" and "Board permissions". Settings about letters, mail, ARC and bookings are spread, not grouped by what they affect.
5. **Sysadmin activity vs What happened.** Two audit-style pages in two sections (Admin and the Association overview). "Sysadmin activity" also shows a board member Server tasks history, which the board cannot start.
6. **Committees are invisible on the Board side.** A board member who wants to create a committee or appoint a member goes Community > About the community > Board and committees > New committee or the committee's name. In Board Mode that path leaves the Board menu (Owner and Board menus switch).
7. **Setup and running mixed on one page.** The committee page shows one "BOARD" cue panel (Change settings), End buttons and Appoint next to Discussions and Tasks (see `desktop-committee-board.png`). A committee member sees the same page without those, so the board member sees clutter and the member cannot tell what the board controls.
8. **Same names, two places.** Announcements, Calendar, Documents, and Resolutions and policies exist on the Board side (create and manage) and the Owner side (read). They look the same in the menu list. For a manager or auditor both sets show in one menu.
9. **A sysadmin and a board member see different Admin**, but the same word. A sysadmin who is also on the board sees both sets mixed.
10. **Wording**: "Kind" appears as a label on the committee page and in tiles (ARC request types: "Kinds of…"). Item 17 of the list already covers this; use "type".

## 4. Proposed menu tree

Plain names, US English, "type" not "kind". Grouping follows *who does the work*, not who built the page.

**Board side (Board Mode and staff)**

- Dashboard, My items, Help (unchanged)
- **Association** (unchanged, plus):
  - **Committees** (new entry, board only): list, New committee, each committee's Settings, Members and Retire. This is the *setup* side only.
  - Sysadmin activity moves here beside What happened and is renamed **Sysadmin activity log**.
- **Publish and decide**, **Property and vendors**, **Finance**: unchanged.
- **Settings** (replaces the Admin heading for the board; one entry, no "Admin > Settings"). Its page is grouped under headings instead of 15 loose tiles:
  - *Setup*: Setup guide (the wizard), Community settings (the rules).
  - *Home requests (ARC)*: ARC request types, ARC approval wording, Home neighbors.
  - *Letters and mail*: Letters and certificates, Paper mail settings.
  - *Places and bookings*: Common area booking rules.
  - *Records and privacy*: Records retention, Contact retention.
  - *Look and features*: Branding, Features.
  - *Board rules and backup*: Board permissions, Export configuration.

**Sysadmin**

- **Server** (replaces "Admin"): System status, Server tasks, Keys and connections, Incidents.
- **Site settings** stays a sysadmin entry (Branding, Demo data). Branding also stays on the board's Settings page, under *Look and features*.

**Manager and auditor**: **Settings** with Community settings only (read only), same name as the board's, so the heading stops changing meaning.

**Homeowner side**

- **My committees** (new entry, shown only to people who are on a committee): opens each committee's workspace (discussions, events, tasks, surveys, documents, sender-name proposal). No setup controls.
- **Board and committees** (About the community) stays as the read-only "who serves" list for every resident.

## 5. What must stay separate, and why

- **Committee setup (Board) vs running (Homeowner).** A committee can have no board member, so a member must reach the workspace without any board page. Setup needs `committee.manage`, which is a board power (CLAUDE.md: the manager never decides; appointing is a board act). They stay two pages with two permissions.
- **Server vs Settings.** Sysadmin pages are server tasks and keys (`system.*`). A board member may read the activity log but must never reach Keys (CLAUDE.md, D93). One merged "Admin" would invite a board member into pages that answer "no access" (they get that now on System status).
- **Sysadmin activity log vs What happened.** The first is the oversight trail of the people who run the server and must stay readable by the board and auditor; the second is business activity for the board. Placing them side by side is fine; merging them would blur who can read what.
- **Manage vs read pages** (Announcements, Documents and the rest on both sides). They have different permissions and different audiences; Homeowner/Board Mode (D116) is presentation only. Only the names and labels should help tell them apart (for example "Manage announcements" on the Board side).
- **Community setup (wizard) and Community settings (rules).** The wizard is a guided path and the rules page is the reference list with citations; both stay, and only the wizard's name changes.

## 6. Pages that would merge or move (needs your approval)

| Change | Type | Why it matters |
|---|---|---|
| New board-side **Committees** page (setup only) split from the workspace | **Move** (part of the committee page) | Owner request 2026-12-04; needs your OK to remove setup controls from the shared page |
| New **My committees** entry for members | Add | A member with no board seat has no menu route today |
| Sysadmin activity moves from Admin to Association | **Move** | Frees the board's Admin heading |
| Admin heading for board, manager and auditor becomes **Settings**; sysadmin's becomes **Server** | Rename | Fixes "Admin > Settings > Settings" |
| Settings hub regrouped under 7 headings | Re-layout, no page removed | Easier to find |
| Community setup renamed Setup guide | Rename | Removes the one-word difference with Community settings |
| Manage pages renamed (for example "Manage announcements") | Rename | Tells them apart from the owner pages |
| **No page is removed or merged** in this proposal | | |

## 7. Before and after

| Question | Today | Proposed |
|---|---|---|
| Board member wants to add a committee | Community > About the community > Board and committees > New committee (leaves Board Mode) | Association > Committees > New committee |
| Board member wants to change a rule or letter wording | Admin > Settings > a flat list of 15 tiles | Settings > the right heading |
| Board member wants to see what the sysadmin did | Admin > Sysadmin activity | Association > Sysadmin activity log |
| Sysadmin looks for backups | Admin > Server tasks | Server > Server tasks |
| Committee member wants the workspace | Community > About the community > Board and committees > committee | My committees > committee |
| Manager looks for rules | Admin > Community settings | Settings |
| Board's Admin entries | 2 (one named Settings) | no Admin; Settings is one entry |
| Menu clicks to start a committee | 4 | 3, and stays in Board Mode |

## 8. Questions for you

1. Do you want the board's **Admin** heading dropped in favor of **Settings** (section renamed), as proposed?
2. Is moving **Sysadmin activity** to Association right, or should the board keep it with Settings?
3. Is **My committees** (members only) the right name and place for the workspace?
4. Is **Setup guide** an acceptable new name for the wizard?

Any answer other than "yes" goes into the next release's scope; the build would also add tests for each menu (menu label equals page heading, cross-owner access, the URL matrix, the Setup wizard guard) and the regression catalogue entries.

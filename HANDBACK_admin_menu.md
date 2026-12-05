# Hand-back: admin_menu (0.78.0)

Branch: `claude/b078-admin-menu` (last commit: see `git log -1` on the branch; the final hand-back message names it).
Built from `origin/main` at 0.77.0. Owner-approved proposal (2026-12-05, "Yes" to all four questions) copied to `docs/reviews/admin-menu-proposal.md` with its screenshots in `docs/reviews/admin-menu/`; after-screenshots (Playwright, desktop 1366 px and phone 390 px) in `docs/reviews/admin-menu-after/`.

## What was built (proposal section 4; section 5 kept apart)

- **Board, manager, auditor: "Admin" is gone.** The board's **Settings** is one work section whose heading is the hub's own link with no rows (no Admin > Settings > Settings; phone drawer shows "SETTINGS" with no chevron). The manager and auditor read **Settings > Community settings** (read-only, permissions unchanged).
- **The board's Settings page** is grouped under the 7 headings: Setup (the Setup guide card and Community settings); Home requests (ARC); Letters and mail; Places and bookings; Records and privacy; Look and features; Board rules and backup (`navigation.SETTINGS_GROUPS`, a test keeps every hub page in exactly one group). Branding, Features and Contact retention are tiles again under their headings (they were hidden behind the setup steps).
- **Sysadmin activity log** (renamed) moved from Admin to the Association overview beside What happened; board and auditor only, as before. The auditor's start page gains a tile for it (it left their sidebar).
- **Association > Committees** (`/board/committees/`, `committee.manage`, board only): every committee, New committee, and each committee's setup page `/board/committees/<pk>/` (settings: type, sender name, budget line; accept or decline a proposed sender name; members, Appoint and End; Retire or Reactivate). Same services and permissions; setup actions return to the setup page. The shared workspace keeps discussions, events, tasks, surveys, documents and the members' "Propose a sender name"; its setup controls are gone (the board sees one "Settings and members" link). The sender-name My items row now opens the setup page.
- **My committees** (`/committees/mine/`, new action `committee.mine` = current committee members only): Community menu entry and page listing only the person's own current, active committees, each opening its workspace. Board and committees stays the read-only list (its "New committee" button now opens the board's Committees page).
- **Old address:** `/committees/` forwards the board to Committees and a member to My committees; the manager and auditor keep the read-only list there.
- **Sysadmin: "Admin" is now "Server"**: System status, Server tasks, Keys and connections, Incidents, then Site settings. A sysadmin on the board keeps Server tasks and Incidents as their own entries (a menu fix so an entry further down is never swallowed as another entry's subpage).
- **"Setup guide"** replaces "Community setup" wherever shown: menu tile, headings, breadcrumbs, page titles, help text, My items ("Finish the Setup guide"), the board email when setup mode ends, audit labels, the install script's closing message, the manuals and glossary. URLs and code names unchanged. Community settings keeps its name.
- **Manage names:** Manage announcements, Manage calendar, Manage documents, Manage resolutions and policies in the menu and overview tiles, and as the page heading with `?manage=1` for someone with the manage permission (`{% page_label %}`); the owners' pages keep their names.
- "Type" not "kind" in text touched ("Committee type", "Types of home improvement project", "each type of document", the workspace's Type row and Social note).
- Docs: `docs/claude/ui-navigation.md` (new 0.78.0 paragraph), `docs/glossary.md` (Settings, Setup guide, Site settings, new rows), manuals' menu paths.

## Owner choices I made (conservative; please confirm)

1. **Sysadmin activity log is an overview page, not a sidebar row** (like What happened beside it). Board: Association heading > Sysadmin activity log. Auditor also gets a start-page tile.
2. **Site use and Microsoft Clarity** (added in 0.77.0, not in the proposal's list) sit under **Records and privacy**; **Demo data** (sysadmins on demo portals) under **Board rules and backup**.
3. The committee setup page's heading is "<Committee name>: setup"; the board reaches it from Committees or the workspace's "Settings and members" link. The workspace keeps its neutral mode (no forced mode switch).
4. Icons: Committees "layers", My committees "leaf" (no two drawn entries share an icon).

## New lines for regression/ids/unit.yaml (integrator numbers them)

```
"core/tests/test_admin_menu_078.py::test_board_mode_tree"
"core/tests/test_admin_menu_078.py::test_board_owner_mode_tree_has_no_work_sections"
"core/tests/test_admin_menu_078.py::test_board_member_on_a_committee_gets_my_committees_in_owner_mode"
"core/tests/test_admin_menu_078.py::test_manager_tree"
"core/tests/test_admin_menu_078.py::test_auditor_tree"
"core/tests/test_admin_menu_078.py::test_sysadmin_tree"
"core/tests/test_admin_menu_078.py::test_sysadmin_on_the_board_keeps_server_tasks_and_incidents"
"core/tests/test_admin_menu_078.py::test_arc_reviewer_tree"
"core/tests/test_admin_menu_078.py::test_committee_member_not_on_the_board_tree"
"core/tests/test_admin_menu_078.py::test_owner_tree_has_no_committees_or_settings"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[board]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[manager]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[auditor]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[sysadmin]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[arc]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[member]"
"core/tests/test_admin_menu_078.py::test_menu_label_equals_the_page_heading[owner]"
"core/tests/test_admin_menu_078.py::test_overview_tiles_match_headings"
"core/tests/test_admin_menu_078.py::test_shared_pages_keep_the_owner_name_without_manage"
"core/tests/test_admin_menu_078.py::test_settings_page_groups"
"core/tests/test_admin_menu_078.py::test_every_settings_page_is_in_exactly_one_group"
"core/tests/test_admin_menu_078.py::test_manager_and_sysadmin_keep_their_plain_pages"
"core/tests/test_admin_menu_078.py::test_the_wizard_is_called_setup_guide"
"core/tests/test_admin_menu_078.py::test_sysadmin_activity_log_permissions_unchanged"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[manager]"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[auditor]"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[sysadmin]"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[owner]"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[member]"
"core/tests/test_admin_menu_078.py::test_committee_setup_pages_refuse_non_board[arc]"
"core/tests/test_admin_menu_078.py::test_board_creates_a_committee_from_the_setup_page"
"core/tests/test_admin_menu_078.py::test_board_setup_page_appoints_ends_and_retires"
"core/tests/test_admin_menu_078.py::test_workspace_has_no_setup_controls_for_a_member"
"core/tests/test_admin_menu_078.py::test_workspace_for_the_board_links_to_setup_only"
"core/tests/test_admin_menu_078.py::test_member_cannot_use_the_setup_actions"
"core/tests/test_admin_menu_078.py::test_my_committees_lists_only_my_current_committees"
"core/tests/test_admin_menu_078.py::test_my_committees_goes_when_the_membership_ends"
"core/tests/test_admin_menu_078.py::test_my_committees_refuses_staff_without_a_committee"
"core/tests/test_admin_menu_078.py::test_committee_mine_is_members_only"
"core/tests/test_admin_menu_078.py::test_old_committees_address_redirects"
"core/tests/test_admin_menu_078.py::test_sender_name_item_opens_the_setup_page"
```

The URL matrix's parametrized ids gain `my_committees`, `committees_manage` and `committee_manage` (`core/tests/test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data[...]` and `test_anonymous_visitors_are_sent_to_sign_in[...]`); add those ids as the matrix's own entries are added today.

## regression/manual.yaml entries (MAN-580..584; the catalogue matches these keys)

```yaml
- key: admin menu board and sysadmin on a real phone
  check: "On a real phone (about 390 px), the board's drawer shows Association (with Committees), Publish and decide (Manage … names), Property and vendors, Finance and SETTINGS as one link with no chevron; the sysadmin's shows SERVER with System status, Server tasks, Keys and connections, Incidents and Site settings; nothing reads Admin (MAN-580)."
  steps: "Sign in as a board member, open Menu, scroll to the end; tap Settings. Sign in as the sysadmin, open Menu."
  last: "not done yet"
- key: admin menu a sysadmin on the board
  check: "A sysadmin who is also on the board sees Server (with Server tasks and Incidents as entries) and Settings, and Association > Sysadmin activity log on the Association overview (MAN-581)."
  steps: "First officer login; Board Mode; open Server tasks from the menu, then the Association overview."
  last: "not done yet"
- key: board settings page grouped under headings
  check: "The board's Settings page reads Setup (Setup guide card, Community settings), Home requests (ARC), Letters and mail, Places and bookings, Records and privacy, Look and features, Board rules and backup, on desktop and phone (MAN-582)."
  steps: "Board login; Settings; check each heading's tiles open their pages."
  last: "not done yet"
- key: committee setup moved to the board side
  check: "Association > Committees creates a committee, changes its type and sender name, decides a proposed sender name, appoints and ends members and retires it; the committee's workspace shows none of these to a member who is not on the board (MAN-583)."
  steps: "Board login: Association > Committees > New committee; Settings and members. Then a committee member's login: My committees > the committee."
  last: "not done yet"
- key: my committees for a committee member
  check: "A homeowner on one committee sees My committees in the Community menu listing only that committee; after the board ends the membership the entry is gone (MAN-584)."
  steps: "Member login; Menu > Community > My committees; board ends the membership; reload."
  last: "not done yet"
```

## CHANGELOG lines (owner-facing)

- The board's "Admin" menu heading is now "Settings": one link straight to the Settings page, which groups its pages under seven headings (Setup; Home requests (ARC); Letters and mail; Places and bookings; Records and privacy; Look and features; Board rules and backup). The manager and auditor find Community settings under Settings.
- The sysadmin's "Admin" menu heading is now "Server" (System status, Server tasks, Keys and connections, Incidents, Site settings).
- Sysadmin activity is now the "Sysadmin activity log", on the Association overview beside What happened.
- New Association > Committees for the board: create committees, change their settings, decide proposed sender names, appoint and end members, retire them. A committee's own page keeps its work (discussions, events, tasks, surveys, documents) without the board's setup buttons.
- New "My committees" in the Community menu for people on a committee, opening each committee's page.
- The Community setup wizard is now called the "Setup guide".
- The board's menu reads Manage announcements, Manage calendar, Manage documents and Manage resolutions and policies, so they are not confused with the owners' pages of the same name.

## Tests run

- `core/tests/test_admin_menu_078.py` (41 tests) and every existing test that asserted the old labels, menus, committee page or wording (nav streamline, D145 menus, D-MENUS, board cues, modes, menu 0.43, UX nav, server tasks reach, walkthrough 041/043/052/053/flow, URL matrix, committees, social committee, committee events and surveys, events 0.77, sender-name item, setup wizard and guard, install, US English, phone layout, form grid): all pass after updates.
- Full suite (`pytest -n 8`, 45 min): 13,881 passed, 6 skipped; one more old assertion (`core/tests/test_finance_overview.py::test_hub_tiles_show_their_own_counts_and_sum_to_the_bubble`, read the flat tile list) updated and passing; 28 tests that use `caplog` errored only because I ran with `-p no:logging` and all 28 pass when rerun normally.
- `python3 regression/run.py --stage ci`: pass 14, fail 0.
- `ruff check .` and `ruff format --check .`: clean except a pre-existing E501 on main in `community/tests/test_config_transfer.py:32` (not touched).
- Playwright: board, sysadmin and committee-member menus, Settings, Committees, a committee's setup page, the workspace and My committees at 1366 px and 390 px; no horizontal overflow at 390 px.

## Left undone / notes

- Screenshots use a small fictional dataset (factories), not the full Oak Creek demo: `seed_demo` failed in this container on an email-health write unrelated to this work.
- The docs/manual menu paths were updated by search and replace only; item 1 (the full documentation pass) should re-read them.

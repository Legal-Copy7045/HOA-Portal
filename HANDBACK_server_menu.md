# Handback: Server below Community for the board (b084, for 0.84.0)

Owner 2026-12-07, refined: for a login holding a board seat the menu reads work sections (Association, Publish and decide, Property and vendors, Finance), then Community (and My home where shown), then **Settings**, then **Server**, then My profile.

## What changed
- `core/navigation.py` `build()`: for `policy.BOARD` in the groups, Settings and Server are lifted out of `work_sections` into a new `tail_sections` (Settings, then Server); the `sections` list is reordered the same way. They stay work sections (Board badge, counts, open rules, `work_count`). Nothing else changes for the manager, auditor, ARC reviewer, owners, or a sysadmin who is not on the board (`tail_sections` is empty; same order as before).
- `templates/base.html`: after the personal group, a `nav-work nav-work-tail` group (`data-testid="nav-tail"`) draws `tail_sections`; in Board Mode (no Community) it follows Finance, so Board Mode and Homeowner Mode show the same sections as before.
- Phone drawer is the same markup, so it follows. Tab bar, bubbles and counts are unaffected (counts still read the same sections). The Help page builds its menu guide from `SECTIONS`, not drawn order, so it needed no change.
- Docs: `docs/claude/ui-navigation.md` Sidebar line, `docs/decisions.md` D100 addendum, `docs/manual/board.md`, `docs/manual/sysadmin-setup.md`. Catalogue: `regression/catalogue/server_menu_084.yaml`.
- Not touched: VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml, RUNS.md.

## Tests
New `core/tests/test_server_menu_084.py`:
- `test_community_then_settings_then_server_for_a_board_sysadmin`
- `test_board_mode_and_homeowner_mode_keep_their_sections`
- `test_a_board_member_who_is_not_a_sysadmin_has_settings_last`
- `test_a_sysadmin_who_is_not_on_the_board_keeps_the_old_order`
- `test_manager_and_auditor_have_no_tail`

Updated: `core/tests/test_menu_d145.py::test_the_board_sidebar_groups`, `core/tests/test_board_cues.py::test_work_sections_sit_under_one_board_heading` (Settings now in `tail_sections`).

Note: a board member who also has a home gets the Homeowner/Board switch, so Community and Server are never on one screen for them (Board Mode: work, Settings, Server; Homeowner Mode: personal only). The Community-then-Server order shows for a board member with no home (the usual board-sysadmin).

## Manual check (for regression/manual.yaml, not added by me)
Sign in as a board member with no home of their own (and as a board member who is also a sysadmin), desktop and phone: the menu reads the work sections, Community, Settings, Server, then My profile; the Server badge and count still show. Sign in as a sysadmin who is not on the board: Server is still first, unchanged.

## Second request (owner 2026-12-08): tighter menu, no "Manage " prefix
1. **Spacing** (CSS only, `static/css/site.css`, a block at the end under `@media (min-width: 821px)`): desktop entries and section headings 44px to 32px, gaps between sections .9rem to .6rem (work group 1.1rem to .8rem), hub chevron 44px to 36px. The phone drawer (820px and under) is untouched, so it keeps 44px targets; focus outlines and heading sizes are unchanged.
2. **Labels**: Publish and decide now reads Votes and surveys, Announcements, Calendar, Documents, Resolutions and policies (`core/navigation.py` menu and overview tiles, `core/nav_labels.py`). The page headings and breadcrumbs follow, since label = h1 is one function; `voting.html` hint and `voting_views` heading follow. A menu that draws both sides (manager, board with no home) still drops the Community twin (`_drop_board_tool_twins`, unchanged).
3. **Tests**: new `test_no_two_sidebar_entries_share_a_label_in_any_role_or_mode` and `test_publish_and_decide_has_no_manage_prefix` in `core/tests/test_server_menu_084.py` (board+sysadmin, board with and without a home in both modes, manager, auditor, sysadmin, ARC, owner). Updated for the new names: test_admin_menu_078, test_menu_d145, test_menus_d_menus, test_modes (two assertions that "Votes and surveys" is absent for owners/Homeowner Mode were now wrong, replaced by "Publish and decide" absent / `voting_manage` absent), test_walkthrough_052_nav. 456 menu/layout/walkthrough/mode/glossary tests pass; `run.py --stage ci` 14/14.
4. **Docs**: ui-navigation.md, governance.md, glossary.md (two rows reworded), decisions.md (Addendum 2), manual board.md, manager.md, feature-index.md.

**For the coordinator**: `regression/ids/walkthrough.yaml` holds walkthrough check IDs built from the old labels (e.g. WALK-11380 "menu \"Manage announcements\" ..."); I may not edit regression/ids, so the next walkthrough run will mint new IDs for the renamed entries and the old ones will go unmatched. `regression/manual.yaml` lines ~969 and ~1117 and a few catalogue descriptions (`admin_menu_078`, `menus_d_menus`, `board_actions_068`, `fixes_052`) still say "Manage ...", also left alone. `docs/manual/README.md` line 52 and `docs/claude/governance.md` use the older section names already and were not otherwise changed.

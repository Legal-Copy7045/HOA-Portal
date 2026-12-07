# Handback: Our community (0.81.0)

Owner request 2026-12-06 (approved): an "Our community" button on the homeowner home and an "Our community" page. Branch `claude/b081-our-community`, from `main` at v0.80.0. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml and RUNS.md are untouched (yours). Nothing in `arc/`.

## What changed

- **Button** (`core/dashboard_zones.owner_tasks`): key `community`, "Our community", sub "Neighbors, committees and what's going on", short sub "What's going on", icon `users`, right after "Update my phone and email"; only for someone with the new permission `community.overview`.
- **Even grid** (`core/dashboard_zones.even_grid`, called from `core/dashboard.py` after the balance button is dropped): if the count of non-wide buttons is odd, the last one spans the row. With the balance card the owner grid reads ARC | Board decisions, Phone and email | Our community, Get help (wide). A tenant (no ARC, no balance) has Board decisions | Phone and email, Our community (wide), Get help (wide). I chose spanning over leaving a half-empty row.
- **Permission** `community.overview`: COMMUNITY (owners, contacts, tenants, board, manager, ARC reviewer, auditor). Not former owners or a sysadmin-only login. Listed in `core/role_map.py`. Each card also checks its own page's permission and feature, so this permission opens only the page shell.
- **Page** `/community/our-community/` (name `our_community`, `core.hub_views.our_community`, builder `core/our_community.py`, template `templates/core/our_community.html`). Its cards use the dashboard's card classes, one column on a phone. Each card is drawn only where `policy.can` allows its linked page and `core.features` has that page's feature on:
  - **Coming up**: the Calendar's own rows (`dashboard_zones.calendar_rows`, already scoped by audience) for the next 21 days, up to 6. Each row links to its page, with RSVP (`#rsvp`, if RSVP is on and the viewer has `event.rsvp`) and What to bring (`#bring`, for an event a committee hosts and a viewer with `event.bring`).
  - **Have your say**: open formal votes and elections (`vote.view`, features votes/elections) and open surveys (`surveys.visible_surveys`, audience-checked), with the closing date.
  - **Committees**: `governance.services.committees_public`, which already backs Board and committees, so it shows the same names. Each row has the purpose and members' names, a link into the space only where `can_view_committee` allows, and the existing "Message the committee" POST for a social committee (the same condition as on its events). No new governance.
  - **Neighbors**: a count only, from the new `community.services.directory_count()` (distinct current owners with `in_directory`), linking to the owner directory. No names (owner decision).
  - **Places to book**: `reservations.bookable_areas()`, with Book (to the bookings page) only for `reservation.request`.
  - **Community projects**: the new `operations.capital_projects.owner_titles(3)` (owner-visible, not cancelled, title and status) with See all N.
  - **Latest announcements**: `Announcement.objects.for_user`, not expired, newest 3, with See all.
- **Menu**: "Our community" (`users` icon) in the Community section, and first in the owners' Community group (`OWNER_GROUPS`).
- Fixed wording carries `clarity_unmask`. Names, titles and counts do not. US English; no script or command named.
- No new feature switch, so the setup wizard is unchanged.

## Files

New: `core/our_community.py`, `templates/core/our_community.html`, `core/tests/test_our_community.py`, `regression/catalogue/our_community_081.yaml`, this file.
Changed: `core/policy.py`, `core/role_map.py`, `core/urls.py`, `core/hub_views.py`, `core/navigation.py`, `core/dashboard_zones.py`, `core/dashboard.py`, `community/services.py` (directory_count), `operations/capital_projects.py` (owner_titles); tests `core/tests/test_url_matrix.py` (our_community in NAMES_AND_OFFICES), `core/tests/test_query_budget.py` (owner 64, board 183: measured 62 and 181, plus 2), `core/tests/test_nav_streamline.py`, `core/tests/test_owner_decisions_d144.py`, `community/tests/test_authorization.py` (MEMBER_READS).

## New test node ids (to number)

core/tests/test_our_community.py:
- test_the_button_follows_phone_and_email
- test_owner_home_grid_reads_arc_decisions_contact_community_then_help
- test_even_grid_spans_the_last_narrow_button_only_when_odd[1..5]
- test_a_tenants_home_grid_is_even
- test_no_button_without_the_permission
- test_our_community_leads_the_owners_community_group
- test_a_tenant_has_it_in_the_menu
- test_anonymous_is_sent_to_sign_in
- test_every_community_role_may_open_it_and_a_former_owner_may_not
- test_owner_sees_every_card_with_the_features_on
- test_a_switched_off_feature_hides_its_card
- test_votes_and_surveys_off_hides_have_your_say
- test_a_tenant_sees_no_neighbors_and_cannot_book_for_nothing
- test_neighbors_is_a_count_and_never_names
- test_directory_names_never_appear_on_the_page
- test_committees_show_purpose_members_and_the_open_link_for_members
- test_a_social_committee_offers_message_the_committee
- test_coming_up_lists_events_with_rsvp_and_board_only_events_stay_hidden
- test_have_your_say_lists_open_votes_only
- test_projects_and_news_are_short_lists_with_see_all
- test_places_to_book_have_a_book_link_for_those_who_may_book
- test_owner_a_sees_nothing_of_owner_bs_home

core/tests/test_url_matrix.py (parametrized by the new name): test_board_and_committees_shows_names_and_offices_only[our_community], plus test_every_named_url_is_classified.

## Catalogue

`regression/catalogue/our_community_081.yaml` (six features: button and grid, menu, who may open and cards by role and feature, card contents, no neighbor names, query budget).

## Suggested manual check (regression/manual.yaml)

"Our community on a phone and a desktop: sign in as an owner and as a tenant. On the home, the task buttons read two to a row with no half-empty row, and Our community follows Update my phone and email. Open it: each card reads clearly in one column on the phone; RSVP and What to bring jump to the event's sections; Book opens Common area bookings; no neighbor's name appears outside the committee member lists."

## Docs and help (coordinator addition 2026-12-07)

- `docs/manual/owners.md`: the menu table has Our community; the dashboard section describes the task buttons and the even grid; a new section, "Our community", covers every card and who sees it; the community pages table has a row.
- `docs/manual/feature-index.md`: a row for Our community.
- In-portal help (`community/help.py`, "Community events and the social committee" topic): one line saying Our community lists the coming events with RSVP and What to bring links.

## Persona scenarios for the 0.83.0 suite

Features on unless stated. Each is "role: steps -> expected".

1. **Owner (one home, balance shown)**: sign in, home -> the buttons read ARC | Board decisions, Phone and email | Our community, Get help (wide); click Our community -> all seven cards; Neighbors reads "N neighbors share..." with no names; the Owner directory link opens the directory.
2. **Owner, phone (390 px)**: same steps -> cards in one column, no horizontal scroll; the button shows the short sub "What's going on".
3. **Tenant**: home -> no ARC or balance button; Our community spans its row and Get help spans the next; open the page -> Coming up, Have your say (surveys only, no formal votes), Committees, Places to book with Book, Community projects, Latest announcements; **no Neighbors card**; typing /community/directory/ is refused.
4. **View-only contact**: open Our community -> cards shown; Places to book lists areas but no Book; RSVP and What to bring are absent (no event.rsvp or event.bring); no Message the committee.
5. **Authorized contact**: same cards as the owner, including Book, RSVP and What to bring.
6. **Committee member (owner)**: their committee's name links to its space; another committee's name is plain text.
7. **Social committee exists**: as an owner, Message the committee posts and opens their own conversation with it; as the auditor, no such button.
8. **Board member in Homeowner Mode**: the Community menu leads with Our community; the page shows the same cards as an owner, each committee linked (committee.view_all); a board-only event is not listed in Coming up unless they can see it on the Calendar.
9. **Manager / auditor (no home)**: open Our community from the Community menu -> cards for their permissions (no Book, no Neighbors for the auditor; the manager sees Neighbors).
10. **Former owner**: no button; /community/our-community/ is refused (403); not in the menu.
11. **Anonymous**: /community/our-community/ goes to sign-in.
12. **Feature switches**: turn off Committees, Owner directory, Common area reservations, Capital projects and Announcements in Settings -> Features -> those five cards disappear; turn off Votes, Elections and Surveys -> Have your say disappears; Calendar off -> Coming up disappears.
13. **Privacy**: owner A opens the page while owner B shares their details in the directory and has a board-only event and a draft vote -> B's name, B's address, any email address, the board-only event and the draft vote never appear.

## Uncertain (for the coordinator or owner)

- **Page permission**: I added `community.overview` (COMMUNITY) rather than reusing `board_committees.view`, so the page can change audience on its own later. Former owners and a sysadmin-only login get neither the page nor the button.
- **Committee member names for tenants**: the page shows them exactly where Board and committees already does (every COMMUNITY role). The brief asked for that, but tenants do see committee members' names.
- **Grid**: the odd button spans the row. If the owner prefers a single button with an empty cell, `even_grid` is the only place to change.
- **Book link** opens Common area bookings without preselecting the area (the form takes no area parameter today).
- **Have your say** lists elections taking nominations as well as those in voting. It skips votes and elections whose voting has not opened yet.
- A test note: patching `core.policy.can` with monkeypatch leaks into modules that `from core.policy import can` when they are first imported during that test. I dropped such a test for a real former-owner login. It looks worth noting in `docs/claude/development.md`.

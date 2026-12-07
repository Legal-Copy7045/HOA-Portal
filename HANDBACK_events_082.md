# Handback: events b082 (owner requests 2026-12-07)

Branch `claude/b082-events` from `main` (v0.80.0). VERSION, CHANGELOG.md, CLAUDE.md,
regression/ids/*, regression/manual.yaml and regression/RUNS.md are untouched.

## What changed

### 1. Household RSVP lists everyone in the home (bug)

**Cause.** Ownership type filtered nothing. The household (`comms.rsvp._household_person_ids`:
current owners on the deed plus the open account's authorized contacts) was right, but the form
listed only `Household.answering`, which kept **people with a portal login** who could answer
(`_may_answer(p.user, ...)`). A person with no login (here: the co-owner recorded as "sole")
was dropped silently. The POC demo produces exactly this: `community/demo/attach.py`
(reseed requester) and `demo_make_me_owner` add the requester as **Joint owner** beside a
demo owner recorded as **Sole owner** who has no login.

**Fix** (`comms/rsvp.py`, `comms/rsvp_views.py`, `templates/comms/event_detail.html`):
- `Member` gains `has_login` and `why_not`; `_member_for` decides per person. Everyone on the
  deed (any ownership type) and authorized contacts are listed. Someone **without a login** is
  answerable by the others when the event is for everyone (Audience members), or on a
  committee-only event when they are a current member of that committee; never a board-only
  event. A login that is switched off (suspended) or cannot see the event is named under
  "Also in your home" with the reason and is not answerable.
- The RSVP rows are per person (`EventRsvp.person`), so counts, the cap, the head count and
  the "Last changed by" work unchanged. Only people with a login of their own are emailed
  ("We email the other adult" shows only then).
- Other homes and the tenants' side stay out of scope (404 / `PermissionDenied`).

**Is "one sole owner + one joint owner" inconsistent?** Yes. When a second owner is added
through the board's deed-change approval, the code itself flips any remaining "sole" owner to
"joint" (`community.services._approve_owner_change`), and back to "sole" when one is left.
`record_ownership` (used by the demo attach / `demo_make_me_owner` and the board's add-ownership
page) does not, so such records can exist. The type now gates nothing in RSVPs or the bring
list. An existing pattern for board notices on the home's page (`<p class="notice">`, the
sellers' credit) was reused: `community.views.ownership_type_mismatch` shows the board
(`ownership.manage`) a warning on `lot_detail` when a "Sole owner" sits beside another current
owner, or a lone owner is "Joint". Nothing is changed. There is no page to change a type today
(`set_ownership_type` is service-only); see uncertainties.

### 2. Calendar card: no "Cancel this event"
- `templates/comms/calendar.html`: the button is removed from the card (RSVP badge, You're
  going, Cancel my RSVP and Add to calendar stay).
- The event's own page did **not** carry the button before; it now does at the top for
  `calendar.manage` (board, manager), never for meeting events (`rsvp_views._can_cancel`).
- `comms.views.event_cancel` now returns to the event page (it used to return to the calendar).

### 3. Committee asks a home to bring something
- Model: `BringItem.assignment` ("", asked, accepted, declined; `BringAssignment`) and
  `BringItem.assigned_lot` (the home). Migration `comms/migrations/0040_bring_assignments.py`
  (also the history table). Lines stay append-style: a decline sets `removed`.
- Services (`comms/social.py`): `homes_to_ask` (current owners of invited homes as
  "Name · home"; committee members only for committee-only events; not oneself),
  `assign_bring_item` (permission `may_add_for_others`: the active members of the committee
  running the event, i.e. whoever already may add lines for others; a wanted item up to what is
  left, or something else; quantity; note; line limits), `household_may_answer` (the person
  named, or anyone in that home's owners' household while the person named still owns it),
  `answer_assignment` (accept / decline), `_decline` (removes the line, frees the quantity,
  emails the committee's members), `assignment_items` (My items, one query).
  `change_bring_item` by the home accepts it ("Changed by" shows when another person of the
  home changed it); `remove_bring_item` by the home is a decline.
- Notifications: `comms.notify.send_update` (each person's routine-update choice: at once or
  weekly digest, plus push). To the person named; if they have no active login, the home's
  logins. Subject: "Asked to bring something: <event>" (no item, no name: it goes to phones);
  body: committee, what and how many, event, date, link to `event_detail#bring`. Decline:
  "Declined on the bring list: <event>" to the committee's members (not the decliner).
  In-portal: a "My home" item "Asked to bring: <item> xN" linking to the event's What to bring.
- Views/URLs (`comms/bring_views.py`, `comms/urls.py`): new POST `event_bring_assign`
  (`calendar/<pk>/bring/ask/`); accept/decline reuse `event_bring_action` (`.../accept/`,
  `.../decline/`). Out of scope is 404 everywhere.
- Page: committee panel "Ask a home to bring something"; the home sees a box "The … committee
  asked your household to bring:" with Accept / Decline; the line shows
  "Asked by the committee · waiting for an answer / accepted" only to that home and the
  committee (`templates/comms/_bring_asked.html`). Everyone else sees the line as before
  (names are public within the community, D96; "Added by <member>").
- Audit (ids only): `event.bring_assigned` {line_id, lot_id, person_id, quantity,
  committee_id, want_id?}; `event.bring_assignment_accepted` / `_declined` {line_id, lot_id,
  by_person_named}; `event.bring_changed` adds `by_household` when another person of the home
  changed it.

### Docs and help
- `docs/claude/governance.md`: new "Events b082" entry.
- `docs/manual/owners.md`: new section "Events: RSVP for your household and what to bring";
  Calendar row updated. `docs/manual/board.md`: Cancel an event, the ownership-type warning,
  asking a home to bring something.
- In-portal help `community/help.py` (topic community-events): household RSVP wording, being
  asked to bring something, the committee's Ask a home.

## Files
comms/models.py, comms/migrations/0040_bring_assignments.py, comms/rsvp.py,
comms/rsvp_views.py, comms/social.py, comms/bring_views.py, comms/urls.py, comms/views.py,
community/views.py, community/help.py, core/my_items.py, templates/comms/event_detail.html,
templates/comms/calendar.html, templates/comms/_bring_asked.html (new),
templates/community/lot_detail.html, core/tests/test_url_matrix.py,
core/tests/test_walkthrough_068_words.py (calendar no longer has the button; the event page
does), comms/tests/test_events_082.py (new), regression/catalogue/events_082.yaml (new),
docs/claude/governance.md, docs/manual/owners.md, docs/manual/board.md.

## New test node ids (comms/tests/test_events_082.py)
- test_household_rsvp_lists_both_owners_whatever_their_ownership_type
- test_every_ownership_type_counts_as_the_household[types0..2]
- test_one_owner_answers_for_the_owner_without_a_login
- test_nobody_answers_for_another_homes_owner_without_a_login
- test_an_owner_without_a_login_is_not_answered_for_on_a_committee_only_event
- test_an_authorized_contact_without_a_login_is_in_the_household
- test_the_board_is_warned_when_ownership_types_disagree
- test_the_calendar_card_has_no_cancel_button_and_the_event_page_does
- test_a_committee_member_asks_a_home_and_the_person_is_emailed (notification + audit)
- test_something_else_can_be_asked_too
- test_only_the_committee_running_the_event_may_ask[ann|outsider|board]
- test_the_person_must_own_the_home_named
- test_the_household_sees_it_in_my_items_and_on_the_event_page (cross-owner view)
- test_the_other_owner_accepts_and_it_leaves_my_items
- test_changing_it_answers_it
- test_a_decline_takes_it_off_and_emails_the_committee
- test_removing_an_asked_line_is_a_decline
- test_another_home_cannot_answer_or_change_it[bea|outsider]
- test_after_a_sale_the_new_owners_do_not_inherit_the_ask (ownership transfer)
- test_a_committee_only_event_asks_only_its_members
- test_the_ask_form_is_shown_to_the_committee_only

Also: core/tests/test_url_matrix.py `event_bring_assign` ("POST", "event") feeds
test_owner_a_cannot_reach_owner_b_data[event_bring_assign] and
test_anonymous_visitors_are_sent_to_sign_in[event_bring_assign]; updated
core/tests/test_walkthrough_068_words.py::test_calendar_separates_my_rsvp_from_cancelling_the_event.

## Catalogue
`regression/catalogue/events_082.yaml` (five features; `since: "0.82.0"`, assumed from the
branch name: please set the real release).

## Suggested manual checks (for regression/manual.yaml; not added here)
1. Household RSVP on desktop and phone: a home with a joint owner (login) and a sole owner
   (no login): both listed, "not in the portal · you answer for them", save, totals.
2. Board home page warning wording for a sole + joint pair, and for a lone joint owner.
3. Calendar list on desktop and phone as board: no Cancel on cards; the event page's Cancel
   this event asks to confirm and returns to the event.
4. Ask a home to bring something: the email as received (plain text and digest line), the
   My items entry on the dashboard, the Accept / Decline box on a phone.
5. Decline email to the committee's members as received.

## Persona scenarios for the 0.83.0 persona suite
1. **Joint owner (login) with a co-owner without a login** — open a community event → RSVP:
   both names listed, the co-owner "not in the portal"; answer Going for both + 1 kid → totals
   +3; no email sent (co-owner has none); "Last changed by" shows the joint owner.
2. **Two owners with logins, types sole + sole** — owner A answers for B → B emailed "Your
   RSVP"; B changes A back → A emailed. Side effect: audit `event.rsvp_household_saved`
   (counts only).
3. **Owner of another home** — posts an answer naming the first home's co-owner → 404, nothing
   saved.
4. **Owner on a committee-only event (member) whose co-owner is not a member** — co-owner shown
   under "Also in your home (not invited to this event)", not answerable.
5. **Board member** — Homes and owners → the home with sole + joint → warning shown; nothing
   changes; a consistent home shows none.
6. **Board member / manager** — Calendar: no Cancel this event on any card; open the event →
   Cancel this event → confirm → back on the event page, crossed out; people going emailed.
   **Owner** — no button on either page; POST to cancel → 403/404.
7. **Social committee member** — event page → Ask a home to bring something → choose
   "Ann · 10 Maple Row", Folding chairs, 4 → line on the sheet "Added by" them, status
   "waiting"; Ann emailed (or digest); audit `event.bring_assigned` with ids only; remaining
   count down by 4.
8. **Ann (asked)** — dashboard/My items "Asked to bring: Folding chairs x4" → event page box →
   Accept → status accepted; item leaves My items; audit `..._accepted`.
9. **Ann's co-owner** — changes the quantity to 2 → accepted, "Changed by" co-owner; the
   remaining count updates.
10. **Ann** — Decline (or Remove) → line off the list, quantity freed, committee members emailed
    "Declined on the bring list", audit `..._declined`.
11. **Another homeowner** — sees the line as an ordinary line with names; no status, no
    Accept/Decline; POST accept/decline/change → 404.
12. **Board member not on the committee / owner** — no Ask panel; POST to `event_bring_assign`
    → 404.
13. **After a sale of Ann's home** — the buyer sees no ask in My items and cannot answer it.

## Uncertainties
- No page exists to correct an ownership type (`community.services.set_ownership_type` has no
  view). The warning says "Check the deed"; correcting it today means ending and re-recording
  the ownership. A small board action to change the type (audited, never one's own home) may be
  wanted; not built (it touches ownership data).
- The demo attach / `demo_make_me_owner` still create sole + joint pairs; left as is (demo data,
  "do not change ownership data or rules").
- Answering for an owner without a login: chosen because the owner asked for it and owners'
  names are public within the community (D96); a person without a login gets no email.
- The bring list "assigned" requests count against "still wanted" while waiting (like a
  sign-up), so a committee cannot over-ask; a decline frees them.
- The board (oversight, `can_manage_event`) cannot ask homes; only the committee's members
  (`may_add_for_others`), as the request said "whoever already may manage the event's bring
  list" for others. Easy to widen if wanted.
- Query budget: My items adds one query per page for anyone with `event.bring` (owners,
  authorized contacts, tenants). Owners' pages stayed within budget; the board fixture owns a
  home, so every board budget in `core/tests/test_query_budget.py` was raised by 1 (noted
  there).
- Pre-existing, not touched: `ruff check .` reports E501 in
  `community/tests/test_config_transfer.py:32` on main; the change form on a wanted item's
  line in `event_detail.html` has two "How many" inputs with the same name.
- `since: "0.82.0"` in the catalogue is a guess.

## Also changed to pass the guards
- `audit/actions.py`: `event.bring_assigned`, `event.bring_assignment_accepted`,
  `event.bring_assignment_declined`; `event.bring_changed` allows `by_household`.
- `docs/emails.md`: rows for `comms/social.py:_tell_asked` and `_tell_declined`.
- `core/tests/test_query_budget.py`: board budgets +1 (see above).

## Runs (local, Postgres 16)
- `ruff check .`: one error, the pre-existing E501 in `community/tests/test_config_transfer.py`
  (on main, not touched); `ruff format --check .`: clean.
- `python3 regression/run.py --stage ci`: ci pass 14, fail 0.
- `pytest comms/ core/tests/test_url_matrix.py core/tests/test_us_english.py
  core/tests/test_query_budget.py core/tests/test_walkthrough_068_words.py community/tests/
  governance/tests/test_social_committee.py governance/tests/test_committee_events_073.py
  governance/tests/test_streamline.py audit/`: 4817 passed, 2 failed (query budget, email
  inventory); both fixed as above and re-run: 12 passed.
- `comms/tests/test_events_082.py` after the audit fix: 26 passed.
- After merging 0.80.0 into the branch (the local `main` had been 0.79.0): ci stage pass 14,
  fail 0; `makemigrations --check` clean; events_082, url matrix, US English, email
  inventory, walkthrough 068 and query budget under `-n 8`: 1393 passed, 1 failed
  (`test_pages_stay_within_their_query_budget`, run mixed with the url matrix under xdist);
  the same query-budget test alone: 9 passed. Its own notes say some board pages are
  order-dependent under xdist; if CI shows it over by 1, raise that page's budget by 1.
- Not run locally: the whole suite (CI runs it).

# Review: committee events, sign-up sheet, calendar type chips (0.73.0 candidate)

- Scope: `git diff v0.72.0...claude/b07x-committee-events` (head `cc8b512`; merge base = `v0.72.0`, main not merged in).
- Reviewer: fresh read-only security and bug reviewer (CI-014 style, diff-scoped). Nothing was fixed or run; findings come from reading the code.
- Date: 2026-12-04.

## Summary

| # | Severity | Area | Owner decision? |
|---|----------|------|-----------------|
| 1 | Medium | A committee-only Social event can be announced (and emailed) to every owner | Yes (block it, or warn and allow) |
| 2 | Low/Medium | Members can name any current owner on a committee-only event's sign-up sheet, including owners who cannot see the event | Yes (limit to the committee's members, or block) |
| 3 | Low | The adoption/edit form fails open: a POST without `audience` makes a committee-only event community-wide | No |
| 4 | Low | Lock order can deadlock (line→event in bring-line change/remove; event→want→lines in `change_want`/`remove_want`) | No |
| 5 | Low | `remove_want` detaches removed lines too, losing which wanted item a removed line answered | No |
| 6 | Nit | Service-level guards rely on views (`publish_announcement` on an un-adopted event, `update_committee_event` on a hosted event, no read-only refusal) | No |
| 7 | Nit | Board-only events get the "Community" chip | No |
| 8 | Nit | The old `committee_action … 'event'` POST still creates events for non-social committees (a second way to add) | No |
| 9 | Nit | A committee member without `event.bring` sees "I'll bring this" for themselves and gets a 404 | No |

No findings on: other committees' or board/annual/meeting events (meeting events carry no `committee`/`hosted_by`, and `runs()` requires membership of that active social committee or `committee.manage`); quantity races (every sign-up, line change and want change takes the event row lock first, then the want row); CSRF (every new view is POST with `{% csrf_token %}`, no `csrf_exempt`); XSS (all values autoescaped, `linebreaks` escapes, chip CSS class comes from fixed keys, join links go through `clean_join_url`, https only, no credentials); former owners and tenants as named people (`owners_to_name` and `_current_owner` use active ownerships; tenants may only sign up themselves, as before); owners changing others' lines (unchanged `_check_change`); audit metadata (ids, counts and field names only); query budget (`upcoming()` adds `select_related("committee", "hosted_by")` for the chip; `wants_for` is two queries with `select_related("person")`).

## Findings

### 1. Medium: announcing a committee-only Social event tells everyone

- Where: `templates/comms/event_detail.html:19` (Announce button shown for every hosted event), `governance/social_views.py` `social_event_announce` (~line 517), `comms/social.py:798` `publish_announcement`.
- New in this diff: `social.create_event(..., committee_only=True)` and adoption make hosted Social events with `audience=committee`. `publish_announcement` does not look at the event's audience: it publishes to `Audience.MEMBERS` and emails every owner.
- Failure scenario: a social committee adds "Planning night" as "The committee's members only", then presses Announce. The prefilled body ("Join us for Planning night on Thursday, December 10 at 7:00 PM, Clubhouse…") is published and emailed to all 44 lots; the announcement links to an event page those owners get a 404 for.
- Suggested fix: refuse in `publish_announcement` when `event.audience != Audience.MEMBERS` ("Make the event visible to everyone first"), hide the Announce button for committee-only events, and add a test. Alternatively announce to the committee only.
- Owner decision: yes — refuse, or allow with a warning that it reveals the event.

### 2. Low/Medium: naming owners on a committee-only event's sign-up sheet

- Where: `comms/social.py:395` `owners_to_name`, `may_add_for_others`; `comms/bring_views.py` `event_want_signup`; `comms/rsvp_views.py:157`.
- For a committee-only hosted event, the "For" list offers every current owner. A member can put a non-member owner on the sheet ("Added by …") for an event that owner cannot open: they can't see, change or remove their own line (`line_for_user` 404s), and other members see that owner's name against the item.
- Suggested fix: for `audience=committee`, limit `owners_to_name` (and `add_bring_item`'s `for_other` check) to people who can see the event (the committee's current members who are current owners), or hide "for someone else" there. Add a test.
- Owner decision: yes — which people a member may name on a members-only event.

### 3. Low: the edit/adoption form fails open on audience

- Where: `governance/social_views.py:476` (`committee_only=data.get("audience") == "committee"`), `audience` is `required=False`; `comms/social.py:248,268`.
- Failure scenario: a stale or hand-made POST (or a future template change) that leaves out `audience` turns a committee-only event, including an old bare one being adopted, into a community-wide event; its title, place, description and join link become visible to every owner. The rendered form defaults correctly, and members may choose "everyone" deliberately (intended, test at line 227), so this is only the missing-field case.
- Suggested fix: when `audience` is absent, keep the event's current audience (pass `committee_only` only when the field was posted), or make the field required. Test: POST without `audience` keeps `audience=committee`.

### 4. Low: possible deadlock between bring-line and want changes

- Where: `comms/social.py` `change_bring_item`/`remove_bring_item` (lock the line, then the event) vs `change_want:647`/`remove_want:678` (lock the event, then the want, then UPDATE the lines).
- Failure scenario: an owner changes their quantity while a member renames or removes that item at the same moment. Postgres detects the deadlock and one request gets a 500. No data is wrong and nothing goes over the limit.
- Suggested fix: in the line paths lock the event first (load `line.event_id` without a lock, lock the event, then the line), so every path is event → want → line.

### 5. Low: removing a wanted item rewrites the record of removed lines

- Where: `comms/social.py:688` `BringItem.objects.filter(want=want).update(want=None)`.
- It also clears `want` on lines already removed, so "removed lines stay as a record" loses which wanted item they answered (and the quantity becomes meaningless). Not a financial/legal record, so not an append-only breach, but it changes history.
- Suggested fix: keep the FK and treat `want.removed` as "detached" when listing/changing lines (or limit the update to `removed=False`).

### 6. Nit: service guards rely on the views

- `publish_announcement` (`comms/social.py:798`) accepts an un-adopted committee-only event now that `can_manage_event` covers `event.committee`; it would publish with `from_committee=None`. Only `social_event_announce`'s new `hosted_by_id is None` redirect stops it.
- `update_committee_event` (`comms/services.py:221`) does not refuse hosted (Social) events or read-only actors (`social.update_event` calls `_refuse_read_only`); only `committee_event_edit`'s redirect for social committees keeps hosted events on the Social path.
- Suggested fix: add the checks in the services (`event.hosted_by_id is None` → refuse in `publish_announcement`; `event.hosted_by_id is not None` → refuse and `_refuse_read_only(actor)` in `update_committee_event`) with unit tests.

### 7. Nit: board-only events show the "Community" chip

- Where: `comms/event_types.py:62`. An `audience=board` event with no committee reads "Community" next to the "Board only" badge. No leak (only the board sees it), but the chip contradicts the badge. Suggest a "Board" chip for `audience=board`.

### 8. Nit: the old POST address

- `governance/committee_views.py:181`: for social committees it now redirects (302 → GET `social_event_new`, typed fields dropped; fine for stale tabs, permission checked again there). For other committees it still creates a bare event without join link or description, so there are still two ways to add. Suggest redirecting every committee to `committee_event_new` (or `social_event_new`) and keeping a test that it creates nothing.

### 9. Nit: "I'll bring this" for members who cannot sign up themselves

- `comms/rsvp_views.py:156` shows the sign-up form when `for_others` is true even without `event.bring`; choosing "Me" ends in `PermissionDenied` → 404. Suggest leaving out the "Me" option (require a person) in that case.

## Tests suggested

- Announce is refused/hidden for a committee-only hosted event (finding 1).
- `owners_to_name` on a committee-only event never lists a non-member (finding 2).
- An edit POST without `audience` keeps a committee-only event committee-only (finding 3).
- `update_committee_event` refuses a hosted event and a read-only actor (finding 6).

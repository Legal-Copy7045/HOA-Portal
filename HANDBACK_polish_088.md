# Handback: 0.88.0 polish (owner feedback 2026-12-08)

Branch `claude/b088-polish` (from `origin/claude/integ-0870`). No VERSION, CHANGELOG, ids, manual.yaml, RUNS.md or catalogue edits; no migration needed (comms 0052 not used). Not pushed to any other branch; no PR.

## What changed
1. **Menu title**: the sidebar brand is the site's short name alone (`templates/base.html`, branding preview). Page `<title>` and emails unchanged.
2. **Menu groups start expanded**: `navigation._open_by_default` is always true (the staff "closed" rule and the Community fold are gone). A click folds a group; `static/js/app.js` already stored each person's choice per group in the browser, and a group holding the current page always opens. Without JavaScript every group stays open. Desktop and phone share the same menu.
3. **Events, "something else"**: example is "Folding chairs" (form help text). An owner's line is on the list at once; same name (case and spacing ignored) combines into one entry ("Folding chairs ×3", "2 homes bringing"; two people of one home count once). Other owners see the item and the count but never which home. The committee running the event and the board (`can_see_names`) see each line's home and "Added by" / "Changed by". Wanted-item sign-up rows (the sheet) are unchanged (owner 2026-12-05 shows signers' names there). Code: `comms/social.py` (`group_others`), `comms/rsvp_views.py`, `templates/comms/event_detail.html`.
4. **Coming up titles**: no underline until hover or keyboard focus (Our community; dashboards' todo links also underline on focus).
5. **Radios**: every radio is a fixed 18 px (22 px on a phone) circle, never shrinks (`site.css`, last rules; `.choice input { width: auto }` was the oval).
6. **Chips never wrap**: the later `.status { white-space: normal }` and five other `normal` overrides are now `nowrap`.
7. **Statement PDF**: more room between "Account statement as of ..." and the names (`ledger/letters.py`).
8. **Invitation wording** (`accounts/invite_email.py`): the no-home / new-owner invitation is now a warm welcome ("welcome to your new home" when an ownership is recorded but not started), says what the portal is for, the button, who to contact. "Not sure this email is real?" and every "you can ignore this email" line are gone from the invitation, reminder, paper letter's code box and footer, and the vendor form email. Replaced by "You were sent this email because you have been added as a member of <association> [for <home>]. Our portal is at <address>. If you have any questions, email <contact>. We never ask for your password by email." The expiry line stays under the button. New subject for the no-home version: "Welcome to <site>: set up your portal account".

## Tests
New: `core/tests/test_polish_088.py`; five new tests in `governance/tests/test_social_committee.py` (combining, same-home counts once, other owners vs committee/board visibility, no approval step, no "Beer"). Updated for the new behaviour: invite email tests, short-name, nav-open tests (layout_046, ux_nav, menus_069, menus_d_menus, owner_decisions_d144, walkthrough_flow/052_nav/068_words), the two social-committee page tests.

## Gate results
See the end of this file (filled in when the shards finished).

## For the integrator
- Catalogue/manual text still mentions the old wording: `regression/catalogue/welcome_invite_084.yaml` ("Not sure this email is real?") and `regression/manual.yaml` MAN-639. Not edited (rules). Suggested manual checks are in `HANDBACK_polish_088_ids.yaml` (MAN-840..844).
- Pre-existing on the base, not from this branch: `accounts/tests/test_phone_signin.py::test_the_masked_copy_masks_sign_in_numbers` fails because `comms.EmailUsageNotice.period` and `.provider` are not classified in `core/maskcopy_fields.py` (0.87.0 SES model).
- No screenshots (the container's CPU went to the full-suite shards).

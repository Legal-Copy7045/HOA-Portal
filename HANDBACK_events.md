# Hand-back: events (Monday 2026-12-07 list, items 9 to 14)

Branch: `claude/b077-events` (from origin/main at 0.76.1). Last commit: see `git log -1` on the branch (the commit that adds this file).

## What was built, per item

**9. Committee "Change settings" side card.** Every form in a side card (`.split > aside`, `.plain-aside`) is now one column: fields full width, a select shows its whole choice, help wraps across the card. The details list above it (Kind, Sender name, Budget line) stacks label over value in a side card too. The sender-name help is the short text proposed in the list: "Shown as the sender name; the address stays the association's. Not 'Board' or 'Manager', not the association's own name. Empty = the association." Checked with screenshots at desktop width; the rule covers every other side-card form (one CSS rule, `static/css/site.css`, "Events, 0.77.0" block).

**10. "What to bring" broken in the board view.** Cause: the board's "Change" expander took a 100% flex basis in a row that did not wrap, squeezing the item text to one letter a line. The old list rows are replaced by the table of item 11; the item text keeps its own cell and wraps, Change sits at the end of the row (or on its own line on a phone). Layout test plus MAN-543.

**11. "What to bring" redesign** (owner-approved mockup). A table: Item | Requested | Quantity | Person. Each sign-up is its own row ("Tents" and its 3 on one line); then the orange "remaining N" row with "I'll bring" and a quantity choice up to what is left, or green "Covered"; "Change" on your own row only. Phone: the same as stacked rows (item · N requested, name left and quantity right, "N remaining" with the choice and button), no sideways scrolling (checked at 390 px). Everyone who can see the event sees the signers' names (owner decision). Signing up again for an item you already bring adds to your own row. "Also bringing" lists things offered that are not on the sheet. **Print list** (committee running the event and the board): "Who's bringing what" PDF via `core.report_pdf` / `core.pdf` (house fonts, logo and letterhead; the letterhead name is the committee's sender name, else "<community> <committee> Committee"): event, date, time and place, "WHO'S BRINGING WHAT" with the printed date; Item, Requested, Bringing, Who, Still needed, Arrived (tick box); totals line; one portrait page where it fits. Owners and other committees' members: no button, 404. Audit `event.bring_printed` (counts only).

**12. RSVP redesign** (owner-approved mockup). Going / Maybe / Not going as three options on one line per person (stacked on a phone), one "Save our RSVP" button ("Save my RSVP" when alone) with "Cancel our RSVP" beside it; the duplicate "Your answer" is gone. **Household**: the people who share a home's account and may see it: the owners on the deed plus the open account's authorized contacts (owners' side), or the home's tenants (tenants' side, a household of its own). Each person with a login who may RSVP and can see the event is listed; anyone in the household answers for the others and they may change it back; the other adult is emailed (who changed it and the new answer, with a link); "Last changed by" shows. **People not in the portal**: "Adults and teens", "Kids 5–12", "Under 5" (labels only), numbers 0 to 20 each with − / + steppers (plain number boxes without JavaScript), no names or ages stored (`EventRsvpHousehold`). Totals are people ("Going: 7 people (4 adults and teens, 2 kids 5–12, 1 under 5) · Maybe 2 · Not going 3"); a household's extras count with its answer (Going if anyone in it is going, else Maybe); the cap counts people and a save that adds people past it is refused and rolled back (fewer is always allowed). Homeowners see the totals line only; the board and the committee running the event see the **head count per household** (home, answer, the three age columns, people, "(1 of 2 going)"), with **Print** (PDF in the same community style). The manager (no names) and owners cannot print it (404). The day-before reminder still goes to everyone going, including an adult answered for. Nobody answers for another household, or for the other side of their own home: 404, nothing saved (tests for every combination). Audit `event.rsvp_household_saved` (counts only, never names), `event.headcount_printed`.

**13. "Spending goes to the board" banner** removed from the event page, committee page, committee spending page and event form; `SPENDING_NOTE` removed. The rule is unchanged and its tests stay (no committee permission approves or moves money); the owner help's sentence about it stays.

**14. "Items to bring" box** removed from the new and change event forms (a posted `wanted` is ignored); the sheet is its own step on the event page: "Add a sign-up sheet" (no items yet), then "Add item" (name and how many). The form's hint now reads "Next, on the event's page: add a sign-up sheet of items to bring, and volunteer slots. Then announce it."

Also: owner help (Community events topic) updated for the household RSVP and the sheet; `docs/claude/governance.md` has a new "Events 0.77.0" paragraph.

## Data and migration

`comms/migrations/0038_rsvp_households.py`: `EventRsvp.household_lot`, `household_tenant`, `changed_by` (and on its history table), new `EventRsvpHousehold` (+ history), check constraint 0..20, unique per event and household. No data migration: each existing answer stays the person's own row with zero household counts (as instructed). Existing guests are still counted (as adults and teens) and pre-fill "Adults and teens" on the form; the household's next save moves them into its counts. If another builder also adds a `comms` migration numbered 0038, the integrator renumbers/merges.

## Owner choices I made (conservative; please confirm)

1. **Guests setting**: the RSVP settings forms (event page and the committee's event form) no longer ask "Guests each person may bring"; the household's counts replace it. `Event.rsvp_max_guests` and the single-person `rsvp.answer(..., guests=)` path stay (demo data and simulation still use them). Cap label is now "Headcount limit (everyone coming)", help "Kids count too."
2. **Who counts as a household member**: owners on the deed and **authorized** contacts; view-only contacts are not (they cannot RSVP today). Tenants are always their own household, separate from the owners of the same home.
3. **Extras with Maybe**: a household whose people all answered Maybe has its extras counted in Maybe; with Not going they are not counted anywhere.
4. **Head count and the printed list** are shown to the board (`event.rsvp_names`) and the running committee only, not the manager (the manager has never seen RSVP names). Print list for the bring sheet: the committee running the event and the board (`social.can_manage_event`).
5. **Email to the other adult**: only when their *answer* was changed for them (not when only the counts change), through `send_update` (weekly-digest choice honoured).
6. **"Who answered"** (names list) stays for the board/committee, folded under the head count.
7. Committee-settings label "Kind of committee" left as is (item 17's "kind" -> "type" sweep is another part).

## Lines for the integrator

### regression/ids/unit.yaml (new, unnumbered)
```
"comms/tests/test_events_077.py::test_the_owners_side_is_the_deed_and_authorized_contacts_with_logins"
"comms/tests/test_events_077.py::test_the_tenants_are_their_own_household"
"comms/tests/test_events_077.py::test_a_former_owner_leaves_the_household"
"comms/tests/test_events_077.py::test_one_adult_answers_for_both_and_the_other_is_emailed"
"comms/tests/test_events_077.py::test_tenants_answer_for_each_other_the_same_way"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[pat-b-bob]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[pat-a-bob]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[pat-a-tia]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[pat-at-tia]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[tia-a-pat]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[tia-at-pat]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[bob-a-pat]"
"comms/tests/test_events_077.py::test_nobody_answers_for_another_household[pat-a-viewer]"
"comms/tests/test_events_077.py::test_a_household_key_that_is_not_a_key_is_404"
"comms/tests/test_events_077.py::test_a_view_only_contact_and_a_former_owner_cannot_answer"
"comms/tests/test_events_077.py::test_a_household_member_who_cannot_see_the_event_is_not_offered"
"comms/tests/test_events_077.py::test_counts_are_numbers_from_0_to_20_only"
"comms/tests/test_events_077.py::test_capacity_counts_people_and_the_households_extras"
"comms/tests/test_events_077.py::test_extras_count_with_maybe_and_not_with_not_going"
"comms/tests/test_events_077.py::test_cancel_our_rsvp_sets_everyone_not_going_and_zero_counts"
"comms/tests/test_events_077.py::test_answers_from_before_become_the_persons_own_row_with_zero_counts"
"comms/tests/test_events_077.py::test_audit_carries_counts_only"
"comms/tests/test_events_077.py::test_the_reminder_reaches_the_adult_answered_for"
"comms/tests/test_events_077.py::test_the_households_counts_are_scoped"
"comms/tests/test_events_077.py::test_three_choices_on_one_line_per_person_and_one_button"
"comms/tests/test_events_077.py::test_homeowners_see_totals_only_and_the_board_the_head_count"
"comms/tests/test_events_077.py::test_the_sheet_is_a_table_with_a_row_per_sign_up_and_what_remains"
"comms/tests/test_events_077.py::test_signing_up_for_more_adds_to_ones_own_row"
"comms/tests/test_events_077.py::test_change_shows_on_ones_own_row_only"
"comms/tests/test_events_077.py::test_the_committee_adds_items_on_the_event_page"
"comms/tests/test_events_077.py::test_whos_bringing_what_prints_for_the_committee_and_the_board"
"comms/tests/test_events_077.py::test_the_bring_pdf_uses_the_committees_sender_name"
"comms/tests/test_events_077.py::test_side_card_forms_are_one_column_and_the_sheet_rows_keep_their_text"
"comms/tests/test_events_077.py::test_committee_settings_help_is_short"
"comms/tests/test_events_077.py::test_the_event_form_has_no_items_box_or_guests"
"core/tests/test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data[event_bring_pdf]"
"core/tests/test_url_matrix.py::test_owner_a_cannot_reach_owner_b_data[event_headcount_pdf]"
"core/tests/test_url_matrix.py::test_anonymous_visitors_are_sent_to_sign_in[event_bring_pdf]"
"core/tests/test_url_matrix.py::test_anonymous_visitors_are_sent_to_sign_in[event_headcount_pdf]"
"governance/tests/test_social_committee.py::test_the_spending_banner_is_gone_and_the_rule_stays"
```
Renamed (the old ID's test no longer exists; it is replaced by the last line above): `UNIT-14751` "governance/tests/test_social_committee.py::test_the_spending_rule_is_stated_where_the_committee_works".

### regression/ids/manual.yaml
```
MAN-540: "household rsvp form on desktop and phone"
MAN-541: "household rsvp email to the other adult"
MAN-542: "printed head count"
MAN-543: "what to bring table on desktop and phone"
MAN-544: "printed who is bringing what"
MAN-545: "committee settings side card on desktop and phone"
```

### regression/manual.yaml
```yaml
- key: household rsvp form on desktop and phone
  check: "On a Social event's page, an owner whose home has a second adult with a login sees both names, each with Going, Maybe and Not going on one line (stacked on a phone), the Adults and teens, Kids 5-12 and Under 5 boxes with - and + buttons, one Save our RSVP button with Cancel our RSVP beside it; the totals line counts people; nothing runs off a phone screen; a tenant sees only their own household (0.77.0)."
  steps: "Local demo with fictional data; a home with two owners with logins and a tenant home; desktop and a phone-size window; save, change the other adult's answer, cancel."
  last: "not done yet"
- key: household rsvp email to the other adult
  check: "When one adult changes the other's answer, the other gets one email naming who changed it and the new answer, with a sign-in link and nothing else; the page shows Last changed by; changing it back emails the first adult (0.77.0)."
  steps: "Local demo, mail catcher on :8025; two owner logins of the same home."
  last: "not done yet"
- key: printed head count
  check: "On an event with RSVPs, the board and a member of the running committee see the Head count table per household (home, answer, adults and teens, kids 5-12, under 5, people) and Print opens a one-page PDF in the community's letterhead with the totals line; an owner sees only the totals and no Print (0.77.0)."
  steps: "Local demo; board, committee member and owner logins; open the event page and Print."
  last: "not done yet"
- key: what to bring table on desktop and phone
  check: "The What to bring table reads Item, Requested, Quantity, Person, each sign-up on its own row (e.g. Tents and 3 on one line), then the orange remaining row with I'll bring and a quantity up to what is left, or Covered; in the board view the item text keeps its width (no letter-per-line squeeze) and Change sits at the end of the row; on a phone the rows stack with no sideways scrolling (0.77.0)."
  steps: "Local demo; board, committee member and owner logins; desktop and a 390 px window."
  last: "not done yet"
- key: printed who is bringing what
  check: "Print list on a Social event (committee member or board) opens a one-page portrait PDF with the community's logo and the committee's sender name, the event, date, time and place, WHO'S BRINGING WHAT with the printed date, columns Item, Requested, Bringing, Who, Still needed and Arrived tick boxes, and a totals line; it prints cleanly on Letter paper (0.77.0)."
  steps: "Local demo; open the event page as a committee member, Print list, print to paper or PDF."
  last: "not done yet"
- key: committee settings side card on desktop and phone
  check: "On a committee's page as the board, Change settings in the Settings side card is one column: Kind of committee shows its whole choice, the sender-name box is full width and its short help wraps across the card; the same for the other side-card forms (Propose a sender name, Appoint a member, Add a task) on desktop and phone (0.77.0)."
  steps: "Local demo; board login; a social committee's page; open each side-card form."
  last: "not done yet"
```

### CHANGELOG lines (owner-facing)
- RSVP for your household: answer Going, Maybe or Not going for yourself and the other adults in your home who have a portal login, on one line each, and add how many others are coming (adults and teens, kids 5–12, under 5; numbers only). Either adult can change both answers; the other gets an email, and the page shows who changed it last. Tenants' households work the same way.
- Event totals now count people ("Going: 7 people (4 adults and teens, 2 kids 5–12, 1 under 5)"), and an event's limit counts everyone coming.
- The committee running an event and the board see a head count per household and can print it.
- "What to bring" is now a sign-up table: each item with how many are requested, who is bringing how many, and what is still needed, with "I'll bring" for the rest; it fixes the board view where the item's text was squeezed to one letter per line.
- "Print list" gives the committee and the board a "Who's bringing what" sheet in the community's style, with an Arrived tick box for the day.
- The sign-up sheet is now its own step on the event's page ("Add a sign-up sheet", then "Add item"); the event form no longer has an "Items to bring" box or a guests box.
- The large "Spending goes to the board" banner is gone from the event and committee pages (a committee still cannot approve spending).
- A committee's settings panel, and every other form in a side card, is one tidy column with shorter help.

## Tests run

- New and changed areas: `comms/tests/test_rsvp.py`, `test_rsvp_concurrency.py`, `test_events_077.py`, `governance/tests/test_social_committee.py`, `test_committee_events_073.py`, `core/tests/test_walkthrough_068_words.py`, `test_url_matrix.py`, `test_us_english.py`, `test_maskcopy.py`, `test_keep_config.py`, `test_phone_layout.py`, `test_phone_overflow_071.py`, `test_layout_046.py`, `community/tests/test_owner_help.py`, `test_setup_wizard_guard.py`, `test_demo_coverage.py`, `test_authorization.py`, `audit/tests`: **1857 passed, 0 failed**; after the final polish the RSVP, events, committee, walkthrough-wording, US-English, owner-help and phone-layout files again: **327 passed, 0 failed**. (Baseline on main before the change: 137 passed for the RSVP and committee files.)
- `ruff check . && ruff format --check .`: clean except one error that is already on main (`community/tests/test_config_transfer.py:32` E501).
- `python3 regression/run.py --stage ci`: **14 pass, 0 fail**.
- Screenshots (desktop 1280 and phone 390, board, committee member, owner and household views) and both PDFs rendered and checked against the mockups; no horizontal overflow.

## Left undone / notes

- Older catalogue files (`committee_events_073.yaml`, `social_committee_072.yaml`) still describe "items to bring" in the form and "guests" in their feature text; their tests were updated, the wording is the integrator's call (shared history).
- No new concurrency test for household saves; they take the same event-row lock as single answers (covered by `test_rsvp_concurrency.py`).
- Community setup wizard: nothing new (no community-wide setting was added; the changes are per event).

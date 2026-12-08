# Handback: b085 one Inbox (D179)

Branch `claude/b085-one-inbox` from `origin/main` (0.83.0). No migrations. VERSION, CHANGELOG.md, CLAUDE.md, regression/ids/*, regression/manual.yaml and RUNS.md untouched; proposed IDs and manual checks are in `HANDBACK_one_inbox_ids.yaml`.

## What it does

- **One board-side Inbox** (`/board/inbox/`, url name `inbox` kept so every existing link, bookmark and `{% url 'inbox' %}` still works). It replaces the sidebar entries and Association-overview tiles "Owner questions and problems" and "Inbox" with one "Inbox" entry and tile.
- **Filters** (`?f=`): Needs reply, Mine, Owners (with "Closed questions"), Vendors and other, Unmatched senders, Records requests, plus search over questions and email together. The email folders (`?tab=`: topic addresses, Held replies, Other email, Filed, Snoozed) are below the filters, unchanged, so the 0.70.0-0.77.0 list, bulk filing, tags, claims and digest choice stay where they were.
- **Source labels** on every row: "Portal form", "Email", or both when an owner's email joined their question (a reply to a question's code or thread, or "Add to an item"). The question's own page shows the same labels to staff.
- **Turn into an owner question** (one step) on an email page: shown only when the email waits, exactly one person is confirmed as the sender (the portal's own match, checked or from a known address; never a hand link), they have a login and one home, and it is not the actor's household. Uses the same `inbox_ui.make_new_item` as "Make it a new item", inside one transaction with the audit row `inbox.to_question`. Otherwise "Make it a new item" (prefilled form) as before.
- **Old URLs**: board `GET /requests/` redirects to `/board/inbox/?f=owners` (`assigned=1` to Mine, `show=closed` to Closed questions, `q` kept). `/requests/?export=csv` still downloads (the Inbox links it). Owners' `/requests/?mine=1` is unchanged. `/requests/<pk>/` and `/board/inbox/<pk>/` deep links unchanged; a question's page marks the Inbox current, breadcrumb "Inbox".
- **Counts**: owner-question My items now carry `nav` "inbox"; the Inbox chip counts waiting email *conversations* (`inbox_speed.conversation_counts`), not emails; screen-reader words "N waiting". An email on a question's thread is no longer waiting, so nothing counts twice.

## What stays separate

- Records requests: own filter with the deadline (68 Pa.C.S. § 5316) on each row, never in Needs reply; own sidebar entry, list and pages unchanged (`_requests_tabs.html` now links Inbox / Records requests).
- ARC: an ARC reviewer who is nothing else gets the ARC email tabs only (no filters, no owner questions), as before.
- Unmatched senders: never classed as owners; the phishing check and all email rules untouched.

## Permissions and the feature switch

- Page: `request.manage`, or `inbox.view` with feature `inbox` on. With the feature off, the board and manager still get the Inbox (owner questions); ARC reviewers and the auditor get 404 as before. `inbox` left the feature's url names; everything else under `/board/inbox/` still follows the feature. Navigation: `INBOX_PERMISSION` and a small `FEATURE_PERMISSIONS` / `entry_permission` helper (also used by Help's section links).
- Manager: reads, turns email into questions (intake, as "Make it a new item" already allowed); decides nothing. Own matters: marked on the list; own-household email refused with `policy.own_matter_refused` (action `to_question`).

## Files

- New: `comms/inbox_one.py`, `templates/comms/inbox_one.html`, `templates/comms/inbox/_one_nav.html`, `comms/tests/test_one_inbox.py`.
- Changed: `comms/inbox_views.py` (list view, `inbox_to_question`), `comms/urls.py`, `comms/inbox_speed.py` (`conversation_counts`), `comms/inbox_audit.py`, `core/navigation.py` (entries, tile, `SUBPAGES["inbox"]`, phone bar staff tab, permission helper), `core/features.py`, `core/my_items.py`, `core/dashboard_zones.py` (two links), `operations/request_views.py` (redirect, sources), `community/help.py`, templates (inbox, inbox_email, request_detail, _requests_tabs, ask_board, nav chip words in nav_section/base/hub), docs (`decisions.md` D179, `docs/claude/inbox.md`, `ui-navigation.md`, `docs/manual/board.md`, `feature-index.md`, `docs/glossary.md`), existing tests updated for the one entry.

## Integration notes

- `core/navigation.py` diff is small but touches the Association section list, the hub tile list and `TABBAR_STAFF`; b084 also edits this file (menu order, spacing): expect a trivial conflict around the Association entries.
- `regression/catalogue/walkthrough_words_068.yaml` still describes "Owner questions and problems" (b068 history); the coordinator may want a catalogue line for D179 (proposed in the ids file).
- Not built (out of scope or later): scanned letters and texts as sources (the label list is ready for them); a reply box on an email that is not yet a question (by design the reply goes from the question's thread once it is one).

## Checks run

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest -n 4 comms operations core arc community`: 10,508 passed, 6 skipped. The 18 failures were existing tests that still expected the old two entries, the old tab bar, `/requests/` and the email-only chip, plus "labelled"; all of them are fixed. The 11 errors came from this container's app-role password and also cleared. The re-run of those files plus the new tests, menus, UX nav and the URL matrix: 1,799 passed.
- Changes after the first full run: the filters swap the list in place (`data-swap`, owner rule), the daily-email choice is on the merged page, the email folder tabs show after a bulk Find, and the Inbox entry's icon is "mail" so it no longer duplicates My items' "inbox".

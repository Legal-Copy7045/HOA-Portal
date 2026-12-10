# Release 0.90.0 integration

Integration branch `claude/integ-0900`, from `df8be245` (0.89.0's integration head before its last fixes). Once `main` has v0.89.0 it is merged in first. Integrator: Opus. Rule 6 (merge as each branch lands): each branch is merged as it is handed back, then `run.py gate --guards` (from the guards branch on) and the branch's own areas' tests; the ci stage at the end of each batch, before the push.

Every builder branched from `df8be245`, so each branch is merged as-is (`git merge --no-ff`). IDs are issued above 0.89.0's highest (UNIT-21354, MAN-887), so the merge of `main` adds no clash.

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b090-guards` | `23dc8e88` | Scoping and safe-HTML inventories, `gate --guards`, upload progress, the app.js registry, C-7, E-6, dark-mode colors |
| 2 | `claude/b090-insurance-ai` | `73062c39` | Record a policy reads the declarations page by AI (D199) |
| 3 | `claude/b090-preview` | `61d8efb7` | Use preview of the next release on a test system (D198) |
| 4 | `claude/b090-inbox` | `b084c71b` | The Inbox: one row of views, one toolbar, one list (D200) |
| 5 | `claude/b090-live-meeting` | `3d2661fc` | The chair's live meeting and minutes from the record (D195), QR check-in (D196) |
| 6 | `claude/b090-packet` | `45f90180` | Every agenda item carries its own details in the meeting packet (D197) |
| 7 | `origin/main` | `0b20bcb3` | v0.89.0 |

## 1. Guards (`claude/b090-guards`)

- Base `df8be245`; merged cleanly. No migration.
- IDs: the handback's 34 tests became UNIT-21355..21388 (same order); `core/tests/test_upload_progress_browser.py::test_app_js_sets_up_swapped_in_content_once_per_element`, which the handback left out, UNIT-21389. The four older `regression/tests/test_gate.py` tests keep UNIT-7048..7051. Manual checks MAN-888 (a refused upload on a phone) and MAN-889 (dark-mode taps on a phone) from the handback's two lines, in `regression/manual.yaml`.
- Catalogue `regression/catalogue/guards_090.yaml` (new; the handback suggested it), seven entries; listed in `catalogue_map.yaml` as `not_persona: tooling` (the review fixes C-7 and the scoped reads are tested per role in their own files).
- Changelog: five lines written from the branch's commits (none relayed).
- For the merge of `main` (0.89.0): `static/css/site.css`'s `tbody tr:hover` keeps this branch's `var(--row-hover)` inside `(hover: hover)`; `docs/claude/development.md` keeps one "Lean test passes" table.
- Not built (from the handback): the nightly walk has no dark-mode pass; proposed a phone pass with `colorScheme: 'dark'`, an axe color-contrast check and screenshots.

## 2. Insurance declarations page by AI (`claude/b090-insurance-ai`, D199)

- Base `df8be245`; merged cleanly. Migration `operations/0025_declarations_reading` (after `0024`, the only leaf).
- IDs: the handback's 21 tests expand to 42 cases (parametrized), UNIT-21390..21431 in the handback's order, then the four URL-matrix cases `renewal_declarations_file` and `_read` (owner A/B and anonymous), UNIT-21432..21435. Manual check MAN-890 ("declarations page read by AI", the handback's entry and key), added to the D199 entry in `documents_renewals.yaml` as the handback asked.
- Changelog: one line written from the branch (none relayed).

## 3. Use preview (`claude/b090-preview`, D198)

- Base `df8be245`. Conflict: `docs/decisions.md` (D198 here, D199 from insurance at the same place); both kept, in number order. Migration `core/0044_release_preview` (the only `core` leaf).
- New Approval rules row `server.release_preview` with its guard tests (`test_approval_rules.py`, `test_approval_rules_start.py`) and a variant, as the elevations rule asks.
- IDs: UNIT-21436..21517 (the handback's 50 tests, parametrized cases one each, then the two `system_preview` URL-matrix cases). `core/tests/test_approval_rules.py::test_raising_an_approval_amount_is_audited_naming_the_rule_and_the_board_member`, which had no ID on this base, was issued UNIT-21515 (retired at the merge of main: 0.89.0 had given it UNIT-21307). Persona scenarios SCN-6475..6484 (`walks_090_preview`, above 0.89.0's SCN-6474). Manual checks MAN-891..893 (use a preview on the POC, back to the release, never on production) from the handback, with a manual-only entry in `release_preview_198.yaml`.
- Changelog: one line written from the branch.

## 4. Inbox views (`claude/b090-inbox`, D200)

- Base `df8be245`. Conflict: `docs/decisions.md` (D200 after D199; both kept). No migration ("Not yet sorted" is a display label only).
- IDs: renamed parameter cases keep their IDs (keys edited): UNIT-18861..18864 (`test_old_requests_address_redirects_to_the_inbox`, `?f=` now `?view=`). New: UNIT-21518..21581 (`test_inbox_views_090.py`, parametrized cases one each, and the eleven `test_inbox_views_follow_the_permission` URL-matrix cases); persona scenarios SCN-6485..6490 (`test_inbox_views_090_each_reader_sees_the_views_and_what_waits`, one per persona). Manual check MAN-894 ("inbox views and toolbar on desktop and phone"; the handback gave only the key, the entry is written from D200).
- `inbox_views_090.yaml`: its scenario match named the file path; it now uses the scenario IDs' key form (`^scenarios:scenarios: area_comms_inbox::test_inbox_views_090`), and the manual check is matched.
- The branch also edits two existing manual entries (the Inbox's new names).
- Changelog: one line written from the branch.

## 5. Guards meet the later branches (integrator)

- `gate --guards` on the inbox merge (`0aa90b47`): 3 failed. The inbox branch was built before the guards existed. `core/tests/test_scoping_inventory.py` (two tests): two allowlisted reads renamed (`comms/inbox_one.py` `_current_owner_ids` to `_current_owner_homes`, `email_rows` to `sort_conversations`; the same reads) and two new ones that only narrow the reader's own scoped rows (`comms/inbox_list.py` `_emails_from_homes`, email ids for search by home; `comms/inbox_views.py` `_folder_context`, a subquery of emails with files); each given its reason in `core/scoping_allowlist.yaml`. `core/tests/test_css_dark_mode_guard.py`: the More menu's shadow now uses `--shadow-lg`; the current view's white count on its `--green-700` chip keeps a reason (a mid or dark fill in every scheme's dark form, as `.board-badge`).
- `core/tests/test_palettes.py::test_the_generated_stylesheet_is_current` (inbox areas): the guards branch added its dark state tokens (`--row-hover`, `--control-line` and others) to the generated `static/css/schemes.css` by hand, not in `core/palettes.py`, and wrapping hover rules moved one accent selector. The tokens are now `palettes.DARK_STATE_TOKENS`, written by `render_css()` in the same place; `schemes.css` regenerated (the token block is byte for byte the same; one selector's order follows `site.css`). The guards branch's own run had not included the palettes tests.

## 6. Live meeting (`claude/b090-live-meeting`, D195, D196)

- Base `df8be245`. Conflicts: `core/tests/test_approval_rules.py` and `test_approval_rules_start.py` (preview's `server.release_preview` beside `live.owner_vote` and `live.minutes_publish`; all kept); `docs/decisions.md` (D195, D196 before D198..D200). Migration `governance/0038_live_meeting_090` (after `0037`).
- Query budgets +2 on board pages and +1 on manager pages (My items reads the live meeting's action items and, for the board, minutes waiting): accepted by the coordinator.
- IDs: `test_the_screen_share_window_shows_the_open_vote_by_name` renamed `..._as_a_count` keeps UNIT-14670. The handback listed no unit IDs; every collected test without one in the branch's changed test files: UNIT-21582..21619 (`test_live_meeting_090.py`, `test_live_poll_js.py`, fifteen URL-matrix cases); persona scenarios SCN-6491..6497 (`live_meeting_090`). Manual checks proposed as MAN-887..890 (taken by 0.89.0 and guards) issued as MAN-895..898, with a manual-only entry in `live_meeting_090.yaml`.
- Changelog: three lines written from D195 and D196.

## 7. Meeting packet (`claude/b090-packet`, D197)

- Base `df8be245`. Conflicts:
  - `arc/services.py` and `governance/agenda.py`: both branches gave `agenda.add_item` a `source` for an ARC request referred to the meeting. Live meeting registered `arc_referral` as an approval source (the board's adoption records the ARC decision; `live_chair` reads it); packet used `arc_request`/`arc_appeal` (keys of its suggested items) so the packet section reads the request, and its docstring said a source is never adopted. Kept `arc_referral`; packet's ARC section is also registered for `arc_referral` (`packet_sections`, which its guard `test_every_agenda_source_has_a_section` now requires); `add_item` takes packet's typed signature and once-per-record check; the automatic merge had left `source_key`/`source_id` passed twice (a syntax error), removed; docstring corrected. D197 integration note.
  - `governance/packets.py`: packet's new `render_packet`; the live meeting's "Action items from earlier meetings" stay in the board packet's minutes part.
  - `docs/decisions.md`: D197 after D196.
- Migration: built as `0040_packet_sections` after `0037`; repointed to `0038_live_meeting_090` and renumbered `0039_packet_sections` (nothing pushed; the coordinator's call left to the integrator).
- IDs: `test_a_long_paper_mail_letter_keeps_the_box_on_its_first_page` renamed `..._ends_with_the_box_after_its_signature` keeps UNIT-18624. New UNIT-21620..21653 (the handback's order); SCN-6498..6518 (the packet persona walk per homeowner and household persona, the ready notice, a suggestion); MAN-899..900 from the handback's two entries, matched in `packet_sections_090.yaml`.
- Changelog: two lines.

## 8. Guards meet the live meeting and the packet; main (v0.89.0)

- `gate --guards` on the packet merge (`993f3e1f`): 4 failed (17 scoping reads, two QR SVGs, four QR panel colors). Each read checked: system reads inside already authorized flows (the packet build, the packet notice, the ARC referral source and its adoption, suggested agenda after a `for_user` read, the walk-in limited to the runner and the listed choices, minutes publishing after a board majority). Reasons written. The QR code is an SVG made by `checkin.qr_svg` from the portal's own address; its panel is white with dark text in both modes so it scans.
- **A leak, fixed** (`a1834b55`): a committee meeting's check-in page opened for anyone who chairs any committee (so they can turn their own code on) and then listed who came. Reproduced (a chair of another committee: 200 with the attendee's name). The list now goes only to the person running it, the board and manager, and that committee's members; new test `test_another_committees_chair_never_sees_who_came` (UNIT-21654).
- Merge of `origin/main` (`0b20bcb3`, v0.89.0; `f208ae6c`): main holds 0.89.0 as one squashed commit, so the merge base was old and 62 files conflicted on the same changes. Each was merged three-way against `df8be245`; all 255 files that differ from main were checked against that merge. Real overlaps: `site.css`'s row hover (the guards version, `var(--row-hover)` inside `(hover: hover)`, with 0.89.0's note), its live-meeting and waiting-strip blocks (both kept); D193's two addenda (0.89.0's first); `regression/manual.yaml` (both); CHANGELOG (the 0.90.0 draft above main's released 0.89.0 section, identical to main's); VERSION 0.89.0. `development.md` has one "Lean test passes" table (main has none). ID files are the union; UNIT-21515 (issued at the preview merge) retired, never reused: 0.89.0 had given the same test UNIT-21307.

- Batch 2's first full check (`9f677841`) found where the branches meet 0.89.0 and each other; fixed in `12da39c6`, `3ed749cf` and `a97996fb`:
  - five reads 0.89.0 added (home documents at a sale, a former owner's version, the sellers on a resale certificate) had no reason in the guards' scoping list: each follows an authorization check; reasons written;
  - the live meeting's records-disposal approval source had no packet section: it uses the records-past-retention section, which lists those records and any pending disposal;
  - 0.89.0's persona guards did not know two live-meeting pieces: the owners' notice rule (how long the chair's owner vote stays open) is excused with a new unit test, `test_owner_vote_window_is_at_least_the_owners_notice_days` (UNIT-21655); the "I'm here" check-in is reasoned in `NOTHING_WAITS` (nobody approves it);
  - the Click2Mail persona scenario reads the service box's new heading (the packet branch changed it and its unit tests);
  - bandit: a fictional private agenda title in a test, marked as not a password.

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, 4 cores; the integrator's own database names (`hoa_integ0900*`). `gate --guards` with 3 workers, run as `nobody` as CI does.

- Guards (`ec57c72a`): `gate --guards` passed, 179 tests (380 s, the template migrated once); areas (accounts, community, governance agenda, the new guard tests, `regression/tests/test_gate.py`): 3,049 passed.
- Insurance (`dfcb59c6`): `gate --guards` passed, 179; areas (operations, renewals, the declarations URL-matrix cases): 408 passed.
- Preview (`4ba2ee39`): `gate --guards` passed, 179; areas (preview and its agent, Approval rules, host tasks, browser ops, server tasks, role map, the persona walk, the `system_preview` cases): 439 passed.
- Inbox (`0aa90b47`): `gate --guards` 3 failed, 176 passed (section 5). Fixed in `d7636a5d` and `b21b5c07`.
- Batch head `b21b5c07` (the two fixes of section 5): `gate --guards` passed, 179 (36 s, the template kept); inbox areas (comms, the menus and own-matters tests it changed, palettes, modes, the persona inbox walk, the inbox-view URL-matrix cases): 2,401 passed; ci stage 14/14.
- Batch 2 (live meeting, packet, main v0.89.0), first run on `9f677841`: `gate --guards` 2 failed, 177 passed; areas (governance, documents, arc, comms, URL matrix, query budget): 4,483 passed, 1 failed; persona scenarios: 6,542 passed, 4 failed; ci stage 13/14 (bandit). All fixed (section 8); the failed tests rerun: 82 passed. Head `a97996fb`: `gate --guards` passed, 179 (48 s); ci stage 14/14.
- Before freeze, the shuffled whole-suite run from zero on `0aa8e53f` (seed 538086, 95 min): 7 failed, 24,392 passed, 9 skipped; ci stage 14/14. None was order-dependent; fixed in `7f0c56ab`:
  - Use preview (D198): a one-person approval by the approval rule was not recorded with `approval_rules.record_alone` (no ApprovalRuleUse row, no `completed_alone` audit); now recorded, checked in `test_release_preview`. The task now sits in "Updates, restarts and repairs" on Server tasks (it fell under "Other"). Three `test_infra_scripts` checks read the agent's new `TRACK` lines and the `v*` tag match.
  - Packet (D197): `meeting.packet_notice_days` has its Act guidance (not set by the Act; the board's practice). Coordinator accepted the wording.
  - 0.89.0's row-hover test reads the guards' `--row-hover` token; new `test_dark_mode_row_hover_is_the_schemes_surface` (UNIT-21656) holds every dark mode to `--surface-2`.
  - Affected tests: 258 passed; related suites (Approval rules, preview, URL matrix, persona guards, setup-wizard guard): 1,719 passed. The coordinator waived a second shuffled run under the lean rules (no shared test setup changed; CI's whole suite is the pass).
- Security review (0.90.0): E-2 and E-5 by the integrator (`e2b6ce60`, `933fcc07`): `lib.sh` `env_stage` (the one `DEPLOYMENT_STAGE=` line; two or none refused) read by update-portal.sh, host-tasks.sh and portal-agent.sh; a preview only on exactly `poc` in the scripts and in `release_preview.offered()`; the production switch blocked while a preview runs and `make-production.sh` refuses the `preview` branch. UNIT-21657..21671; the 35 tests without an ID in `test_make_production.py` and `test_infra_scripts.py` issued UNIT-21672..21706. Preview-related tests: 1,801 passed; `gate --guards` passed; ci stage 14/14.
- Merge of `claude/b090-review-fixes` (`5c09b925`; `141c4b15`): governance `0040_live_review_fixes` after `0039`; UNIT-21707..21733, MAN-901; HANDBACK removed; changelog line. The first full gate stopped on a Postgres restart (environment) and on one real finding: "Not present" took `select_for_update` on `MeetingArrival`, an append-only table the runtime role cannot lock (refused on the live server; the suite runs as the owner). Fixed with `core.locks.lock` (`b21cbc89`). Full gate (lint, migrations, secrets, the cross-cutting tests plus governance, documents, URL matrix, query budgets, Approval rules, the meeting scenarios): 5,693 passed; ci stage 14/14.

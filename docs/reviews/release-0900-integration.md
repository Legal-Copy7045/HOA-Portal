# Release 0.90.0 integration

Integration branch `claude/integ-0900`, from `df8be245` (0.89.0's integration head before its last fixes). Once `main` has v0.89.0 it is merged in first. Integrator: Opus. Rule 6 (merge as each branch lands): each branch is merged as it is handed back, then `run.py gate --guards` (from the guards branch on) and the branch's own areas' tests; the ci stage at the end of each batch, before the push.

Every builder branched from `df8be245`, so each branch is merged as-is (`git merge --no-ff`). IDs are issued above 0.89.0's highest (UNIT-21354, MAN-887), so the merge of `main` adds no clash.

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b090-guards` | `23dc8e88` | Scoping and safe-HTML inventories, `gate --guards`, upload progress, the app.js registry, C-7, E-6, dark-mode colors |
| 2 | `claude/b090-insurance-ai` | `73062c39` | Record a policy reads the declarations page by AI (D199) |
| 3 | `claude/b090-preview` | `61d8efb7` | Use preview of the next release on a test system (D198) |
| 4 | `claude/b090-inbox` | `b084c71b` | The Inbox: one row of views, one toolbar, one list (D200) |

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
- IDs: UNIT-21436..21517 (the handback's 50 tests, parametrized cases one each, then the two `system_preview` URL-matrix cases). `core/tests/test_approval_rules.py::test_raising_an_approval_amount_is_audited_naming_the_rule_and_the_board_member`, an older test that had no ID, is UNIT-21515. Persona scenarios SCN-6475..6484 (`walks_090_preview`, above 0.89.0's SCN-6474). Manual checks MAN-891..893 (use a preview on the POC, back to the release, never on production) from the handback, with a manual-only entry in `release_preview_198.yaml`.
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

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, 4 cores; the integrator's own database names (`hoa_integ0900*`). `gate --guards` with 3 workers, run as `nobody` as CI does.

- Guards (`ec57c72a`): `gate --guards` passed, 179 tests (380 s, the template migrated once); areas (accounts, community, governance agenda, the new guard tests, `regression/tests/test_gate.py`): 3,049 passed.
- Insurance (`dfcb59c6`): `gate --guards` passed, 179; areas (operations, renewals, the declarations URL-matrix cases): 408 passed.
- Preview (`4ba2ee39`): `gate --guards` passed, 179; areas (preview and its agent, Approval rules, host tasks, browser ops, server tasks, role map, the persona walk, the `system_preview` cases): 439 passed.
- Inbox (`0aa90b47`): `gate --guards` 3 failed, 176 passed (section 5). Fixed in `d7636a5d` and `b21b5c07`.
- Batch head `b21b5c07` (the two fixes of section 5): `gate --guards` passed, 179 (36 s, the template kept); inbox areas (comms, the menus and own-matters tests it changed, palettes, modes, the persona inbox walk, the inbox-view URL-matrix cases): 2,401 passed; ci stage 14/14.

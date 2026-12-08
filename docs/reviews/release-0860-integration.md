# Release 0.86.0 integration

Integration branch `claude/integ-0860`, from `main` at 0.85.0 (`7a295137`). Nine builder
branches merged one at a time, each followed by `python3 regression/run.py gate`. The first four
were cut from 0.83.0 (`3b2126a`), so each merge also brought them up to 0.85.0; the fifth,
`claude/b085-color-schemes`, was added by the coordinator once its builder had merged 0.85.0 into it.
`VERSION` stays 0.85.0; the coordinator bumps it at freeze. The CHANGELOG section is a draft
headed "Unreleased: 0.86.0" (a test requires the first numbered section to equal `VERSION`).

The builders' handback files (`HANDBACK_*`) were removed once reconciled. They stay readable
in each branch's history. A short summary of each follows.

## 1. One Inbox (D179), `claude/b085-one-inbox` (Opus)

- **What it does.** One board-side Inbox (`/board/inbox/`, url name `inbox`) replaces the entries and tiles "Owner questions and problems" and "Inbox".
  - Filters: Needs reply, Mine, Owners (with Closed questions), Vendors and other, Unmatched senders, Records requests (with each deadline). Search covers questions and email.
  - The email folders sit below the filters, unchanged.
  - Every row is labeled "Portal form" or "Email".
  - "Turn into an owner question" is a one-step action, offered only for an email whose single sender the portal matched.
- **Old addresses.** The board's `/requests/` redirects to the Inbox. Counts are per conversation.
- **Merge notes.**
  - No migrations.
  - The expected `core/navigation.py` conflict with 0.84.0's menu order merged cleanly.
  - Conflicts were only in docs:
    - `ui-navigation.md`: 0.84.0's menu text was kept, and the Inbox sentence replaced the "Owner questions and problems" one.
    - `glossary.md`: 0.84.0's "Votes and surveys (board side)" rows were kept, with the branch's My requests, Records requests and Inbox rows.
    - `decisions.md`: D176 to D178, then D179.
- **Open, from the handback.**
  - Scanned letters and texts as sources.
  - A reply box on an email that is not yet a question.
  - `walkthrough_words_068.yaml` still describes the old name (history).

## 2. Compact PDFs (D180), `claude/b085-compact-pdfs` (Opus)

- **What it does.**
  - Compact house style in `core/pdf.py`:
    - content from 0.45 in at the top;
    - 3/4 in sides;
    - body 10.5 pt, never below 9.5 pt body or 7.5 pt small print.
  - Window and plain layouts chosen by purpose.
  - A print-and-mail service's letter goes plain behind the service's own address sheet.
  - Printing on both sides is the default.
  - Tables are on one 98-character grid.
  - Payment slips print six to a sheet.
- **Measured.** A three-line mailed statement went from 2 pages to 1; a service piece from 4 sheets to 2.
- **Merge notes.**
  - The migration was renumbered `comms/0045_compact_pdfs` → `0047_compact_pdfs`, depending on `0046_held_outcome_expired`.
  - Conflicts were in `docs/claude/comms.md` (0.85.0's mail-hold lines kept, plus the branch's house-style and Compact PDFs lines) and in `decisions.md` (D180 after D179).
  - The catalogue file is renamed `compact_pdfs_085.yaml` → `compact_pdfs_086.yaml`, `since: "0.86.0"`.
- **Proposals left for the owner.**
  - A service statement could be its own covering letter, saving one more page per home.
  - Report PDFs shrink wide tables to 6 pt, below the small-print floor. This was already the case before this release.
  - Persona scenario outputs were not regenerated on the branch.

## 3. Phone codes for anyone without an elevated role (D164 and D163 addenda), `claude/b085-phone-codes-eligibility` (Opus)

- **Who can use codes by phone.** Every login that does not hold an elevated role (`core.policy.ELEVATED`, an office, or the staff flags), now or within the last 30 days. That includes a login with no home yet. The elevation guard is unchanged.
- **The board's "why not" note.** It appears on a person's page and on Invitations.
- **Under the mail hold.** The option reads "available after go-live", and enrolling sends nothing.
- **The test phone on Server tasks → Testers.**
  - Only a sysadmin can set it.
  - It is shown only as "ends 1234".
  - It is kept per server and never read on the live portal.
- **Merge notes.**
  - The migration was renumbered `comms/0045_test_phone` → `0048_test_phone`, depending on `0047_compact_pdfs`.
  - Conflicts:
    - `templates/community/setup/step.html`: the branch's Environment line, with the test phone, plus 0.85.0's Production site line.
    - `templates/mfa/index.html`: 0.84.0's shorter setup wording, plus the branch's "available after go-live" line.
- **Left open.**
  - `CLAUDE.md`'s Security rule still reads "homeowner-side logins may opt in" (still true, now narrower than the rule). Suggested wording: "logins without an elevated role may opt in". CLAUDE.md is left to the coordinator.
  - `is_staff` given later to a phone-code login is not held back from the Django admin. This is only relevant if `ADMIN_ENABLED`, and it was already so before this release.

## 4. Friendly wording, `claude/b085-friendly-wording` (Sonnet)

- **What it does.**
  - Every outgoing email, text and push message is reworded to be warmer and plainer.
  - A new guard, `comms/tests/test_friendly_wording.py`, bans internal terms in message text.
  - A new `payments.services.check_lead` makes check lines say "To pay, mail a check." when checks are the only way to pay.
- **Merged in full, the 20 rows marked LEGAL included.**
  - The first integration pass held those rows back, waiting for the owner's approval.
  - Owner, 2026-12-08 10:45 ET, relayed by the coordinator: "Approve all wording changes".
  - The hold was reverted, so the branch's wording, and its guard without any waiver, are as built.
  - The rows' list is kept below for the record.
- **Merge notes.**
  - `community/tasks.py`: 0.85.0's mail-hold notices were kept, with "in the portal" dropped as the branch did elsewhere.
  - `ledger/payment_slips.py` and `ledger/letters.py`: the compact grid was kept, with the branch's online-dependent slip head.
- **Fixed while integrating.**
  - The branch's statement slip head read `online` after the function had reused that name for the activity table. A truthy value there meant the slip always said "Paying by check?".
  - The head is now computed where `online` still means "online payments are on" (`slip_head`).

The 20 legal or official notices reworded (tone and order only; every fact, deadline, amount, citation and right kept), approved by the owner:

| # | Where | Message |
|---|---|---|
| 1 | `governance/ballot_links.py` `issue` | Voting is open (ballot link) |
| 2 | `governance/window.py` `_remind` | Vote reminder |
| 3 | `governance/window.py` `_notify_extension` | Voting extended |
| 4 | `governance/elections.py` `_email_nominee` | Nomination and reminder |
| 5 | `governance/elections.py` `_email_new_close` | Nominations close time changed |
| 6 | `governance/services.py` `meeting_notice_values` | Meeting notice default wording |
| 7 | `governance/services.py` `tell_co_owners` | Home has voted |
| 8 | `governance/presidents_letter.py` `send_emails` and its email template | Annual Board Letter |
| 9 | `arc/notify.py` `send_changes_requested_email` | ARC changes requested |
| 10 | `ledger/notice_email.py` `body` | Collection notice email copy |
| 11 | `ledger/statement_email.py` `_body` | Monthly statement email |
| 12 | `ledger/statement_send.py` `_email_body`, `_letter_words` | One home's statement |
| 13 | `ledger/opening_statements.py` | Opening statement |
| 14 | `ledger/services.py` `budget_notice_values` | Budget notice |
| 15 | `ledger/special_assessments.py` `notice_wording` | Special assessment notice |
| 16 | `ledger/letters.py` (Pay online, Questions, payment plan lines) | Statement letters and notices |
| 17 | `ledger/chargebacks.py` `notice_text` | Charge notice |
| 18 | `community/transfer_flow.py` `notice_paragraphs` (and `_removed_paragraphs`) | Transfer notice to previous owners |
| 19 | `community/transfer_flow.py` `_send_notice` | Transfer notice subject |
| 20 | `compliance/services.py` `notice_letter` | Violation notice letter |

The handback's placeholder check IDs (`FW-*`) were not issued. Its tests got `UNIT-` numbers like every other branch, and the catalogue is `friendly_wording_086.yaml`.

## 5. Color schemes (D182), `claude/b085-color-schemes` (Sonnet)

- **What it does.**
  - Seven schemes: Oak Green (unchanged), Creek Blue, Slate, Teal, Walnut, Rose and High contrast, each in light and dark and checked for AA contrast (`core/palettes.py`, generated `static/css/schemes.css`).
  - A personal choice on My profile, Appearance: mode System, Light or Dark, and a scheme or "Site default".
  - A default scheme per site: production Oak Green, the development site and the test box Creek Blue.
    - A sysadmin of that site changes it on System status, Site color scheme; it is audited by setting name.
    - It is stored per server (`core.EnvironmentAppearance`, fingerprinted), so a copy to the test box or a restore never carries production's choice over.
  - The development site's and test box's tab tint is kept; the colored bar and its settings page are removed.
  - The leaf logo and icons are drawn in each scheme. PDFs, emails and letters keep the Oak Green letterhead.
- **Merge notes.**
  - The builder had already merged 0.85.0; it merged here without conflicts.
  - Migrations: `accounts/0017_user_color_scheme_user_theme_mode` and `core/0040_environmentappearance` (after `0039_make_production`). The delivery-choice branch takes accounts 0018.
  - D182 had landed before D178 in `decisions.md`; it is moved after D180.
  - One test file (`community/tests/test_setup_wizard_guard.py`) needed `ruff format` after the textual merge.
- **Checks.** Run after merging, as the coordinator asked: its own tests, `core`, `accounts`, the community profile and setup tests, and the URL matrix (results in the handback to the coordinator).
- **Open.** The handback's screenshots were rendered from the stylesheets with a sample card, not from a live site; MAN-697 covers a look on real pages.

## 6. One delivery choice (D183), `claude/b086-delivery-choice` (Opus)

- **What it does.**
  - Each person makes one choice, email or mail, for notices, statements and letters (`community.services.delivery_choice`, stored as the notices consent with `CONSENT_VERSION` 2026-12-08). Statements follow it.
  - `ContactProfile.statement_emails` and `statement_paper` are removed by `community/0046_one_delivery_choice`. Its data rule keeps paper wherever the old choices disagreed, and moves nobody from mail to email.
  - Household members and view-only contacts get the choice too; for them it decides only the statement email.
  - The board's person page shows the choice, read-only.
  - The register gains a `delivery` column; an upload never changes anyone's choice.
  - "Same as my home's address" now offers every current home (`ContactProfile.mail_lot`).
- **Merge notes.**
  - The branch's D179 clashed with the one Inbox and is renumbered D183. The renumbering was done only on the lines the branch added (diff `7a295137..14dd2b79`): code comments, tests, persona scenarios, catalogue, docs and manuals.
  - Conflicts:
    - `docs/claude/comms.md`: the branch's held-messages line, plus 0.85.0's and the compact PDFs' house-style lines.
    - `decisions.md`: D183 after D182.
  - Migration `community/0046` follows `0045` unchanged.
  - The existing manual check "monthly statement email" is reworded for the one choice.
- **IDs.**
  - Renamed, keeping their IDs: UNIT-2506, UNIT-2512, UNIT-8299, SCN-1170, SCN-1171.
  - New: UNIT-19037..19062, for `test_delivery_choice.py` (26).
  - Manual checks: MAN-670 to MAN-673, from its block.
- **Final head `1ce07865` (owner's answers and the rename prompt).** Merged after the first head (`14dd2b79`); its new lines got the same D179 → D183 renumbering.
  - Mail choosers keep the statement email until paper statements are on.
  - A choice made before owning is reset on becoming an owner (`ContactProfile.delivery_reset_at`), and they are asked once at the next sign-in.
  - A co-owner rename that looks like another person asks "Are you trying to change ownership?" (`AccountChangeRequest.name_looks_different`). These are all in `community/0046_one_delivery_choice`.
  - Conflicts:
    - docs: the branch's text with D183;
    - `decisions.md`: D183's answers before D184;
    - `templates/community/_change_subject.html`: UI wording's card without the repeated reason, plus the new "Name looks like a different person" badge.
  - IDs: 17 more tests, UNIT-19164..19180, 43 in all for `test_delivery_choice.py`. SCN-3175 keeps its old key (no longer renamed). New manual checks: MAN-672, MAN-673.
  - Open, from the handback:
    1. A former owner who buys again is asked again.
    2. The ask at sign-in is once per session, not a blocking page; My items keeps the to-do.
  - The builder did not rerun its whole community, comms, ledger and accounts batch after its last two test fixes; those areas ran here after the merge (results in the handback to the coordinator).

## 7. UI wording and standards (`claude/b086-ui-wording`, Sonnet)

- **What it does.**
  - Approve, the reason box and Decline sit on one aligned row (`.decide-row`) on the home page card and on six detail cards.
  - "Kind" becomes "Type" in display text across about 80 files. The US English check now reports "kind" in display text and never rewrites it. Kept on purpose, marked: SQL column names, the AI prompt format, the historic CSV column, and two `arc/models.py` help texts that need a migration.
  - Server tasks: "Set up" and "Run" are the same size, with no ellipses.
  - Long selects fill their field, and date and month fields are 44 px tall.
- **Merge notes.**
  - The branch was cut from this branch's 0.85.0 + five-branch head (`b3d9b5d`) and merged cleanly after delivery choice; its later head `79fab3c2` (sidebar section spacing, CSS only, owner's request) is merged too.
  - `core/tests/test_us_english.py` passes on the merged tree, including delivery choice's new text.
  - `regression/manual.yaml`'s backup check now says "Back up now" (no ellipsis).
- **IDs.**
  - UNIT-19063..19073 (11): the stiff-word tests, and the board card test in `test_owner_name_change.py`.
  - The range also includes UNIT-19064, for `test_the_production_switch_is_on_the_server_step`, a 0.85.0 test that had no ID.
  - MAN-720..723, the branch's own block.
- **Flaky test fixed.** `core/tests/test_phone_layout.py::test_find_a_home_by_number_address_or_owner` searched for an owner named by the factory sequence. The search matches part of a name, so "Test Person 1" also found "Test Person 1x" on the other home when the sequence ran that way. The test now names the owner uniquely; the product is unchanged. Rerun 5 times under `-n 4` on the integration branch: 5 of 5 passed (44 tests each).
- **Board sidebar after the spacing change** (head `79fab3c2`, demo data, a board member who is also an owner):
  - Desktop, 1366 px: ![Board sidebar on a desktop](release-0860/board-sidebar-desktop.png)
  - Phone, menu open: ![Board sidebar on a phone](release-0860/board-sidebar-phone.png)
- **Left by the builder.** UI standards page priorities 1, 3, 5 and 6 and sections 1, 2 and 7-11 had no demonstrated defect without a browser walk.

## 8. Inbox privacy (D184, D185, D186), `claude/b086-inbox-privacy` (Opus)

The branch was built on one-inbox plus 0.85.0. It was merged last, at head `39b1182e`, which includes the owner's answers, the security review's fixes (M1-M3, L1-L3), "who asked" and "one place for messages".

**What it adds**

- **Private owner requests (D184).**
  - Requests are private to their raiser, unless the raiser checks "Share with my household". The raiser can share or stop sharing after sending.
  - Existing requests are private to their raiser.
  - A board setting, "Board members and staff see their own household's private requests", controls the board side. It needs a fresh second factor to change, is audited and tells the board. It is not applied while there is one board member.
- **A staff member's emailed reply (D185).**
  - It is posted publicly only from their own login address, with a single checked sender, under the hourly limit.
  - Otherwise it waits for that staff member alone and is hidden from everyone else.
  - No internal note can be made from email.
- **Other email to a topic address (D186).** Mail from an unknown sender stays in Other email until the board or the manager moves it to a topic address in its To or Cc. It then reaches that address's readers.
- **Who asked.** "Asked by" appears on the board side, never in Anonymous mode, and each owner-side email greets its reader by name.
- **One place for messages.**
  - A first public staff reply moves a request to In progress.
  - "Mark as resolved" has no note, and `ask_owner` is gone.
  - The "waiting" state reads as In progress (operations 0024, choices only).

**Merge notes**

- **Decisions renumbered.** The branch's D180, D181 and D182 clashed with the compact PDFs, the Approval rules page reference and the color schemes. They are now:
  - D184: private owner requests;
  - D185: staff emailed replies;
  - D186: the topic move.

  Only the lines the branch itself added were renumbered (diff `2529237d..39b1182e`, 94 lines in 40 files).
- **Migrations.** `operations/0023` and `0024` are as built; `comms/0049_staff_replies_and_topic_moves` now depends on `0048_test_phone`.
- **Conflicts.**
  - `comms/threads.py`: friendly wording's "Open it (sign in first):", the branch's staff note, greeting and follower line, and a "marked resolved" line that combines both sides.
  - `community/tasks.py`: friendly wording's notices plus the branch's `household_private_changed`, without "in the portal".
  - `ui-navigation.md`: the branch's line.
  - `glossary.md`: "types", from UI wording.
  - `docs/manual/board.md`: the branch's text, with "type".
  - `decisions.md`: D184 to D186 after D183.
- **US spelling.** The new docs said "tick" and "ticked"; `regression/tools/us_english.py` rewrote them to "check" and "checked" in `docs/glossary.md`, `docs/manual/board.md` and `docs/manual/owners.md`. The manual checks say "check box" too.
- **Stale references.** A grep for `ask_owner` and "needs more information" finds only the branch's own notes and its tests that prove the step is gone.

**IDs**

- New unit tests: UNIT-19074..19163 (90).
- Renamed unit tests, keeping their IDs: UNIT-773, UNIT-14350, UNIT-777, UNIT-793, UNIT-14091.
- New scenarios: SCN-6059..6082 (24).
- Renamed scenarios: SCN-1312..1314 (internal note only → a reply everyone sees).
- Manual checks: MAN-651..659, the branch's own block.

**Open, from the handback**

1. The household setting also applies to the auditor and the manager who live at the home.
2. The Inbox's daily email and the dashboard tile still give counts only (no names).
3. The new elevated action (changing the household setting) goes to the 0.87.0 Approval rules registry.

## 9. Test speed (`claude/b086-test-speed`, Opus)

Only tests, `conftest` and `.github/scripts/test_database.sh` changed; no workflow file and no product code.

- **What it does.**
  - The migrated test template is kept between runs on Bruce: a fingerprint of the migrations, the modules they import, the packages and the server decides whether it is reused. A dump is stored under the runner's work folder.
  - The two longest tests are split:
    - the lot-number sweep, now `core/tests/test_addresses_sweep.py`, one test per page;
    - the empty-database test, made smaller with the same assertion.
  - The switched-operations walk is now `core/tests/test_demo_review_045_walk.py`, which is already in `GATE_TESTS`.
  - The demo seed checks share one seed in `community/tests/test_demo_coverage.py`, and `documents/tests/test_demo_renewals.py` is removed.
  - The persona world is package-scoped; a new guard checks that every scenario module runs in savepoints.
  - The Annual Board Letter tests share one world.
- **Merge notes.** It merged cleanly; the builder had already updated the catalogue entries (`documents_renewals.yaml`, `fixes_045.yaml`).
- **IDs.**
  - Moved tests keep their IDs; the key follows the test:

    | ID | New test |
    |---|---|
    | UNIT-528 | `test_demo_coverage.py::test_seed_demo_builds_the_fictional_community` |
    | UNIT-533 | `::test_seed_demo_includes_operations_and_every_page_loads` |
    | UNIT-2962 | `::test_default_is_oak_creek_and_its_output_is_unchanged` |
    | UNIT-10937 | `::test_demo_homes_have_the_houses_either_side_as_neighbors` (the oak_creek case) |
    | UNIT-4391 | `::test_demo_has_every_renewal_and_retention_state` |
    | UNIT-4167 | `::test_without_a_key_the_demo_skips_onboarding` |
    | UNIT-6742 | `::test_no_personal_data_in_the_sheet_of_the_demo_community` |
    | UNIT-10938 | `test_demo_datasets.py::test_demo_homes_have_the_houses_either_side_as_neighbors` (the fresh_start case, no parameters now) |
    | UNIT-3610 | `test_addresses_sweep.py::test_the_sweep_has_its_pages` (the guard that stands for the old single sweep) |
    | UNIT-5029 | `test_demo_review_045_walk.py::test_the_walk_has_its_urls` |

  - UNIT-4970 keeps its node ID.
  - New: UNIT-19181..20390 (1,210). They are the per-page sweep cases, the per-URL walk cases and the template tests, plus any other test in those files without an ID.
  - New scenario: SCN-6083 (`test_every_scenario_module_runs_in_savepoints`).
- **Finding from the handback, for the owner (product code, not changed).** About 30% of the persona suite's time is signing in. Most of that is allauth's "Successfully signed in" message, which renders with the navigation context processor (every My items query). Proposed for the next release.
- **Risks from the handback.**
  - A schema change outside migrations, their imports and packages would reuse a stale template. `HOA_TEST_DB_TEMPLATE=0` turns reuse off, and the fingerprint has a `FORMAT` constant to bump.
  - The docker-exec path could not be run in the build container. Read the `[template_db]` lines in the first two Bruce runs: the first should say "migrated and stored", the second "restored from".

## Persona suite follow-ups at integration

- **Profile home address.**
  - The scenarios `people.profile_home_address` (`test_area_ops_vendors.py`) followed 0.85.0's one-home rule. They now follow D183: every current home is offered, and the household member (`authorized`) gets their household's home.
  - The matrix decision and the scenario outcomes are updated together.
- **Paper statements.** `test_owner_comms_083.py::test_monthly_paper_statements_go_to_paper_homes_with_a_balance_owed[paper_owner]` expected an owner with a login who chose paper to keep the statement email. Under D183 (one delivery choice) a mail chooser gets paper once paper statements are on, so the scenario now expects the paper statement.
- **Catalogue map.** New catalogue files are mapped for the catalogue guard:
  - `one_inbox_086.yaml` → `inbox.access`;
  - `inbox_privacy_086.yaml` → `owner_request.submit` and `inbox.receive_reply`;
  - `phone_codes_086.yaml` → `signin.stronger`;
  - compact PDFs, friendly wording, UI wording and color schemes: `not_persona` (`layout_or_wording`).
- **Open.** No persona scenario walks phone-code eligibility by role yet; its unit tests cover every elevated role. Color schemes' sysadmin-only site default is likewise covered by unit tests only.

## Regression IDs

### Unit IDs

Next free on `main` was UNIT-18824. The branches' placeholders, UNIT-18776 onward, had already been used on `main`.

| Branch | New IDs | Tests |
|---|---|---|
| One Inbox | UNIT-18824..18874 (51) | `test_one_inbox.py` (48); the URL matrix's two `inbox_to_question` cases; the phone layout's Inbox filter case |
| Compact PDFs | UNIT-18875..18903 (29) | `test_pdf_compact.py`, `test_print_mail_compact.py`, `test_statement_compact.py` |
| Phone codes | UNIT-18904..18954 (51) | `test_phone_eligibility.py` (30), `test_testphone.py` (21) |
| Friendly wording | UNIT-18955..18965 (10; the number issued for the hold's waiver test, since removed, is left unused) | `test_friendly_wording.py` (3), `test_check_lead_wording.py` (7) |

| Color schemes | UNIT-18966..19036 (71) | `test_appearance.py` (33), `test_palettes.py` (22), `test_scheme_icons.py` (13), the URL matrix's two `site_scheme` cases, the setup wizard guard's color scheme case |

| Delivery choice | UNIT-19037..19062 (26) and UNIT-19164..19180 (17) | `test_delivery_choice.py` (43) |

Two renamed tests keep their IDs. Only the key changed:

- UNIT-14499: `test_board_requests_page_is_owner_questions_and_problems` → `test_board_requests_page_is_the_one_inbox`.
- UNIT-7505: `..._about_14_mm_high` → `..._about_11_mm_high`.

### Manual checks

The branches' MAN-638..642 numbers collided with `main`'s, so they were renumbered:

| Branch | Branch's number | New ID | Check |
|---|---|---|---|
| One Inbox | MAN-639 | MAN-690 | one inbox on desktop and phone |
| One Inbox | MAN-640 | MAN-691 | owner email turned into a question reaches the owner |
| Compact PDFs | (none) | MAN-692 | compact letter in a double-window envelope |
| Phone codes | MAN-639 | MAN-693 | phone codes offered to an invited person with no home |
| Phone codes | MAN-640 | MAN-694 | board sees why phone codes are not offered |
| Phone codes | MAN-641 | MAN-695 | phone codes read available after go-live under the mail hold |
| Phone codes | MAN-642 | MAN-696 | test phone on Testers survives a refresh of the test box |
| Inbox privacy | MAN-651..659 (its own block) | MAN-651..659 | share with my household; joint owners' private questions; staff emailed reply; held staff reply; other email moved; household private requests hidden; raiser shares after sending; who asked; one place for messages |
| UI wording | MAN-720..723 (its own block) | MAN-720..723 | approve and decline cards; Server tasks Set up and Run; no 'kind' on screens; collections How to mail it |
| Delivery choice | MAN-670..673 (its own block) | MAN-670..673 | one delivery choice; same as my home for two homes; rename that looks like another person; delivery choice asked again on becoming an owner |
| Color schemes | (none) | MAN-697 | color schemes on a phone and a desktop |
| Color schemes | (none) | MAN-698 | tell production and test apart |
| Color schemes | (none) | MAN-699 | site default survives a copy and a restore |

The manual IDs file's "highest issued" is now MAN-723 (UI wording's block, MAN-720..729). MAN-651..689 stay reserved for other builders.

### Decisions and catalogue

- **Decisions.** No two branches used the same D number: D179 is the Inbox, D180 the compact PDFs, D182 the color schemes, D183 the one delivery choice (renumbered from its D179), D184 to D186 the inbox privacy work (renumbered from its D180 to D182), and the phone branch added addenda to D163 and D164 (D181, the Approval rules page, is referenced but belongs to another branch).
- **New catalogue files.** `one_inbox_086.yaml`, `phone_codes_086.yaml`, `friendly_wording_086.yaml`, `color_schemes_086.yaml`, `ui_wording_086.yaml`, `inbox_privacy_086.yaml`, the branch's own `delivery_choice_086.yaml`, plus the renamed `compact_pdfs_086.yaml`.
- **Updated catalogue file.** `phone_signin_057.yaml`'s first feature now says "logins without an elevated role".

## Test results

Final head runs (before the last two test-only commits, which were rerun on their own files):

- `regression/run.py gate`: 2,730 passed.
- `--stage ci`: 14 passed, 0 failed.
- The whole persona suite (`regression/scenarios`): 6,207 passed and 1 failed, the paper-statements scenario above, fixed after the run (105 passed on a rerun of its file and the quality guards).

Earlier targeted batches are recorded in the handback to the coordinator. Per merge, every gate run used its own database name, set inline.

URL-matrix cases for 0.84.0 and 0.85.0 pages (neighbor import, mail-hold release status, make production, sole board, the auditor's executive-session cases) and `test_the_production_switch_is_on_the_server_step` had no unit IDs on `main`; they were left for the ID tool to issue on the next run, since they are not this release's.

## Full-history secrets scan

The coordinator asked for the full-history gitleaks scan (manual and weekly runs) to pass. On `main` it failed with 5 findings, all fictional redaction-test values:

- `core/tests/test_error_reports.py:29`, from commit `c0a114c1`.
- `core/tests/test_update_log_task.py:48, 49, 99`, from commit `023ce529`.

The four distinct values are now exact entries in `.gitleaks.toml`'s single `[allowlist]` table, with a comment naming the files; no regex characters, as `core/tests/test_image_pins.py` requires. Verified locally with gitleaks 8.24.3 (the CI pin):

- `gitleaks git --log-opts=--all` over 1,264 commits: no leaks.
- The range from `origin/main` to this branch: no leaks.
- `.gitleaks.toml` itself, scanned with `main`'s configuration: no leaks.

## Release security review (on `64da9207`) and its fixes

A read-only code review run by the coordinator found no highs. Every item was fixed on this branch with tests; one line per item:

- **B1 (medium): statement email footer.**
  - The footer now names the one "Notices, statements and letters" choice and links My profile.
  - A mail chooser emailed while paper statements are off reads "You chose mail. Until the association mails statements, we email yours; it is always in My account."
  - The docstrings and the `statements.paper_frequency` help no longer name the removed boxes.
  - Guard test: no product code or template names the removed boxes.
- **B2 (medium): test template.**
  - Every worker's copy re-applies `apply_runtime_grants()`.
  - A reused or restored template must carry every append-only trigger, or it is built afresh.
  - The fingerprint covers every models file, `core/db_roles.py`, `core/apps.py` and their imports, relative ones included (format 3).
- **B3 (medium): held staff replies.**
  - A held staff reply is hidden from others only while its staff member can still post on that thread (`inbox_match._staff_writer`), and for at most 3 days.
  - After that it is in the board's Held replies, marked "Waited for <name>". It is sorted as the sorting board member's own internal note, never posted as the staff member's reply.
  - The confirm page's refusal now says where the reply went.
- **B4 (low):** money columns are 14 characters wide ("-$1,234,567.89"), and a right-aligned cell is never cut.
- **B5 (low):** the Inbox's closed questions keep the newest 500, ordered in the database.
- **B6 (low):** the requests CSV, My items and the Inbox list name who asked through `operations.services.asker_names`, one query each. The name is blank while the thread is in Anonymous mode.
- **B7 (low):**
  - A person whose last choice was mail keeps mail when they become an owner, and is still asked again (`delivery_reset_at`).
  - An email or blank choice resets as built.
- **B8 (low):** the scenario savepoint guard also fails on `django_db(transaction=True)`, `transactional_db`, `live_server`, serialized rollback and transaction or live-server test cases.
- **B9 (nit):** the appearance preview's reset falls back to the site's default scheme. The page carries `data-site-scheme`.
- **C1 (low):** the ARC reviewers' Inbox scope applies the board side's filters (a waiting staff reply; email that became an internal note the reader may not read), through one shared helper.
- **C2 (low):** saving a test system's test phone needs a fresh passkey or authenticator check (fresh-check registry), and the board is told (`test_phone_changed`).
- **C3/E2 (docs):**
  - The test phone is kept per environment label (production, test, development), not per server fingerprint; this is now said in `decisions.md`, `deployment.md` and the sysadmin manual.
  - `security.md`'s list of pages open without signing in now names the sign-in pages' pictures (`branding_logo`, `branding_icon`, `/scheme-icon.svg`).
- **E1 (low): template dump store.**
  - Only runs on `main` started by the schedule, by hand or by a push write the store (`HOA_TEST_TEMPLATE_STORE_WRITE`, decided in `.github/scripts/test_database.sh` from `GITHUB_REF` and `GITHUB_EVENT_NAME`). Pull-request runs may read it but never write it.
  - A restored template is still checked: fully migrated, every append-only trigger present, the grants applied again.
  - No workflow file changed.
- **E3 (low):** the owner-side "Are you trying to change ownership?" prompt uses the word rule only (`name_changes.shares_no_name`). Another person's matching name sets only the board's flag, so the prompt reveals no one.
- **CLAUDE.md:** now says "logins without an elevated role (now or in the last 30 days) may opt in to Twilio Verify phone codes, never board or staff". Four small trims keep it under 8 KB (8,189 bytes).
- **IDs:** UNIT-20391..20409 and SCN-6084 for the new tests.

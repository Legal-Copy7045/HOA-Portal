# Handback: B087 docs and persona walks (branch `claude/b087-docs-walks`)

Base: `origin/main` v0.86.0 (583aa31f). No product code changed: no walk found a product bug.
The integrator edits VERSION, CHANGELOG.md, `regression/ids/*`, `regression/manual.yaml` and
RUNS.md from the lists below; the proposed IDs are in `HANDBACK_docs_walks_ids.yaml`.

## 1. Persona walks (`regression/scenarios/test_walks_087.py`, 121 tests)

Eight new functions in `matrix.FUNCTIONS`, each with its `DECISIONS` entry (every persona
allowed, refused or n/a with a reason). They use only the shared world's savepoints: no committed
test.

| Function | Catalogue | Walked |
|---|---|---|
| `arc.neighbor_import` | arc_neighbor_import_084 | each board member uploads, checks (counts) and imports; neighbors written; counts-only audit; export audited; manager, sysadmin, auditor, ARC reviewer, committee chair, owner, tenant refused at every step (403, nothing changed); a visitor sent to sign in |
| `server.make_production` | production_switch_178 | the sysadmin's request (task, hold switched on, audit by setting name, every board member emailed, no owner); wrong word and demo data start nothing; board, treasurer, manager, auditor, owner refused; 404 on the test box and once live; after the switch the testers are cleared (audited by count) and the board is told how to open mail |
| `mail_hold.held_review` | production_switch_178 | each board member reviews what the hold kept, sends one chosen message (released, delivered), the other is discarded; audit without subject or address; manager, sysadmin, auditor, owner never see or open it |
| `board.sole_member` | sole_board_084 | three seats resigned: the president records a co-owner on their own home alone only with a fresh check (SoloApproval, audit, listed); with four members, or after removing the last colleague (90-day guard), refused even fresh; a seat for oneself refused; the next member gets "Done alone by the sole board member" in My items and acknowledges it; manager, sysadmin, auditor, owner gain nothing |
| `invite.welcome_letter` | welcome_invite_084 | each board member invites an owner without a login (the welcome letter: home, dues, one link, the "Create your Account" button, "Not sure this email is real?", no token or address in the audit, never another home); a household member gets the household letter without dues; a person with no home the short invitation; manager, sysadmin, auditor, owner, tenant refused with nothing sent |
| `signin.phone_codes` | phone_codes_086 | 13 non-elevated personas (committee members, owners of every shape, former owner, tenant, contacts) set up codes by phone (number usable from tomorrow; never in the audit); board, offices, manager, auditor, sysadmin, ARC reviewer: 404, nothing sent; an ARC role ended 10 days ago refuses, 31 days allows; the board's note on an invited person who becomes elevated; owners and the manager never read it. **Variants**: `feature:phone_signin` off/on and `mail_hold` not_production/held/open ("available after go-live" and the board's note under the hold) |
| `appearance.own_scheme` | color_schemes_086 | every login with a second factor sets its own mode and scheme (drawn on `<html>`), never another's, not audited; a bad choice, a visitor and an unenrolled login save nothing |
| `appearance.site_scheme` | color_schemes_086 | the sysadmin sets the site default (audited by setting name and environment; a person's own choice wins; the same value again writes nothing); board, manager, auditor, ARC reviewer, owner, tenant, visitor refused |

- `catalogue_map.yaml`: `baseline_b083` is now empty and `BASELINE_MAX = 0`
  (`test_catalogue_guard.py`); `color_schemes_086.yaml` moved from `not_persona` to the two
  appearance functions (the site default is a permission, not wording).
- Each of the six catalogue files gains a "Persona walk (B087)" feature whose `match` covers every
  new scenario (checked: 121 of 121 matched).
- `variants.py`: a `feature:` axis on a security feature (`features.SECURITY_FEATURES`, e.g.
  `phone_signin`) is now switched with the president's own signed-in session, whose second factor
  is fresh, as its page asks (it raised `FreshCheckNeeded` before; documented in the module).
- Mutation check (`python3 -m regression.scenarios.mutate --no-side-effects --functions <the
  eight>`): 12 mutants, 11 killed, 1 reviewed as equivalent and recorded in `DECISIONS`
  (`grant:mail_hold.open:manager`: the review page also requires a board seat,
  `comms/mailhold_views._board_member`). `signin.phone_codes` and `appearance.own_scheme` have no
  policy permission (eligibility and a personal display choice), so no permission mutants.

## 2. Documentation refresh (roadmap item 1)

`docs/manual/{README,owners,board,manager,arc,finance,security,operations,sysadmin-setup,feature-index}.md`,
`docs/glossary.md`, `docs/claude/ui-navigation.md` brought up to 0.86.0: one Inbox (D179) with its
filters and "Turn into an owner question", private owner questions and "Share with my household"
(D184), one place for messages, emailed staff replies (D185), topic-address mail (D186), compact
letters and "Print on both sides" by default (D180), color schemes and Appearance (D182), one
delivery choice (D183), phone codes by role with the reasons and "available after go-live", the
production switch and held-mail review, the sole board member, welcome-letter invitations, Import
home neighbors, Server tasks "Set up"/"Run", Kind -> Type. Removed: "Owner questions and problems"
as a separate entry, "Ask the owner for more", the statement boxes, "Board tools", the colored
environment bar, the Approval rules page (not on main). Every bolded page, menu and button name
added was checked against the templates and `core/navigation.py`; owner menu paths follow
`OWNER_GROUPS` (My home, Votes and meetings, Documents, Community). No owner-facing manual names a
script or command.

## 3. Findings (no product bug; for the owner or a later release)

1. **Wording, 0.86.0 CHANGELOG** (already released): "anyone without a board, office, manager,
   committee, auditor or sysadmin role can now choose sign-in codes by phone". The code
   (`policy.ELEVATED`) and the walk show ordinary committee members *may* use codes by phone; only
   the ARC reviewer role is elevated. The manuals and glossary now say "ARC reviewer". Proposed
   0.87.0 changelog line below.
2. `core/navigation.py` comments still mention the removed "Board tools" section (around line
   1832 and `_drop_board_tool_twins`), and describe Home change requests (ARC) and Violation
   notices as sub-pages of My requests (lines 324, 773): comments only.
3. The Setup guide's section is titled "People and sign-in" but its step is "People and access"
   (`community/setup.py:38`, `:209`).
4. `templates/core/server_tasks.html:26`: the links "Restore from a backup…" and "Disaster recovery
   test…" keep a trailing "…" (0.86.0 removed it from buttons; these are links).
5. `templates/community/my_profile.html:5` says "your directory and email choices" while the
   section is "Directory and emails"; `templates/mfa/index.html:17` "Get a code by text or phone
   call" vs the setup page's h1 "Get your sign-in code by phone".
6. `python3 regression/tools/us_english.py --check` flags three files already on main
   (`community/register_import.py` incl. the visible `CONFLICT_MAILING` "mailing address for post",
   `core/tests/test_update_log_task.py`, `arc/tests/test_signed_form_old_label.py`); not changed
   here (product code / tests outside this scope) — see the test results for whether
   `test_us_english` excuses them.

## 4. Proposed CHANGELOG lines (0.87.0)

- Tests: the last four features that had no persona walk (Import home neighbors, Make this the
  production site with the held-mail review, the sole board member, the welcome-letter
  invitation) are now walked as every role, as are sign-in codes by phone by role and the color
  schemes; nothing is left waiting for a walk.
- Changed: the manuals and the glossary describe everything up to 0.86.0: the one Inbox, private
  owner questions, one delivery choice, compact letters, color schemes, the production switch,
  the sole board member and welcome-letter invitations, with every page and button name checked
  against the portal.
- Fixed (wording): 0.86.0's note on codes by phone said committee members could not use them;
  only ARC reviewers (with board members, officers, the manager, the auditor and the sysadmins)
  cannot. Other committee members can.

## 5. Proposed manual checks (`regression/manual.yaml`, MAN-760..762)

```yaml
- key: sole board member acknowledgment on a phone
  check: "With one board member left, they record a co-owner on their own home after a fresh passkey or app check; the banner shows; a second member then seated sees Done alone by the sole board member in My items and acknowledges it with I have read the list on a phone (MAN-760, D177)."
  steps: "Test system with demo data; end all board seats but one; act as that member; seat a second member; sign in as them on a phone."
  last: "not done yet"
- key: held mail review after the production switch
  check: "On the POC after Make this the production site, Open mail to the community lists the held messages by area with recipient and age; Send selected sends only the ticked one, the rest are discarded, and the board gets the summary by count (MAN-761, D178)."
  steps: "POC install with fictional data; as the sysadmin make it the production site; trigger two owner emails; as a board member open mail and send one."
  last: "not done yet"
- key: manuals match the menus and buttons
  check: "Open the owner, board, manager and sysadmin manuals beside the portal in each role: every menu path, page and button named exists with that name (MAN-762)."
  steps: "Demo data; sign in as an owner, a board member, the manager and the sysadmin; follow each manual's Where: lines."
  last: "not done yet"
```

## 6. Tests run

- New walks: `pytest -n 3 regression/scenarios/test_walks_087.py`: 121 passed.
- Guards: `test_variants_guard.py`, `test_scenario_quality.py`, `test_catalogue_guard.py`,
  `test_access.py`: 260 passed.
- Release readiness (development.md): the whole `regression/scenarios`, split as CI splits it, on a
  database migrated from scratch (`HOA_TEST_DB_TEMPLATE=0`, fresh name `hoa_b087`),
  `-n auto --dist worksteal`: `--shard 0/2` 3127 passed (12 min 44 s), `--shard 1/2` 3127 passed
  (13 min 9 s).
- `core/tests/test_us_english.py`, `test_ux_nav.py`, `test_ci_local_runner.py`,
  `community/tests/test_household_member_wording.py`, `ledger/tests/test_budget_line_category.py`:
  121 passed (after removing one "(formerly "Kind")" the check caught). `test_us_english` passes on
  main's three flagged files (they are excused there), so finding 6 is informational.
- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `python3 regression/run.py gate <the four scenario files>`: lint, migrations, secrets and tests as
  CI runs them (2918 passed): gate passed.
- Mutation check on the eight functions: 11 killed, 1 equivalent (recorded).

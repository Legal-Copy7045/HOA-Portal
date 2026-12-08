# Handback: B084 area "people and setup"

Branch `claude/b084-area-people-setup`, from `claude/b083-persona-suite` at 72e77d8
(already rebased on 0.83.0 when I started, so everything is written and run against 0.83.0).

## What was walked

New file `regression/scenarios/test_area_people_setup.py`: 179 scenarios (with persona
parameters), all passing. There are 15 new functions in `matrix.py` (block "B084 area
people and setup"), and 13 files were removed from `baseline_b083` (86 entries → 73).

| Catalogue file | Function(s) | What the personas do |
|---|---|---|
| address_045 | `home_picker.suggest` | 14 member personas find every home by address with owner names only. No contact details or money, and nothing is audited. The former owner and the sysadmin get nothing. Anonymous is sent to sign in and POST is refused. The unenrolled login gets nothing. A home with no owner (D175) appears with no names. A violation is reported by typed address (close matches offered). Board-only Home neighbors. An owner's resale form lists only their two homes. |
| fresh_checks_059 | `fresh_check.sensitive` | A role grant on the person page, and the start and approval of a sign-in reset, each ask for a fresh check on a stale session, then succeed fresh (the starter cannot approve). Changing someone else's contact details needs a fresh check: refused and audited, then on a fresh check every address is told and no address appears in the notice. A person changes their own phone without the staff check. No self-grants of a role, office or ownership, even with a fresh check. Ordinary pages need no fresh check. |
| home_town_line_0641 | `community.town_line` | Each board member sets the town line. It is audited without the address, and letters to the home (the paper owner with no login) carry it while screens keep the street. The former owner never gets the home they left; the buyer does. Manager, auditor, owner, tenant and ARC are refused. A bad line is refused in both the service and the wizard. |
| person_merge_064 | `person.merge` | Each board member merges at once on the pages: the phone moves, the email never goes onto a record with a login, the audit holds ids only, and the merged record shows on the keeper's page as "Also recorded as". A merge with history needs a second board member: My items for the other board members, the proposer cannot approve, and the ownership is ended and reopened with its deed date. D65: the director (joint on the sole-no-login home) is refused, and the refusal is audited. No merging into your own record, and two logins are refused. A stale session goes to the re-check page. In setup mode one board member approves alone, never on their own record. Undo is exact. 7 non-board personas are refused on every page and POST. |
| recovery_shorten_048 | `recovery.shorten` | President proposes on the page and treasurer approves. Emails go to the owner and to the other three board members ("[Board]"), with no identity note in any email. My items go to the others, not the proposer. A stale check is refused. Household (D65): a board member added to the owner's household is refused and audited. Setup mode never lets one board member approve alone (ALWAYS_TWO). 6 non-board personas get 403. |
| register_import | `register.conflicts` (adds to b083's `register.import`) | Treasurer's import: a home that already has owners is left alone, a person is matched by email (any case), joint owners are recorded joint, an address-only row loads a home with no owner, and the audit holds counts only. The importer's own home is left for another board member, then recorded by the secretary. An infected file is refused (400), nothing is stored, and the audit shows `register.upload_blocked`. 5 non-board personas are refused on the detail, file, run and remove pages. |
| rollout_055 | `rollout.invite` | 4 board members see the statuses: joint owners under one home, paper and no-login owners not yet invited. 7 others are refused on every page and POST. A batch stops at the daily cap, and the invitation email goes to the person's own address. A printed letter PDF has the welcome letter, then the code box; it is recorded as mailed, the code opens the sign-up, and a letter is refused for someone with an email. The board is told after 14 days in My items and the weekly email, which give counts and no names. Reminders carry `reminder=True`. |
| settings_048 | `settings.zone_logo_records` | Board changes the time zone (warning shown, audited from and to). Five others are refused. Board or sysadmin uploads a logo, which is audited without its file name. Manager, auditor, owner and ARC are refused. Keeping every record forever stops disposals, is audited and is shown on Community settings. |
| settings_060 | `settings.page` | Board reads rows, filters and edit panels; the cited monthly charge shows. The manager reads with no forms. Owner, ARC, tenant, former owner and sysadmin are refused. A loosening waits on its row and another board member sees it. |
| setup_wizard | `setup.wizard` | Each board member saves Community details through the services with audit, then moves on to the next step. 8 others are refused (nothing saved). Anonymous goes to sign in. Skip saves nothing. My items show to board members only until the guide is finished. No step has a key or secret field. |
| setup_parts_069 | `setup.progress` | The same progress line appears on Settings, a step, Review and My items. Each step shows its section, Step N of M, the needed tag and the skip note. Homes and owners is done by the data. |
| wizard_order_064 | `setup.order` | Back and Next follow the order. A switched-off step is left out of Review. Saving without typing records nothing, and Use the default records the default. Review is printable with Needs attention first and steps in order, and citations show for governing settings. |
| view_as_person_055 | `preview.view_as_person` | Board (president, director) views an owner of two homes: both homes open, a third is 404, it is read-only, audited, and Exit returns to the person. The manager does it from a home's Preview as owner. A board member is shown without board powers. A former owner sees history only; a tenant is shown as a tenant. Nobody can view themselves or a staff-only person. An ownerless home keeps the one-home view. Five others are refused. Production returns 404 with no button. |
| welcome_offices_preview_056 | `preview.view_as_person`, `rollout.invite`, `welcome.letter`, `offices.duties` | The person's own requests show, never the viewer's, and stay read-only. Each board member saves a letter version (audit without text) and previews the PDF. Five others are refused. An owner reads only their own letter. After a sale, the buyer with a login gets the email with `welcome-letter.pdf`, and a buyer with no login gets nothing. Each board member records an office's duties in the Setup guide. Owners, the tenant and the manager read them, and only the board gets the edit link. Offices grant no extra power. |

## Product bugs found and fixed (small, with tests)

1. **No board could record an office's duties (D158).** `community.rules.validate_value` ran the one-or-two-word check meant for `charge.term` on every free-text rule. That refused the board offices' duties ("a sentence or two, with the article") and `tax.nonqualifying_accounts` (account numbers) on the Setup guide, Community settings and configuration import. Fix: only `TERM_RULES` (`charge.term`) keeps the word check. Other free-text rules take one line of plain text up to 200 characters (the column's length), with no control characters. `community/docread.py` now tells the reader the same. Tests: `community/tests/test_rule_text_values.py` (new), plus the persona scenario `test_a_board_member_records_an_offices_duties_in_the_setup_guide`.
2. **"Record the offices' duties" on Who can do what linked to the wrong step.** It opened Meetings and voting, but the duties have been on "Records, resale and board offices" since the 0.69.0 split. Fixed in `templates/core/role_map.html`, with `core/tests/test_office_duties.py` updated to the new step. Manual: `docs/manual/board.md` (board offices paragraph).

Neither change touches a security, legal or governance rule, and no page was removed.

## Expected-to-fail scenarios

None.

## Noted, not changed

- **View as a person and the manager.** `view_as_person_055.yaml` says "only the board and manager start it". The person page's start (`core.preview.start_person`) needs `person.manage`, which is board-only, so the manager gets 403 there. The manager starts it from a home's Preview as owner, which opens the home's first owner as a person. I left the authorization alone, and the scenario walks the manager through the home. The catalogue wording may want "the manager from a home".
- `BASELINE_MAX` in `test_catalogue_guard.py` is still 86 (the baseline now has 73 entries). Lowering it would conflict with the other area builders, so the coordinator can lower it once everything is merged.

## Not walked

Not walked here, because they're covered by their unit tests and not role-specific:
- logo SVG sanitising
- zip-bomb and macro refusals on the register
- the IMb routing digits
- the `import_register` command

The register's address-only rows and homes with no owners are walked in b083's `test_register_homes_083.py`; I added one address-only row to the conflicts import.

## Runs

- `pytest regression/scenarios/test_area_people_setup.py -n 8`: 179 passed (the last full run had 177; the 2 scenarios added after it pass on their own).
- `pytest regression/scenarios/test_catalogue_guard.py`: passed.
- Changed areas' unit tests: see the commit message.
- `ruff check . && ruff format --check .`: clean.

## Proposed IDs

`HANDBACK_area_people_setup_ids.yaml` has 179 scenario IDs and 8 unit IDs, numbered after the highest issued. The coordinator renumbers them if they collide with another builder's.

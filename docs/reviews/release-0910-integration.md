# Release 0.91.0 integration

Integration branch `claude/integ-0910`, from `ab599a5f` (`main` v0.90.0 plus the restored "Lean test passes" section). Integrator: Opus. Each branch is merged as it is handed back (`git merge --no-ff`), then `run.py gate --guards`, the branch's own apps and any list tests its change touches (URL matrix, host tasks, Approval rules); the ci stage at the end of each batch. The lean passes (`docs/claude/development.md`) bind: shellcheck-py and node Playwright installed first, every run with `-rs` (a skipped check is not a pass); before freeze one shuffled whole-suite run from zero plus the ci stage.

IDs are issued above 0.90.0's highest (UNIT-21733, SCN-6518, MAN-901).

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b091-bulk` | `cc1da81f` | Bulk actions for low-risk board items (D203); C-6 scoping label guard |
| 2 | `claude/b091-yearly-summary` | `a8b2e582` | Yearly summary (D202) |
| 3 | `claude/b091-agenda-sources` | `32a63f76` | Agenda sources (D204) |
| 4 | `claude/b091-insurance-fields` | `22d6a969` | Insurance fields (D205) |
| 5 | `claude/b091-walk-flows` | `0c8c23ff` | Walk flows (D201) |
| 6 | `claude/b091-review-fixes` | `26e5c1af` | 0.91.0 security review fixes, the walk-flow product bugs, the vendor form's Referrer-Policy (D79 addendum) |

## 1. Bulk actions (`claude/b091-bulk`, D203, C-6)

- Base `ab599a5f`; merged cleanly (`1ee80d5`). No migration.
- IDs: the handback's 37 tests became UNIT-21734..21770 in its order (`test_bulk_091.py`, then the C-6 tests in `test_scoping_inventory.py`; six parametrized keys the handback had cut at a space written in full from collection); the four URL-matrix cases `bulk_confirm` and `bulk_result` (owner A/B and anonymous), which the handback left out, UNIT-21771..21774. Persona scenarios SCN-6519..6527 (`bulk_091`), manual check MAN-902 ("bulk 091: check, confirm and send on a phone"), both as proposed. HANDBACK file removed.
- Catalogue `regression/catalogue/bulk_actions_091.yaml` (the branch's; two entries, D203 and C-6) matches all of them; the URL-matrix cases fall under the matrix's own entry.
- Changelog: two lines written from D203 and the branch (none relayed).
- Not ours to fix here: collecting the persona suite shows about fifty scenario cases on `main` with no ID yet (`finance`, `notices_people`, `owner_comms_083`, `variants_guard` parameter cases); the scenarios stage issues them on its next run as before. Bulk added none of them.

## 2. Yearly summary (`claude/b091-yearly-summary`, D202)

- Base `ab599a5f`. Conflicts: `docs/decisions.md` (D202 here, D203 from bulk at the same place; both kept, in number order) and `regression/scenarios/matrix.py` (`ledger.yearly_summary` beside `board.bulk_actions`; both kept). No migration (a send is a `StatementSend` with period `s<year>`).
- IDs: the handback proposed UNIT-21734.. and MAN-902..903, taken by bulk. Issued: the 18 tests of `test_yearly_summary_091.py` UNIT-21775..21792 (collection order), the eight URL-matrix cases for `my_yearly_summary`, `my_yearly_summary_pdf`, `lot_yearly_summary` and `lot_yearly_summary_pdf` (owner A/B and anonymous) UNIT-21793..21800; persona scenarios SCN-6528..6535 (`yearly_summary_091`); manual checks MAN-903 ("the PDF reads well printed and on a phone") and MAN-904 ("the emailed summary arrives as chosen"), added to `regression/manual.yaml` from the handback's text, and `^manual:yearly summary 091: ` added to the catalogue's first feature as the handback asked. HANDBACK file removed.
- Changelog: one line written from D202.
- Found on the way (not this branch's): `docs/manual/finance.md`, `docs/manual/owners.md` and `docs/claude/ui-navigation.md` have carried unresolved merge-conflict markers since 0.88.0 (`<<<<<<< HEAD` / `>>>>>>> origin/claude/integ-0870`). The HEAD side is the 0.88.0 text in each (statements always on paper for owners not on email, the six-card My profile, the 0.88.0 menu wording); kept, markers dropped (`5a0c48a`). Checked against the other side as the coordinator asked (every sentence of the `integ-0870` side not in the kept text): owners.md and ui-navigation.md lost nothing current (the 0.88.0 My profile cards and menu text replace the older ones). finance.md had lost two current facts, now back: the monthly statement email follows the one choice for notices, statements and letters (0.86.0, D183; the kept side still said "on by default ... uncheck it on My profile", a box that no longer exists), and compact statements printed on both sides by default (`comms/tests/test_print_mail_compact.py`). Its "until someone answers, the email still reaches a login" was not kept: since 0.88.0 an owner who never answered gets paper.
- New guard (coordinator's go-ahead): `core/tests/test_conflict_markers_guard.py`, in `GUARD_TESTS` and `GATE_TESTS`: a tracked text file with a line starting `<<<<<<< ` or `>>>>>>> ` (or just the seven characters), or exactly `=======`, fails; `ALLOWED` (empty) takes a file that legitimately shows them, with its reason. It reads `git ls-files` with `safe.directory` set, so it runs as `nobody` too (checked: 3 passed). UNIT-21816..21818, catalogued in `guards_090.yaml` (since 0.91.0); `development.md` Guards line updated.

## 3. Agenda sources (`claude/b091-agenda-sources`, D204)

- Base `ab599a5f`. Conflict: `docs/decisions.md` (D204 after D202 and D203; all kept). No migration.
- IDs: the handback's proposals (UNIT-21734.., SCN-6519.., MAN-902) were taken. Issued: the 13 tests of `test_record_sources_091.py` UNIT-21801..21813 (collection order), the two URL-matrix cases for `agenda_source_put` UNIT-21814..21815; SCN-6536..6538 (`record_sources_091`); MAN-905 ("record sources in the board packet", the handback's text added to `regression/manual.yaml`). HANDBACK file removed.
- Catalogue fixes (integrator; checked by matching every issued ID against each file):
  - `record_sources_091.yaml` matched `^unit:core/tests/test_url_matrix.py`, the whole matrix, so its first feature would have claimed every matrix case; narrowed to the `agenda_source_put` cases. MAN-905 matched in the packet-sections feature.
  - `bulk_actions_091.yaml` and `yearly_summary_091.yaml` (merged earlier) matched scenarios as `^scenarios: <area>::`; match runs over `<stage>:<check>`, so that found nothing; now `^scenarios:scenarios: <area>::` (9 and 8 scenarios matched).
- Changelog: one line written from D204.

## 4. Insurance policy fields (`claude/b091-insurance-fields`, D205)

- Base `ab599a5f`. Conflict: `docs/decisions.md` (D205 after D202..D204; all kept). Migration `documents/0018_insurance_policy_fields` (after `0017_document_transfers_with_lot`, the only documents leaf; it adds the append-only `InsuranceLapseNotice` with its triggers). Not pushed before this merge, so not frozen until now.
- IDs: the handback's 79 tests UNIT-21819..21897 in its order (eight `test_a_requirement_names_its_source` keys written as pytest prints them, `§` as `\xa7`, the form the unit stage reads from JUnit); SCN-6539..6546 (`insurance_fields_091`); MAN-906..908 (a real declarations page on the POC, counsel on § 5312, a lapse's Notify all owners task), added to `regression/manual.yaml` with check and steps written from the handback's keys and D205. No URL-matrix case was new (the renewal policy pages were already classified); no renamed test. HANDBACK file removed.
- Catalogue `insurance_fields_091.yaml` (integrator's fixes): its scenario match used `^scenario:regression/scenarios/...` (found nothing), now `^scenarios:scenarios: insurance_fields_091::`; `^unit:ledger/tests/test_resale_issue\.py::test_` dropped (the branch adds no test there, and the file sorts before `resale_pdf_089.yaml`, so it would have taken those checks); the three manual checks matched. Checked: with it loaded, no issued ID changes feature.
- Found on the way (main since 0.89.0): `regression/catalogue/gaps_089.yaml` was not valid YAML (a bare `"..."` inside a quoted string), so `catalogue.load_catalogue()` could not load the catalogue at all; escaped. New check `regression/tests/test_ids_files.py::test_every_catalogue_file_loads_and_each_feature_says_what_covers_it` (one test over every catalogue file, so one ID: UNIT-21898; in the guards through `test_ids_files.py`; fails on the 0.90.0 file, checked).
- Changelog: one line written from D205.

## 5. Walk flows (`claude/b091-walk-flows`, D201)

- Base `ab599a5f`. Merged with `git merge --squash` (one commit), as the coordinator asked: two of its intermediate commits (`2f367b81`, `703c54ae`) wrote out the public RFC 6238 test-vector key, which gitleaks flags; the branch head computes it instead. Conflict: `docs/decisions.md` (D201 before D202..D205; all kept). No migration; regression and tooling only.
- IDs: the walkthrough block WALK-13456..14697 (1,242 checks: fifteen flows and the dark-mode phone checks) as proposed (main's highest was WALK-13455); the 18 tests of `test_walk_flows.py` and `test_nightly_walkthrough.py` UNIT-21899..21916 (the handback's order); MAN-909..910 ("nightly walk flows: the Flows section reads well", "...: dark mode on a phone section"), entries added to `regression/manual.yaml` from the handback and matched in `walk_flows_091.yaml`'s first feature. Checked: every issued ID of this branch is catalogued and none moves feature. HANDBACK file removed.
- Expected until the review fixes land (coordinator): three flows fail on product bugs the fixes branch now covers (live meeting, reimbursement, vendor onboarding). The walkthrough stage is not run here; the nightly run covers it.
- Changelog: one line written from D201.

## 6. Review fixes (`claude/b091-review-fixes`)

- Base `ce2f8b52` (this branch after insurance). Merged cleanly; no migration. Holds the 0.91.0 security review fixes (B-1, B-2, B-5, B-7, C-1..C-7, E-1, E-2, E-4 and nits), the product bugs the nightly flows found (QR fit, minutes wrap, reimbursement stage and names, topic request answered on adoption, sticky bar room, no nomination for a sysadmin), the owner-approved `Referrer-Policy: same-origin` on the vendor form's steps (D79 addendum, relayed by the coordinator; new guard `core/tests/test_referrer_policy_guard.py`, in `GUARD_TESTS` and `GATE_TESTS`) and the yearly summary's phone table.
- Read against the integrator's guards: it tightens `test_conflict_markers_guard.py` (trailing spaces after `=======`, the diff3 `|||||||` marker, a missing git fails in CI) and the catalogue check in `test_ids_files.py` (duplicate keys, entries that are not mappings); it drops a duplicated `last:` line in `regression/manual.yaml`. Nothing loosened.
- IDs: the handback's 53 proposals (from UNIT-21899, taken by walk flows and the integrator) issued UNIT-21922..21974 in its order, four `test_the_catalogue_check_names_each_problem` keys written as pytest prints them (`\n` escaped); the two `test_ids_files.py` cases for `scenarios.yaml`, missing on main, UNIT-21975..21976. Every ID issued in 0.91.0 is catalogued. HANDBACK file removed.
- Changelog: two lines written from the branch's commits and decisions.

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, the integrator's own database names (`hoa_integ0910*`), `PYTHONNOUSERSITE=1`; shellcheck-py 0.11.0 and node Playwright 1.63.0 installed before any run. `gate --guards` with 3 workers, run as `nobody` as CI does.

- Bulk, before IDs (`1ee80d5`): `gate --guards` 1 failed, 186 passed (`test_every_manual_check_has_an_id`: MAN-902 not yet issued; 430 s, the template migrated once).
- Bulk with IDs: `gate --guards` passed, 187 (54 s, the template kept).
- Bulk areas (`c26947e`; bulk, scoping inventory, URL matrix, Approval rules, background, query budgets, menus, all of comms and ledger, resolutions, audit, the bulk scenarios, the catalogue, variants and ids guards): 5,581 passed, none skipped (34 min).
- Yearly summary + agenda sources + the marker guard (`4f78c9d`): `gate --guards` passed, 190 (the template migrated again: code changed its fingerprint).
- Yearly summary + agenda sources areas (`14c09eb`; ledger, community, documents, governance, compliance, operations, URL matrix, Approval rules, security level and review, the marker guard, the live-meeting, governance, record-sources and yearly-summary scenarios, catalogue, variants and ids guards): 9,289 passed, none skipped (46 min).
- Batch ci stage: 13/14 (bandit B404 on the new marker guard's `import subprocess`; given the project's `# nosec B404` reason); then 14/14.
- Insurance fields (`5a4d7f2`): the first `gate --guards` stopped on 100 connection errors: the container had restarted and Postgres was down (environment, no test fault). Restarted; `gate --guards` passed, 191.
- Insurance areas (`3a6f67f`; documents, operations, ledger, governance, community, comms, the rule guard, My items counts, waiting strip and board cues, query budgets, keep_config, maskcopy, append-only coverage and row locks, audit, database roles and runtime-role grants, URL matrix, Approval rules, the insurance scenarios, the catalogue, variants and ids guards): 9,724 passed, 1 skipped (47 min). The skip is `core/tests/test_waiting_strip.py::test_every_counted_menu_entry_and_tile_opens_a_page_that_says_the_same_number` for one of the three demo personas whose sign-in reset stands in front of the portal (no menu to check; the test asserts the skip is only ever one of `owner_late`, `joint_b`, `owner_arc`): by design since 0.89.0, not an environment gap; the file alone again: 19 passed, the same 1 skipped.
- Batch ci stage (`3a6f67f`): 14/14.
- Walk flows (`a287856`): gitleaks on `ab599a5..HEAD` (25 commits): no leaks. The first runs stopped on another container restart (Postgres down) and on `regression/flows/lib.js` needing the locked `axe-core` (`npm ci --prefix regression --ignore-scripts`, as CI does; environment). Then `gate --guards` passed, 191; `test_walk_flows.py` and `test_nightly_walkthrough.py`: 73 passed; ci stage 14/14.
- `regression/tests` whole (with the catalogue guard): 334 passed, 1 failed: `test_simulation.py::test_a_one_month_smoke_run_keeps_every_invariant`. The adversarial attempt "a former owner opens every money address of the home they sold" now reaches `my_yearly_summary` and `my_yearly_summary_pdf` (GET and POST 200). D202 gives a former owner their own era of the sold home on purpose (`test_a_former_owner_sees_only_their_own_era_and_no_documents`), so the yearly-summary merge met the 0.84 sweep; POST answering 200 on a read-only page is the product's loose end. Not changed by the integrator (a security check): asked the coordinator.
- The former-owner sweep and D202 (coordinator's call: the stronger check, and GET-only pages): `regression/simulation/scenario/adversarial.py` `_sweep(..., own_era=True)` for the former owner only: `my_yearly_summary` and `my_yearly_summary_pdf` must answer GET 200 (or send a year outside their time back) with nothing dated on or after the sale (every "Mon D, YYYY" in the page text or the PDF text), no document title of the home and no board sale mark, for the default year, the sale's year and this year; POST must be refused. Any other answer is a hole. Product: the four yearly-summary views are `require_GET` (POST 405); new `test_the_summary_pages_are_read_only_a_post_is_405` (5 cases, UNIT-21917..21921). `test_yearly_summary_091.py`: 23 passed.
- Simulation on `c36f48b` (the stronger former-owner check, GET-only summary pages): `test_a_one_month_smoke_run_keeps_every_invariant` passed (26 min).
- Review fixes (`70f5d40`): `gate --guards` passed, 202 (with the referrer guard).

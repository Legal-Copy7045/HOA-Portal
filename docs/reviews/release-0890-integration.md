# Release 0.89.0 integration

Integration branch `claude/integ-0890`, from `origin/main` 0.88.1 plus the First-pass quality rules (`4d89a261`). Integrator: Opus. Rule 6 (merge as each branch lands): each branch is merged as it is handed back, then `run.py gate`, the branch's app tests and the ci stage run before the push.

Every builder branched from the integration branch (main 0.88.1 already in), so each branch is merged as-is (`git merge --no-ff`): only its own diff reaches `claude/integ-0890`.

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b089-gaps` | `656dbfef`, then `72e0c800`, then `550e2fe5` | Claim paid by check, vendor activation email, former-owner refund told, Paper mail letters batched, records integrity checked right after a new run; item 6: Approval rules row for a sign-in reset after one's own contact change (D193); item 7: a home's documents by ownership era, Goes with the home (D194, privacy) |
| 2 | `claude/b089-walk-progress` | `35823f41`, then `c660ee29` | Walkthrough progress lines and total time, nightly artifact kept 2 days, identical screenshots once, fresh-check and file links pass |
| 3 | `claude/b089-resale-pdf` | `f50be482` | Resale certificate: § 5407(a) items 1-17, Issue refused until answered, the issuer signs and seals (D192), branded attachments, governing documents' amendment dates |
| 4 | `claude/b089-walk-findings` | `fb35ef55` | Walkthrough findings: no dead-end links, chips on one line, tap target, naming, direct links, the send row |
| 5 | `claude/b089-test-quality` | `acd2503f` | Wider gate, shuffled order with a printed seed, frozen-date guard, query budgets from a fixed start, id sequences put back, `run.py readiness` |
| 6 | `claude/b089-community` | `07ac41bb` | Our community and About the community as one page, Board and committees card, Neighbor directory, board members' photos and shared contacts |
| 7 | `claude/b089-walk-fixes` | `71336800` | Security review E-1, E-3, E-4, E-5: red walks stay red and are kept 7 days, a refused cache trim explained, errors recorded by name |
| 8 | `claude/b089-resale-fixes` | `3b0cf134` | Security review C-1, B-1, Q2, C-8, B-6 to B-9, B-11: the certificate pinned to the seller's account, no issue after a sale, unscanned documents never attached, Attachment A without account number or history |
| 9 | `claude/b089-gaps-fixes` | `1138543f` | Security review B-4, Q3, B-5, C-2 to C-4, B-12, Q4: Goes with the home a board decision, former owners' documents to the recorded sale day, records integrity health, claim amounts, D193 fallbacks |
| 10 | `claude/b089-menu-counts` | `86172921` | A "Waiting for you" strip on every page whose menu or tile shows a count (owner feedback on the preview) |

## 1. Hand-off gaps (`claude/b089-gaps`)

- Base `4d89a261` (it merged the integration head itself at `a43bcbc2`); merged cleanly. No migration.
- Owner decision (2026-12-09, through the coordinator): no separate paper letter for a refund to a former owner; the check's memo and stub say "Refund of your account credit, <home>". Former owners who chose email are emailed.
- Checked for the coordinator: `ledger/tests/test_disbursements.py::test_check_pdf_escapes_hostile_payee_names`. The builder narrowed the negative assertion `b"Way) Tj" not in data` to `b"1 Way) Tj"` because the new memo legitimately ends "3 Bravo Way". The payee name's escaping is still asserted positively (`Evil\) Tj ET BT /F1 99 Tf \(pwn` present). The address had only negative assertions, which would pass if the address were not printed at all; added a positive one: the hostile address is printed escaped (`1 Way\) Tj \(x`). Passes.
- IDs: the handback's UNIT-21100..21120 and SCN-6500..6503 became the next free numbers, UNIT-21008..21028 and SCN-6419..6422 (same order). No manual checks. Catalogue `regression/catalogue/gaps_089.yaml` (`since` 0.89.0).
- Changelog: five lines under "Unreleased: 0.89.0 (draft)".
- CI-014 ("security review due") fails as expected until the coordinator logs the review.

## 2. Walkthrough progress (`claude/b089-walk-progress`)

- Base `4d89a261`; merged cleanly. No migration. Changes `.github/workflows/nightly-walkthrough.yml` (retention 2 days, owner-approved): under the pins group, so this release's pull-request tests run on GitHub's runners.
- IDs: the handback's list had no numbers and lacked four later tests. Every collected test in `regression/tests/test_walk_progress.py` and `test_nightly_walkthrough.py` without an ID was issued one with `run.py`'s own `Ids` writer: UNIT-21029..21081 (the 0.88.1 test `test_setup_python_has_no_pip_cache_in_the_container`, which had none, included).
- Changelog: three lines (the handback's four, the two artifact lines joined).
- Expected until `claude/b089-test-quality` lands: `test_nightly_walkthrough.py::test_documented_for_the_owner_and_in_the_development_rules` (the restored development.md line).
- Known, also on `4d89a261`, left for the owner's decision (coordinator): `regression/tests/test_simulation.py::test_a_one_month_smoke_run_keeps_every_invariant` ("approve own reset: the portal allowed it").

## 3. Hand-off gaps item 6 (`claude/b089-gaps` at `72e0c800`, D193)

- On top of `656dbfef`. One conflict: `HANDBACK_gaps_089_ids.yaml` (removed at the first merge, extended by the branch); removed again. No migration. Decision D193 (D192 is the resale branch's).
- New Approval rules row `accounts.mfa_reset_contact`, registered with its guard tests (`core/tests/test_approval_rules.py`, `test_approval_rules_start.py`) and a variant in `regression/approval_rules_variants.yaml`, as the elevations rule asks.
- The simulation check SIM-159 keeps its ID; it now expects "recorded". This is the owner decision the coordinator raised for `test_a_one_month_smoke_run_keeps_every_invariant`.
- IDs: the handback's UNIT-21121..21135 became UNIT-21082..21096 (same order).
- Changelog: the handback's line.

## 4. Resale certificate (`claude/b089-resale-pdf`)

- Base `4d89a261`. Conflict: `docs/decisions.md` (D192 from this branch, D193 from gaps item 6 at the same place); both kept, D192 first.
- Migrations `ledger/0069_resale_signatory` (after `0068`) and `documents/0016_governing_amended_through` (after `0015_records_request_documents`): AddField only; no other 0.89.0 branch adds a migration in either app.
- IDs: the handback's UNIT-21008..21058 were taken (gaps and walk-progress); issued as UNIT-21097..21147 in the handback's order with `run.py`'s `Ids` writer. Every collected test in the branch's changed test files has an ID. Manual checks MAN-881..883 (free; the handback's numbers kept) with the three `regression/manual.yaml` entries from the handback and a manual-only entry in `regression/catalogue/resale_pdf_089.yaml`.
- Changelog: the handback's four lines.
- For counsel or the owner (from the handback): counsel's reading against § 5407 stays open (MAN-882); the old typed insurance figures on Letters and certificates no longer feed item 9 (Renewals does).

## 5. Order-dependent tests and a CI timing failure (integrator)

- CI dispatch run 48404238831 on `53a45447` (GitHub's runners), shard 0: `core/tests/test_install_progress.py::test_no_heartbeat_for_a_quick_command` failed ("assert None"). `phase_run` (`infra/poc/lib.sh`) polls the command every `HEARTBEAT_TICK` (1 s by default) and counts whole seconds, so a quick command took 2 s on a busy runner; the test asserted "took [01] s". It and `test_exit_status_is_kept_and_failure_is_reported` now set the threshold and tick explicitly and assert no heartbeat and a time below `HEARTBEAT_SECONDS` (`3016d8eb`). The product script is unchanged.
- The gate on `534682c2` (item 6 and resale): `core/tests/test_walkthrough_flow.py::test_arc_types_fold_to_a_line_with_the_citation` failed in a full run and passed alone (the walk-findings builder saw "duplicate key on arc_arcprojecttype"). Cause: a committed test (`transaction=True`) ends with Django's flush, which restarts every id sequence; `restore_seeded_rows` (0.86.0) put the seeded rows back with their own ids, so the next row created in a seeded table on that worker collided. The restore now moves every sequence past the restored rows; new test `test_a_new_row_after_the_restore_gets_a_fresh_id` (fails with exactly that duplicate key without the fix).
- Same area: when a committed test was the last in a process, the root conftest's teardown hook ran after pytest-django had dropped the test databases and queried the real, empty database ("relation django_content_type does not exist"; the error the resale builder reported for `test_accounting_concurrency` on an empty base database). The hook now skips the restore when no test follows (`8d2bf40e`).
- The same gate: resale's new `ResaleRequest` and `Document` fields were not classified in `core/maskcopy_fields.py` (14 `test_maskcopy` failures). Classified: the hashes K as `documents.SignedDocument`, the issuer's name NAME, capacity and authority TEXT, the recording reference K (`adafa562`).
- Walk-progress (W1) moved the reauthentication landing out of `walkthrough.js`, which `core/tests/test_walkthrough_052_nav.py` reads. The coordinator asked for the list of pages that must ask (`REAUTH_EXPECTED`) to stay, with a failure when one does not ask; the walk-progress builder is restoring it, and the integrator's interim test change (`adafa562`) gives way to that version.

## 6. Walkthrough findings (`claude/b089-walk-findings`)

- Base `4d89a261`. Conflicts: `regression/ids/manual.yaml` and `regression/manual.yaml` (both this branch and resale took MAN-881..883). Resale keeps MAN-881..883; this branch's three checks are MAN-884..886 (keys unchanged). No migration.
- IDs: the handback's UNIT-21008..21038 were taken; issued as UNIT-21148..21178 in the handback's order (every collected test in its changed test files has one).
- Intended test changes (from the handback): `core/tests/test_ux_nav.py` (the Features tile's address) and `comms/tests/test_papermail.py` (no bouncing link).
- Changelog: the six lines the coordinator relayed.

## 7. Hand-off gaps item 7 (`claude/b089-gaps` at `550e2fe5`, D194, privacy)

- On top of `72e0c800` (it had merged `c4029d64`). Conflicts: `HANDBACK_gaps_089_ids.yaml` (removed again); `audit/actions.py` and `documents/services.py`, where resale's governing-details action and service and this branch's "goes with the home" action and services were added at the same place: both kept.
- Migration `documents/0017_document_transfers_with_lot` (AddField) repointed from `0015` onto resale's `0016_governing_amended_through`, as the branch's own comment asked, so `documents` has one leaf.
- IDs: the handback's UNIT-21136..21153 became UNIT-21179..21196 (same order); the two new pages' URL-matrix cases UNIT-21197..21200; SCN-6510 became SCN-6423.
- Changelog: the two lines the coordinator relayed (one is an action needed: check "Goes with the home" on home documents the next owner should see).
- For the owner (from the handback): a former owner with no home left and no role reads no documents at all (unchanged policy), so "the seller keeps their own read-only" holds only while the seller still has a login that reads documents.
- Resale follow-up `6d83ac11` (merged after this): the 17 `resale.cert.*` settings had no `community/pa_law.GUIDES` entry (`community/tests/test_pa_law.py` in the gate on `8d2bf40e`); the resale builder added them.

## 8. Test quality (`claude/b089-test-quality`)

- Base: the integration branch. Conflict: `core/tests/test_query_budget.py` (board `paper_mail`: gaps lowered it to 201, this branch kept 209 with a new note; kept 201; `lot_list` takes this branch's note). Its `pytest_runtest_teardown` (sequence put-back) merged cleanly with the integrator's two fixes: the `nextitem is None` return comes before both restores.
- Interaction fixed at the merge: this branch wraps Postgres's `sequence_reset_sql` to note sequence positions a test moves, and `sequences.restore()` puts them back in the same teardown. The integrator's seeded-rows reset (`8d2bf40e`) calls `sequence_reset_sql` itself, so in a committed test's teardown it would have been noted and then undone. `seeded_rows._reset_sequences` now calls the unwrapped original.
- Restores the nightly-walkthrough bullet in `docs/claude/development.md` (`test_documented_for_the_owner_and_in_the_development_rules`).
- IDs: the handback's UNIT-21008..21030 became UNIT-21201..21223 (same order).
- Changelog: the handback's five tooling lines, the fifth extended with the integrator's two seeded-rows fixes, and one for the install-progress timing fix.

## 9. Our community (`claude/b089-community`)

- Merged cleanly; no migration. `/community-info/` is a 301 to Our community keeping the query string (URL matrix group `MERGED_REDIRECTS`). New query budgets (owner, board_and_committees) 60 and (board, board_and_committees) 190. Menu tests changed on purpose (owner 15 to 14 entries, board 33 to 32).
- IDs: renamed tests keep their IDs (keys edited): UNIT-2128, UNIT-18240, UNIT-18241, UNIT-20597, UNIT-7839, and the three hub-crumb cases UNIT-3698..3700 whose parameters changed. Retired, never reused: UNIT-1151 and UNIT-1154 (`community_info` is now a merged redirect) and UNIT-2088 (replaced). New: UNIT-21224..21258 (the handback's list, its two parametrized tests one ID per case); persona scenarios `test_community_089.py` SCN-6424..6474 (one per persona case). No new manual check (folded into MAN-615, per the handback).
- Changelog: the four lines the coordinator relayed.

## 10. Walkthrough progress, final (`claude/b089-walk-progress` at `c660ee29`)

- On top of `35823f41`: free-disk's build-cache cap chooses `buildx prune --max-used-space` or `builder prune --keep-storage` as the installed Docker lists, with Docker's reason surfaced when the trim fails; the nightly workflow's last step (`nightly_report.py --verdict`) is red on failed checks or missing report data, the commit still marked once a report is uploaded; the schedule is `15 5 * * *` (12:15 AM Eastern). Merged cleanly.
- `REAUTH_EXPECTED` restored in `walkthrough.js`: a listed page (server tasks, Keys and connections, repair) that opens without asking fails; a fresh-check landing off the list is a warning. `core/tests/test_walkthrough_052_nav.py` (the integrator's interim `adafa562` rewrite replaced) now asserts the list, the "must ask" failure and the warning.
- IDs: UNIT-21259..21274 (the new tests the coordinator listed, plus `test_growth_on_update_days_counts_and_a_drop_is_left_out`, which had none).
- Changelog: three lines.

## 11. Shuffled readiness run and the review's first fixes

- Shuffled whole suite, seed 435427 (`run.py readiness --only shuffle --seed 435427`), on `d2b648d7`, migrated from zero (`HOA_TEST_DB_TEMPLATE=0`, a fresh database), 4 workers: 23,936 passed, 8 skipped, 3 failed (49.5 min). All three failed alone too: branches meeting in the persona suite, not test order. `test_variants_guard[contact.staff_change]` (community's Board and committees reads the directory switch on that path; declared in `NOT_VARIANTS` with the reason); `test_reconcile_before_the_books_says_so_and_records_nothing[auditor]` (walk-findings draws the setup link only for `accounting.manage`); `test_the_resale_certificate_the_owner_asks_for_states_the_same_labelled_reserve` (resale states the reserve's source as one clause; items 1 to 17). Fixed in `df8be245`; the two files and the guard: 869 passed. No shared test setup changed, so the shuffle was not rerun (owner's leaner process, 2026-12-10).
- ci stage: CI-003 (bandit B608) on `core/tests/test_sequences_kept.py`'s f-string query (review B-13); the query is now built with psycopg's `sql.Identifier` (`4c93d6cf`). 14/14.
- `claude/b089-walk-fixes` (`71336800`, review E-1, E-3 to E-5): merged cleanly. IDs UNIT-21275..21289; UNIT-21264 and UNIT-21265 retired (folded into the parametrized plain-words test), never reused. Three changelog lines; the earlier retention line now says green 2 days, red 7.
- `claude/b089-resale-fixes` (`3b0cf134`): merged cleanly. New migration `ledger/0070_resale_account` (AddField and a backfill; after `0069`, the only leaf; migrations in the pushed head untouched). A D192 addendum. IDs UNIT-21290..21305 (the handback's order). One changelog line folded under the resale lines.
- `claude/b089-gaps-fixes` (`1138543f`): conflict in `docs/decisions.md` (the D192 addendum from resale-fixes and this branch's D194 security-review addendum at the same place; both kept). No migration. IDs: UNIT-21185 keeps its ID under its new name (`test_the_setting_is_a_board_decision_audited_and_read_only_for_the_manager`, the rule now board-only); new UNIT-21306..21318. One changelog line written from the branch's commit (none was relayed).
- `claude/b089-menu-counts` (`86172921`): merged cleanly; no migration. Manual check MAN-887 (the next free number, kept). IDs UNIT-21319..21342 (`core/tests/test_waiting_strip.py`). Catalogue `menu_counts_089.yaml` reviewed as layout and wording. One changelog line.
- Owner report from the preview (coordinator, 2026-12-10): on a phone in dark mode a tapped table row on My account turned white with light text. `static/css/site.css` had `tbody tr:hover { background: #fbfbf8; }`, and a tap leaves `:hover` on; it is now `@media (hover: hover) { tbody tr:hover { background: var(--surface-2); } }` (every dark scheme defines `--surface-2`; `table.bring` keeps its transparent rows). New `core/tests/test_table_row_hover_089.py`: no hover rule sets a hard-coded background color, the row highlight sits inside `(hover: hover)`; both fail on the old rule.
- Owner report (coordinator, 2026-12-10): "Coming up shouldn't show meetings that are marked as held." `comms.views._meeting_row` marks a held meeting (`held`); `core.dashboard_zones.coming_up` and `home_coming` skip it as they skip a canceled one, and This week (`week_ahead`) builds on `coming_up`; the Calendar keeps the meeting with a Held chip. New `core/tests/test_held_meetings_089.py` (fixed day): Coming up, This week, Homeowner Mode's Coming up and the home page in each mode leave it out, the Calendar lists it as Held; 7 of its 8 tests fail without the fix (the eighth is the canceled-meeting control). No query added.
- Final shuffled whole suite, seed 297941 (`run.py readiness --only shuffle --seed 297941`), on `77725071`, migrated from zero, 4 workers: 24,012 passed, 9 skipped, 3 failed (51 min). All three failed alone too, none order-dependent: menu-counts' Waiting for you strip lists what waits for the person above a page's list whatever its filter, and `arc/tests/test_permit_required.py::test_the_required_filter_includes_requests_with_no_size_given`, `arc/tests/test_permit_sometimes.py::test_the_required_filter_leaves_sometimes_out` and `governance/tests/test_streamline.py::test_one_list_with_open_and_past_filters` checked the whole page for what a filter leaves out (those apps were outside menu-counts' gate, as the coordinator scoped it). New test helper `core/tests/page_parts.without_waiting_strip`; the three read the page without the strip. The three files: 107 passed. No shared test setup changed, so the shuffle was not rerun.

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, 4 cores; the integrator's own database names (`hoa_integ0890*`).

- Base `4d89a261`: see below.

## Appendix A: b089-gaps handbacks (verbatim)

The builder handed back by message, three times. The coordinator's note on the first is kept as it was relayed.

### First handback (18:28 UTC, head 28bdd6a5)

b089-gaps handback. Branch claude/b089-gaps, head 28bdd6a5 (base 11af156b). No migrations, no decision number used, no VERSION/CHANGELOG/ids/RUNS.md edits.

All four gaps were real, but item 4 was not what the brief described:
1. Claim paid by check: vendor_checks.issue now calls tell_claimant(…, check_number=N). The email reads "was paid by check #N." with no bank details. The transfer path is unchanged.
2. Vendor activation: new vendor_onboarding._tell_vendor_activated emails Vendor.email, which is the address the onboarding link went to (not the form's contact email). It is sent after the commit, from _activate. An update round says its updated documents were approved. No tax or bank details and no portal link.
3. Former-owner refund: disbursements.issue_checks, on a refund line of a closed account, calls the new former_owners.tell_refund. Each former owner gets one channel (D183): email if they chose email for notices (former_owners.notice_emails), otherwise a Paper mail letter created as SYSTEM to the check's own mail_to. That is their address or the forwarding address typed on the refund, never the sold home. The message gives the amount, check number and date, and payee. It never includes a card or bank number or the address. New audit action ledger.former_owner_refund_told carries ids and counts only. owner_notice_plan covers current owners only, so I used the former-owner equivalents of the same rule.
4. Paper mail: the list page has no per-home balance read (0.88.0 already batched it through homes_owing; measured 198→198 and 199→199 with more homes). The real N+1 was on a mailing's page (paper_mail_detail): 4 queries per letter for addresses. Fixed in community.services.paper_mail_letters by reading profile, old address and left-home for all letters at once (the paper_mail_groups pattern). It is now flat (196/196 for 3 vs 9 homes). New budgets 201 board / 95 manager in the new test. Also lowered core/tests/test_query_budget.py paper_mail from 209 to 201 (board, measured 198) and from 104 to 95 (manager, measured 92).

Also added: persona scenarios regression/scenarios/test_flow_notices_089.py (claim paid by check; refund to the former_owner persona, with and without a manager) plus a vendor-email assertion in the 088 vendor flow; catalogue regression/catalogue/gaps_089.yaml, mapped to flow.vendor_onboarding, flow.reimbursement and flow.disbursement; docs/emails.md (one row changed, two added); docs/manual/finance.md; docs/claude/finance.md and comms.md.

Tests:
- gate with -n 4 (ruff, migrations and gitleaks all pass; GATE_TESTS plus my paths plus us_english, email_inventory, catalogue_guard, query_budget, board_activity, the 088 flow): 2819 passed, 4 errors. All 4 errors are core/tests/test_us_english.py failing at collection under runuser nobody: git ls-files exits 128 because the checkout is owned by root in this container. Run as root it passes 35/35.
- run.py --stage ci: 14 pass, 0 fail.
- Full app suites operations, ledger, comms, community, audit: 6375 passed.
- New tests: 16 unit and 4 scenarios, all passing. Dates are frozen with time_machine.

Proposed IDs are in HANDBACK_gaps_089_ids.yaml (UNIT-21100..21115, SCN-6500..6503).

Proposed changelog lines:
- An expense claim paid by check now emails the claimant, with the check number.
- A vendor is emailed when its onboarding form (or updated documents) is approved and it becomes active.
- A refund check to a former owner now tells them: by email if they chose email for notices, otherwise by a Paper mail letter to the address the check went to.
- A mailing's Paper mail page no longer slows down with more homes (its letters' addresses are read at once); the Paper mail query budgets are lowered.

Question for the owner: a former owner without email consent now gets a separate letter about a check that is mailed to them anyway, which means extra postage. Keep the letter, or skip it when the check itself goes to the same address?

[Coordinator note for the appendix: the owner's question was decided by the coordinator, "skip the letter; the check stub says what it is", and implemented at 656dbfef.]

### Second handback (19:19 UTC, head e13e94f4)
b089-gaps, second handback: item 5 done and 0.88.1 merged in. Head e13e94f4, pushed to claude/b089-gaps.

Item 5 (records integrity after a restart):
- The start_record_chain command now calls the new record_chain.check_new_run(reason) after sealing. The "Start a new records integrity run" server task and restore-portal.sh both run that command.
- check_new_run does notice_new_epoch (board and sysadmins emailed, as the nightly would), then verify() and record(report, "restart" or "restore"). A real mismatch in the new run is audited and emailed like any other. If the check errors, it logs with no personal data and the new run stands.
- The command's output also says whether the new run was checked.
- (b) overview() and health() treat a verification that ran before the current epoch started as superseded. The card shows "A new records integrity run started <when>; the next check confirms it" (testid chain-new-run), and health passes with that text.
- health() reads the epoch only when the last result failed or is stale. Reading it on every page put the sysadmin dashboard at 61 against its budget of 60.
- Tests: core/tests/test_chain_new_run_089.py, 4 tests: the restart clears the old mismatch at once and tells the board and sysadmins with no personal data in audit or logs; a real mismatch in the new run still shows; with no check run the card says the new run started; System status is closed to owners.
- Docs: docs/manual/sysadmin-setup.md and docs/claude/security.md. Catalogue entry added to gaps_089.yaml. Proposed IDs UNIT-21116..21119 added to HANDBACK_gaps_089_ids.yaml.
- Changelog line: "Fixed: after Start a new records integrity run (or a restore), System status and the health check show the new run's result straight away instead of the old mismatch; the board and sysadmins are still told."

Results at head:
- Gate (with my paths plus email_inventory, catalogue_guard, query_budget, board_activity and the 088 flow): passed, 2823 tests.
- test_us_english as root: 35 passed. Under the gate's nobody user here it fails on git ownership, which is environmental, as reported before.
- Full core/tests: 8033 passed, 6 skipped, 2 failed. One was the sysadmin home budget, since fixed and re-run green. The other is test_template_db's password test, which fails only because my local database user's password equals its username.
- Earlier app suites (operations, ledger, comms, community, audit): 6375 passed.
- run.py --stage ci: 13 pass, 1 fail. CI-014 says "A security review is due (security or accounting change)" for 0.89.0. This is release-level: RUNS.md needs a security review or full check logged on 0.89.0, and per the brief I did not touch RUNS.md. It passed before the 0.88.1 merge.

The owner question from my first handback (the paper letter beside a mailed refund check) still stands.

### Third handback (19:42 UTC, head 656dbfef)

b089-gaps: new head 656dbfef, pushed.

(A) Item 5 and the merge of integ-0890 (4d89a261, main 0.88.1) were already in my second handback, at head e13e94f4. Our messages crossed.

(B) Done as you decided:
- tell_refund no longer creates a Paper mail letter. Former owners who chose email still get the email.
- Every refund check's memo and stub now read "Refund of your account credit, <home label>", from the new disbursements.refund_memo. That replaces "Refund of credit, account <number>" and the stub's "account <number>". There is no account or bank number on it.
- Audit ledger.former_owner_refund_told now carries account_id, check_id, emailed and by_check_only.
- Tests: the no-consent test now checks there is no mailing and the memo is right; a new test checks the printed check's memo and stub have no account number. In test_disbursements' hostile-name PDF test, I narrowed one assertion: its broad "Way) Tj" pattern now matches the legitimate memo ending "3 Bravo Way", so it checks the hostile "1 Way) Tj" address instead. The escaping assertion itself is unchanged.
- Docs updated: emails.md, manual/finance.md, docs/claude/finance.md, the catalogue, and the IDs file (renamed one test, added UNIT-21120).
- Revised changelog line: "A refund check to a former owner now emails them if they chose email for notices; every refund check's memo and stub say 'Refund of your account credit, <home>' (no account or bank number)."

Results at 656dbfef:
- Gate: passed, 2824 tests.
- ledger/tests: 2060 passed.
- test_us_english: 35 passed.
- --stage ci: 13 pass, 1 fail. The failure is still only CI-014, the release-level "security review due for 0.89.0" (RUNS.md is yours).

### Fourth handback, item 6 (21:00 UTC, head 72e0c800)

b089-gaps item 6 (D193): done. New head 72e0c800, pushed on top of 656dbfef. Decision number is D193; D192 is the resale builder's.

(1) New Approval rules row accounts.mfa_reset_contact, "Reset someone's two-step sign-in after you changed their email or contact details", in A_ACCOUNTS next to row 1.
- Settings: Who approves (one / a board member who did not start it) and a new registry setting, window_days, labeled "Counts a change made in the last (days)": default 7, range 0–90, 0 = off, a longer window is stricter, a shorter one is a loosening. It shows on the page as a number field.
- Starting value: one board member at every level, High included (start={APPROVERS: ONE}, no high_before).
- Site: approve_reset calls mfa_reset.changed_contact_recently(approver, subject). It reads contact.staff_change_notice audit events by the approver for the subject's person within the window (kind "name" excluded; ids only).
- At "other": refused with "You changed this person's email or contact details in the last N days, so a different board member must approve this reset (Approval rules)."
- At one: allowed, plus record_alone(CONTACT_RULE, basis "rule"), so the board gets the "Done by one person" email. The person is still emailed for both steps.
- Row 1 still applies first. At High it already refuses the starter, so in practice the new row matters at Medium and Low, or wherever row 1 is set to one.
- Guards updated: OLD, START and the inventory "extra" set in test_approval_rules.py; the owner-table "extra" in test_approval_rules_start.py; a variant in regression/approval_rules_variants.yaml.

(2) advsim "a board member adds an email to an owner's record, then resets their sign-in alone" (SIM-159, same name) now expects recorded.
- The demo world is at High, so the scenario first shows row 1 refusing, then sets row 1 to one board member (rolled back) and walks the new row.
- At the starting value, the reset is allowed, the owner is told of the email change (the audit's email count) and of the reset (tell_subject queued on commit), and both steps are audited (mfa_reset.approved and completed_alone for this row).
- Tightened to "other", a second owner's reset is refused. A gap is raised only if a step goes unnoticed.
- Fixed in passing: _add_email_fresh ignored its owner argument.
- SIM_SMOKE=1 run of test_advsim.py: 4 passed, 0 gaps.

(3) Docs:
- docs/decisions.md D193, with the trade-off in plain words.
- docs/claude/security.md addendum under the starting values.
- Addendum section in docs/reviews/approval-rules-owner-choices-2026-12-08.md, written as prose: a test counts that doc's 57 numbered table rows.
- docs/manual/board.md Approval rules bullet.
- Catalogue entry in gaps_089.yaml.
- UNIT-21121..21135 in HANDBACK_gaps_089_ids.yaml.

(4) Tests: accounts/tests/test_mfa_reset_contact_089.py, 15 tests covering:
- the row at every level
- validation and loosening
- the page shows it and tightens it
- owners can't open or change it
- the starting value lets the reset through, recorded and everyone told, with no personal data in audit
- "other" refuses and a different board member then approves
- the changer is refused even when someone else started it
- a change by another board member doesn't trigger it
- window edges at 6d23h and 7d1h
- a window of 0 is off
- a name change doesn't count
- High still refuses through row 1

Results:
- Gate (with these plus the earlier paths, email_inventory, catalogue_guard, query_budget, board_activity): passed, 2906 tests.
- accounts/tests plus the approval_rules suites, url_matrix, us_english, catalogue_guard: 2174 passed.
- advsim smoke: 4 passed.
- --stage ci: 13 pass, 1 fail. The failure is only CI-014, as agreed.

Changelog line: "Approval rules: a new rule for a sign-in reset by a board member who changed that person's email or contact details in the last 7 days. It starts at one board member (recorded, the board and the person told) and can be tightened to a different board member, with the number of days adjustable (D193)."

### Fifth handback, item 7 (D194), part 1 (head 384d8bdd, as forwarded by the coordinator)

b089-gaps item 7 (D194, privacy): done. New head 384d8bdd, pushed. Decision number is D194.

First I merged integ-0890 (c4029d64) into the branch. HANDBACK_gaps_089_ids.yaml now lists only items 6 and 7, since items 1–5 were reconciled.

(1) Document.scope_for_owner: LOT documents now come through owner_era_q(roles, lot_path="lot", created_field="created_at"), or through Q(transfers_with_lot=True, lot_id__in=roles.account_lot_ids). OWNERS and COMMITTEE documents are unchanged.
- Every owner path goes through Document.objects.for_user, so this one change covers the library, detail, download, search, documents_requester_may_open, committee docs, and any agenda or records-request offer.
- I grepped for direct Document queries and found no owner-facing bypass. No email or digest lists LOT documents.

(2) New field Document.transfers_with_lot, default False, migration documents/migrations/0017_document_transfers_with_lot.py.
- It currently depends on 0015, because resale's 0016_governing_amended_through isn't on integ yet. When both are in, point 0017's dependency at 0016, a one-line change, so the graph has one leaf.
- Service documents.services.set_transfers_with_lot: requires document.manage (board and manager), works on LOT documents only, and is audited as document.transfers_with_lot_set with document_id, lot_id and on only.
- View document_transfers_with_lot (POST), added to the url matrix.
- Panel "Goes with the home" on the document page, LOT documents only, with your help text.

(3) Policy point to check with the owner: a former owner with no home left and no role has no document.view_owner permission at all. That is unchanged, and an existing test asserts it. So "the seller keeps their own read-only" holds only while the seller still has a login that reads documents, such as another home. I kept the policy and documented it rather than granting former owners the permission. If the owner wants sellers with no home left to read their old home documents, that's a separate change.

(4) Tests: documents/tests/test_lot_documents_era_089.py, 11 tests:
- The buyer gets 404 on detail and download of the seller's document, and it is absent from the list and search.
- The seller who still owns another home keeps theirs, cannot manage it, and cannot see the buyer's.
- A ticked document reaches the buyer, including after ticking an old one.
- A joint owner who joined later sees only their own era plus ticked documents.
- Board and manager are unchanged.
- Another home's owner gets 404 on everything.
- The setting is board/manager only (buyer and outsider get 403/404) and audited with ids.
- Only LOT documents can carry it, and the default is False.
- A records request never offers the buyer the seller's document.
- A seller with no home left reads nothing, as before.
Persona scenario: test_people_governance_more.py::test_after_a_sale_the_buyer_sees_only_what_goes_with_the_home on the persona world's sale.

(5) Docs: D194 in decisions.md with the trade-offs (existing documents become seller-only; a document added on the sale day is seen by both sides because the era counts whole days), docs/claude/authorization.md, a manual/board.md section with the Action-needed line, a manual/owners.md row, and a catalogue entry. Proposed IDs UNIT-21136..21146 and SCN-6510.

Results:
- Gate at 384d8bdd: passed, about 2934 tests.
- --stage ci: 14 pass, 0 fail. CI-014 passes now.
- documents, community, core and governance tests at 1911fb7a: 11270 passed, 3 failed:
  - test_us_english: my wording "tick"/"Unticked", now "check"/"Unchecked" and passing.
  - test_template_db password test: my local database user's password equals its username, as before.
  - core/tests/test_walkthrough_052_nav.py::test_the_walkthrough_expects_reauthentication_on_sensitive_server_pages fails with "const REAUTH_EXPECTED = [" missing from the walkthrough script. This comes in with integ c4029d64: it fails with my changes stashed, and I touched no walkthrough files. Probably the walk-progress merge; flag it to its owner.

Changelog lines as you gave them:
- Fixed (privacy): after a home is sold, the new owner no longer sees documents the board shared with the previous owner; a new "Goes with the home" setting passes property records on.
- Action needed: check "Goes with the home" on any home documents the next owner should see.
(I used "check" rather than "tick" because the US English guard flags "tick".)

### Fifth handback, item 7, part 2 (head 550e2fe5, as forwarded by the coordinator)

b089-gaps item 7 follow-up (choosing home documents at a sale): done. New head 550e2fe5, pushed. It sits on top of 384d8bdd, the item 7 head I sent you earlier.

(a) "Home documents: choose which go to the new owner": a shared partial, documents/_home_documents.html.
- It shows on Transfer to new owner's Review step, which is board-only (ownership.manage).
- It also shows on the home's page next to the owners' pending "Sale to a new owner" request, for users with both ownership.manage and document.manage, which is the board. The manager doesn't record sales, so it is absent from their view of the home, by policy.
- Each of the home's non-archived LOT documents is listed with its state and a checkbox. The help line reads "Documents not checked stay with the seller." The guard flags "tick", so "checked" is used.
- It posts to the new home_documents_save view (documents/home/<pk>/goes-with-home/, added to the url matrix).
- The view requires document.manage, reads the home through Lot.objects.for_user, and only ever touches that home's documents.
- Each change is saved through services.set_home_documents → set_transfers_with_lot, so it carries the same audit as on the document page (ids only).
- The redirect only goes back to the home's own pages; anything else goes to lot_detail.

(b) Library: a "This home only" filter (?home=1) for board and manager (document.manage). Each home document shows "Goes with the home" or "Stays with the owners of its time". Owners get neither the filter nor the state, and the parameter is ignored for them.

Tests: documents/tests/test_home_documents_at_a_sale_089.py, 7 tests:
- the review step lists only this home's documents, saving checks and unchecks, each change audited with ids
- another home's documents are never touched
- owners are refused (403/404), and an outside redirect is refused
- the list shows beside the transfer request for the board, not for the manager, and not without a request
- the library filter and states for the board and manager
- no filter or state for owners

Docs: manual/board.md paragraph, authorization.md, a catalogue entry, and UNIT-21147..21153.

Results at 550e2fe5:
- Gate (with the transfer flow and request tests plus the earlier paths): passed, 3007 tests.
- --stage ci: 14 of 14 passed.
- documents/tests, community/tests, us_english and mode_switch_sweep: 3512 passed.

Changelog: add to item 7's fixed line, ", chosen at a sale on the transfer pages or reviewed in Documents with This home only".

## Appendix B: b089-walk-progress final handback (verbatim)

FINAL HANDBACK, builder b089-walk-progress. Head 35823f41, pushed on claude/b089-walk-progress (from integ-0890 4d89a261). No PR. VERSION, CHANGELOG, regression/ids and RUNS.md untouched.

WHAT CHANGED
1. Progress: regression/walk_progress.py (strict formatter), walkthrough.js emits WALK-PROGRESS lines to stderr (role start, every 10 pages via WALK_PROGRESS_EVERY, role done), run.py run_streaming() echoes them live, still writes walk-crawl.log, and prints "walkthrough stage took H:MM:SS". The nightly report header already shows time taken. Privacy: only role name, counts and elapsed time get through. No path or URL is shown at all. Hostile-input tests included.
   Sample: [role 3/11 board] page 40/160, 12:34 elapsed  /  [role 3/11 board] started, 00:12 elapsed  /  [role 3/11 board] done, 160 pages, 12:34 elapsed. Roles run 3 at a time, so lines interleave. The page total is pages seen plus queue, so it grows.
2. Artifact size (nightly_report.py): JPEG q70, width capped at 1280, identical pictures stored once. Per your measurement this saves little, and no doc or catalogue text claims the target.
3. Retention: .github/workflows/nightly-walkthrough.yml retention-days 2 with the comment "Owner 2026-12-09: 2 days, because a night's artifact is about 240 MB", plus the header comment, the test (== 2), the manual (kept for 2 days, about 240 MB each) and the catalogue text.
4. W1/W2: regression/walk_rules.js (isReauthLanding, isDownloadError, isDownloadOk) used by walkthrough.js. Any reauthenticate landing passes with the detail "asks for a fresh check". A "Download is starting" goto is fetched and passes when status is 200 and the type is a file type (pdf, zip, csv, octet-stream, json, calendar, plain, image); text/html fails; no console error is recorded. Node-backed tests cover both. These were not run in a real browser walk.
5. Docs/catalogue: sysadmin-setup.md "Watching it work (0.89.0)" note; 3 entries in regression/catalogue/nightly_walkthrough_088.yaml. The catalogue guard asked for no not_persona entry.

TESTS
- run.py --stage ci: 14/14 pass.
- run.py gate regression/tests/ (full, 66 min here): lint, migrations and secrets PASS; tests 3002 passed, 2 failed, neither caused by this branch:
  a) test_nightly_walkthrough.py::test_documented_for_the_owner_and_in_the_development_rules: the development.md line you are restoring on claude/b089-test-quality. All the other tests in that file pass.
  b) test_simulation.py::test_a_one_month_smoke_run_keeps_every_invariant ("a board member adds an email to an owner's record, then resets their sign-in alone: went through unnoticed: approve own reset: the portal allowed it"). It fails the same way on the untouched base integ-0890 4d89a261 (checked in a clean worktree), so it is an existing product or simulation issue that needs an owner decision. Not mine to fix in a walkthrough branch.
- test_walk_progress.py 51 pass; core/tests/test_us_english.py 35 pass.

PROPOSED IDS (HANDBACK_walk_progress_089_ids.yaml; it lacks the later tests, so add): unit test_walk_progress.py::{test_any_page_may_land_on_the_fresh_check_prompt, test_a_download_is_a_pass_when_it_is_the_expected_file_type, test_the_walk_uses_both_rules}; test_nightly_walkthrough.py::test_shots_are_small_jpegs_wide_ones_scaled_and_identical_ones_stored_once.

CHANGELOG LINES
- Nightly walkthrough: the Walkthrough step's log shows progress (role start, every 10 pages, role done) and the stage's total time.
- Nightly walkthrough reports are kept for 2 days instead of 7 (about 240 MB each).
- Nightly walkthrough: duplicate screenshots are stored once.
- Walkthrough: landing on the fresh-check prompt, and links that send a file, now count as passes.

Note: the workflow edit moves CI to GitHub's runners, as you said the owner approved.

## Appendix C: b089-resale-pdf handback (verbatim, as forwarded by the coordinator)

Builder handback: resale certificate (0.89.0). Branch claude/b089-resale-pdf, head f50be4822eb2321fe23cc3e2e187e8d97f99e2c5 (2 commits on 4d89a261). No PR opened. VERSION, CHANGELOG, regression/ids, RUNS.md, .github, requirements and Dockerfiles are untouched.

WHAT CHANGED
- Certificate: § 5407(a) items 1-17 in the statute's order. All wording is in ledger/letters.py ("Resale certificate wording"), so counsel's edits stay in one file. After the items come: Additional information (the home's full special-assessment schedule, and open notices that aren't alterations), Accompanying documents (Declaration, Bylaws and Rules, each with its amended-through date and recording reference), a Notice to the purchaser quoting § 5407(c) and (d) plus the not-a-payoff line, and "Requested by X on <date>". The old reliance note is gone. Item 10 says "limited common elements" and covers alteration-type violations only. Item 11 covers governmental requirements and § 5402(a)(27) hazards for the unit and its LCEs (answered per request) and for the rest of the community (rules). Item 16 is one sentence. Item 4 has one line per fiscal year, "None" when empty. Item 2 states § 5313 surplus credits only (unapplied surplus-batch credits) and always says "None" when there are none; any other credit appears on Attachment A as "Account credit (not a surplus fund credit)". Item 9 lists every policy in force from Renewals; with none, it needs the explicit rule answer. Item 6 attaches real statements, or says none exist and attaches the cash position.
- Data: new governing rules resale.cert.* (group Resale, cited, no defaults) for voting, termination, master association, time-share estates, merger, governmental requirements, hazardous conditions, no_insurance, officer_authority and management_agreement_date. They appear on the setup wizard automatically. New fields: ResaleRequest gets the item 11 answer and the signatory, hash and seal fields (migration ledger 0069). Document gets amended_through and recording_reference (migration documents 0016), set from the document page's governing panel.
- Issue is refused, naming each gap, for: any unanswered rule or details, the item 11 answer, no policy without a "none" answer, no reserve figure, and any of the three documents missing, not a scanned PDF, or without its date or recording reference. Drafts print "[not yet answered: …]", never a silent default.
- Signing (D192, added to docs/decisions.md): the issuer is the signatory. The signature block holds name, D142 capacity and Authority: "<Office>, elected <date>, under <bylaws rule>", or "Director, elected …", or "Community manager under the management agreement dated …" (the manager is refused without that date). The method is recorded as e-sign does (D168); a phone-code session never issues. The PDF is sealed through esign_seal when a seal is configured; otherwise it is unsealed, the page says so, and an ink line is printed. The SHA-256 is stored, and Verify a signed document recognizes the certificate as genuine or flags a changed copy. Audit resale.certificate_signed records ids, capacity kind, method and sealed. The seller can't issue their own (D65, tested).
- Attachments, each with the letterhead headed by the legal name (pdf.house_name): A is the owner's own statement document (letters.statement_document, as of the certificate date), B financial statements or cash position, C budget, D insurance, E the documents' list followed by their PDF pages.
- Letterhead: letters and statements keep the letterhead's first line; legal documents (the resale certificate) use legal_name. Letters and certificates and the setup wizard show "Legal documents such as resale certificates use the legal name: …" when the two differ. Guard test core/tests/test_letterhead_names.py: no letterhead builder or letter template hard-codes a name, and both letterheads follow a settings change.
- docs/reference/pa-68-5407.txt holds § 5407 (a)-(d) and pa-68-5402a27.txt holds (a)(27), with the owner's source line. A test matches items 1-17 by number and phrase.
- ledger/demo_resale.ready() fills in fictional answers for the demo seed, the simulation and the older tests that issue a certificate.
- Docs: manual finance.md and board.md, docs/claude/finance.md, D192, catalogue regression/catalogue/resale_pdf_089.yaml.

PAGES: before, 4 (owner's report). After the first pass: the certificate on 1 page, 3 pages total. Final (per your no-limit instruction): the certificate is 2 pages with typical data (items 1-16 on page 1; 17, documents, notice and signature on page 2), each item and the signature block whole, "Page x of n". The full PDF is 9 pages with the A-E attachments and the three test documents.

TESTS: ci stage 14/14 pass. regression/run.py gate on my paths: 2991 passed, gate passed. test_query_budget: 9 passed. The ledger, documents, own-matters, setup-wizard guard, audit, PDF house-style and flow-scenario areas all pass. Not run here: test_accounting_concurrency errors on this machine's empty base database, and does the same on the unmodified base, so it's unrelated.

PROPOSED IDS: HANDBACK_resale_pdf_089_ids.yaml proposes UNIT-21008..21058 and MAN-881..883. It also holds the three manual.yaml entries (printed check, counsel review against § 5407, issue-signs-and-seals); they aren't in regression/manual.yaml because the gate requires IDs for manual checks.

CHANGELOG LINES:
- Resale certificate: items 1-17 of 68 Pa.C.S. § 5407(a), the accompanying documents, special assessments in full and a notice to the purchaser; Issue is refused until every answer is given (owner 2026-12-09).
- Issuing a resale certificate signs it as the issuer (name, office and authority) and seals it with the document seal; Verify a signed document checks a copy (D192).
- The certificate's attachments are the owner's own account statement and the board's financial reports, insurance and governing documents, each with the letterhead; legal documents use the association's legal name.
- Governing documents record their amended-through date and recording reference.

FOR COUNSEL OR OWNER: counsel's review against the official text stays open as a manual check. Old resale_insurance_* fields on Letters and certificates no longer feed item 9; Renewals does.

## Appendix D: b089-walk-findings handback (verbatim, as forwarded by the coordinator)

Handback b089-walk-findings (0.89.0). Branch claude/b089-walk-findings, head fb35ef5522407612c19d42df774b853e4ef49e3c (base 4d89a261). No PR; VERSION, CHANGELOG, .github, requirements and Dockerfiles untouched.

Method: crawled every demo persona's pages (10 roles, up to 700 pages each), flagging 403/404 links and redirects. Also added a permanent test: every menu entry and hub tile opens with 200 for each of 10 roles, in both modes.

P1 dead ends. Links are drawn only when the view's own core.policy check passes; otherwise the words stay as plain text. No access was granted.
- Approval rules on Security and on the setup step: approval_rules.view (manager and auditor no longer see the link).
- My requests on Change name: request.submit (the sysadmin got 403, the former owner was redirected).
- Request page breadcrumb (request_views._detail_crumb): My requests only with request.view_own; otherwise the Inbox Owners filter where the Inbox shows it (inbox_one.unified); otherwise plain text. The auditor got 403 here, and this is the only /board/inbox/?f=owners link.
- Extra: Accounting setup links on the general ledger, statements and reconcile pages now need accounting.manage (the auditor got 403).
- Extra: deed file links on account changes use the download view's own check (new filter user|can_view_deed:ch); the manager got 404.

P2 chips. They never wrapped; .meta stretched them to 44 px beside a 44 px link or button. Fix: .status/.badge/.badge-count/.chip get align-self: center. "No login yet" is now a span.status inside a.chip-link, which stays the tap target. Measured in Playwright on the demo pages at 390 px and on desktop: every chip one line, no horizontal scroll.

P3: a.owner-banner-line is inline-flex with min-height 40px.

P4: the Features step heading and tab title read "Features", like the tile (setup.WORK_PAGE_STEPS and setup.heading). Every other step keeps "Setup: X" (WT-017).

P5 redirects.
- navigation.FINAL_URLS: the Features tile goes straight to setup_step features; the Setup guide tile goes to settings_hub#setup (also found redirecting). The query string is kept.
- People "Encourage stronger sign-in" link points at the final address.
- Committee discussion breadcrumb: committee_views.committees_crumb, from the same checks as committee_list.
- Meeting "Prepare paper notices": shown only when paper_notice_status by_hand (legacy_meetings) holds; otherwise one line saying the letters go out with the approved notice. That link bounced to /paper-mail/.
- Former owner's link: hidden by the P1 fix (no request.submit).
- Not changed: /help/getting-started/steps/ is a dispatcher to the first waiting step, intentional.

P6 send row (comms/partials/send_document.html, via .send-document CSS):
- Both actions on one row at 44 px.
- Mail class uses field-sizing: content (max 12rem) and sits beside its own button.
- Groups never shrink; the mail group wraps whole.
- An old phone rule forced Send by mail to 100% width; it is overridden for the partial.
- Measured on the demo's resale certificate and a collection case:
  - Resale, desktop: one row.
  - Phone 390: email on one line, then class plus Send by mail, no horizontal scroll.
  - Collection case sidebar (about 260 px): the mail group needs 280 px, so it wraps into two lines. Nothing is stretched.
- The ARC acknowledgments decide-row tests still pass.

Tests:
- New: core/tests/test_walk_findings_089.py (31 tests: P1 per role and link, the menu and tile sweep for 10 roles, P2/P3/P6 CSS, P4 naming, P5 template guard REDIRECT_ONLY plus final addresses).
- Updated to the intended behavior: core/tests/test_ux_nav.py (the Features tile's href) and comms/tests/test_papermail.py (no bouncing link; asserts the old one redirected).

Results on fb35ef5:
- run.py gate (3 paths): passed, 2814 tests.
- ci stage: 14/14.
- test_url_matrix and test_query_budget: 1390 passed.
- Touched apps (core, community, comms, governance, operations, ledger): 15111 passed, 2 failed. One was papermail, since fixed. The other, core/tests/test_walkthrough_flow.py::test_arc_types_fold_to_a_line_with_the_citation, hit a duplicate key on arc_arcprojecttype; it passes alone, so it is order-dependent and not from this branch. Candidate for the 0.89.0 order-dependence pass.
- regression/scenarios/test_notices_people.py: 196 passed.

IDs:
- Unit IDs are proposed in HANDBACK_walk_findings_089_ids.yaml as UNIT-21008 to 21038.
- Deviation: regression/tests/test_ids_files.py fails the gate without manual IDs, so I appended MAN-881 to 883 (walk 089: no dead-end links / chips on a phone / send row on a phone) to regression/ids/manual.yaml and moved its header to MAN-883. Append only, nothing renumbered; reassign if they clash.
- Catalogue: regression/catalogue/walk_findings_089.yaml (5 features). Docs: docs/claude/ui-navigation.md (one paragraph), docs/manual/manager.md, docs/manual/board.md.

Proposed changelog lines: (as in my previous message)

[Integrator: the "previous message" lines, as the coordinator relayed them:]
- Links you cannot open are no longer shown: Approval rules on the Security page (manager, auditor), My requests on Change name (sysadmin, former owner), Accounting setup on the books pages (auditor), deed files on account changes (manager); a request's breadcrumb leads only where you may go.
- Status chips (Expired, Referred to counsel, No login yet, Waiting for the manager) stay on one line on phones and desktop.
- The homeowner banner's payment slip link is easier to tap on a phone.
- Settings → Features opens a page headed Features.
- Links go straight to their page: Features, the Setup guide, a committee discussion's breadcrumb; a meeting offers Prepare paper notices only when the notice is still prepared by hand.
- Send by email and Send by mail sit on one row, with the mail class beside its own button, on every send-a-PDF page.

## Appendix E: b089-test-quality handback (verbatim, as forwarded by the coordinator)

Builder b089 handback: test quality 0.89.0.

Head: acd2503 on claude/b089-test-quality (from 11af156b, merged with integ-0890 and main 0.88.1). No PR. VERSION, CHANGELOG headings, ids and RUNS.md are untouched. No requirements, Dockerfile or workflow change was needed.

WHAT CHANGED
1. Gate (regression/gate.py): adds test_us_english, test_email_inventory, the catalogue guard, the rule guard, keep_config, maskcopy, query_budget, the board_activity budget test and the new test_frozen_dates. It runs on up to 3 xdist workers sharing the kept template, prints "gate: passed in N s", and runs as nobody with git trusting the checkout via GIT_CONFIG safe.directory.
2. Shuffle: core/tests/shuffle.py adds pytest --shuffle-seed N|random (or HOA_TEST_SHUFFLE_SEED). The order is hierarchical (packages, modules, classes, tests) and reproducible. Under xdist the controller's seed goes to every worker. With --shard, the shard is picked in CI's order and then shuffled. The seed is printed in the header and the summary. `run.py readiness [--seed N] [--only shards|shuffle] [--workers N]` (regression/readiness.py) runs CI's two shards and then one shuffled run.
3. Frozen dates: a conftest fixture `fixed_day` (time_machine, noon on 2026-06-15 or the module's FIXED_DAY). A guard, core/tests/test_frozen_dates.py, finds clock-defaulted date helpers called without a date or freezing; its ALLOWED list needs a reason per entry (1 entry). Fixed-day marks were added in 14 tests across 13 modules.
4. Budgets: _fixed_start forgets every per-process cache before each page is measured.
5. Docs: development.md First-pass quality has a "How to (0.89.0 tooling)" section, and the nightly-walkthrough bullet is restored. Catalogue test_quality_089.yaml has 6 entries, plus a not_persona line.

ORDER-DEPENDENT FAILURES FOUND AND FIXED (at the cause)
- work_orders 186 alone, 187 in the suite: core.credentials caches state for 15 s and the budget test takes about 15 s. When the copy expires between the warm-up and the measured visit, that page pays +1 (core_credentialchange). Fixed with _fixed_start plus a test.
- The ledger.cashflow warning_months cache (10 min) leaked rows between tests. The conftest now clears it before and after each test.
- Shuffled run (seed 186407): 14 failed or errored on arc_arcprojecttype_pkey, ledger_glcategory_pkey and a missing ArcProjectType. keep_config.import_data and keep_logins.import_data end with sequence_reset_sql. A test importing into an emptied table sets the sequence to 1, and setval is never rolled back. Fixed with core/tests/sequences.py: the conftest wraps the Postgres sequence_reset_sql, notes every sequence on the first reset in a test, and puts back the moved ones at teardown. Reproduced (a probe reset followed by test_arc_types_fold fails without the put-back and passes with it). 4 tests.
- Still open, and it is YOUR integrator's cause (1), fixed by 8d2bf40e: in the shuffled core+arc run, 3 setup errors in test_keep_config (glcategory pk 1, 2, 3, all on gw1). Reproduce in 14 s with: `pytest -n 1 --shuffle-seed 1 core/tests/test_committed_keeps_seeded_rows.py core/tests/test_keep_config.py::test_books_structure_round_trip_keeps_accounts_funds_and_rules`. The test's own call_command("flush") resets sequences (RESTART IDENTITY), the seeded rows come back with their ids, and the sequence stays at 1. My wrapper does not see it, because flush does not call sequence_reset_sql. Please run that command after the merge to confirm 8d2bf40e.

CONFTEST CHANGES, FOR THE MERGE (all in the root conftest.py)
(a)–(g) as I sent you earlier.

BUDGETS (before -> after; all others unchanged)
board work_orders 187 -> 186; board opening_statements 199 -> 195. The "order-dependent" notes on collections 189, board_agenda 215 and lot_list 187 now give the real cause. Measured counts are identical across runs and orders.

GATE TIME
1,320 s on the final head, 4 cores, 3 workers. 434 s of that was waiting for a template rebuild (the conftest change alters the fingerprint), so about 886 s of tests. Earlier, with the template kept: 1,007 s, 2,878 passed. The new guards add about 122 tests and about 40 s. The pre-existing URL matrix (1,381 tests) and demo walk (764) dominate. 1 to 2 minutes is not reachable without trimming those; that is your call.

RESULTS
- ci stage: 14/14.
- Gate on acd2503: passed.
- Shard 0/2: 11,816 passed, 2 failed (my scratch probe, deleted; the catalogue guard, map entry added). Shard 1/2: 11,816 passed, 1 failed (test_shuffle compared pytest's timing line; it now compares test IDs). Both from a migrated-from-zero database, on the tree before cdee925.
- Full shuffled run, seed 186407, before cdee925: 23,621 passed, 2 failed, 12 errors, all the sequence cause above.
- Shuffled core+arc, seed 186407, on acd2503: 8,546 passed, 3 errors (the committed-flush cause, fixed by 8d2bf40e). The full shuffled rerun was stopped as you asked.

PROPOSED IDS: UNIT-21008 to UNIT-21030, in HANDBACK_test_quality_089_ids.yaml (numbered from UNIT-21007, the highest issued).

CHANGELOG LINES: as I sent you earlier.

[Integrator: the conftest changes (a)–(g), as the coordinator relayed them earlier:]
a) pytest_addoption: shuffle.add_option(parser).
b) pytest_configure: the import becomes `failfast, sequences, shuffle`; it adds shuffle.configure(config) and sequences.install().
c) New hooks: pytest_configure_node (optionalhook), pytest_report_header, pytest_terminal_summary (seed lines).
d) pytest_collection_modifyitems: shuffle.reorder(config, items) after the shard is picked and before failfast.
e) _fresh_community_settings: cashflow._cache.clear() before and after.
f) _clock_on_the_modules_today: skip when "fixed_day" is in request.fixturenames. New FIXED_DAY and a fixed_day fixture.
g) pytest_runtest_teardown, after the yield: restore the seeded rows for a committed test and put back the sequences a test moved; the integrator's `nextitem is None` return comes before both.

## Appendix F: b089-community handback (verbatim, as forwarded by the coordinator)

Handback for b089-community. Branch: claude/b089-community, head 07ac41b, based on 4d89a261.

WHAT CHANGED
1. One page. The address is /community/our-community/ (our_community). I kept it because it is the page with the content, its name is already the menu label, heading and glossary name, and it sits under /community/ with the other community pages. /community-info/ (community_info) now redirects permanently (301) there and keeps its query string. Anonymous visitors sign in first; a former owner gets 403, as on the page itself. The hub is gone from HUBS, the hub PAGES, the menu and OWNER_GROUPS, so every role has one entry: Our community.
   Where the hub's tiles went:
   - "Board and committees" tile -> the Board and committees card (its footer links to /community/board-and-committees/).
   - "Owner directory" tile -> the Neighbor directory card (same permission and feature switch).
   - Committee workspaces opened from the hub -> now open from the card (SUBPAGES["our_community"] = board_and_committees, directory, committees).
   - Breadcrumbs on Board and committees and the directory now lead to Our community (CRUMB_PAGES). The FAQ breadcrumb now leads to Help.
2. The Committees card is now "Board and committees". It lists the Board of directors first, then each active committee. A committee links to its own space for its members and the board, and to its section of Board and committees for everyone else. Each row has one purpose line, cut at 90 characters. The members list and "Message the committee" are gone. The card is shown for board_committees.view; the board row still shows when the committees feature is off.
3. The Neighbors card is now "Neighbor directory", keeping the count line and the "You choose whether to be listed on your profile" note. Renamed from Owner directory: the directory page's title and heading, its breadcrumb, the search provider label, the feature's display name, the role-map line, and the My profile card heading and wording. URL names and permissions are unchanged.
4. Board page. community.services.board_members_public plus a new helper, _board_directory_details. Each current seat shows the office and initials. The photo shows only where profile_photo.can_view allows it. Address, email and phone show only when all of these hold: the directory feature is on, the viewer has directory.view, the member is a current owner listed in the directory, and the member shares that particular field. A board seat grants nothing extra, and ended seats are not shown.
Docs updated: ui-navigation.md, authorization.md, glossary, the manual (owners, board, feature-index, README), catalogue our_community_089.yaml, the persona scenario regression/scenarios/test_community_089.py (added to matrix.py), and manual.yaml. No new manual ID: I folded the 0.89.0 checks into the existing MAN-615 entry ("our community on a phone and a desktop").

TESTS
- core/tests/test_our_community_089.py (new, 31 tests): the redirect keeps the query and refuses anonymous and former owners; one menu entry for every role; current page and breadcrumbs; each card only for roles that may open its page (7 roles); the card lists the board then committees with no message button or members; one purpose line. Board page: shared photo and contacts show; negative tests for unshared email and phone, not listed in the directory, photo not shown in the directory, directory switched off, viewers without directory.view, a board seat granting nothing extra, former members, and a cross-owner case (owner B's unshared details are hidden and the photo address returns 404).
- URL matrix: community_info moved from MEMBER_PAGES to a new MERGED_REDIRECTS group with its own test.
- Query budgets: added (owner, board_and_committees) 60 (measured 57) and (board, board_and_committees) 190 (measured 187). Our community stays within its existing budgets.
- Layout: Playwright on the seeded demo site at 390 px for owner, tenant, board, manager and auditor: our-community, board-and-committees, /community-info/?x=1 and /directory/ all had 0 px of sideways scroll.
- Updated older tests for the new rules: menus (test_nav_streamline, d144, ux_nav, menu_043: owner 15->14 entries, board 33->32), crumbs (walkthrough_041), the renamed wording, our_community's committee tests, and test_board_and_committees (the old "opt-in details stay off this page" now reads "show only as shared").

RESULTS
- regression/run.py gate (with -n 4 and my paths): passed, 2935 passed.
- ci stage: 14 passed, 0 failed.
- community, governance and core plus my scenarios: 11269 passed and 2 failed, both expected from the new rules. I fixed both and they now pass (21/21); the gate rerun above covers them. I did not rerun the whole of community, governance and core after those two fixes.
- Watch: test_query_budget's board pages are order-dependent by ±1 (collections 190 and double_payments 184 in separate runs). Base passed once in my checks. These are not pages this branch touches, and it is the known 0.89.0 clean-up item.
- Local setup only: as root I had to add git safe.directory so the gate's run as nobody could read the repo.

PROPOSED IDS: HANDBACK_community_089_ids.yaml, including retire/rename notes. The walkthrough and page IDs that name /community-info/ now describe a redirect, not a page.

CHANGELOG LINES: as I sent you earlier.

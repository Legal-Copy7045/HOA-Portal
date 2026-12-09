# Handback: b086 Approval rules (D181), release 0.87.0

## Round 2 (owner answers, 2026-12-08 evening)

- **Merged** the updated origin/claude/integ-0860 (now with D184-D186). No new migrations; conflicts only in docs (decisions order D183-D186 then D181; sysadmin manual bank step).
- **Answer 1 (waits kept)**: rows 3 (24 h), 14 (72 h), 15 (24 h notice) and 19 (7-day notice) keep today's wait or notice as starting values (as built).
- **Answer 2 (High restores two people)**: the starting values are Medium's and Low's. At High, these rows keep what applied before 0.87.0 (`_entry(..., high_before=True)`, `Entry.start_levels`): 1 accounts.mfa_reset, 2 accounts.recovery_shorten, 9 community.person_merge, 12 keys.bank_connection, 13 keys.stripe_change, 14 keys.pin_move, 15 keys.service_change, 16 server.guarded_task, 17 server.backups_fewer, 36 books.reopen, 38 books.basis, 39 books.start_history, 40 books.opening_correction, 43 ledger.interfund. All were two-person before. At High their notices from 0.87.0 are off (none before). Rows 6, 18, 19, 53, 55 and the loosening row keep the owner's values at every level (they touch no money, keys or server secrets).
- **Overrides and level changes** (unchanged from before 0.87.0): the value in force is the newest value the board recorded on Approval rules; with none, the current level's preset. Switching the level changes every setting the board has not recorded; a recorded override stays until changed on the page (or by "Apply a preset", which records the preset's values with the same tighten/loosen rule). Test: `test_a_recorded_value_survives_a_level_change`.
- **0.86.0 privacy setting registered**: row `requests.household_private` ("Change whether board members and staff see their own household's private requests", Communications), default one board member, no wait, fresh check on, at every level. Enforced in `community.set_rule` (fresh via the row) and `core.rule_guard._check_privacy`: with "one who did not start it" or a notice it goes through delayed kind `rules.household_private` (Handler names the row); either direction counts as a change. Persona variant added. No other new elevated action in integ-0860.

## 0.87.0 update (first pass, 2026-12-08)

**Base.** origin/main (0.85.0) merged, then origin/claude/integ-0860 (0.86.0 integration, not yet released). Core migration renumbered `0038_approval_rules` -> `0041_approval_rules`, depending on `core/0040_environmentappearance`; no other app migrations. D181 kept (integ-0860 reserves it for this branch; its D182/D183 untouched). Conflicts resolved: mail hold (main's D178 always-fresh open kept), fresh-check registry (both), Setup guide guard tests (both), docs (both; D177's authorization bullet now says the sole-board fallback is the row's `fallback_sole`). Old helpers used by 0.85.0's persona suite (`security_level.credential_needs_second`, `2 if threshold`) re-pointed to the registry.

**Owner's starting values** (`docs/reviews/approval-rules-owner-choices-2026-12-08.md`, copied with the inventory into `docs/reviews/`). Each answer is the row's default at **every** security level (`_entry(..., start={...})`; what applied before is kept in `Entry.before` and drives the "Below the rule that applied before" warning, never a refusal). The page marks them "starting value". "Keep as today" rows are unchanged (level presets as before).

| # | Row (key) | Starting value now enforced |
|---|---|---|
| 1 | accounts.mfa_reset | one board member (fresh) |
| 2 | accounts.recovery_shorten | one board member (fresh) |
| 3 | accounts.new_method_confirm | one who did not start it (already); 24 h wait kept |
| 6 | accounts.login_remove | one board member + 7-day notice from the proposal (new `notice_from_start`; lapse 7 days after the notice) |
| 9 | community.person_merge | one board member (fresh) |
| 12 | keys.bank_connection | one board member (sysadmin's change applies with page-level fresh check, board told) |
| 13 | keys.stripe_change | one board member |
| 14 | keys.pin_move | one board member; 72 h wait kept |
| 15 | keys.service_change | one board member; 24 h notice now at every level (was: High a second board member) |
| 16 | server.guarded_task | one board member |
| 17 | server.backups_fewer | one board member + 7-day notice (was 48 h) |
| 18 | security.lower | one board member + 7-day notice |
| 19 | security.window_longer | one board member (its 7-day notice kept) |
| 29-31 | capital.approve / change_order / insurance.settlement | one who did not start it (already, D181 fix) |
| 36 | books.reopen | one board member + 24 h notice from the request, fresh |
| 38 | books.basis | one board member + 7-day notice from the proposal, fresh |
| 39 | books.start_history | one board member (fresh) |
| 40 | books.opening_correction | one board member + 24 h notice from the correction, fresh |
| 43 | ledger.interfund | one board member + 24 h notice from the proposal, fresh |
| 53 | inbox.address | one board member (fresh) |
| 55 | agenda.reply | one board member (fresh now on) |
| - | approval_rules.loosen | like row 18: one board member + 7-day notice (a sysadmin's proposal still needs a board member) |
| all others | | keep as today |

Row 27 (write, void or clear a disbursement check) is an own-matter rule only (D66): no row, unchanged. **All 57 rows map**; none unmapped.

**New mechanics (`core/approval_rules.py`).**
- `alone()` grants the row's own "one board member" only when the row's fresh check passes (request None = trusted server code) and, for `notice_from_start` rows, once the notice from `started_at` has ended; `notice_ends`, `notice_waiting`, `announce_notice` (board emailed at the start), `refusal(..., request=, started_at=)` says from when / to confirm it's you.
- `record_alone` now emails the board ("Done by one person: <rule>", on commit, by name) for every rule-based or escalated one-person completion; setup mode/sole board keep their own records.
- Sites updated: `ledger/books/periods.py`, `ledger/books/basis.py` (proposer may now agree after the notice), `ledger/books/opening.py`, `ledger/interfund.py` (proposer approve after notice), `accounts/suspension.py` (removal; `lapse_after`, `proposer_may_approve`, `removal_terms`). Pages: close, basis, opening corrections, loan, Suspended logins show the starter the date and an approve button once the notice ends (template tags `starter_may_finish`, `notice_words`).
- Approval rules page: "starting value" badge; subtitle says one-person completions need a fresh check, are recorded by name and emailed.
- Guard: `test_every_row_with_a_fresh_setting_is_enforced_by_its_site`; the existing bypass/elevation guards still pass with main's and integ's code.

**Rules text.** CLAUDE.md (7.9 KB): Authorization and Security bullets say two-person, key and server-secret rules follow the Approval rules page with the starting values doc; new "Elevations" rule (every new elevated action registers in the registry with a guard test). Detail and the old key wording moved to `docs/claude/security.md` (new section "Approval rules: the owner's starting values"); `authorization.md`, D181 addendum in `docs/decisions.md`, `docs/manual/board.md`, `docs/manual/sysadmin-setup.md` (key approval table, Stripe/SimpleFIN steps, assisted reset), Setup guide security step text (`community/setup.py`, `_security_step.html`).

**Persona suite.** New variant kind `approval:<row>.<setting>` (`regression/scenarios/variants.py`, applied through the registry, read back). People-setup scenarios declare and walk `approval:accounts.recovery_shorten.approvers` and `approval:community.person_merge.approvers` (one/other) crossed with setup mode and level; the shorter-wait and merge scenarios assert the "one" path (fresh, ApprovalRuleUse by name, board email) and the "other" path.

**Tests (this pass, local Postgres 16, own DBs `hoa_b086`/`hoa_integ`, xdist).**
- `regression/run.py --stage ci`: pass 14/14.
- `regression/run.py gate` (paths: approval rules, suspension, books, finextras, people-setup scenarios): lint, migrations (no changes) and secrets PASS; its single-process test step was stopped by my 40-minute limit (not a failure); the same tests pass under xdist below.
- core, ledger, comms, governance, documents, operations (11,170 tests) + regression/scenarios, community, accounts, payments (9,584): all pass after fixes except these, each also failing on integ-0860 itself (checked in a worktree of origin/claude/integ-0860): `ledger/tests/test_statement_send_period.py::test_a_year_from_the_box_is_reviewed_then_sent`; 26 persona scenarios in comms_inbox (inbox off 404, seller statement), bank_payments and variants_finance_notices (how to pay by check/online), ops_vendors (town line), owner_comms_083 (paper statements); `community/tests/test_logo.py::test_the_default_leaf_logo_is_used_until_one_is_uploaded`; `regression/scenarios/test_catalogue_guard.py` (integ's color_schemes_086 and four other catalogue files have no persona scenario).
- New: `core/tests/test_approval_rules_start.py` (owner's 57-row table to rows at every level, notices from the start, fresh check, board email by name, still adjustable, every fresh setting enforced at its site). The fresh-setting guard found 8 rows whose "fresh check" setting nobody read: contract, capital project, change order, insurance settlement and owner communication approvals now call `require_fresh` (off by default, so no behavior change); check signatures, autopay review and the petty cash count no longer offer a fresh setting.
- Older tests that walk the two-person path now pin the rows they walk to the pre-0.87 defaults (`core/tests/approval_before.py`, monkeypatched registry, no DB rows); persona scenario names and parameters kept for stable IDs, new scenarios added for the "one" value.

**Not done / open questions for the owner.**
1. (Answered: waits kept.)
2. (Answered: High restores two people on the 14 rows above.)
3. (Done in round 2.) The 0.86.0 inbox-privacy setting ("board members living at the home see a co-owner's private request", `claude/b086-inbox-privacy`) is not in integ-0860, so it is not registered; when it lands, add a row (the guard tests will name its file if it compares a starter with the actor). No other new elevated action found in integ-0860 (color schemes, compact PDFs, delivery choice, phone codes, one inbox: none needs a second person).
4. Catalogue entries still need IDs (proposed in `HANDBACK_approval_rules_ids.yaml`: UNIT-19300.., MAN-730..734).
5. `community/tests/test_config_transfer.py:32` fails ruff E501 on integ-0860 itself (not this branch).

Proposed CHANGELOG lines (0.87.0, Features): "Approval rules: every action that needs a second person, a notice or a wait has its own setting on Settings → Approval rules, starting at the owner's chosen values; stricter at once, looser after a 7-day notice; one-person steps need a fresh check, are recorded by name and emailed to the board (D181)." "Reopening a month, an opening correction and a loan between funds (24 hours), and removing a login, the reporting basis, fewer backups and lowering the level (7 days): the one who started it may finish it after the notice unless another board member declines."

---

## Earlier pass (0.83.0 base)

Branch `claude/b086-approval-rules` from origin/main (0.83.0). No VERSION, CHANGELOG.md, CLAUDE.md, regression/ids, regression/manual.yaml or RUNS.md edits. Migration `core/0038_approval_rules` (b084 also uses 0038: renumber at integration). Not yet rebased on 0.84.0 (D177): see "Rebase notes".

## What it does
- **Registry** `core/approval_rules.py`: 58 rows, one per action of the two-person inventory (56 of its 57; the 57th, "write, void or clear a disbursement check", is an own-matter rule only), plus "Loosen an approval rule" and the post-recovery lock. Each row has a key, area, plain name, what it guards against, the allowed values, and defaults per level. Settings:
  - approvers (+ `approvers_over` at or above a money amount);
  - the amount (still the cited governing rule);
  - wait or notice;
  - fallbacks (setup mode, sole board member, starter after N days);
  - fresh check and its window.
  Rows that were floors are flagged `was_always_two`.
- **Storage**: append-only `core.ApprovalRuleChange` (newest per key and setting wins; none means the level's default) and `core.ApprovalRuleUse` (a step completed by one person because a row allows it). Both have DB triggers in the migration and are added to keep_config, maskcopy and config import. Audit `approval_rules.changed` / `.loosening_proposed` / `.completed_alone` (key, setting, basis and ids only). The board is emailed on every tightening and at every step of a loosening.
- **Enforcement**: every site reads its row through `alone` / `fallback` / `approvals_needed` / `needs_second` / `starter_may_approve` / `wait_hours` / `require_fresh` / `propose` / `record_alone`. `core.delayed.Handler` gains `rule_key`, and `delayed.propose` and `agree` use the row's fallbacks and fresh check. `fresh_mfa.is_fresh` and `require` accept a row's own window (`seconds=`). `ALWAYS_TWO` and the `security_level` helpers are removed (`vendor_approvals_needed`, `communication_approvals_needed`, `disposal_two_people`, `close_note_needs_agreement`, `credential_needs_second`, and the delay constants). Key changes: `credentials.board_terms`, `rule_for`, `pin_words`, `change_rule_words`. Server tasks: `browser_ops`.
- **Page**: `approval_rules` (Settings, board) and `server_approval_rules` (Server sidebar, sysadmin). Rows are grouped by area. Each shows today's value, "From the <level> preset" or "Recorded by the board", "differs from <level>", the risk sentence, and warnings ("below the old rule" or "looser than the preset"). There is one form per row (amounts in dollars), preset buttons, waiting loosenings with Agree and Cancel, and the history. The own-matter rule is shown as fixed. The Security level page and the setup wizard's security step now summarise the rules and link here instead of the always-two list.
- **Who changes what**:
  - Tightening: board or sysadmin, at once (it cancels a waiting loosening of the same setting).
  - Loosening: through the row `approval_rules.loosen`. By default a different board member agrees, both with fresh checks, then a 7-day notice any board member may cancel. A sysadmin's proposal always needs a board member's agreement. In setup mode one board member does it alone.
  - A preset applies High, Medium or Low per setting under the same rule. Inside a row, a notice dropped together with a stricter approver is part of the tightening.
  - The manager, owners, auditors and ARC reviewers are refused (`approval_rules.view` and `.change` belong to the board and sysadmin).
- **Amounts**: an amount changed on Community settings is governed by the same loosening rule (`rule_guard.check` hands approval amounts to `approval_rules.guard_threshold`). Behaviour change: raising one at Medium or Low used to be a 24-hour notice and is now the 7-day loosening path by default. `rules.loosen` stays for the other controls (ARC votes, anomaly checks, recovery waits) and reads its own row.
- **Owner decisions applied**:
  - The MFA reset can be set to "one board member" on the page; the default is unchanged.
  - The post-recovery lock (`accounts.recovery_lock`, 0 switches it off, which also lifts locks in progress) and the 72-hour pin-move wait are adjustable rows with "was always two" warnings.

## Inconsistencies fixed (inventory section "Inconsistencies noticed")
1. **Capital projects** exclude the board member who created the project, and **insurance settlements** exclude the one who recorded the offer, unless the row is set to "one board member" (`operations/capital_projects.py`, `operations/insurance_claims.py`).
2. **Start the books from history** asks for a fresh check on ask and confirm (`ledger/books/start_history.py`; row `books.start_history` fresh on).
3. **Stripe and bank connections** behave the same when no other board member has a second factor: a bank connection's key change (SimpleFIN or a Stripe financial account) completes alone, recorded, as Stripe's does. It follows the row's sole-board fallback (`core/credentials.py` `save`).
4. **Setup guide reimbursement skip text** now says the security level's amount still applies (`community/setup.py`).
5. **Wording**:
   - Vendor activation says "never the board member who sent the link" (`security_level.PRESET_WORDS`, sysadmin manual).
   - The key rule names every service it covers. Keys and connections states the rule in force per service (`credentials.change_rule_words`, `pin_words`; `templates/core/keys_service.html`).
   - The test-box comment is corrected.
6. **Thread anonymity**: switching it off, and agreeing to it at High, asks for a fresh check (`comms/thread_anonymity.py`; Handler `agree_needs_fresh`). This is the one fix that adds a step at Medium and Low: one board member switching it off now needs a fresh check.

The defaults test (`test_defaults_equal_the_old_behaviour`) lists exactly these as its exceptions.

## Tests
- New: `core/tests/test_approval_rules.py` (61 tests) covers:
  - inventory coverage and row completeness; every row read by a site; the bypass guard (grep); every notice kind names its row; escalation rows pass `started_at`;
  - defaults equal an independent "before" table at all three levels; thresholds; the old helpers' answers; former floors the same at every level;
  - each setting enforced across areas (accounts, people, keys, money, books, comms and vendors, security): one, one-not-the-starter, two, notice and cancel, amount, setup fallback on and off, escalation, fresh on and off and window;
  - tighten and loosen permissions for board, sysadmin, manager, owner, auditor and ARC reviewer; the loosening path, cancel, a tightening cancelling a loosening, the sysadmin path, the self-governing row, setup mode, presets, Community settings; append-only;
  - warnings; audit metadata; both pages for each role; POST from the page; amounts in dollars; menus; the Security level page.
- Also: `test_setup_wizard_guard.py` (the security step links Approval rules), `test_rule_guard.py` (re-pointed to a non-approval control, plus the approval-amount case), `test_url_matrix.py` (both pages, role matrix), `test_security_level.py` and `test_inbox_first_d171.py` (removed helpers, new wording).
- `python3 regression/run.py --stage ci`: pass (14/14). Full pytest for core, accounts, community, ledger, payments, operations, comms, governance and documents (`-n 4`): 13880 passed, 6 skipped, 5 failed. Of the 5:
  - one was a British spelling in this branch, now fixed;
  - four pass when run alone (`community/tests/test_config_transfer.py`, 3 tests: chart of accounts `DoesNotExist`; `accounts/tests/test_phone_signin.py::test_the_client_posts_to_verify_with_a_timeout_and_no_redirects`: Twilio stub "held"). They also failed in the first parallel run and touch nothing this branch changed, so they look like ordering flakiness under xdist, possibly present on main too.
  Existing tests updated for the new behaviour:
  - the demo data's capital project and insurance offer are approved by board members other than the one who started them;
  - the start-from-history tests now expect its fresh check;
  - the thread-anonymity agreement passes a fresh check;
  - tests that patched `setup_mode.may_act_alone` patch `approval_rules._setup_alone`;
  - ALWAYS_TWO assertions check `was_always_two`;
  - menu lists include Server → Approval rules (after Error reports);
  - Community settings shows a waiting approval-amount loosening on its row.

## Docs
- D181 in `docs/decisions.md`.
- `docs/claude/security.md` (the D111 bullet), `docs/claude/authorization.md` (D111, the new D181 bullet, D112, merges, suspension) and `docs/claude/finance.md` (former ALWAYS_TWO mentions).
- `docs/manual/board.md` (new "Approval rules" section), `docs/manual/sysadmin-setup.md` (level table, the approval rules paragraph replacing "always two"), `docs/manual/security.md`, `docs/manual/finance.md`.
- No page names a script or command (D117).

## Proposed CLAUDE.md wording (Authorization bullet; 11 bytes shorter, 8172 bytes)
Replace
"two-person rules follow the security level (`core/security_level.py`, D111; its always-two floors are code) and, in initial setup mode, one board member with a fresh second factor completes them (`core/setup_mode.py`, D112; never own matters)."
with
"two-person rules, notices and waits are rows of `core/approval_rules.py` (D181; D111 levels are presets; setup mode D112 a fallback), read by each site and shown on Approval rules; any new one adds a row; only own matters are fixed."
(If b084's sole-board wording lands first, write "setup mode D112 and sole board member D177 are fallbacks".)

## Enforceable for every new feature (coordinator, owner 2026-12-08: "any new feature should add to this Approval Rules page")
- `test_a_new_elevation_must_read_its_approval_rule` fails, naming the file, when a service compares the one who started something with the actor (`proposed_by_id == actor.pk` and similar) without reading `core.approval_rules`. Pages and six named non-elevations are exempt, each with its reason.
- `test_no_enforcement_site_bypasses_the_registry` catches `setup_mode.may_act_alone`, `delayed.propose`, the removed level helpers and constants, and `2 if threshold`.
- `test_every_approval_amount_is_a_row`: every governing rule named `*_approval(s)_cents`, `*_signatures_cents` or `*_review_cents` must be a row's amount.
- `test_every_row_is_on_the_page_with_its_risk` and `test_every_row_has_a_persona_walk_variant` (`regression/approval_rules_variants.yaml`, one variant per row).
- Not caught by the guard: "fresh check plus approval" pairs written without a starter comparison. Review still needs to look for those.
- New section "Adding an elevated action" in `docs/claude/security.md`.
- CLAUDE.md: it is 8183 bytes, and a separate "Rules for every change" line (about 190 bytes) would pass the 8 KB limit. The Authorization wording below carries the rule instead ("any new one adds a row") and is 11 bytes shorter than today's. If you prefer a separate line, this is it, and something else must be trimmed: "- **Elevations**: anything needing a second person, notice or wait is a row of `core/approval_rules.py` read by its site, shown on Approval rules (`docs/claude/security.md`, D181)."

## Rebase notes (0.84.0, D177)
- `approval_rules._sole_alone` already imports `core.sole_board` when it exists.
- After the rebase:
  - `setup_mode.may_act_alone` (b084 makes it ask the sole board rule) is no longer called by any site. Sites go through `approval_rules.fallback`, which checks setup mode and the sole board member separately, each gated by its row setting (`fallback_setup`, `fallback_sole`).
  - `setup_mode.record_alone` records `basis=sole_board` itself.
  - b084's own-matter changes (`conflicts.own_matter` false for the sole member) are untouched here.
- Check `approval_rules._setup_alone` against b084's `setup_mode._board`, the `SoloApproval.basis` labels, and that `setup_mode.alone_words` is used where pages show "approved alone".
- Migration numbers: both use 0038.
- 0.84.1 (D178, "Make this the production site", and opening mail with the held-mail review): when it lands, add rows for it (a sysadmin with a fresh check plus a board notice → a row with `fresh` and a `wait` notice), and fold its checks into `approval_rules`. The guard tests will name its files if it compares a starter with the actor.
- At 0.85.0: re-run the guard tests to catch any new two-person site.

## Persona suite
`regression/scenarios` is not on main, so no scenario entries were added. Suggested variants for the persona walk, one per setting:
- MFA reset at "one board member";
- invoice at "two board members" below the amount;
- disposal notice cancelled;
- the security level lowered with a 48-hour notice;
- setup-mode fallback off;
- sysadmin nomination escalated after 3 days;
- fresh check off for MFA reset start;
- a sysadmin's loosening agreed by a board member;
- High preset applied, then Low proposed and cancelled.

## Known limits and follow-ups
- "Two board members" is offered only where the records already hold two approvals: invoices, contracts, disbursements, reimbursements, capital projects and change orders, insurance, vendor activation, owner notices, key changes, the pin move, check signatures. Single-decision records (write-offs, plans, books steps and others) offer one or one-who-did-not-start-it.
- Notices (`core.delayed`) hold one agreement at most, so delayed rows offer one or other.
- The new-method confirmation and the disputed phone vote have a fixed approver (their "one" would be the person's own matter). Only their wait and fresh check are settings.
- Keys and connections and server tasks keep their page-level fresh check (D93, D136), so their rows have no fresh setting.
- Escalation applies where the step is decided after it was started. The rows completed at proposal (interfund, charge-back, journal entry, basis, Stripe difference) offer none.
- Restore from a backup and releasing a legal hold stay one person (inventory items 7 and 9 were not asked for).
- Catalogue entries (`regression/catalogue`) are not added because they need the IDs. IDs and manual checks are in `HANDBACK_approval_rules_ids.yaml`.

# Handback: b086 Approval rules (D181)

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

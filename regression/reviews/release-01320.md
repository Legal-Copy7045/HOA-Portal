# Security review: release 0.132.0 (`v0.131.0..claude/project-thread-pvnj2r`)

Release 0.132.0 (owner 2026-12-18): Acorn dressed for the day (folded PR 219: D-ACORN-LOOKS, comms 0054) and the whole-codebase security review fixes (folded PR 220: M-1, M-2), plus the fix for Aikido's PR 222 comment (an unconfirmed passkey or app could vouch for a new one). Three fresh, read-only reviewers that had not written the code (bugs, claims, exposure), full audit (52 claims). bandit clean; pip-audit clean.

**Counts:** high 0, medium 1 (fixed; found by two reviewers), low 8 (6 fixed, 2 queued), info 2 (both fixed). Claims: 50 of 52 held; CLM-003 is the known SEC-002 (queued), CLM-050 is SEC-002 below (queued).

## Fixed

- SEC-001 / EXP-001 (medium): making new recovery codes still needed only a password (or nothing in the first 5 minutes) and told nobody, so an open board session could keep the role's sign-in through recovery codes, the route M-1 closed for passkeys and apps. `accounts/2fa/recovery-codes/generate/` now goes through the same check (`accounts.mfa_views.new_recovery_codes`) and `authenticator_reset` emails every address (`new_methods.tell_reset`). Tests `test_new_recovery_codes_need_a_fresh_check_for_a_board_member`, `test_new_recovery_codes_are_told_by_email`.
- SEC-003 / BUG-001 (low): with an unconfirmed passkey beside a trusted app the check asked for a passkey forever. `fresh_mfa.accepted_types` leaves excluded passkeys out. Test `test_an_app_counts_when_the_only_passkey_is_unconfirmed`.
- SEC-004 / EXP-002 (low): "lot-12", "Lot12", "unit 7b", "lots 12-14" and "the house numbered 22" reached the AI. `assistant.LOT` widened. Test `test_scrub_removes_more_lot_forms_and_keeps_section_lists`.
- BUG-003 (low): plural section lists, ranges and rule numbers were scrubbed as amounts. `SECTION_BEFORE` protects them. Same test.
- BUG-002 (low): "why does the tie go to the president under your bylaws?" got Acorn's look answer; "why do you have the hat?" did not. The thing must be his ("your"/"Acorn's"), "why the X" needs "you"/"Acorn", a second sentence goes to the documents. Parametrized cases q13-q18.
- SEC-007 (info): the new fresh-check item is in the D168 list (`docs/claude/security.md`) and on Who can do what (`role_map.FRESH_MFA_SELF`).
- BUG-004 (info): the welcome look showed for a second home; now only a first home. Test `test_an_owner_buying_a_second_home_is_not_welcomed_again`.
- BUG-005 (info): a question about Acorn's look was kept for and offered "Send this question to the board"; no longer. Test `test_a_question_about_acorns_look_offers_no_send_link`.

## Queued for the catch-up release

- SEC-002 (low, CLM-050): `new_methods.phone_session` uses `waiting_ids`, not `guard_excluded_ids`, so a homeowner's unconfirmed (past-wait) method can vouch for a new passkey that gets no hold; if that person is later given a role, the passkey lifts the guard without a second board member. Needs a decision on homeowners' second methods being held; the release blocks the same chain for logins that hold a role when adding.
- "lot twelve" (number words) still reaches the AI.
- Known: SEC-005 = SEC-002 scoping (own release), SEC-006 = L-1 example keys in production (catch-up).

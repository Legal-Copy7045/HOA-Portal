# Security review: release 0.108.0 (`v0.107.0..claude/project-thread-fou9dp`)

Release 0.108.0 (owner 2026-12-13/14): removed passkeys end their sign-in (EXP-003), the 0.106/0.107 review lows, and the owner's 2026-12-14 batch (ARC one return vote and permit flow, owner completion, directory listed unless hidden, resale numbers by lot, layout fixes). Three independent read-only reviewers (bugs, claims, exposure) on the release diff from `run.py brief` (full audit: a new minor version). Findings JSON: `regression/out/findings/release-01080-*.json`.

**Counts:** high 1, medium 1, low 6, info 3. All 52 claims held. bandit 0 issues, pip-audit clean.

## Fixed in 0.108.0

- **BUG-001 (high):** one committee member could ask for a permit with one vote and then confirm it alone, a full approval by one person while `arc.approvals_required` is 2. The member whose vote asked for the permit no longer confirms it (`services.may_confirm_permit`); another member does, unless the board set one member to decide. Owner asked on a decision card (2026-12-14). Test `test_the_member_who_asked_for_the_permit_does_not_confirm_it_alone`. **Owner's final call (2026-12-14 18:32, card "Yes, any member"):** any committee member confirms a submitted permit, also the one who asked for it; never their own or a neighboring home's (recused). `may_confirm_permit` removed; test `test_any_member_confirms_the_permit_even_the_one_who_asked`, recusal test `test_a_member_never_approves_the_permit_on_their_own_home`. Accepted risk, owner's governance call.
- **EXP-001 (medium):** Verify told any member, tenants included, whether a home had a resale request from a made-up lot-numbered title. Title lookups are now only for `resale.manage`; everyone else gets Genuine for the exact issued file or no match. Test `test_verify_tells_a_neighbor_nothing_about_a_made_up_title`.
- **BUG-002 (low):** the vote message after a pending-permit return says it went to the owner.
- **BUG-003 (low):** a deemed approval pending a permit sends its decision email only (no "nothing has been approved" email).
- **EXP-002 (low):** the permit-needed email never goes to a former owner.
- **EXP-003 (low):** the board-powers guard (`core/elevation.strong_used`) ignores a removed passkey or app, like the fresh check.

## Accepted

- **SEC-001 / EXP-004:** community 0052 lists every existing profile once: the owner chose "listed unless they hide" (2026-12-14) before go-live; only name and address, email, phone and photo stay opt-in.
- **SEC-002 (info):** a session MFA entry without an id still counts; allauth records an id on every passkey and app use.

## Queued (0.109)

- **BUG-004 (low):** a live-meeting check-in made with a passkey later removed covers that session until the check-in ends (at most 6 hours); record the authenticator on the check-in. The CHANGELOG claim says so.

# Security review: release 0.98.0 (`v0.97.0...claude/project-thread-i8q3e0`)

Release 0.98.0 is PR 134 (the docs, tests and persona walk coverage audit; owner said yes on 2026-12-11): docs refresh, demo data for the 0.92 to 0.95 features, five new walk flows and phone steps, a Stripe stand-in for the walk, and a stored walk baseline. No change to the portal's own code. 0.97.0's automatic installs were in range again because this is a full audit.

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.98 is a new minor version; 45 files since c3ba33414).

**Counts:** high 0, medium 1, low 5, info 5. All 52 claims held. bandit, pip-audit, gitleaks and the privacy guard are clean. `regression/` stays out of the image (`.dockerignore`), and the Stripe stand-in loads only with `REGRESSION_FAKE_SERVICES=1`. Its key is made up and split, and it refuses every call without a connection. Demo data is fictional only (made-up streets, `video.example.com`), and seeding still needs `SEED_DEMO_ALLOWED`. Nothing new is reachable without signing in.

## Fixed in 0.98.0

- **BUG-001 (medium):** a demo reseed that keeps the board's settings stopped part-way, after the database was emptied, if the kept Bylaws rule forbids recordings. Fix: the demo's recorded meeting gets its recording only where `statute_rules.may_record` allows it. Test `community/tests/test_demo_states_reseed.py`.
- **BUG-002 (low):** a reseed replaced the board's own lot map street names with the demo's. Fix: with kept settings, the demo names go only where none are set. Same test file.
- **BUG-003 / EXP-001 (low):** the Stripe stand-in swapped the connection only on the walk server's first request. Seeding and the flow scenes had the fake key and the real connection, although none called Stripe. Fix: `fake_services.after_setup()` right after every `django.setup()` in `page_setup.py`. Test `test_a_command_line_walk_process_swaps_stripe_at_once`.
- **BUG-004 (low):** the baseline missed a stored skip or warning that now fails. Fix: statuses are ranked (pass < skip < warn < fail), and getting worse counts as new. Test `test_a_stored_warning_that_now_fails_is_new`.
- **BUG-006 / SEC-002 (info / low, from the 0.97.0 fix):** a release tagged between an install and the agent's follow-up check was marked as tried without being installed. Fix: the agent records the release `update-portal.sh` went for, read before the check fetches again. Test `test_a_newer_release_tried_by_the_install_is_recorded_as_tried`.

## Queued (docs/claude/roadmap.md)

- BUG-005 (info): the autopay flow leaves online payments and autopay on for the later flows.
- EXP-002 (info): a leftover test-box refresh file is reused however old it is.
- EXP-003 (info): the 15-minute wait reads the commit time, which the commit's author sets.
- SEC-001 (info, CLM-011 holds): the database cache keeps unsalted email digests for up to an hour (django-axes, allauth).

## Added after the review: the owner's choice on 0.97.0 SEC-001

The owner chose "Fresh check + Approval rules row" (2026-12-11). Turning on automatic installs now asks for a fresh passkey or authenticator check, in both the view (`fresh_mfa.ask`, the POST kept and finished after the check) and the service (`approval_rules.require_fresh`). The switch is a row on Approval rules: `server.auto_install`, one sysadmin, fresh check on, its use recorded with `record_alone`. The board is emailed when it is turned on, and turning it off never asks. This only adds a check to an action that already existed. Tests: `test_turning_it_on_asks_for_a_fresh_check_and_tells_the_board`, `test_a_stale_check_is_refused_by_the_service_too`, and the approval-rules, fresh-registry and email-inventory guards.

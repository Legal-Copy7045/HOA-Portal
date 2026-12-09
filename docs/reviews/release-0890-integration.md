# Release 0.89.0 integration

Integration branch `claude/integ-0890`, from `origin/main` 0.88.1 plus the First-pass quality rules (`4d89a261`). Integrator: Opus. Rule 6 (merge as each branch lands): each branch is merged as it is handed back, then `run.py gate`, the branch's app tests and the ci stage run before the push.

Every builder branched from the integration branch (main 0.88.1 already in), so each branch is merged as-is (`git merge --no-ff`): only its own diff reaches `claude/integ-0890`.

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b089-gaps` | `656dbfef` | Claim paid by check, vendor activation email, former-owner refund told, Paper mail letters batched, records integrity checked right after a new run |

## 1. Hand-off gaps (`claude/b089-gaps`)

- Base `4d89a261` (it merged the integration head itself at `a43bcbc2`); merged cleanly. No migration.
- Owner decision (2026-12-09, through the coordinator): no separate paper letter for a refund to a former owner; the check's memo and stub say "Refund of your account credit, <home>". Former owners who chose email are emailed.
- Checked for the coordinator: `ledger/tests/test_disbursements.py::test_check_pdf_escapes_hostile_payee_names`. The builder narrowed the negative assertion `b"Way) Tj" not in data` to `b"1 Way) Tj"` because the new memo legitimately ends "3 Bravo Way". The payee name's escaping is still asserted positively (`Evil\) Tj ET BT /F1 99 Tf \(pwn` present). The address had only negative assertions, which would pass if the address were not printed at all; added a positive one: the hostile address is printed escaped (`1 Way\) Tj \(x`). Passes.
- IDs: the handback's UNIT-21100..21120 and SCN-6500..6503 became the next free numbers, UNIT-21008..21028 and SCN-6419..6422 (same order). No manual checks. Catalogue `regression/catalogue/gaps_089.yaml` (`since` 0.89.0).
- Changelog: five lines under "Unreleased: 0.89.0 (draft)".
- CI-014 ("security review due") fails as expected until the coordinator logs the review.

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, 4 cores; the integrator's own database names (`hoa_integ0890*`).

- Base `4d89a261`: see below.

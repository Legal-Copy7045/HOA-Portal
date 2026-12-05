# Security review: Hostinger hostinger.io trust and the connection-test evidence, 0.76.0

Diff-scoped review (Opus), 2026-12-04. Scope: `git diff a3caffd 658245e` (`claude/b0751-inbox-auth`): `comms/inbox_parse.py` (`_PROVIDER_ALSO`, `_under`, `trusted_authserv`), `comms/inbox_reader.py` (`_test_arrived`, `send_connection_test`), `comms/tests/test_inbox_auth.py`, `docs/claude/inbox.md`. Method: `auth_result`, `_above_first_received`, `trusted_authserv`, `_trusted_base`, comment stripping, the test token, `provider_stamps`, `health`, `daily`, `core/credential_checks._inbox`; every write to `test_auth`.

## Findings

| ID | Severity | Finding | Resolution |
|---|---|---|---|
| IA-1 | low | The branch kept `test_auth` on every new connection test, and nothing else reset it, so evidence that one mail provider stamps its mail carried over to a new provider until that provider's test email came back (forever if it never does). While it holds, the topmost Authentication-Results is accepted from below the receiving `Received` lines: a sender could forge `dmarc=pass` for a new provider that adds no verdict of its own. | Fixed: `send_connection_test(keep_evidence=True)` only for the daily test (the owner's concern); the check run when the connection is saved (`core/credential_checks._inbox`) clears it, as before 0.76.0. Tests `test_the_health_check_says_whether_the_test_email_came_back_checked`, `test_the_daily_test_keeps_the_evidence_and_a_connection_check_clears_it`. |
| IA-2 | info (not verified) | Mail reaching a Hostinger mailbox without passing Hostinger's `*-smtpin*.hostinger.io` (if such a route exists, e.g. between two Hostinger-hosted mailboxes) would let a sender-written Hostinger-named header be topmost. Adding `hostinger.io` adds nothing a sender could not already do with `*.hostinger.com`; this is the residual risk already in `docs/claude/inbox.md`. | No code change. Optional owner check: send one test from another Hostinger-hosted mailbox and confirm a Hostinger `smtpin` stamp is on top. |

## Checked, no finding

- Domain matching: exact or "."-boundary suffix; `evilhostinger.io`, `hostinger.io.evil.example` refused; the extra domain only when the trusted name's parent is exactly `hostinger.com`.
- Case and format: trimmed, lower-cased, trailing dot removed, comments stripped; the no-authserv form refused except for Microsoft 365.
- Only the first Authentication-Results counts; a lower one is never used; `ARC-Authentication-Results` is not matched.
- The test email counts only with its 128-bit token, compared in constant time.

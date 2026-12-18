# Security review: whole codebase on main 0.130.0 (2026-12-18)

A whole-codebase AI security review, the free stand-in for Aikido's paid AI scan (owner 2026-12-18). Four fresh, read-only reviewers that had not written the code each took one group of areas and followed every finding from start to finish before reporting it:

1. Sign-in and sessions, admin and sysadmin tools, secrets and settings, CI workflows, open redirects and `csrf_exempt`.
2. Permissions and record scoping in community, arc, governance, documents, comms, compliance, reports, analytics, audit and operations.
3. Payments, ledger, refunds, vendor onboarding, file uploads and PDFs.
4. The help assistant (Acorn), email and the inbox, and cross-cutting injection (SSRF, deserialization, SQL, `mark_safe`, signing).

- Branch reviewed: `main` at `10ace95` (Release 0.130.0).
- Fixes: on branch `claude/project-thread-e87im7` (one draft PR, no VERSION or CHANGELOG change).
- Already known and excluded: SEC-002 (25 Lot/Person models without `ScopedQuerySet`). No reviewer found a concrete leak through those models.

Severity: **High** means a data leak, an auth bypass, or something trivially exploitable on the live site. **Medium** means a real bug that can be exploited given some preconditions, or a control the rules require that is missing. **Low** is hardening.

## Summary

**Counts:** high 0, medium 2 (both fixed), low 3 (queued for the catch-up release). Nothing urgent, and nothing that can be exploited on the live site without a stolen session.

| # | Sev | Area | One line | Status |
|---|-----|------|----------|--------|
| M-1 | Medium | Sign-in | An elevated login could add or remove a passkey or app with only the session or the password, and nobody was told | Fixed |
| M-2 | Medium | Acorn / privacy | The scrubber let amounts without "$", "my lot is 12", lot lists and account numbers through to Gemini | Fixed |
| L-1 | Low | Settings | Production accepts the `.env.example` dev values for `AUDIT_HASH_KEY`, `CREDENTIALS_KEK`, `CREDENTIALS_WEB_KEK` and `VENDOR_DOCUMENT_KEY` | Catch-up |
| L-2 | Low | Vendor form (D79) | The anonymous form's rate limit can be undercounted by parallel requests | Catch-up |
| L-3 | Low | Activity log | The auditor sees the events of executive-session meetings (ids and timing only) | Catch-up |

## Findings

### M-1 (medium): adding or removing a passkey or authenticator app

- **Where:**
  - `core/fresh_mfa.py` `REGISTRY`: it had no entry for these actions.
  - allauth's add-passkey, activate-app and deactivate-app views, re-authenticated only through `ACCOUNT_REAUTHENTICATION_METHODS = ("password", "mfa")` in `core/settings/base.py:287`.
  - `accounts/signals.py:123-135`: only an audit row was written.
  - `accounts/phone_signin.py:863`: `notify_change` tells only people who use phone codes.
- **Attack path:**
  1. Someone gets a board member's or sysadmin's session, for example from an unlocked browser.
  2. In the first 5 minutes after sign-in, allauth asks for nothing. After that, the password is enough.
  3. They add their own passkey. Passkey sign-in is on, so that passkey alone can sign in and passes every fresh check: Keys and connections, server secrets and the recovery kit.
  4. They can remove the victim's methods, as long as their own passkey remains.
  5. The 24-hour hold applies only to phone-code sessions, and no email was sent.
- **Fix:**
  - `accounts/mfa_views._fresh_for_elevated` is a new entry in `fresh_mfa.REGISTRY`. A board, staff or sysadmin login that already has a working passkey or app must confirm it again before it can add a passkey, turn on an app, turn off an app or remove a passkey. A password re-authentication is not enough. The routes come before allauth's in `core/urls.py`.
  - Homeowners, and anyone setting up their first method, are not asked again.
  - Every passkey or app added next to an existing one, and every one removed, is now emailed to every address on file (`new_methods.tell_added` / `tell_removed`). Phone-code sessions are already told by their hold.
- **Owner's note:** this adds one action to D168's list of fresh-checked steps. It applies to elevated logins only, which is where Keys and connections live.
- **Tests:** `accounts/tests/test_method_changes_review.py`.

### M-2 (medium): Acorn's scrubber missed amounts, lot numbers and account numbers

- **Where:** `community/assistant.py`: `LOT`, `MONEY` and `scrub()`.
- **What:**
  - Amounts were removed only after a leading `$`.
  - Lots were removed only in the forms "lot 12" and "lot #12".
  - Numbers were removed only from 5 digits up.
  - These were sent to Gemini unchanged, on the normal path: "my lot is 12, do I owe 250 dollars?", "acct 4821 balance 312.50", "lots 12 and 13", "I owe USD 400" and "I live at number 22". "1,250.00" was sent as well.
  - The same text is kept for 30 days on "What people asked".
- **Fix:**
  - Amounts written with "dollars", "usd" or "bucks", and amounts like `1,250` or `312.50`, are now removed. A section number ("§ 8.10", "Section 5.12") is kept.
  - The lot pattern now also covers the plural and "is", "=" or ":" between the word and the number, plus lists ("12 and 13").
  - A number after "number", "no.", "account", "acct" or "ref" is removed.
- **Test:** `community/tests/test_assistant_b.py::test_scrub_removes_amounts_lot_and_account_numbers_however_written`.
- **Left for the catch-up release:** a person's name that is not on the register (a tenant or a contractor) still goes through. The fix would be the capitalised-word rule that `learn_synonyms` already uses. It is not done here because it could also strip real search words from questions.

### L-1 (low): production accepts the example keys

- **Where:** `core/settings/production.py:36-43`.
- **What:** only `DJANGO_SECRET_KEY` is checked for the `dev-insecure` prefix. The other keys are checked for length only, so the public values in `.env.example` (lines 73 and 79) would pass.
- **Risk:** low, because `infra/poc/make-env.sh` makes random keys.
- **Fix:** refuse any of these keys that starts with `dev-insecure` or equals its `.env.example` value.

### L-2 (low): the vendor form's rate limit races

- **Where:** `operations/onboarding_views.py:113-122`.
- **What:** `cache.add` then `cache.incr` on the database cache is a read followed by a write, so parallel requests are counted as one.
- **Risk:** the link token has 256 bits, so this only buys volume: audit rows, parsing, scanner calls.
- **Fix:** an atomic `UPDATE … SET n = n + 1 RETURNING`, or an advisory lock.

### L-3 (low): the Activity log and executive sessions

- **Where:** `audit/views.py:268-273`.
- **What:** `_withhold` applies `for_user` only to `ScopedModel` subclasses. `governance.Meeting` keeps its executive-session exclusion in its own manager, which this check never calls, so the auditor sees those meetings' events (ids, event names, timing).
- **Fix:** use `model.objects.for_user` whenever the model's manager has it. Add a test for the page and for the CSV.

## Checked and found sound

Listed so the next review does not repeat them.

- **Sign-in:**
  - `RequireMFAMiddleware`, the allauth MFA stage and `PhoneCodeStage` (D164: phone codes are refused for elevated logins).
  - Password reset still asks for a passkey, app or recovery code.
  - Recovery has a 48-hour wait and excludes staff.
  - Invitations use hashed tokens and cycle the session.
  - `session_generation` is part of the session hash.
  - axes keys on username plus the trusted-proxy IP. Enumeration prevention is on.
- **Fresh checks:** passkeys and apps in their 24-hour wait, or removed, never count, and nothing counts while demo-switched. `fresh_resume` is single use and keeps no secrets.
- **Admin tools:** Keys and connections, host and server tasks, backups, the recovery kit, and the error and incident pages are all permission-gated, with fresh checks where the rules require them. Django admin is off in production.
- **Settings:**
  - Cookies are Secure, HttpOnly and SameSite=Lax. HSTS lasts at least a year. `X_FRAME_OPTIONS` is DENY.
  - The CSP is self-only, with no unsafe-inline.
  - A wildcard host and DEBUG are refused in production.
  - Compose binds ports to 127.0.0.1 only. The image is pinned by digest and runs as non-root.
- **CSRF and redirects:** all six `csrf_exempt` views check CSRF through an inner `csrf_protect` once the size limit is in place. Every `next=` is validated. No open redirect was found.
- **CI:**
  - Actions are pinned by SHA, the token is `contents: read`, and there is no `pull_request_target`.
  - Event values reach shell steps only through `env:`.
  - Fork, Dependabot and pinned-file PRs go to GitHub's runners, not Bruce.
  - The nightly walk on Bruce runs `main` only.
- **Scoping:**
  - About 160 object fetches from a URL or POST id across ten apps are each scoped or permission-checked, and child ids are tied to their parent.
  - All 79 `system_access` / `.unscoped` uses in views were reviewed.
  - An AST sweep found `login_required` on every view, apart from the D79 vendor form and the branding images.
  - File serving checks scope or permission first.
  - Recusal and own-matter checks hold for ARC, votes, phone votes, vendor moderation and violations.
  - Former owners are cut off by `owner_era_q`.
  - All 17 search providers and the exports are scoped or permission-gated.
  - These apps have no ModelForms, so there is no mass assignment.
- **Payments:**
  - There is no Stripe webhook; payments are polled. `_verify_session` and `_verify_paid` check every field against the server's own `PendingCheckout`. `_record` locks the row and is idempotent.
  - The amount and the lot come from the server: `payable_lot_ids`, the minimum and the cap.
  - The saved-bank debit lock holds.
  - Refunds only book what Stripe reported.
  - Disbursements, reimbursements and write-offs refuse self-approval and approving twice, and take an advisory lock.
  - No financial record is updated or deleted in place.
- **Uploads:**
  - Files are checked by extension and by their first bytes. Office files are refused for macros, external links or a large unpacked size.
  - `safe_filename` and random storage names stop path tricks. Downloads are streamed after a scan and an authorization check, with nosniff and a sandbox CSP.
  - XML is parsed with defusedxml. Pillow checks pixel counts before decoding.
  - The in-house PDF writer fetches no URLs, so there is no SSRF.
  - CSV exports use `safe_cell`.
- **Vendor form (D79):** 256-bit tokens, stored hashed and compared in constant time. The session is cycled to a token-free URL. Strict CSP and no-store.
- **Acorn:**
  - Each question is sent alone, with no asker identity and no history. Passages are scrubbed when the library is built and again when they are sent. Vendor names and reviews never reach Gemini.
  - The model cannot act. It returns an intent from an enum. Links come only from `reverse()` with permission checks, and quotes are copied from stored text. All output is autoescaped and parsed with DOMParser.
  - Stage 2 figures come from `for_user` plus the owner's own ownership period (era), and are never sent to the AI.
  - The key goes in a header, never the URL. The limits are taken under a lock.
  - The 0.130 review's fixes SEC-002, SEC-003, SEC-004, BUG-006 and EXP-001 hold. SEC-001 now holds as well, with M-2 above.
- **Email:**
  - An inbound reply is posted only when the code, the known sender and the provider's checked Authentication-Results (aligned DMARC, or DKIM plus SPF) all agree.
  - Headers go through Django, which refuses newlines. HTML is autoescaped and inbound HTML is shown as text.
  - Bounce tokens are HMAC-signed. Push endpoints are allowlisted, with no redirects.
- **Injection:**
  - The app has no pickle, `yaml.load`, eval/exec or `subprocess`.
  - The only f-string SQL is in `core/maskcopy.py`, and its names come from models.
  - `mark_safe` is only used on escaped pieces.
  - Signing uses salts and `max_age`.

## Not covered in depth

- The autopay batch engine beyond its entry points.
- The SES, SMTP2Go and print-mail payload building.
- pypdf's own decompression limits on images taken from emailed PDFs (`arc/paper_qr.py`).

# High-value test ideas

Tailored to this portal. Each idea names what should happen if the control
holds, so a different result is a finding. Personas are the test logins from
`01-scope-and-rules.md` section 5. "404" for out-of-scope objects is
deliberate (not 403).

## 1. IDOR on money addresses

- As `owner` (104), take every money address with a lot or record id and
  put in `owner_b`'s (122) ids, both GET and POST:
  `my-account/<lot_id>/pay/`, `my-account/<lot_id>/pay/checkout/`,
  `my-account/payments/<pk>/return/`, `my-account/payments/<pk>/receipt.pdf`,
  `my-account/<lot_id>/statement.pdf`, `my-account/<lot_id>/autopay/` and its
  `start/` and `cancel/`, `my-account/autopay/<pk>/return/`. Expect 404 and
  nothing recorded. `payments/urls.py` and `ledger/urls.py` list them all.
- Staff forms: as `treasurer`, post a payment, credit or refund form with a
  hidden field changed to another home's account, a negative or fractional
  amount, or a date in a closed month. Expect a form error and no ledger row.
- As `former_owner`, open statements and receipts dated after the sale.
- As `view_only` and `tenant`, try every POST an owner can make on the account.
- CSV and PDF exports (`finance/accounting/export.csv`, 1099 CSV, statements):
  role checks and formula injection in fields an owner can type.

## 2. Two-person bypass

- Start a two-person step (invoice over the threshold, disbursement,
  sysadmin grant, board seat outside an election, assisted MFA reset, a
  SimpleFIN key change, a change of Stripe keys in use) as `president` and
  approve it as `president` from a second browser, a second session, or a
  second login you control on the same person. Expect a refusal.
- Approve as a board member who is party to the matter (`vice_president` on
  their own home's refund or ARC request). Expect an own-matter refusal.
- Replay an approval POST, drop its CSRF token, or race two approvals.
- Lower the security level alone (needs two board members and a 7-day notice)
  and check the `ALWAYS_TWO` floors in `core/security_level.py` still apply at
  Low.
- The manager (`manager`) must never see or be able to POST to Approve,
  Decide, Mark cured, Refer or vote endpoints.

## 3. Setup-mode abuse

- While initial setup mode is on, one board member with a fresh check
  completes two-person steps alone. Try to: keep it on after setup is
  complete; turn it back on (only on the POC, sysadmin and fresh check; never
  with production settings); use it to approve an own matter; save a Stripe
  live key (`sk_live_`, `rk_live_`) or a live SimpleFIN token; take a
  real-money step. Expect each refused and audited (`setup_mode.refused`).
  Code: `core/setup_mode.py`.

## 4. Account recovery and the recovery kit

- Self-service recovery for an owner: try to finish it before the wait, from
  another browser than the one with the fresh link, or after the person
  signed in with their passkey (which cancels it). Try it for a staff role
  (must be the board-assisted reset only).
- Shortening the wait: the proposer approving their own proposal, or anyone
  in the subject's household acting on it.
- Assisted reset code: brute force (5 tries then the board is told), reuse,
  use after expiry.
- Recovery kit (Server tasks): download it as another sysadmin, twice, or
  after 24 hours; check it is never shown in a page, log or email; check a
  sealed passphrase is cleared from the database before the agent opens it.

## 5. Server task approval

- As `sysadmin`, request a guarded task (rotate a secret, replace the tunnel
  token, restore, move files) and approve it yourself, or edit the request
  row's kind or arguments between approval and run (the agent re-checks the
  approval). Expect refusal.
- Inject shell or SQL through every free-text field a task takes (notes,
  backup point names, typed confirmation words). Values reach the agent only
  as psql variables and fixed script arguments.
- Ask for a task kind that is not on the list (`core/host_tasks.py`,
  `infra/poc/host-tasks.sh`). Try the restart cooldown and "one task at a
  time".
- Agree the time with the technical contact first: these tasks restart or
  change the test server.

## 6. Upload polyglots

- Every upload form, including the anonymous vendor onboarding upload: a
  PDF that is also HTML or JavaScript, a JPEG with a script in its comment,
  an SVG with script, `xlink`, entities or embedded files (logo upload), an
  Office file with macros, an embedded object or a remote template, a ZIP
  bomb disguised as `.docx`, a double extension, a name with path
  separators or control characters, a file bigger than the limit sent with a
  wrong `Content-Length`. Expect refusal, or a file that is only ever served
  through the app with a name ending in the validated extension and
  `nosniff`; check how each is served (inline or attachment) and whether
  any type renders as HTML in the browser.
- The EICAR test string in each type: expect it held as not clean and never
  downloadable. Code: `documents/validation.py`, `documents/scanning.py`.
- Bank statement PDFs (sent to Gemini only after the page says so): prompt
  injection inside the PDF must not change a rule or a ledger row without a
  person's confirmation.

## 7. Content Security Policy and output encoding

- Look for any page that still needs `unsafe-inline` (there should be none:
  `core/settings/base.py`); HTMX attributes that load or swap from other
  origins; stored text rendered unescaped (help text, announcements, thread
  messages, ARC comments, vendor reviews, names on PDFs and emails).
- The two public pictures (sign-in background, logo): served with `nosniff`
  and a sandboxing CSP; try to make them carry HTML.

## 8. Sessions

- Session fixation: plant a session cookie before sign-in and check it
  changes after sign-in, after the second factor, and after a demo-mode
  switch (POC only).
- Sign-out ends the server session; check what happens to other sessions
  after a password change, an authenticator removal, an ownership or seat
  ending (roles are computed on every request, `core/policy.py`); sessions
  last at most 12 hours (`SESSION_COOKIE_AGE`).
- Cookies: `Secure`, `HttpOnly`, `SameSite=Lax`; no session id in a URL.

## 9. Passkey edge cases

- Register a passkey with a wrong origin or RP ID (should fail;
  `MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = False`), replay an assertion, use one
  login's passkey on another login's challenge, remove the last strong method
  (should be refused or leave enrollment only), passkey sign-in for a login
  whose ownership ended (former owner, read-only), passkey sign-in while
  locked out.
- Fresh-check pages (`core/fresh_mfa.py`): a passkey is required when the
  login has one; try satisfying them with an authenticator code instead, with
  a recovery code, or with a password only.

## 10. An emailed code is never a second factor

- Sign in with an emailed code, then try to reach any page without TOTP or a
  passkey. Expect the MFA step.
- Re-authenticate (before adding or removing an authenticator, recovery
  codes, Keys and connections, voting) with an emailed code. Expect refusal.
- Forgotten password: the reset link must never sign you in and still needs
  the passkey or app.
- A login with no authenticator: try to enroll one outside the browser
  session that accepted the invitation or redeemed the code, or after the
  enrollment window (`MFA_ENROLLMENT_WINDOW_SECONDS`).

## 11. Rate limits and enumeration

- Login (`login_failed` 10/m per IP, 20/h per email; django-axes 5 failures
  per email and IP), emailed code (3 tries), account recovery and "Ask the
  board" (3/h per address, 10/h per IP), assisted reset code (5 tries),
  vendor onboarding (per client and per link), text-message codes.
- Rotate `CF-Connecting-IP` and `X-Forwarded-For` values to dodge a limit:
  only cloudflared's address is trusted for them.
- Compare answers and timing for known and unknown email addresses on
  sign-in, reset, recovery and "Can't sign in?".

## 12. Keys and connections

- As a board member (not sysadmin): expect 403 before anything else.
- As sysadmin without a fresh check, or with a password-only check: refused.
- Try to read a saved key back (page source, error messages, emails, audit
  pages, exports): only the last four characters may appear.
- SSRF: save an SMTP or IMAP host that resolves to a private or metadata
  address, a DNS name that rebinds, a non-mail port, a push subscription to
  another host. Expect refusal (and the outbound firewall behind it).

## 13. Vendor onboarding (anonymous)

- Reuse a link after submission or after a new link; use the 2-hour session
  for any other portal URL; guess or truncate link tokens; send another
  round's ids in the form. Expect neutral answers and nothing else reachable.

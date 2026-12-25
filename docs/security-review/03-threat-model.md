# Threat model (STRIDE per boundary)

Each row: a threat, the control that answers it, where the control lives, and
the regression claim (`regression/claims.yaml`) that the claims reviewer checks
on every full regression. Boundaries TB1 to TB8 are defined in
`02-architecture.md`. S = spoofing, T = tampering, R = repudiation,
I = information disclosure, D = denial of service, E = elevation of privilege.

Known residual risks the board has accepted are in
`docs/security-review-2026-11.md` section 4; please do not report them again
unless you find a new way to exploit them.

## TB1: Internet -> Cloudflare -> web

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| S | Forged client IP (`CF-Connecting-IP`, `X-Forwarded-*`) to dodge rate limits or poison audit | Proxy headers trusted only from `TRUSTED_PROXY_CIDRS` (cloudflared's fixed address on `edge`; dynamic addresses come from the other half of the subnet); production refuses an empty or `/0` list | `core/net.py`, `core/settings/production.py`, `docker-compose.tunnel.yml`, `core/tests/test_trusted_proxy.py` | CLM-027 |
| S | Host header attacks (poisoned emailed links) | Strict `ALLOWED_HOSTS` (no `*`); emailed links built from `PORTAL_BASE_URL`, which must be `https://` | `core/settings/production.py` | CLM-026 |
| T | Cross-site request forgery | Django CSRF on every POST, `SameSite=Lax`, `Secure` and `HttpOnly` cookies | `core/settings/base.py` | CLM-026 |
| T | Clickjacking, script injection | CSP without inline script or style and no third-party origin, `frame-ancestors 'none'`, `X-Frame-Options: DENY`, `nosniff` | `core/settings/base.py` | CLM-026 |
| I | Downgrade, cookie theft over HTTP | HSTS (a year, on the POC too since 0.62.0), SSL redirect, secure cookies | `core/settings/production.py` | CLM-026 |
| I | Reaching Postgres, the object store or other VM services directly | Web publishes no port with the tunnel overlay; cloudflared can reach only web; the VM takes no inbound connections | `docker-compose.tunnel.yml`, `infra/poc/provision-vm.sh` | CLM-035 |
| D | Flooding through the tunnel | Cloudflare in front; request size limited before buffering | `core/uploads.py` | CLM-025 |

## TB2: Anonymous -> signed in

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| S | Password-only or email-only sign-in | Every login needs a passkey, or a password or emailed code followed by TOTP or a passkey; `RequireMFAMiddleware` on every request; trusted browsers off (`MFA_TRUST_ENABLED = False`) | `accounts/middleware.py`, `accounts/auth.py`, `core/settings/base.py` | CLM-004 |
| S | Email inbox takeover used as a factor (reset, then enroll a new authenticator) | Enrollment only in the browser session that accepted the invitation, redeemed a reset code or finished a recovery, within `MFA_ENROLLMENT_WINDOW_SECONDS`; re-authentication never accepts an emailed code | `accounts/enrollment.py`, `accounts/password_reset.py` | CLM-005, CLM-006 |
| S | Stolen invitation, invitation to an attacker's address | Invitations only to the Person record's email, created only by the board, a re-send kills the old link, grant nothing | `accounts/services.py`, `accounts/tests/test_invitations.py` | CLM-009 |
| S | Lost-authenticator abuse | Staff: two-board-member assisted reset with a single-use code; owners: self-service recovery that waits 48 hours, alerts every address and the board, can be cancelled | `accounts/mfa_reset.py`, `accounts/recovery.py`, `accounts/recovery_shorten.py` | CLM-007 |
| S | Password guessing | 12+ characters, common and breached-password checks; django-axes (5 failures per email and IP), allauth limits (`login_failed`, `account_recovery`, `setup_link_request`), 3 tries per emailed code | `accounts/validators.py`, `core/settings/base.py` | CLM-010, CLM-011 |
| I | Account enumeration | Sign-in help and "Ask the board" answer every address the same way; unknown-email failures stored as a keyed hash | `accounts/signin_help.py`, `accounts/setup_requests.py` | CLM-008, CLM-011 |
| I | Anonymous pages leaking data | Only the sign-in steps, vendor onboarding, the ballot photo page, the pay-code pages, the public Verify page (a completed signing's title, signers and date only) and the public pictures are public; the matrix test classifies every named URL | `core/tests/test_url_matrix.py` | CLM-001 |
| E | Vendor onboarding session reaching the portal | One emailed 256-bit link per round stored as a keyed hash, swapped for a 2-hour session bound to that round; rate-limited; strict CSP with no script; reaches nothing else | `operations/onboarding_views.py`, `operations/vendor_onboarding.py`, `operations/tests/test_vendor_onboarding_public.py` | CLM-037 |
| R | Denying a sign-in or MFA change | Audit of logins, MFA changes, invitations and resets (append-only) | `audit/models.py`, `audit/services.py` | CLM-023 |

## TB3: Signed-in role -> other data and powers

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| I | IDOR: another home's lot, account, statement, request, file by changing an id | Scoped querysets raise on unscoped use; out of scope is 404; every named URL tried cross-owner | `core/scoping.py`, `core/tests/test_url_matrix.py`, `core/tests/test_scoping.py` | CLM-002, CLM-003 |
| I | Buyer reading the seller's records, former owner reading later records | Owner-era scoping; former owners read-only, their own era only | `core/scoping.py` (`owner_era_q`), `core/policy.py` | CLM-018, CLM-019 |
| I | Recused ARC reviewer reading deliberations | Recusal for applicants, affected homes, contacts and earlier owners | `arc/` services, `core/conflicts.py` | CLM-016 |
| I | Linking a secret ballot to a home | Identity-free pool, shuffled flush in another transaction, no tallies while open | `governance/sealing.py`, `governance/mixing.py` | CLM-029 |
| I | Search leaking out-of-scope results or logging queries | Each provider reuses its list page's permission and queryset; the query is never logged | `core/search.py` | CLM-042 |
| E | A role doing what it may not (manager deciding, auditor writing, sysadmin reading owner data) | One permission map; services take an explicit actor and call `policy.require()` | `core/policy.py`, `core/role_map.py` | CLM-012, CLM-031 |
| E | Self-grants and one-person control of two-person steps | No self-grants; sysadmin and off-cycle board seats need a second board member; money thresholds by security level; code floors in `ALWAYS_TWO` | `core/security_level.py`, `accounts/board_views.py` | CLM-013, CLM-014 |
| E | Abusing initial setup mode (one person approves everything) | Ends by itself when setup is complete; re-entry only on the POC with a fresh check, never with production settings; own matters never waived; refuses Stripe live keys, live SimpleFIN and real-money steps while on | `core/setup_mode.py`, `core/tests/test_setup_mode.py` | CLM-013, CLM-007 |
| E | Advancing one's own matter with board powers (own home's payment, refund, ARC, violation) | Own-matter refusals, audited with ids only; payments to board members' accounts handled by another board member | `core/conflicts.py` | CLM-015, CLM-017 |
| E | Stale sign-in used for sensitive steps | Fresh passkey or authenticator check within the security level's window (at most 5 minutes for Keys, restore, granting sysadmin) | `core/fresh_mfa.py` | CLM-045 |
| E | Vote cast from a stolen link | Personal, single-use links; casting needs recent re-authentication | `governance/ballot_links.py`, `governance/voting_views.py` | CLM-030 |
| E | Stored script in board-written help text | Escaped first, small markdown subset only | `community/help.py` | CLM-040 |
| E | Switched-off features still reachable | Feature gate returns 404 and removes menu entries | `core/features.py` | CLM-041 |
| R | Board or sysadmin denies an action | Append-only audit; sysadmin activity visible to the board | `audit/models.py`, `core/sysadmin_audit.py` | CLM-023, CLM-031 |

## TB4: web and worker -> Postgres

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| T | Editing or deleting money, decision, vote or audit records | Model and queryset refuse; BEFORE UPDATE/DELETE/TRUNCATE triggers; grants revoked from the runtime role; corrections are reversing records | `core/append_only.py`, `core/db_roles.py`, `core/tests/test_append_only_coverage.py`, `core/tests/test_app_role_operations.py` | CLM-020 |
| E | Runtime role with DDL, owner membership or superuser | `check_db_role` refuses to start web and worker; the owner role goes only to `migrate` and the agent | `docker/entrypoint.sh`, `core/tests/test_db_roles.py` | CLM-021 |
| T | Float rounding on money | Integer cents everywhere | `core/money.py` | CLM-022 |
| T | SQL injection | Django ORM; raw SQL only in reviewed places; bandit and CodeQL weekly | `.github/workflows/ci.yml`, `.github/workflows/codeql.yml` | (evidence, file 04) |
| I | Personal data in logs | Structured events without bodies, messages, paths or tokens; gunicorn access logs off | `core/logging.py` | CLM-024 |

## TB5: web -> object store and ClamAV

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| T | Malicious upload (polyglot, macro, script in SVG) | Content-based type allowlist; Office macro, embedded-object and remote-template checks; SVG logos sanitised; images re-encoded; ClamAV scan, clean scan needed to download | `documents/validation.py`, `documents/scanning.py`, `community/vendor_review_photos.py` | CLM-025 |
| I | Reading another person's file by key or URL | Random keys in a private bucket; streamed only through web after the record's own check; never signed URLs | `documents/views.py`, `core/file_store.py` | CLM-025, CLM-002 |
| D | Huge uploads | Size limits enforced before buffering | `core/uploads.py` | CLM-025 |
| I | W-9s and vendor documents | Encrypted AES-256-GCM at the application layer, opened only by board members, audited | `operations/vendor_crypto.py` | CLM-037 |

## TB6: web -> server agent

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| E | Web or a sysadmin running commands on the VM | Web only inserts a request row; the agent maps each kind to a fixed script; nothing typed reaches a shell (psql variables) | `infra/poc/portal-agent.sh`, `infra/poc/host-tasks.sh`, `core/host_tasks.py` | CLM-032 |
| E | One person rotating secrets or restoring | Guarded tasks need sysadmin, a fresh check, a typed word and a board member who did not ask; the agent re-checks the approval | `core/browser_ops.py`, `core/guarded_tasks.py` | CLM-049 |
| I | Server secrets shown in the browser | New values made on the server; typed secrets (tunnel token, earlier key, kit passphrase) sealed with RSA-OAEP to the agent's key and cleared before use | `core/agent_seal.py`, `infra/poc/server_secrets.py` | CLM-049 |
| I | Recovery kit taken by the wrong person | Assembled and encrypted on the server with the sysadmin's passphrase; served once within 24 hours to the sysadmin who asked | `core/recovery_kit.py` | CLM-049 |
| T | Installing unreviewed code | Only release tags (or the one `ALLOW_BRANCH`); the release notes review before Install | `infra/poc/update-portal.sh`, `core/update_notes.py` | CLM-032, CLM-048 |
| T | Backup tampering | Keyed checksum; the drill refuses unsigned backups; off-site copies in a locked bucket | `infra/poc/backup.sh`, `infra/poc/restore-drill.sh` | CLM-034 |

## TB7: Portal -> providers

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| I | Service keys disclosed | Write-only, encrypted under a key derived from `CREDENTIALS_KEK`, last four only, never logged or emailed | `core/credentials.py`, `core/keys_views.py` | CLM-033, CLM-045 |
| E | One person swapping the Stripe or SimpleFIN key to redirect money | A different board member approves SimpleFIN changes and changes of Stripe keys in use; pinned account; moving the pin needs two and 72 hours | `core/credentials.py`, `core/credential_stages.py` | CLM-046 |
| T | SSRF through a saved host (SMTP, IMAP, push endpoint, SimpleFIN URL) | Public host names only on mail ports; host allowlists; no redirects; the outbound firewall blocks private ranges | `core/credential_checks.py`, `comms/push.py`, `ledger/bankfeeds/`, `infra/poc/egress-firewall.sh` | CLM-038, CLM-039 |
| T | Forged delivery or bounce reports | Pulled from SMTP2Go for message ids the portal recorded only | `comms/smtp2go.py`, `comms/bounces.py` | CLM-047 |
| I | Portal data sent to the AI provider | Only scanned-clean governing documents and the rule list; answers validated; a person confirms | `core/ai.py` | CLM-033 |

## TB8: Browser -> Stripe and back

| | Threat | Control | Where | Claims |
|---|---|---|---|---|
| S | Forged payment (tampered return, another person's session id) | Pull only, no webhook; the return id must match a `PendingCheckout` this person started; every amount and id checked on the objects fetched from Stripe; a mismatch records nothing and is audited | `payments/checkout.py`, `payments/sync.py` | CLM-028 |
| T | Paying another home's account or a tampered amount | Lot scoping on `my-account/<lot_id>/pay/`; amounts from the server | `payments/views.py`, `core/tests/test_url_matrix.py` | CLM-002, CLM-028 |
| I | Card or bank numbers in the portal | Never handled; Stripe hosted pages only; restricted key without refund rights | `payments/stripe_api.py` | CLM-028 |

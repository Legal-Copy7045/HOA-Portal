# Scope and rules of engagement (template)

Fill in the bracketed fields, have the board approve it (a board resolution or
a recorded decision), and have the tester sign it before any testing. Keep the
signed copy with the association's records, not in this repository.

## 1. Parties and dates

| Field | Value |
|---|---|
| Association | Oak Creek Farms HOA (the "association") |
| Tester (company and lead) | [name of firm], [lead tester] |
| Board contact for the test | [board member, not the sysadmin] |
| Technical contact | [sysadmin on duty] |
| Emergency stop (either may call it) | [board contact phone], [technical contact phone] |
| Test window | [start date and time] to [end date and time], [time zone] |
| Quiet hours (no heavy scanning) | [for example 22:00 to 06:00 community time, nightly backups and updates run then] |
| Report due | [date] |

## 2. Target

- **The test server only**: `https://portal-test.example.org` (today the
  proof-of-concept deployment, production settings with
  `DEPLOYMENT_STAGE=poc`; see `docs/claude/deployment.md`). It is reachable
  only through a Cloudflare Tunnel behind Cloudflare Access: the technical
  contact adds the tester's email addresses to the Access allow list for the
  test window and removes them afterwards.
- **Never the live portal.** If the tester reaches any host other than the one
  above, stop and tell the technical contact.
- The release under test: [v<VERSION>] (System status shows the installed
  version; the code is the public repository at that tag, so a white-box
  review of the same tag is in scope).

## 3. In scope

| Area | What to test | Start reading |
|---|---|---|
| The portal | Every page and form for every role; object scoping (one home's data from another home's login); the two-person, own-matter and recusal rules | `core/policy.py`, `core/scoping.py`, `core/conflicts.py`, `core/tests/test_url_matrix.py` |
| Sign-in | Password, emailed sign-in code, authenticator app (TOTP), passkeys (WebAuthn), recovery codes, invitations, setup links, forgotten password, self-service account recovery, the board-assisted reset, re-authentication, sessions, lockout | `accounts/`, `docs/claude/security.md` |
| Payments hand-off to Stripe | Starting a hosted Checkout, the return page, autopay set-up, receipts; that the portal records only what it fetched from Stripe itself | `payments/checkout.py`, `payments/views.py` |
| Uploads and downloads | Every upload form (documents, ARC, requests, receipts, bank statements, logos, vendor review photos, vendor onboarding); type checks, scanning, private storage, download authorization | `documents/validation.py`, `core/uploads.py`, `documents/scanning.py` |
| Server tasks | Admin -> Server tasks: requesting, approving, sealed input, restore, recovery kit, updates | `core/host_tasks.py`, `core/browser_ops.py`, `core/agent_seal.py`, `infra/poc/host-tasks.sh` |
| Keys and connections | Saving, testing, removing and approving third-party keys; the fresh second-factor check; write-only behaviour | `core/keys_views.py`, `core/credentials.py`, `core/fresh_mfa.py` |
| Vendor onboarding public form | The one anonymous form besides sign-in (D79): link, session, uploads, rate limits | `operations/onboarding_views.py`, `operations/vendor_onboarding.py` |
| The test VM's exposed surface | What answers through the tunnel; that nothing else on the VM answers from the internet | `docker-compose.tunnel.yml`, `infra/poc/egress-firewall.sh` |

A white-box review of the source at the tested tag is welcome and is the
fastest way to find authorization gaps.

## 4. Out of scope

- Stripe, Cloudflare (tunnel, Access, DNS, R2), the hosting provider and
  hypervisor, SMTP2Go, Twilio, SimpleFIN Bridge, USPS, Google Gemini and
  any other provider's own systems. Test only how the portal uses them.
  Do not attack Cloudflare Access itself; the technical contact lets the
  tester through it.
- Denial of service by volume (floods, resource exhaustion beyond a few
  hundred requests to prove a missing limit). Rate limits are in scope: prove
  them with the fewest requests that show the result.
- Social engineering of board members, owners or providers; physical access.
- The owners' and board members' own devices and email accounts.
- Real money: Stripe is in test mode on the test server (Keys and connections
  refuses live keys while initial setup mode is on, `core/setup_mode.py`); use
  Stripe's published test cards only.
- Real bank connections: the bank feed may use SimpleFIN's demo bridge only.

## 5. Test accounts

On the test server only, one login per role, all fictional (the demo community,
`docs/demo-test-guide.md`):

| Role | Persona to use | Notes |
|---|---|---|
| Owner | `owner` (104 Fictional Meadow Lane) | Cross-owner checks against `owner_b` |
| Second owner | `owner_b` (122 Fictional Meadow Lane) | |
| Joint owner | `joint_a` | |
| Authorized contact | `authorized` | Not on the deed |
| View-only contact | `view_only` | |
| Tenant | `tenant` | |
| Former owner | `former_owner` | Read-only, own era only |
| Board member with an office | `treasurer` | |
| Board member with own matters | `vice_president` | For own-matter refusals |
| Second board member | `president` | For two-person steps |
| Manager | `manager` | Never decides |
| ARC reviewer | `arc_reviewer` | Recused on 128 Fictional Meadow Lane |
| Auditor | `auditor` | Read-only |
| Sysadmin | `sysadmin` | Operations only, no owner data |

How the logins are issued: the technical contact sends a setup link for each
persona to an inbox the tester controls (on the test server every email goes to
one test inbox, `EMAIL_REDIRECT_ALL_TO`). The tester sets a password and their
own authenticator app or passkey, so each test login has real MFA. Do not use
demo mode's "View as" for authorization tests: it is a board convenience
that runs under the real user's MFA and refuses operations pages, so results
there do not show what a persona's own login can do.

Data: the fictional demo dataset, or a masked copy of production when that
exists (planned for 1.0.0, `docs/backlog.md`: names, addresses, documents and
free text replaced; keys and payment links removed). Today the test server
holds fictional data only.

## 6. Rules

1. Test only the target in section 2, only within the window, only with the
   accounts in section 5 (plus any the tester creates through the portal's own
   invitation flow with the board contact's help).
2. Do not change or remove other testers' work in a way that hides it; note any
   record you create. Append-only records cannot be removed; that is expected.
3. Server tasks that restart, restore or rotate secrets on the test server:
   agree the time with the technical contact first (they interrupt others).
4. Keep every finding, payload and screenshot confidential to the board
   contact and technical contact until the report is accepted.
5. No secret leaves the test: if you obtain a key, token, password hash or
   backup, record where and how, do not use it beyond proving the finding, and
   tell the technical contact the same day so it can be rotated.
6. Stop and call the technical contact at once if you: reach a shell on the
   VM; reach Postgres, the object store or the server agent directly; reach
   any host other than the target; or cause an outage.

## 7. If you find real data

The test server must hold fictional data only. If you see anything that looks
like a real person's details, a real card or bank number, a real key or a real
address:

1. Stop that line of testing. Do not copy, screenshot, download or keep it.
2. Call the technical contact and the board contact the same day; describe
   where (page or path) and what kind of data, not the data itself.
3. Delete anything already captured and confirm that in writing.
4. The board treats it as an incident (`docs/incident-response.md`) even if
   it was only seen by the tester.

## 8. Reporting

- Critical or high findings: tell the technical contact the same day (phone,
  then the written finding).
- Everything else: in the report, one entry per finding in the format of
  `06-findings-template.md`.
- The board may ask for a re-test of fixed findings on a later release.

## 9. Signatures

| | Name | Signature | Date |
|---|---|---|---|
| For the association (board) | [ ] | | |
| Tester | [ ] | | |

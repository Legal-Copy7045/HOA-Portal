# Architecture and trust boundaries

A summary for the tester. The rules in full are in `CLAUDE.md` and
`docs/claude/` (`architecture.md`, `security.md`, `deployment.md`).

## Components

| Component | What it is | Trust |
|---|---|---|
| Browser | Owners, board, manager, ARC, auditor, sysadmin; the vendor onboarding visitor | Untrusted |
| Cloudflare edge, Access and Tunnel | TLS, the Access allow list in front of the test server, the tunnel to the VM; `cloudflared` runs in the compose stack on its own `edge` network with a fixed address (`docker-compose.tunnel.yml`) | Trusted for client IP and scheme only, and only from `TRUSTED_PROXY_CIDRS` (`core/net.py`) |
| web | Django 5.2 under gunicorn, one image; the only container on both the `edge` and default networks; publishes no port on the VM | Holds the runtime database role, its own narrower `CREDENTIALS_WEB_KEK` (opens only the saved keys web needs while answering a request) and `CREDENTIALS_PUBLIC_KEY` (not a secret: seals what it saves for the worker); never `CREDENTIALS_KEK` (D-KEYS) |
| worker | The same image; scheduled and queued jobs (email, scans, provider syncs, bank feed, reminders) | The runtime database role, the root key `CREDENTIALS_KEK` (opens every saved key; also `CREDENTIALS_WEB_KEK` to give web its copies), the off-site bucket's keys and the `.env`-only fallbacks (USPS, bounce mailbox, push, bank feed); the highest-value target by design (D-KEYS, D-RLS). Read-only root filesystem, no capabilities, no new privileges, non-root, no published port, not on the `edge` network |
| scan-reader | The same image; OCRmyPDF, Tesseract and Ghostscript on PDF files the worker hands it over a Unix socket (`core/pdf_reader.py`) | Nothing: no key, no setting, no database, no network |
| migrate | One-shot container that applies migrations and the runtime-role grants | The only container with the database owner role |
| keys-rewrap | One-shot container before web starts: gives each web-readable saved key its copy under the web key (`manage.py rewrap_credentials`) | `CREDENTIALS_KEK`, `CREDENTIALS_WEB_KEK`; runtime database role |
| Postgres 16 | One database; two roles (`docker/postgres/init-roles.sh`): the owner (schema, migrations) and the runtime role (web and worker). Append-only tables have triggers and no UPDATE, DELETE or TRUNCATE grant for the runtime role (`core/append_only.py`, `core/db_roles.py`) | Not reachable from the internet; publishes no port |
| Object store | SeaweedFS on the VM, or Cloudflare R2; one private bucket, random keys; files are streamed only through web after an authorization check; web and worker hold an object-only key for that one bucket (SeaweedFS: Read, Write, List; versioning on, set up by the one-shot `create-bucket` with the store's admin key, D-STORE) | Not reachable from the internet |
| ClamAV | `clamav` container; every upload is scanned, only clean files can be downloaded in production and on the test server (`documents/scanning.py`, `documents/scan_queue.py`) | Internal |
| Server agent | `infra/poc/portal-agent.sh` run by a root systemd timer on the VM; reads request rows (updates, server tasks) and runs a fixed script per kind (`infra/poc/host-tasks.sh`); writes back through psql variables | Root on the VM; uses the database owner role through `docker compose exec` |
| Outbound firewall | Host rules limiting where the containers may connect (`infra/poc/egress-firewall.sh`): no private ranges, no port 25 | Host |
| Providers | SMTP2Go or an SMTP relay (email), Twilio (texts), Stripe (hosted Checkout, pull only), SimpleFIN Bridge (bank feed), USPS, Google Gemini (document reading), browser push services, Cloudflare R2 (files, off-site backups) | External; keys entered on Keys and connections, sealed to the root key `CREDENTIALS_KEK` (worker only) and, for the ones web needs, also under `CREDENTIALS_WEB_KEK` (`core/credentials.py`, D-KEYS) |

## Data flow

```mermaid
flowchart LR
  subgraph Internet
    B[Browser<br/>all roles]
    V[Vendor onboarding visitor<br/>emailed one-time link]
    STRIPE[Stripe hosted Checkout]
  end
  subgraph CF[Cloudflare]
    ACC[Access allow list<br/>TLS edge]
    TUN[Tunnel]
  end
  subgraph VM[Test VM - isolated network, no inbound ports]
    subgraph edge[edge network]
      CFD[cloudflared<br/>fixed address = trusted proxy]
    end
    subgraph def[default network]
      WEB[web - Django<br/>runtime DB role<br/>CREDENTIALS_WEB_KEK + public key]
      WRK[worker<br/>runtime DB role<br/>CREDENTIALS_KEK, off-site keys]
      MIG[migrate<br/>owner DB role, one-shot]
      PG[(Postgres 16<br/>owner role + runtime role<br/>append-only triggers)]
      OBJ[(Object store<br/>private bucket)]
      AV[ClamAV]
    end
    AG[Server agent - root timer<br/>fixed task list<br/>RSA key for sealed input]
    FW[Outbound firewall]
  end
  subgraph Providers
    MAIL[SMTP2Go / SMTP]
    SMS[Twilio]
    SAPI[Stripe API]
    SFIN[SimpleFIN Bridge]
    USPS[USPS]
    AI[Google Gemini]
    PUSH[Push services]
    R2[(R2: files and<br/>off-site backups)]
  end

  B -- HTTPS --> ACC --> TUN --> CFD -- HTTP, CF-Connecting-IP --> WEB
  V -- HTTPS --> ACC
  B -. redirect .-> STRIPE
  WEB -- SQL, runtime role --> PG
  WRK -- SQL, runtime role --> PG
  MIG -- DDL, owner role --> PG
  WEB -- streamed files --> OBJ
  WRK --> OBJ
  WEB -- clamd --> AV
  WRK -- clamd --> AV
  WEB -- request rows only --> PG
  AG -- reads requests, writes results<br/>owner role via docker exec --> PG
  AG -- runs fixed scripts --> VM
  WRK --> FW
  WEB --> FW
  FW --> MAIL & SMS & SAPI & SFIN & USPS & AI & PUSH & R2
```

## Trust boundaries

The threat model (file 03) is organised by these boundaries.

| ID | Boundary | Crosses it | Main controls |
|---|---|---|---|
| TB1 | Internet -> Cloudflare -> web | Every request, the vendor onboarding visitor | Access allow list on the test server; tunnel only (web publishes no port); trusted proxy headers only from cloudflared's fixed address; strict `ALLOWED_HOSTS`, HSTS, secure cookies, CSRF, CSP (`core/settings/base.py`, `core/settings/production.py`) |
| TB2 | Anonymous -> signed in | Sign-in steps, setup links, recovery, the vendor onboarding form | Invite-only; MFA required on every request (`accounts/middleware.py`); emailed code never a second factor; rate limits (allauth, django-axes); the vendor session reaches nothing else |
| TB3 | Signed-in role -> another role's or home's data | Every page and service | One permission map (`core/policy.py`), scoped querysets (out of scope is 404, `core/scoping.py`), own matters (`core/conflicts.py`), two-person rules (`core/security_level.py`, `core/setup_mode.py`), fresh second factor (`core/fresh_mfa.py`) |
| TB4 | web/worker -> Postgres | All SQL | Runtime role without DDL, TRUNCATE or owner membership (`check_db_role` at start); append-only triggers and revoked grants; Postgres not exposed |
| TB5 | web -> object store and ClamAV | Uploads and downloads | Content-type allowlist, size limits before buffering, Office macro checks, scan before download, random keys, streamed through the app only |
| TB6 | web -> server agent (via the database) | Updates, server tasks, sealed secrets, recovery kit | Web only writes a request row; the agent maps each kind to a fixed script, re-checks the second board member's approval, takes sealed input once and clears it; only release tags install |
| TB7 | Portal -> providers | Email, texts, payments, bank feed, USPS, AI, push, R2 | Keys write-only, sealed to the root key `CREDENTIALS_KEK` (worker and keys-rewrap only) and, for the ones web needs, under `CREDENTIALS_WEB_KEK` (D-KEYS); host allowlists (`PUSH_ALLOWED_HOSTS`, `SIMPLEFIN_HOSTS`, the USPS client); no redirects followed; Stripe pull only, no webhook; outbound firewall |
| TB8 | Browser -> Stripe and back | Checkout start and return | The return carries only an opaque session id that must match a `PendingCheckout` this signed-in person started; the payment is recorded from a server-side fetch only (`payments/checkout.py`) |

## Things a tester should know

- The site has no anonymous pages except the sign-in steps, the vendor
  onboarding form and the two public pictures (sign-in background and logo);
  `core/tests/test_url_matrix.py` lists every named URL as public or not.
- Lot and person data that is out of a login's scope answers 404, not 403.
- No Django admin in production (`ADMIN_ENABLED` must be false).
- The portal never takes card or bank numbers; payment pages are Stripe's.
- Demo mode ("View as") exists only on a seeded POC; anywhere else it is 404
  and the system checks refuse to start with it open (`core/checks.py`).

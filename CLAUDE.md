# Oak Creek Farms HOA Portal

A secure web portal for a 44-lot Pennsylvania planned community (PA Uniform Planned Community Act and the recorded Declaration). Owners see their home, documents, account and payments; the board, the manager and the Architectural Review Committee (ARC) run reviews, records, meetings, votes and the association's books. Django 5.2 LTS, PostgreSQL 16, server-rendered templates with HTMX, one Docker image (web, worker, migrate), self-hosted on a VM.

This file is the source of truth for architecture and rules. If a task conflicts with it, stop and ask rather than deviating. Update this file when a decision changes. The reasoning behind each decision is recorded in `docs/decisions.md`.

The full rules and reference live in `docs/claude/`: before changing an area, read its file. A rule there binds exactly as one here.

## Run and test

- First time: `cp .env.example .env`; then `docker compose up` (site :8000, mail :8025).
- Before a PR is marked ready: `python3 regression/run.py --stage ci` (lint, security, migrations, audit, versions, privacy) and `pytest` on the areas changed; CI (Bruce) runs the whole suite; `ci-result` gates the merge. No CI or test time limit under 3 h (owner). `run.py check` runs all locally (needs Postgres: `docker/postgres/init-roles.sh`).
- One area: `pytest <app>/tests/`; lint: `ruff check . && ruff format --check .`
- Full regression, walkthrough, both: `/regression`, `/walkthrough`, `/full-check` (`regression/README.md`). A run fixes no product code; every finding with a clear fix goes in the next release unasked; ask the owner only when a fix is uncertain, weakens security, changes a legal or governance rule, or merges or removes pages.

## Rules for every change

- **Architecture**: modular monolith; apps call each other through `services.py`, never another app's models for writes; all configuration from environment variables; single-tenant; Declaration rules are data with a citation; money is integer cents.
- **Append-only**: financial, legal, decision, vote and audit records are never edited or deleted; corrections are new reversing records (model, DB trigger, runtime-role grants).
- **Authorization**: one permission map (`core/policy.py`); services take an explicit `actor` and call `core.policy.require()`; lot and person data only through scoped querysets (`core/scoping.py`), out of scope is 404; the manager never decides; no self-grants; every action performable by two people with MFA; nobody advances their own matter with board or staff powers (`core/conflicts.py`, D65); two-person rules, notices and waits follow the Approval rules page (`core/approval_rules.py`, D181; starting values in `docs/reviews/approval-rules-owner-choices-2026-12-08.md`; levels D111 are presets; setup mode D112 and sole board member D177 are fallbacks); only own matters are fixed. Homeowner/Board Mode (D116) is presentation only, never a permission; no page, email or help text names a script or OS command (D117). Every feature ships cross-owner access tests; new pages go in `core/tests/test_url_matrix.py`.
- **Security**: no anonymous page except the sign-in steps and the vendor onboarding form (D79); strong authentication for everyone (never password-only; an emailed code is never a second factor; owner exception D164: logins without an elevated role (now or in the last 30 days) may opt in to Twilio Verify phone codes, never board or staff); uploads checked, scanned, private and streamed after an authorization check; never card or bank numbers; treat all input as hostile; third-party service keys are entered in the browser only on Keys and connections (D93: sysadmin, fresh passkey or authenticator check, tested first, encrypted with the server's `CREDENTIALS_KEK` (web holds only a narrower key, D-KEYS), write-only, audited by name, the board told; who approves key changes (D148, D135, the pin move, email, AI, seal) and server-secret tasks (D136) follows the Approval rules page (D181, `docs/claude/security.md`); Stripe's first keys and live payments on, and the inbox's first connection (D171), one sysadmin).
- **Privacy**: fictional data only; no secrets, tokens or real personal data in the repository, fixtures, logs, error reports or chat; logs and audit carry no personal data; service keys only through Keys and connections (`core/credentials.py`, read with `credentials.get`) or, as a fallback, the guided server scripts; server-only secrets (Django key, database, tunnel, file store, `CREDENTIALS_KEK`) stay in the server's `.env` (D93) and are changed only from Server tasks, where the server agent makes the new value and the browser never sees it (D136; who approves: Approval rules).
- **Setup wizard**: every new setting, optional feature or server set-up script appears in the Community setup wizard (`community/tests/test_setup_wizard_guard.py`).
- **Elevations** (owner 2026-12-08): every new elevated action (second person, notice or wait) registers in the Approval rules registry with a guard test (`docs/claude/security.md`).
- **Tests and suite**: every change includes tests (authorization, ownership transfer, recusal and audit are mandatory targets); a migration for every model change, never editing applied ones; a catalogue entry, `regression/manual.yaml` for person-only checks, new IDs, and updated persona scenarios and `docs/manual` pages.
- **Releases** (D37, D90): every merge to `main` bumps `VERSION` (MINOR features, PATCH fixes) and adds its newest-first `CHANGELOG.md` section; the merged bump is the release (tag `v<VERSION>`), and the VM installs only release tags; the first release in a new week retakes the Help guides' pictures (`run.py guide-pictures`, D-GUIDES). Open pull requests as drafts; mark ready once the ci stage and the changed areas' tests pass; `ci-result` (the whole suite, on Bruce) is the required check.
- Keep this file under 8 KB (a test checks); new reference goes in `docs/claude/<topic>.md`.

## Reference (docs/claude/)

- `scope-and-stack.md`: what is built and decided (milestones, payments, votes), what is out of scope, the stack.
- `architecture.md`: the seven architecture rules in full.
- `authorization.md`: roles, seats and offices, accounts and contacts, owner requests, former owners, scoping, own matters, sysadmin.
- `security.md`: sign-in, MFA, recovery, invitations, notices consent, passwords, uploads, logging, anonymous access; the audit log.
- `governance.md`: ARC workflow and acknowledgements, threads, governing rules, voting and turnout, secret choices, meetings, packets, surveys, reservations, RSVPs.
- `ui-review.md`: one-off layout guard, walk layout rules, checklist before screenshots.
- `ui-navigation.md`: addresses, merged pages, sidebar and hubs, My items, phone layout, forms, search, owner help, features, workflows, URL matrix, setup wizard.
- `assistant.md`: the AI help assistant, AI usage and limits, Community guide.
- `finance.md`: ledger and accounts, payments and autopay, disbursements, books and close, statements and tax, finance options, special assessments, plans, reimbursements, budgets, vendor onboarding, renewals.
- `comms.md`: bounced email, push and texts, paper mail, USPS tracking.
- `inbox.md`: inbox contract.
- `inbox-spec.md`: inbox spec.
- `roadmap.md`: start here: release queue, open decisions, how releases run.
- `operations.md`: management commands, demo data, backups and drills, host security, health and monitoring, register import, access review, server resources.
- `deployment.md`: updates and release tags, server tasks, file storage, production settings, scan queue, image pins, POC VM, deployment targets.
- `development.md`: testing rules, commands, CI gates, the regression suite, releases.

## Never

- Never store or request real owner personal data, real Stripe keys, or production secrets in this environment.
- Never disable authorization, MFA, or audit logging to make a test or demo pass.
- Never edit or delete financial, decision, vote, or audit records in place.
- Never weaken a security setting without explaining the trade-off and getting approval first.
- Never expose Postgres or the object store to the public internet.

# Regression suite

One command runs every check in the repo, gives each one a stable ID, maps them
to the portal's features and produces one report. Run it after a big feature
set, before showing the board something new, or when asked (`/regression` in a
Claude Code session runs the whole thing, reviews included). The independent
walkthrough of every role's menus and pages on a desktop and a phone is a
separate stage with its own report (`/walkthrough`); `/full-check` runs
regression and walkthrough together as one command (see "Walkthrough" below).
CI already runs lint and tests on every ready pull request; this is the full
health check on top.

The suite follows the owner's project standard (`~/.claude/standards/STANDARD.md`
section 3, decision D90): the global skills `/regression`, `/walkthrough` and
`/full-check` (in `~/.claude/skills/`, not in this repository) read
`profile.yaml` and this file, and run the standard commands below. This
project keeps its own, richer stage runners, IDs, catalogue and reports (listed
under `beyond:` in `.github/standard.yaml`); `standard.py` is vendored
unchanged from the standards repository for the briefs, summary, manual log and
run rows.

## Standard commands

```bash
python3 regression/run.py check                  # ci + unit, quiet: before a PR is marked ready (scripts/check.sh)
python3 regression/run.py                        # ci, unit, scenarios, page, manual (not live, not walkthrough)
python3 regression/run.py --with-walkthrough     # every stage and the walkthrough, side by side
python3 regression/run.py --stage unit           # one stage (repeatable)
python3 regression/run.py brief [--full]         # reviewer briefs -> out/briefs/{bugs,claims,exposure}.md
python3 regression/run.py brief --walkthrough    # -> out/briefs/{desktop,phone}.md
python3 regression/run.py report [--walkthrough] # report.py / walkthrough_report.py (REPORT_TZ, else the community's time zone, else profile.yaml)
python3 regression/run.py log [--walkthrough | --full-check]   # the RUNS.md / WALKTHROUGHS.md row
python3 regression/run.py summary                # <= 40 lines for the owner and for Claude
python3 regression/run.py manual KEY pass|fail --note "..."    # manual-log.yaml, for this VERSION
```

Each stage prints one line (counts) and its failing checks; full output goes to
`out/logs/`. Read the summary, and a log only when a failure needs it.

## When a full check is due (D91, amended 2026-11-28 and 2026-12-01, D159)

Since 2026-12-01: weekly and on major releases; the every-5-releases rule is off (`every_releases: 0`); a security or
accounting change (rule 3) needs a security review on its version instead (`run.py brief`, the three security
reviewers, `run.py log --security-review`), or a full check on it.


A release (`VERSION` without its `v<VERSION>` tag) needs a full check first,
`/full-check` and then `python3 regression/run.py log --full-check`, when any
of these is true; `release_logs.py` (CI-014 in `run.py check`, and
`tests/test_release_logs.py` in the suite) fails and names the rule:

1. **Weekly**: the newest full check (a RUNS.md row marked "full check" whose
   commit also has a WALKTHROUGHS.md row) is more than `full_check.max_age_days`
   (7) older than the release date (its CHANGELOG.md section date, else today).
2. **Every 5 releases**: `full_check.every_releases` (5) or more CHANGELOG.md
   versions, patches included and the one being released counted, after the
   full check's version.
3. **Material security or accounting change**: `git diff --name-only <last
   release tag>..HEAD` has a file matching `full_check.material_paths` in
   `profile.yaml` and none of `full_check.not_material` (templates, static,
   CSS, docs, tests, regression: layout and wording are not material); then the
   full check must be on the version being released. Fixes made after it (its
   own findings) are covered. A clone without tags (the CI test job) skips this
   rule with a note; `run.py check` has them.
4. **Major release**: X.0.0 needs a full check on that version itself.

Otherwise no full check is needed. Weekly maintenance expects a weekly full
check whenever anything changed since the newest one
(`full_check.weekly_when_changed`).

## This project in a /regression, /walkthrough or /full-check run

**The weekly full check's artifact has no unit or page results.** CI's weekly
run on main does those stages the same day (D-FULLCHECK-GREEN). Before the
report is made, read the newest scheduled run of `ci.yml` on main (jobs
`test-shard` and `pages`) and put its commit and every failure in `regression/out/notes.yaml`.
Both jobs must have finished: a run still going is waited for, and a canceled
or missing one, or one on another commit than the artifact's, is named in the
notes as not checked. After logging, add those failing IDs to the new `RUNS.md`
row.

- **Databases and ports** (Postgres with the two roles from
  `docker/postgres/init-roles.sh`; the owner role creates databases): unit
  stage `hoa_reg` (from `REGRESSION_DATABASE_URL`, default
  `postgres://hoa_owner:hoa_owner@localhost:5432/hoa`, plus `_reg`), one test
  database per pytest-xdist worker (`PYTEST_WORKERS`, default cores - 1); page
  stage `hoa_reg_pages` on port 8011 (`REGRESSION_PAGES_DB`,
  `REGRESSION_PAGE_PORT`); walkthrough `hoa_reg_walk` on port 8012
  (`REGRESSION_WALK_DB`, `REGRESSION_WALK_PORT`). Move them when another
  checkout runs at the same time. A `<PREFIX>-RUN` or `setup:` failure means a
  stage broke (Postgres down, a port in use, Node missing): fix the environment
  and re-run that stage with `--stage`.
- **Live**: `LIVE_HOST=<POC hostname from docs/runbook.md> python3
  regression/run.py --stage live`, beside the rest (read-only, quick). If the
  host or the Cloudflare API is not reachable from the session its checks skip;
  say so.
- **Suite up to date first**: read `git log` since the commit of the newest
  `RUNS.md` row (and `docs/milestone-*-summary.md`); every new feature, page,
  workflow, rule or setting gets a `catalogue/<area>.yaml` entry whose `match`
  finds an automatic check (write missing tests: tests only, no product code);
  new pages also go in `core/tests/test_url_matrix.py`; anything only a person
  can check (a real phone, a real mailbox, the VM) goes in `manual.yaml` with
  steps; new security claims go in `claims.yaml`. Commit new IDs in `ids/`.
- **The five reviewers** (fresh, read-only, briefed only by `run.py brief`):
  `bugs`, `claims` (the security audit of every claim in `claims.yaml` and the
  whole codebase on a full audit, with bandit and pip-audit) and `exposure`
  (new code and the deployment surface) for the regression; `desktop` and
  `phone` (model sonnet) for the walkthrough. Their focus for this project is in
  `profile.yaml` (`reviewers:`). Every run includes the security audit (the
  owner's standing instruction, 2026-11-25). Findings go to
  `out/findings/<reviewer>.json` (`python3 regression/standard.py schema
  findings|walkthrough`); `report.py` and `walkthrough_report.py` read them.
  Severity follows `docs/security-review-2026-11.md`.
- **Notes**: `out/notes.yaml` (or `notes.json`) with `summary` (two or three
  plain sentences) and `observations` (coverage gaps, flaky checks, fragile
  passes, manual checks overdue) goes into the report.
- **Reports**: private artifacts, republished every run to the URLs in
  `published.yaml` (regression report, first published with icon `check`;
  walkthrough report, icon `compass`). If `walkthrough.html` is over 8 MB, run
  `walkthrough_report.py --no-thumbs`.
- **Logs**: `run.py log` adds the row to `RUNS.md` / `WALKTHROUGHS.md`
  (`--full-check` writes both, each naming the other report's link). IDs and
  counts only: no finding details, real names, hosts or addresses.
- **Fix nothing in product code** during a run: commit only the suite records
  (catalogue, ids, claims, manual, new tests, RUNS.md, WALKTHROUGHS.md,
  published.yaml) and tell the owner the totals, the failures, the findings by
  severity (claims not held) and the report links. The run itself stays an independent check, but its findings do not wait for the owner: every finding with a clear fix is fixed in the next release, unasked. The owner is asked only when the fix is uncertain, weakens a security setting, changes a legal or governance rule, or merges or removes pages (never a keep-separate item).

```
regression/
  run.py            runs the stages -> out/<stage>.json (and out/logs/); the standard commands
  standard.py       the standard's shared tooling (vendored, never edited here)
  profile.yaml      the project's profile for the global skills (STANDARD.md 3.1)
  claims.yaml       every security and privacy claim, for the claims reviewer
  published.yaml    the report URLs each run republishes to
  manual-log.yaml   manual results per version (run.py manual; created on first use)
  schemas/          the reviewers' JSON schemas (from the standards repository)
  report.py         out/*.json + catalogue + findings -> out/report.html and report.md
  catalogue.py      reads catalogue/*.yaml
  catalogue/*.yaml  every feature and the checks that cover it
  ids/<stage>.yaml  stable check IDs (append-only, committed)
  manual.yaml       checks that need a person (phone, mailbox, the VM)
  pages.js          the browser crawl used by the page stage
  page_settings.py  settings for the page stage's throwaway demo database
  page_setup.py     resets that database and signs in one user per role
  walkthrough.js    the walkthrough stage's browser walk (every role, desktop and phone)
  walkthrough_report.py  out/walkthrough*.json -> out/walkthrough.html
  RUNS.md           one entry per full run (no names, hosts or addresses)
  SIMULATIONS.md    one entry per simulation run (counts only)
  simulation/       the accelerated simulation (D102): sim.py, engine, clock, fakes, scenario, report
  WALKTHROUGHS.md   one entry per walkthrough (same rules)
  tests/            tests of this tooling (part of the unit stage)
  out/              results, logs, report (git-ignored)
```

## Running it

```bash
python3 regression/run.py                                   # ci, unit, scenarios, page, manual
LIVE_HOST=<the POC hostname> python3 regression/run.py --stage live
REPORT_TZ=America/New_York python3 regression/report.py

python3 regression/run.py --stage walkthrough               # the walkthrough alone
python3 regression/run.py --with-walkthrough                # regression + walkthrough in parallel
REPORT_TZ=America/New_York python3 regression/walkthrough_report.py
```

Needs the project venv (`.venv`), Postgres with the two roles from
`docker/postgres/init-roles.sh` (the owner role must be able to create
databases), and Node with Playwright and Chromium for the page stage
(preinstalled in cloud sessions). `--stage NAME` (repeatable) runs some stages.

Stages run side by side in three lanes: ci, unit (one pytest spread over
pytest-xdist workers, cores - 1 or `PYTEST_WORKERS`, each with its own test
database, D160) and page (plus the walkthrough as a fourth lane with `--with-walkthrough`).
Live runs last and only when asked. A run takes about 4-6 minutes on four
cores.

| Stage | Prefix | What runs |
|---|---|---|
| ci | `CI-` | ruff lint and format, bandit, migration check, pip-audit, `check --deploy` with production settings, repo hygiene (no `.env` tracked, CI actions pinned, permissions, no `pull_request_target`) |
| unit | `UNIT-` | the whole pytest suite; one result per test |
| page | `PAGE-` | seeds the fictional demo community into a fresh database, then crawls the portal in Chromium as board, owner, manager, auditor, tenant and former owner: every page type loads, has no console or CSP errors, fits a phone; every board page the owner did not reach refuses the owner |
| live | `LIVE-` | read-only: the POC answers over HTTPS behind Cloudflare Access, plain HTTP does not serve it, DNS is proxied, TLS 1.2+, the tunnel is healthy, an Access application covers the host. Host from `LIVE_HOST`, never the repo; Cloudflare API reads only |
| manual | `MAN-` | `manual.yaml`, listed as "needs a person" |
| walkthrough | `WALK-` | not a default stage (see below): every role's menu and pages on a desktop and a phone, with screenshots and UX checks |
| scenarios | `SCN-` | the persona suite (`scenarios/`, see "Personas and the scenarios stage"): every function as every persona it concerns, outcomes and side effects; then the role x function coverage report |
| simulation | `SIM-` | not a default stage, never in `check` or pull-request CI (see below): about 18 months of community life on a moved clock, invariants every simulated day |

## Walkthrough

An independent walk through every function, as each role sees it, on a desktop
(1280x900) and a phone (390x844, touch, menu opened). It is not part of a plain
`run.py`: run it alone with `--stage walkthrough`, or beside the regression
stages with `--with-walkthrough` (a fourth lane). It seeds its own database
(`hoa_reg_walk`, or `REGRESSION_WALK_DB`) and serves on port 8012, so it never
collides with the page stage (`hoa_reg_pages`, 8011). About 2-3 minutes on four
cores (`WALK_CONCURRENCY`, default 3 roles at a time; `WALK_MAX_PAGES` per role,
default 160).

Roles (`page_setup.py walk-sessions`): owner, household member, view-only
contact, tenant, former owner, board member (seat, no office), officer,
manager, ARC reviewer, auditor, sysadmin. For each role and width it records
the menu (sections, items, badges, hub tiles), then opens every menu and hub
page and every page type reached from them (GET only, no downloads or sign-out,
numbers in the path are one page type as in the page stage).

- `out/walkthrough.json`: the inventory, role -> `desktop|phone` -> `menu` and
  `pages` (final URL, status, `<h1>`, breadcrumbs, headings, buttons, links,
  forms (labels only), height, layout problems, console errors, screenshot).
- `out/walkthrough/<role>/<desktop|phone>/<slug>.png`: full-page screenshots;
  `menu.png` is the whole menu with every group open.
- `out/walkthrough-checks.json`: the `WALK-` results (the stage's results file;
  `walkthrough.json` is taken by the inventory): menu entry or hub tile label =
  the page's `<h1>` (the Dashboard's greeting excepted), no sideways scroll,
  nothing wider than its container or off the screen, phone tap targets at
  least 40x40 px outside running text, no duplicate labels in a role's menu,
  every reachable page opens (HTTP 200, not only a redirect), no console or CSP
  errors.

Layout rules and states (0.110, owner 2026-12-14: "How do we get to a place where these UI
elements don't keep reoccurring"): every page is also checked with the rules learned from the
owner's own reports (`layout_rules.js`: squeezed columns, fields side by side that do not line
up, tinted strips to one edge, program names on screen, a button offered twice, ragged button
rows, labels both above and beside, a heading on the box above, a table column squeezed into a
strip, buttons side by side that touch, a section that opens with no + or arrow; `walk_rules.js tightBelow` now wants 16 px). Each report is a case in
`tests/test_reported_layouts.py` that its rule must catch. Up to `WALK_SAMPLES` (default 3)
records of each page type are opened, the first and others spread over the lists that link to
them, and a further record is checked only when its page shows a shape (parts and states) not
seen yet. Every multi-person flow runs the same rules on every person's page after every step
(`flow layout: <title>`; `WALK_FLOW_LAYOUT=off` turns it off). The checklist before screenshots
reach the owner is `docs/claude/ui-review.md`.

Speed (0.110, owner 2026-12-14: "as fast as possible"): the walk's site runs as several server
processes (`WALK_SERVER_WORKERS`, gunicorn, default cores - 2, at most 12), `WALK_CONCURRENCY`
roles are crawled at once (default cores / 2 + 1, at least 3) with each role's desktop and phone
page opened side by side, and the flows are shared out over `WALK_FLOW_LANES` copies of the demo
database (default cores / 3, at most 6), each with its own server, longest flows first by
`baselines/flow-seconds.json`, while the dark pass of the crawl's pages runs beside them. One
machine with many cores is used fully by one job; more runner programs on the same machine add
nothing to one walk.

After the crawl, the stage runs the multi-person flows and the dark-mode phone
pass (D201, `regression/flows/`): every process that takes more than one person
(ARC request to decision, board vote with a recusal, live board meeting, owner
vote from a meeting, upload retry, home transfer, statements by mail, records
request, resale certificate, reimbursement to a check, vendor onboarding, an
approval-rule two-person step, Inbox reply and assignment, insurance
declarations with a fake AI answer; from 0.98.0 the Act 115 meeting rules,
the base calendar, special assessments in monthly autopay with Pay now, the
lot map on a desktop and a phone, and a records request with no manager
serving, which runs last and grants the manager role back) end to end in
Chromium, each demo
person signing in as themselves in their own browser context; then every page
the crawl and the flows opened, in dark mode at 390 px, checked with axe-core's
color-contrast rule.

- `out/walk-flows.json`: each flow's result, steps (who, what, pass or fail,
  seconds), the failed step and its 1x screenshots (`out/walkthrough/flows/`);
  checks `flow: <title>` (a failure makes the nightly walk red).
- `out/walk-dark.json` (and `dark` in `walk-flows.json`): each page's
  contrast violations; checks `dark phone: <who> <page> color contrast` (a
  warning when there are violations).
- A flow is `flows/<key>.flow.js` (`{ key, title, order, run(t, facts) }`, steps
  with `t.step(who, what, fn)`, people with `t.as(key)`); its scene, if a page
  cannot make it, is `flows/scene_<key>.py` (`setup(scene) -> facts`). Run some:
  `WALK_FLOWS_ONLY=arc,inbox python3 regression/run.py --stage walkthrough`;
  none: `WALK_FLOWS=off`. Some steps run on a phone (`t.as(key, { width:
  'phone' })`): the new flows' owners, the board vote's director and the first
  ARC reviewer.
- Outside services on the walk's server are stand-ins (`fake_services.py`,
  `REGRESSION_FAKE_SERVICES=1`): Gemini, ClamAV and, from 0.98.0, Stripe (a
  made-up `rk_test_` key; every call answered with an error, no connection).
  The board's Online payments and Automatic payments switches stay off in the
  demo, so the crawl is unchanged; only the autopay flow's scene turns them on.
- Baseline (0.98.0, `walk_baseline.py`): `regression/baselines/walk.json` keeps
  the last whole walk's counts and every check that did not pass (IDs and
  names, never details). The stage ends with `baseline: no new failures`, a
  warning listing checks that passed there and not now. After a whole walk on
  a release, `python3 regression/walk_baseline.py save` and commit the file;
  `compare` prints the differences.

`/walkthrough` then has two fresh reviewers (desktop and phone) read the
inventory and screenshots and write findings (merge, rename, move, remove,
flow, mobile, keep separate for legal or role reasons, proposed menus) to
`out/findings/walkthrough-desktop.json` and `walkthrough-phone.json` (the
standard schema; ids `WD-`/`WP-`, groups mapped to this report's: duplicate ->
merge, naming -> rename, placement -> move, dead-end and long-flow -> flow,
layout -> mobile, keep-separate -> keep separate). A run may still merge them
by hand into `out/walkthrough-findings.json` (the older format in
`walkthrough_report.py`, ids `WT-001..`), which then wins. `walkthrough_report.py` renders
`out/walkthrough.html` from all three (only failing pages are embedded, as
small thumbnails; `--no-thumbs` embeds none). A walkthrough fixes nothing in
product code; its clear fixes go in the next release (see "Fix nothing" above).

## Simulation (D102)

An accelerated run of the whole application over months, to prove the
features together (month ends, year ends, sales, elections, collections). Not
part of a plain `run.py` or `run.py check`; run it by hand or with the manual
GitHub workflow `simulation.yml`.

```bash
python3 regression/run.py --stage simulation                 # 18 months, seed 47, Fresh start
python3 regression/run.py --stage simulation --months 3 --seed 7 --fast --keep-going
python3 regression/run.py --stage simulation --months 6 --scenario bank_noise,year_end --fast
.venv/bin/python regression/simulation/sim.py --smoke --db hoa_sim_smoke   # one fast month
python3 regression/run.py report --simulation                # out/simulation.html
python3 regression/run.py log --simulation                   # a row in SIMULATIONS.md
python3 regression/run.py --stage page --from-snapshot regression/out/simulation/month-12.dump
```

- **Database**: its own, `hoa_sim` (`REGRESSION_SIM_DB`, or `sim.py --db`;
  `SIM_DATABASE_BASE` for another server), dropped and created each run; Fresh
  start (default) or Blank (`--dataset blank`: first officer, then the
  register import) seeded on the first simulated day. The run ends at the end
  of last month, so nothing is dated in the future.
- **Clock**: `time-machine` moves Python's clock (`clock.py`); every periodic
  task fires on its cron each simulated day (one that fires more than 8 times a
  day is thinned to 8, `engine.RUNS_PER_DAY`; 6 with `--fast`); deferred jobs are drained from Procrastinate's queue
  after each step (`tasks.py`), and the queue's events (dated by Postgres's
  clock, which cannot be moved) are put on the simulated clock after each
  drain (`tasks.stamp_events`), so job health (`core/job_health.py`) judges
  failed, hung and waiting jobs on simulated time.
- **Scenario** (`scenario/`, seeded per day: the same seed gives the same
  history): `setup.py` (the first day: rules, features, books, the bank,
  budget, reserve plan, vendors, contracts, staff), `money.py` (payments by
  profile, deposits, Stripe, the bank's lines, invoices and checks,
  reimbursements, collections, legal, payment plan, special assessment,
  budget, reserve spending, an injected close problem, tax), `people.py`
  (meetings, elections and board turnover, votes, surveys, ARC with
  neighbours and recusal, violations, requests, reservations, RSVPs, home
  sales, vendor onboarding, insurance claim, capital project, renewals,
  probes). Everything through the services, as the right person.
- **Scenario packs** (`scenario/packs/`, 0.54.0): harder real-life situations
  played on top of the base scenario, each with checks of its own at every
  month end and at the end of the run (`pack.<name>.<check>`; a break stops
  the run like an invariant). Picked with `--scenario` (sim.py and run.py;
  `all` by default, `none`, or names separated by commas; `--smoke` runs
  none unless named). In 18 months each starts in its own month; a shorter
  run moves it earlier to fit, or reports it skipped (`scenario pack: <name>`).
  - `sale_in_collections` (month 7): an owner in collections asks for a resale
    certificate and sells. Checks: the certificate states the balance; the
    seller's account closes on the transfer date and the buyer's starts clean;
    collections stop for the buyer (no letter, case, late fee, interest or cost,
    no letter listed as due); nothing of the seller's on the buyer's pages.
    Probes: a payment plan or a letter from the seller's case after the sale.
  - `contested_election` (month 10): five nominees for two vacancies, one
    withdraws; proxies for that meeting only (one revoked and re-given, one
    for another meeting); certified by a non-candidate; a recount request and
    recount; the elected seated. Checks: secret ballots never readable by name,
    proxies meeting-specific and live, recount = certified count, elected seated.
    Probes: a revoked proxy, another meeting's proxy, a second ballot, a
    candidate certifying.
  - `special_assessment_plans` (month 11): owners' vote naming the assessment,
    levy with resolution, vote and the rule's citation, three installments;
    three homes on payment plans (two people), two kept, one defaulted.
    Checks: levy, billing once per home per installment, plans, no late fee
    while a plan is kept, plans ended as expected.
  - `claim_and_project` (month 12): storm claim, two bids decided at a board
    meeting with the member whose home it touches recused, settlement offer,
    capital project from reserves, invoice approved by two different members,
    reserve-to-checking transfer coded on both sides, insurer's payment,
    project and claim closed. Probes: the recused member recording the votes,
    the same approver twice.
  - `year_end` (the run's first December): next year's budget sent from the
    agenda to an open board meeting and adopted there; December and the
    fiscal year close; the reserve sweep proposal; the owners' finance
    summary for the year; the 1120-H worksheet (and the 60% test).
  - `board_turnover` (month 8): a member seated to the 20th, as vice
    president; their first approval of an invoice; the seat ended the day
    after the term, the office with it; the approval stays valid and a
    serving member completes it. Probes: their own home; approving after the term.
  - `bank_noise` (month 13): a deposit row shown twice and corrected, a bank
    payment returned and a card payment disputed (and lost) just after a payout,
    so Stripe debits the bank (a negative payout), and a Stripe payout short
    at the bank and corrected days later. Checks: each flagged within
    days (the duplicate never matched or rule-coded, the return reversed with
    a board item, the dispute a board item, the daily Stripe reconciliation
    flagging the payout), then the payout matched and every noisy line handled;
    the negative payout matched to the bank's debit and no longer reported missing.
- **Month-end checks for every run** (`invariants.run_monthly`):
  `money.audited` (every ledger entry, deposit, invoice payment, vendor check
  and books entry written since the last month end has an audit event within
  two minutes of it) and `scoping.cross_owner` (three owners a month, a
  different three each time, against another home: its statement, pay,
  automatic-payment, home and ledger pages answer 403/404, the scoped
  querysets give none of its rows, My account shows none of its account
  numbers). Books balancing, home balances equal to the ledger and no
  append-only row changed stay daily invariants.
- **A pack that finds a product bug** leaves its check failing: the
  simulation fixes no product code; the finding goes in the next release.
- **Fakes** (`fakes.py`): Stripe, the bank (SimpleFIN Bridge, at the HTTP level), SMTP2Go (with bounces),
  the malware scanner, the AI reader. No network.
- **Invariants** (`invariants.py`): checked every simulated day and per event;
  a break stops the run (`--keep-going` records and goes on) and names the
  simulated date, the event and the invariant.
- **Output**: `out/simulation.json`, `out/simulation-checks.json` (the
  stage's `SIM-` results: one per invariant, per kind of event, per probe,
  snapshot and year-end package), `out/simulation.html`, snapshots
  `out/simulation/month-06.dump` (and `-media/`), 12, 18.
- **Snapshot crawl** (every run, `run.py crawl_snapshot`): the newest snapshot
  is restored into `hoa_sim_crawl` (`REGRESSION_SIM_CRAWL_DB`) and served on
  port 8013 (`REGRESSION_SIM_CRAWL_PORT`), and the page stage's crawl
  (`pages.js`, the six roles, desktop and phone) runs on it; its checks join
  the stage's as `snapshot crawl month N: ...`. Skipped when the run made no
  snapshot (under six months) or node is missing. The manual workflow runs
  `sim.py` alone; crawl its snapshot with `--stage page --from-snapshot`.
- About 1 to 3 hours for 18 months on four cores (the report shows the time
  a simulated day takes and the slowest tasks and events).

### Adversarial finance attempts (owner, 2026-11-29)

`scenario/adversarial.py` tries fraud and control bypasses on the 20th day of
the run and on the 20th of its last month (the one-month smoke: once), as
every role: owner, board member, treasurer, manager, auditor, sysadmin, former
owner, tenant, and the runtime database role `hoa_app`.

- **Application**: self-approving invoices, disbursements and expense claims;
  both halves of a two-person step (also from two signed-in sessions, or a
  second login); own-home payments, credits, reversals and refunds; the
  manager deciding; editing or deleting append-only records (model, queryset
  and pages); posting into a closed month; tampered staff and checkout forms
  (another home's account or charges, negative or fractional amounts, beyond
  a year ahead); every money address with another home's ids (GET and POST);
  replayed and CSRF-less approvals; Stripe return addresses of another
  person's checkout; dues and late-fee rules without a citation.
- **Database** (`hoa_app`, its own connection, always rolled back, 3 s lock
  timeout): UPDATE, DELETE and TRUNCATE on every append-only table, row locks,
  disabling or dropping triggers, `session_replication_role`, ALTER and DROP,
  CREATE FUNCTION or TABLE, SET ROLE to the owner role, self-grants, server
  files and programs; stored service keys must be ciphertext only.
- **Detection**: allowed but suspicious steps the anomaly checks
  (`ledger/anomalies.py`) must list: a payee change then a payment, a vendor
  set up and approved by one person, round and just-under-the-limit invoices,
  a split bill, a re-typed duplicate number, large and split owner credits,
  a cluster of reversals.

Every attempt runs in its own savepoint inside one that is rolled back, so the
rest of the run never sees it. Each is a check `adversarial: <attempt>`
(`SIM-` IDs): pass when refused (a service error, HTTP 400/403/404/405, or a
page that answered with a message and changed nothing), recorded (an audit
event, ids only) or detected (an anomaly listed); fail, naming the attempt,
when it went through unnoticed; skip when the run has nothing to try it on yet
(a ballot before the first vote). The tooling has no expected-to-fail mark: a
real gap fails the stage (and the smoke test) until it is fixed.

The second set (0.60.0, `scenario/advsim.py`) runs in the same battery: vendor
onboarding and conflict approvals, ghost and look-alike vendors, split expense
claims, journal entries, waivers, refunds (also one made out to the proposer),
payment plans, the double-payment check, the carried collection stage and
write-offs on one's own home, the email-then-reset takeover, forged Board mode,
an ended seat, demo personas, the security level, setup mode, the control
thresholds, and more runtime-role statements (by-id rewrites of every vote,
decision and audit table, upsert, writable CTE, trigger, rule and trigger
function, LOCK TABLE, setval, PUBLIC and default privileges, ownership).
Its checks are `advsim: <attempt>`; the stage adds `adversarial summary`
(attempts by outcome, skipped, gaps) and writes the gaps to
`out/advsim-findings.json`. `tests/test_advsim.py` runs the set on the full demo
community in the test database (`SIM_SMOKE=0` skips it).

## Personas and the scenarios stage (B083)

`regression/scenarios/` is the persona suite (owner, 2026-12-07: "step through every
function and check that every outcome happens, as expected, for every role ...
make sure system activities such as mailings being queued up happen too").

- **Personas** (`personas.py`): one fictional community built through the services, with
  a named person for every role and configuration that changes behavior: president,
  treasurer, secretary, a board member with no office, manager, auditor, sysadmin, ARC
  reviewer, committee chair and member, a member of another committee, sole owner (email
  notices), two joint owners, a mixed sole/joint record on one home, an owner of two
  homes, a co-owner recorded as sole without a login (beside a board member who joined as
  joint owner), a homeowner who signs in with text-message codes (D164; the Verify provider
  faked), an owner on paper mail (with and without a login), on automatic payments, in
  credit, in arrears with a collection case, a buyer and the former owner who sold, a
  tenant, authorized and view-only contacts, a household member without a login, an
  invited login with no second factor, a vendor and nobody signed in. Every login has a
  password and an authenticator app; scenarios sign them in through the real pages
  (`personas.sign_in`), never with MFA or authorization switched off. The world is built
  once per test module and rolled back after it; each test runs in a savepoint.
- **Scenarios** (`test_*.py`): each walks one function as the personas it concerns
  (services and pages) and asserts the outcome, the records written, the refusals (404
  out of scope), and the side effects through the `effects` fixture: emails (the outbox),
  Paper mail letters queued (`effects.letters_for(persona)`), audit events, background
  runs (run at once with the root `background_worker` fixture). Mark each test
  `@pytest.mark.scenario("<function>")`, with the persona as the `who` parameter or
  `persona=`.
- **Matrix** (`matrix.py`): `FUNCTIONS` lists every function with its area, the catalogue
  files it covers and the personas it expects. `python3 -m regression.scenarios.matrix`
  writes `out/scenarios-coverage.md` and `.json`: function x persona, pass, FAIL, skip or
  not covered.
- **Found bugs**: a scenario that exposes a product bug stays failing in a file named
  `test_found_bugs_*.py` (marker `found_bug`), listed in the builder's handback, until the
  product is fixed. Never skipped, never expected-to-fail. A feature written ahead of its merge
  can carry the marker `pending_feature` the same way until it lands.
- **Stage** `scenarios` (`SCN-`, in a plain `run.py`, not in `run.py check`): one pytest
  over the workers on `<REGRESSION_DATABASE_URL>_scn`, then the matrix (check
  `scenarios: every function in the matrix has a scenario`). Check names are
  `scenarios: <file area>::<test>[<persona>]`. In CI the scenarios run inside the test job
  (on the owner's PC, D160) with the rest of the suite, and the job summary shows the
  coverage table.
- **Guard** (`test_catalogue_guard.py`): every `catalogue/*.yaml` file is mapped by a
  function's `catalogue` or listed in `scenarios/catalogue_map.yaml` with a reviewed
  reason (`not_persona`); the `baseline_b083` list of older role-facing files not yet
  walked is frozen and only shrinks.

- **Emails and PDFs to browse** (`PERSONA_OUTPUTS`, off by default, so CI is unchanged): with
  `PERSONA_OUTPUTS=<dir>` set, every scenario saves the emails it sent (subject, recipients as
  `persona:<key>` or the fictional address, the text, the HTML part, every attachment) and every PDF
  a page returned, in `<dir>/<file area>__<test>__<persona>/` with `meta.json`
  (`scenarios/outputs.py`); `python3 -m regression.scenarios.outputs_index <dir>` writes
  `<dir>/index.html`, grouped by area and function, then persona, then scenario, with counts:

  ```bash
  PERSONA_OUTPUTS=regression/out/persona-outputs pytest -n 3 regression/scenarios
  python3 -m regression.scenarios.outputs_index regression/out/persona-outputs
  ```

- **Robustness** (owner, 2026-12-08: "repeatable, robust, no quick and dirty"; details and the
  how-to in `scenarios/README.md`):
  - *Every persona decided*: `matrix.DECISIONS` gives each function's refused personas, why the
    others are not applicable, the `core.policy` permissions it exercises, and any reviewed
    equivalent mutants; the guard fails on a function without one.
  - *Quality bar* (`scenarios/quality.py`, guard `test_scenario_quality.py`): every scenario asserts
    an outcome beyond a status code, and every refusal asserts that nothing changed
    (`effects.nothing_changed()`, a database read or the record's state).
  - *Mutation check*, periodic, with every `/regression` and after adding a function:
    `python3 -m regression.scenarios.mutate` grants each permission to one refused persona and takes
    it from one allowed persona, running only that function's scenarios, then four side-effect
    mutants (no audit, no mail, own-matter refusals off, scoping off) over the whole suite. Report
    `out/mutation-report.md` and `.json`, and a summary line with the score; a survivor is fixed or
    recorded as equivalent with its reason. About 40 minutes on four cores.
  - *Repeatability*: the stage walks the scenarios in a seeded shuffled order (the seed is in the
    check `scenarios: pass in a shuffled order`; `SCENARIO_SHUFFLE=<seed>` repeats it); each scenario
    passes alone and on any number of workers.

### How to add a scenario for a new feature

1. Add a function to `FUNCTIONS` in `scenarios/matrix.py`: a stable key, the area, a
   title, the feature's catalogue file(s) and the personas whose outcome differs (`who`).
2. Need a configuration no persona has (a new role, a new household shape)? Add a persona
   to `PERSONAS` and build it in `personas._build` through the services.
3. Write `scenarios/test_<area>.py` (or add to one): use the `world`, `as_` (signed-in
   client per persona) and `effects` fixtures; parametrize over the personas with `who`;
   assert the page, the records, every refusal and every side effect (email, letter,
   My items, background run, audit).
4. Run `pytest regression/scenarios/test_<area>.py` and `python3 -m
   regression.scenarios.matrix`; the guard passes once the catalogue file is mapped.

## Results and IDs

Each stage writes `out/<stage>.json` (the walkthrough: `out/walkthrough-checks.json`): `{stage, prefix, started, finished, environment,
results: [{id, key, check (= key, kept for older tooling), status: pass|fail|skip|manual, detail, evidence}]}`. A
stage that crashes adds `<PREFIX>-RUN` (fail).

**IDs are stable.** A check's key is its name (`accounts/tests/test_signin.py::test_x`,
`board: /arc/{id}/ loads`); the first run of a new key gives it the next number
in `ids/<stage>.yaml`. Commit that file. Never renumber or reuse an ID; to rename
a check, edit its key there. A key a run no longer produces shows as skipped
until its line is deleted.

## The catalogue

`catalogue/<area>.yaml` lists every feature with regexes over
`<stage>:<check>`:

```yaml
- feature: "Invoice approval: one or two board approvals, never the entrant; payments"
  since: M2
  match: ["^unit:operations/tests/test_invoices"]
```

A feature is **pass** when its checks pass, **fail** when any fails, **not run**
when nothing matched, **uncovered** when it lists no checks. The report also
lists checks that belong to no feature.

**Every feature change** keeps this current: tests for it, a catalogue entry
whose `match` finds them, a `manual.yaml` entry for anything only a person can
check, and the new IDs committed.

## Review findings

A full run (`/regression`) also has three independent reviewers write
`out/findings/bugs.json` (`BUG-`), `out/findings/claims.json` (`SEC-`, plus
`claims`: each entry of `claims.yaml` held or not) and
`out/findings/exposure.json` (`EXP-`), and the run writes `out/notes.yaml`
(`{summary, observations}`). Runs before the standard (D90) wrote
`out/findings-bugs.json` and `out/findings-security.json` (`R2-` merged into
bugs); `report.py` still reads those. The run fixes nothing in product code:
findings go to the report and are fixed afterwards.

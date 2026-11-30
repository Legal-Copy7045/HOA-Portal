# Development: tests, commands, CI and releases

Moved from CLAUDE.md when it was cut to its essentials (D90): the same rules and reference, unchanged, read when a task touches this area. A rule here binds exactly as one in CLAUDE.md, which stays the source of truth (if a task conflicts with either, stop and ask).

## Testing and quality

- Full regression (`/regression`, `regression/README.md`): every few features or when the owner asks. Every run includes a full security audit (claims and whole codebase, plus the new code and the deployment surface). Every feature change keeps it current: tests, a `regression/catalogue/*.yaml` entry whose `match` finds them, `regression/manual.yaml` for anything only a person can check, and new IDs in `regression/ids/` committed. A regression run fixes nothing in product code; findings go to the report.

- Every change includes tests. Authorization, ownership-transfer, recusal, and audit behaviors are mandatory test targets.
- CI must pass: ruff, tests, bandit, pip-audit.
- Prefer small, reviewable commits with clear messages. Do not commit generated secrets.
- Add a migration for every model change; never edit applied migrations.

- Agreed work not yet scheduled: `docs/backlog.md` (add to it when a review or the owner agrees something for later; remove a line when it ships).

## Commands

(Fill in as they are created; keep this section accurate.)

- First time: `cp .env.example .env`
- Run locally: `docker compose up` (site http://localhost:8000, mail http://localhost:8025)
- Every check before a pull request is marked ready (the owner's standard, D90): `python3 regression/run.py check` (ci and unit stages, quiet; `scripts/check.sh` runs it; it used to run the checks itself, stopping at the first failure)
- CI security gates (D57), each its own job in `ci.yml` beside the familiar `test` line, all needed by `ci-result` (D90): gitleaks through the standard's reusable `gitleaks.yml` (it was `secrets.yml`; `.gitleaks.toml` allows only marked throwaway values and exact fixtures), the privacy guard (`.github/scripts/privacy_guard.py`, the private terms on push to main), `image-scan` (Trivy, fails on fixable HIGH/CRITICAL in the portal image; compose images report only), `codeql.yml` (weekly, reusable; actions, Python, JavaScript), `pages` (the regression page crawl). Actions and reusable workflows pinned by commit with a `# vX` comment
- Economical CI (D86, Actions minutes are limited; kept by the standard, D90): pull requests only for tests (never on drafts; open as a draft, mark ready once `python3 regression/run.py check` passes), no re-test on merge to main (a push to main runs only the private-terms check and, when `VERSION` has no tag, the release), a full weekly run on main (Sundays 03:17 UTC) and `workflow_dispatch`; `changes` (`.github/changes.yaml`) decides per pull request whether the tests, `image-scan` (the one image build), `pages` and the dependency audit run; two test shards; CodeQL weekly only; Dependabot weekly on Sunday, grouped minor/patch, merging itself when `ci-result` passes. `ci-result` is the only required check. Batch features into few releases, one pull request each, pushed once (`core/tests/test_image_pins.py::test_ci_is_economical`)
- Full regression (stages, stable IDs, report): `python3 regression/run.py` then `python3 regression/run.py report` (runs `python3 regression/report.py`; the global `/regression` skill does the whole run, `regression/profile.yaml`)
- Walkthrough: /walkthrough; regression and walkthrough together: /full-check (`python3 regression/run.py --stage walkthrough` or `--with-walkthrough`, report `regression/walkthrough_report.py`)
- Tests (needs Postgres with the two roles from `docker/postgres/init-roles.sh`): `pytest` (CI runs two shards in parallel with `pytest --shard K/2`, conftest.py; a summary job keeps the single `test` check; locally use four with separate databases)
- Lint: `ruff check . && ruff format --check .`
- Security: `bandit -q -c pyproject.toml -r .` and `pip-audit --strict -r requirements/base.txt -r requirements/dev.txt`
- Update dependencies: edit `requirements/*.in`, then `pip-compile --generate-hashes --allow-unsafe --strip-extras -o requirements/base.txt requirements/base.in` (and the same for dev)
- Releases (D37, D90): `VERSION` holds MAJOR.MINOR.PATCH (`settings.APP_RELEASE`; `APP_VERSION` stays the commit, shown as the build); every merge to `main` bumps it (MINOR for features or changes people notice, PATCH for fixes only; 1.0.0 is the go-live with real owners) and adds a `CHANGELOG.md` entry, newest first (a test checks both; `.github/scripts/check_versions.py` in CI); the merged bump is the release: CI tags `v<VERSION>` and creates the GitHub Release from that section, and nothing deploys from an unreleased commit; System status shows the release and the newer code's number
- Release notes are read by owners' sysadmins before they install (D141): write each `CHANGELOG.md` section for people, not commits. A line that needs something done by a person starts with `Action needed:` (optionally after the bullet mark, e.g. `- Action needed: run the new server task Re-apply host security after installing`; indent continuation lines), and the update review page shows it in a highlighted box above the notes. Use it only for a real step (a server task, a key to enter, a setting to choose, a one-time change of habit), before or after installing; say which in the line. The Release's text and the review page come from the same section
- A full check before a release when one is due (D91, amended by the owner 2026-11-28; `regression/release_logs.py`, run by `python3 regression/run.py check` as CI-014 and by `regression/tests/test_release_logs.py` in the suite). A full check is `/full-check` logged with `python3 regression/run.py log --full-check`: the newest `regression/RUNS.md` row whose Audit says "full check" and whose commit has a `regression/WALKTHROUGHS.md` row. It only runs on a release (`VERSION` without its `v<VERSION>` tag; with no tags at all, as in a fresh clone, every checkout counts) and fails when any rule is due: (1) weekly: the full check is more than 7 days older than the release date (the `CHANGELOG.md` section date, else today); (2) every 5 releases: 5 or more `CHANGELOG.md` versions, patches included and the one being released counted, after the full check's version; (3) material change: `git diff --name-only <last release tag>..HEAD` has a file matching `full_check.material_paths` in `regression/profile.yaml` (policy, conflicts, scoping, credentials, fresh MFA, Keys and connections, accounts, payments and ledger code, ballots and sealing, reimbursements and payouts, audit, `infra/poc/*.sh`, compose files, those apps' migrations) and none of `full_check.not_material` (templates, static, CSS, docs, tests, regression: layout and wording are not material), and then the full check must be on the version being released (fixes made after it are covered); a clone without tags, as in the CI test job, cannot tell and skips this rule with a note, `run.py check` has the history; (4) a major release (X.0.0) needs a full check on that version itself. The message says which rule and what to run. Weekly maintenance expects a weekly full check whenever anything changed (`full_check.weekly_when_changed`)

## Accelerated simulation (D102)

- `python3 regression/run.py --stage simulation [--months 18] [--seed 47] [--fast] [--dataset fresh_start|blank] [--keep-going]`: the community's life day by day on a clock moved by time-machine (no product code reads Postgres's clock), its own database (`hoa_sim`, `REGRESSION_SIM_DB`), every periodic task on its cron, every person through the services the pages use, the fakes in `regression/simulation/fakes.py` for Stripe, the bank (SimpleFIN Bridge at the HTTP level), SMTP2Go, scanning and AI. Never in a plain run, `run.py check` or pull-request CI; on GitHub only by hand (`.github/workflows/simulation.yml`); pull-request test jobs set `SIM_SMOKE=0` so the smoke test is skipped there (0.48.0). Direct: `.venv/bin/python regression/simulation/sim.py --months 3 --db hoa_sim_x` (`--days N` stops early, `--smoke` is one fast month). Months 1 to 24; the database name must start with `hoa_` and contain `sim` (never `hoa` or the one in `DATABASE_URL`); no network: `netguard.py` refuses any outside lookup or connection and the stage fails on one (D102 review fixes)
- Invariants every simulated day (`regression/simulation/invariants.py`): trial balance and owner journal, balance sheet, home accounts, Stripe against the ledger, funds not negative, append-only rows unchanged (UUID-keyed tables too), automatic month close (an injected bank line must block it until coded), year-end package verified, statement emails (account by account); per event an audit event for every change and no staff step on one's own matter; probes the portal must refuse. A break stops the run and names the simulated date, event and invariant
- Snapshots at months 6, 12, 18 in `regression/out/simulation/` (`pg_dump` and the stored files); `run.py --stage page --from-snapshot <dump>` (or walkthrough) crawls one. Report `run.py report --simulation` (`regression/out/simulation.html`), log `run.py log --simulation` (`regression/SIMULATIONS.md`). A new feature with a schedule, a money path or a workflow adds its events to `regression/simulation/scenario/` and, where it has one, its invariant
- Board effort (D133, `regression/effort.yaml`, `regression/effort.js`): the walkthrough stage also does a normal month of board tasks by clicking from the dashboard (approve an invoice, decide an ARC request as the committee member, approve two items in Decisions waiting for you with the fresh authenticator code, the month's close check, send the budget for approval, reply to an owner request), on desktop and phone, counting clicks, page loads and seconds against the targets in `effort.yaml` (change targets there). Checks `board effort: <task> (<width>) is done within its target` are informational: over target says so in the detail and fails only when the task cannot be finished or a figure is more than 50% over (`over_limit`). The walkthrough report has a "Board effort" table. It changes demo data, so it runs after the crawl.

## Builder gate and release flow (D143)

Owner, 2026-11-29: fewer failures, releases that land when estimated.

- **The gate.** Every branch passes `python3 regression/run.py gate [its own test paths]` before it is
  handed back: ruff, migrations check, a secrets scan of the commits not yet on `main` (gitleaks with
  `main`'s `.gitleaks.toml` when installed, else a built-in key-shape scan), and the cross-cutting tests
  in `regression/gate.py` (`GATE_TESTS`: URL matrix, role map, status tones, no scripts on pages,
  append-only coverage, the demo-mode walk, navigation, image pins, CLAUDE.md, setup wizard guard,
  permission matrix, ID files, standard contract), run as a non-root user when run as root, as CI does.
- **Briefs.** The coordinator gives each builder its base commit (the current integration head), its
  decision number and its migration slot. Builders do not issue `regression/ids/` numbers by hand for
  clashing ranges; IDs are reconciled once, when the branch merges.
- **Merge as you go.** A finished, gated branch merges into the next release's integration branch at
  once; a release takes three or four features at most. At freeze: version, changelog, then
  `run.py check` locally while a `workflow_dispatch` CI run starts on the same commit; the pull request
  is marked ready when both pass, so only CI-only surprises remain and they surface early.
- **Push, then mark ready.** Wait about a minute after the last push before marking the pull request
  ready: both at once start two CI runs and the second cancels the first (0.50.0). A run started by
  hand (`workflow_dispatch`) scans the whole history for secrets; judge its other jobs, and rely on
  the pull request's own run for the secrets result.
- **One machine, bounded.** At most two builders and one integration run tests at a time; each uses
  its own database names, set inline (never a shared env script); run `run.py` with the project's
  virtualenv Python.
- **Simulations are off the release path** (owner, 2026-11-29). The accelerated simulation (D102), its
  smoke test and the adversarial finance simulation never gate a release: not in pull-request CI, not in
  `run.py check` or the gate (`SIM_SMOKE=0` unless set), and not in a `workflow_dispatch` run unless its
  `simulation` input is ticked. They run in the weekly CI, the simulation workflow and the full check
  after a release; what they find goes in the next release like any other finding.
- **Estimates.** A range when work starts; updated at freeze, at CI start and on a failure, not between.
- Project standard pin (D90): `.github/standard.yaml` names standard 1.5.3 and every call of a reusable workflow in `.github/workflows/` is pinned to its commit with a `# v1.5.3` comment (`core/tests/test_image_pins.py::test_every_reusable_workflow_is_pinned_to_the_standard_release`); 1.4.0 to 1.5.3 changed no regression kit file (`regression/standard.py` and `profile.yaml` unchanged); 1.5.3's gitleaks refuses `[[allowlists]]`, and `.gitleaks.toml` keeps the one `[allowlist]` table; the GitHub settings (the `main` ruleset requiring `ci-result`, squash-only merging, environments, CodeQL default setup off) are the owner's `tools/apply-repo-settings.sh` in the standards repository (1.5.0)

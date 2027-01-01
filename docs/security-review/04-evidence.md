# Evidence index

Where each piece of evidence lives and how to make it fresh. Reports are
private to the association (claude.ai artifacts, GitHub's Security tab and
Actions runs); the technical contact exports what the tester needs. No
report holds real names, hosts or addresses.

Before the test window, the sysadmin runs a full check on the release under
test (step 1) and gives the tester the items marked "give".

| # | Evidence | Where it lives | How to regenerate | Give |
|---|---|---|---|---|
| 1 | Latest full check (regression and walkthrough reports, findings, claims results) | `regression/RUNS.md` and `regression/WALKTHROUGHS.md` (one row per run, with the report links); the report links are in `regression/published.yaml`; local copies in `regression/out/report.html` and `regression/out/report.md` (ignored by git) | `/full-check` in a Claude Code session, or by hand: `python3 regression/run.py --with-walkthrough`, then `python3 regression/run.py brief --full`, the three reviewers, `python3 regression/run.py report`, `python3 regression/run.py log --full-check` (`regression/README.md`) | Yes: the report's findings and claims sections |
| 2 | Security claims and whether each held | `regression/claims.yaml` (CLM-001 onward, each with the files that keep it); the run's results in `regression/out/findings/claims.json` and the report's "Claims" section; the RUNS.md row says how many held | Part of every regression (`/regression`; a full audit with `/regression full`) | Yes |
| 3 | bandit (Python static security checks) | CI job `checks` on every ready pull request and weekly; locally `regression/out/logs/ci-bandit.log` | `bandit -q -c pyproject.toml -r .` (also in `python3 regression/run.py check`) | Summary |
| 4 | pip-audit (known-vulnerable dependencies) | CI job `audit` (when requirements change, and weekly); locally `regression/out/logs/ci-pip-audit.log` | `pip-audit --strict -r requirements/base.txt -r requirements/dev.txt` | Summary |
| 5 | CodeQL | GitHub -> the repository -> Security -> Code scanning; workflow `.github/workflows/codeql.yml` (Sundays and on demand) | Actions -> CodeQL -> Run workflow (only while the repository is public: the job skips a private one) | Summary of open alerts |
| 6 | Image scan (Trivy) of the portal image and the pinned infrastructure images | CI job `image-scan` in `.github/workflows/ci.yml`: the run's job summary (portal image fails CI on fixable HIGH or CRITICAL; infrastructure images report only) | Actions -> CI -> Run workflow (the weekly run scans everything); locally `trivy image --severity HIGH,CRITICAL --ignore-unfixed oak-creek-portal:local` after `docker compose build` | Yes: the latest weekly summary |
| 7 | gitleaks (secrets in the history) | CI job `checks`, step gitleaks: the pull request's commits on every PR, the whole history weekly; allowances in `.gitleaks.toml`; plus the privacy guard `.github/scripts/privacy_guard.py` | Actions -> CI -> Run workflow; locally `gitleaks git --config .gitleaks.toml` | Summary |
| 8 | Cross-owner URL matrix (every named URL as owner A against owner B's ids; every URL classified public or not) | `core/tests/test_url_matrix.py`; run in the regression's unit stage (`regression/out/logs/unit.log`) | `pytest core/tests/test_url_matrix.py` | Yes: the file, as the tester's starting map of every URL |
| 9 | Append-only and runtime-role tests | `core/tests/test_append_only_coverage.py` (every append-only table has its triggers), `core/tests/test_app_role_operations.py` (the runtime role cannot UPDATE, DELETE or TRUNCATE them), `core/tests/test_db_roles.py`, `core/tests/test_no_row_locks_on_append_only.py` | `pytest core/tests/test_append_only_coverage.py core/tests/test_app_role_operations.py core/tests/test_db_roles.py` (needs Postgres with the two roles from `docker/postgres/init-roles.sh`) | Summary |
| 10 | Adversarial finance simulation (about 110 fraud and control-bypass attempts as every role and as the runtime database role; each must be refused, recorded or detected) | `regression/simulation/scenario/adversarial.py`; results as `adversarial: <attempt>` checks (SIM- IDs) in `regression/out/simulation.html`; one row per run in `regression/SIMULATIONS.md`; the weekly CI smoke and the `simulation` workflow upload `simulation-report` (kept 3 days) | `python3 regression/run.py --stage simulation --months 18 --seed 47`, then `python3 regression/run.py report --simulation` and `python3 regression/run.py log --simulation`; or Actions -> simulation -> Run workflow | Yes: the attempt list and results |
| 11 | Production settings refuse unsafe values | `core/settings/production.py`; `manage.py check --deploy` with dummy production settings (`regression/out/logs/ci-check-deploy.log`) | `python3 regression/run.py check` | Summary |
| 12 | Image and action pins | `core/tests/test_image_pins.py`; `.github/dependabot.yml` | `pytest core/tests/test_image_pins.py` | No |
| 13 | Earlier reviews and their fixes | `docs/security-review-2026-11.md` (internal review, external code review of 2026-11-26, later findings) and the decisions it cites in `docs/decisions.md` | n/a | Yes |
| 14 | Manual checks only a person can make (passkeys on real devices, emails, the live tunnel) | `regression/manual.yaml` and the version's manual log | `python3 regression/run.py manual KEY pass\|fail --note "..."` | On request |
| 15 | Live edge checks (HTTPS only, Access in front, TLS 1.2+, tunnel healthy) | The regression's live stage (`regression/tests/test_live_checks.py`) | `LIVE_HOST=portal-test.example.org python3 regression/run.py --stage live` (the real host name comes from the runbook, never the repository) | Summary |

## What the tester should not need

- Server secrets, the recovery kit, backups or `.env`: never handed over.
  The architecture is documented instead (file 02); a finding that needs them
  is described as a scenario.
- Real production data: there is none on the test server.

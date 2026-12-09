# Handback: nightly walkthrough on Bruce (0.88.0, branch claude/b088-nightly-walk)

Base: origin/claude/integ-0870 (48faad4). No VERSION, CHANGELOG, regression/ids, manual.yaml or RUNS.md edits.

## What was built
- `.github/workflows/nightly-walkthrough.yml`: 07:31 UTC daily (2:31 AM ET) on main, plus `workflow_dispatch`
  (`ref` branch name, default main; `runner` pc|github; `force`). One job, `contents: read`, 180 min,
  concurrency `nightly-walkthrough` (no overlap). Guard: this repository only, and `LOCAL_RUNNER != 'off'`
  unless runner github. Runs on `["self-hosted","hoa-local"]`, or `ubuntu-24.04` with runner github.
  The ref is validated as a plain branch name (no `refs/`, no `pull/`) before checkout; a non-main branch
  that changes the `pins` group is refused on the PC before anything is installed (EXP-001) - rerun with
  runner github. Actions reuse the repo's existing pins (checkout v7.0.1, setup-python v7.1.0,
  upload-artifact v7.0.2). Never on pull requests or pushes; not in ci-result.
- Skip when walked: `.github/scripts/nightly_walk.py due` - a marker per commit in
  `<runner work>/_hoa_nightly_walk/<repo>/<sha>`, written only after a successful upload (`mark`).
- Database: `test_database.sh` (in-memory Postgres) on port 55435 (CI 55432, sim 55433, mutation 55434);
  new `REGRESSION_PG_PORT` in `run.py`'s `_demo_site` (default 5432, unchanged behavior elsewhere).
- Walk: `python regression/run.py --stage walkthrough` (continue-on-error; failing checks are the report's job).
  Layout-check hook: every per-page check named `<role> <width>: <page> <check>` (the walkthrough.js convention)
  attaches to its page automatically, so b088-polish's new checks (round radios, chips nowrap, aligned
  action rows, event titles, phone overflow) appear with no change once merged.
- `walkthrough.js`: `readMenu` now also records `name` (the persona's display name from the sidebar).
- `regression/nightly_report.py`: builds `report.html` (header: date ET/UTC, commit, ref, version, time
  taken, counts; summary: errored pages, failing checks; index by role; per page: URL path, title, role and
  persona, desktop+phone screenshots side by side, click to enlarge, checks failures first, passes folded),
  `walkthrough.json` (schema `nightly-walkthrough/1`: roles -> pages {url, requested, title, status,
  screenshots, checks}) and `shots/` (JPEG q72, re-encoded so no metadata). URLs: path only, token-like
  parts -> `{token}`, risky query keys dropped; the demo server address is scrubbed from check details.
  Drops run.py's "not produced by this run" placeholders (11,697 of them in a short walk).
- Artifact check `nightly_walk.py artifact DIR`: removes sign-in files; fails on any file other than
  report.html, walkthrough.json and shots/*.jpg|png, links, bad image magic, image metadata, credential
  lines, PRIVACY_DENYLIST terms, local addresses or session cookies. Upload `walkthrough-<date>-<shortsha>`,
  retention 7 days. Clean-up step (always) removes sign-in files from regression/out and the container.
- Job colour: green when the walk ran and the artifact uploaded, even with failing checks (the owner reads
  them); red when the walk could not run (no inventory) or the artifact was refused.
- Docs: `docs/manual/sysadmin-setup.md` "Nightly walkthrough on your PC"; `docs/claude/development.md`
  rule (does not replace the weekly full check, D165). Catalogue: `regression/catalogue/nightly_walkthrough_088.yaml`.
- Tests: `regression/tests/test_nightly_walkthrough.py` (25: workflow shape, decision, pins with/without
  PyYAML, report builder on fictional pages, URL cleaning, sanitizer).

## Local run
Short walk (`WALK_MAX_PAGES=12`): 12.1 min in this container, 11 roles, 167 pages, 334 screenshots,
1,777 passed, 34 failed; report built in 8 s, artifact 48 MB, 0 problems. A full walk will be larger
(roughly 3-5x the pages). Screenshots of the report: `HANDBACK_nightly_walk_088/report-top.png`,
`report-page-entry.png`.

## For the owner / integrator
- (Superseded by update 2: nothing is installed on Bruce; the job runs in the Playwright image.)
- Changes `.github/workflows` and `.github/scripts`: this PR's tests run on GitHub's runners (EXP-001).
- IDs and manual checks proposed in `HANDBACK_nightly_walk_088_ids.yaml` (UNIT-NEW-nightly-1, MAN-860..865).

## Update 2 (owner's decisions, 2026-12-09) on top of f530ba8
- Runner: `runs-on [self-hosted, hoa-walk]` (a second runner; CI's hoa-local untouched), or `ubuntu-24.04`
  with dispatch runner github. LOCAL_RUNNER no longer gates this job.
- Schedule gate: the job runs on `schedule` only when `vars.NIGHTLY_WALK == 'on'`; workflow_dispatch always.
- Container: the whole job runs in `mcr.microsoft.com/playwright:v1.63.0-noble@sha256:eff16c30e6f3f4af0a03fa4b706120d5e9b0891c344a27d64559aff5900a4a27`.
  Digest verified here: it is the sha256 of the multi-arch OCI index (amd64 + arm64) served by mcr.microsoft.com
  for that tag. The version matches ci.yml's PLAYWRIGHT_VERSION (a test keeps them equal). Inside the
  container only: apt git, postgresql-client, python3 (Ubuntu packages, not branch pins); setup-python 3.13;
  `npm install playwright@1.63.0` with PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uses the image's Chromium.
  Nothing installed on Bruce, no sudo; the install-deps step was removed from the manual.
- Postgres: a job service (the docker-compose pin, data on tmpfs), reached as host `postgres` on the job's
  own Docker network. No port is published on the PC at all, which is stricter than a dedicated host port
  (55435 is no longer used). Container names are the runner's own per-job names. New `REGRESSION_PG_HOST`
  in run.py (default localhost).
- Marker for "already walked": `/__w/_hoa_nightly_walk/...` inside the container = the runner's `_work`
  folder on the PC, so it persists between runs.
- Manual: "Nightly walkthrough on your PC" rewritten; new "A second runner for the nightly walkthrough"
  (free -g/nproc, .wslconfig memory, ~/actions-runner-walk with label hoa-walk, svc.sh install/start,
  NIGHTLY_WALK=on, Run workflow once); "CI on your PC" "Only one runner with that label" line now says the
  walk's runner is separate (own label, no port). development.md rule updated.
- Smoke-tested here with Docker: the pinned image pulled by digest; apt tools step OK (node 24.20,
  psql 16.16, git, python3); init-roles.sh against the service as host `postgres` OK; `nightly_walk.py due` OK;
  npm playwright@1.63.0 launches the image's Chromium (153.0.8010.12) with no download. Not run here:
  setup-python inside the container and a full walk in the container (the walk itself ran earlier on the host).
- Tests: 135 pass (nightly, image pins, full-check, mutation, local-runner, CLAUDE.md, standard contract).
- Proposed manual check MAN-866: after installing the hoa-walk runner and setting NIGHTLY_WALK=on, the first
  Run workflow on main goes green on bruce-walk while a CI test job on hoa-local runs at the same time.

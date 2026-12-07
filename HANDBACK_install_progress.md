# Handback: install progress lines (b083)

Branch `claude/b083-install-progress` (from main, no PR).

## What changed
- `infra/poc/lib.sh`: one shared helper `phase_run <short name> <start line> <detail fn|""> <cmd...>`, with `format_elapsed`, `heartbeat_line` and `pending_services_words` (plain words for containers not ready: database set-up, virus scanner (ClamAV), web site...). Start line, "Still working: ... (N min so far); still waiting for ..." every `HEARTBEAT_SECONDS` (default 30), then "Finished: ... (took ...)" or "Stopped: ... (after ...)". It returns the command's own exit status and has no timeout.
- `start-portal.sh`: the image build and `compose up --wait` run through `phase_run`. The `==>` lines, `--wait-timeout 300` and the "Some services are not healthy yet" path are unchanged.
- `install.sh`: Step 4 says what to expect. The final "Checking the portal" loop prints a heartbeat (via `heartbeat_line`) every 30 s naming pending containers. Exit codes, reasons and the CHECK_WAIT limit are unchanged.
- `update-portal.sh` needs no edit: it runs start-portal.sh, so it shows the same lines. Its "Checking that the portal now runs" step (exit 3) is unchanged.
- Added lines contain no secrets, addresses or personal data.
- Tests: `core/tests/test_install_progress.py` (10: heartbeat, phase lines, exit codes, plain-word pending names, scripts use the helper, parse check). Related infra tests pass (194).
- Catalogue: `regression/catalogue/install_progress_b083.yaml` (since 0.80.0, adjust at release).
- Docs: `docs/manual/sysadmin-setup.md` section 2.2 ("What you see while it works").

## Checks
- `regression/run.py --stage ci`: 13 pass, 1 fail. CI-001 ruff E501 (115 > 100) fails the same way on main without my changes, so it is not from this branch.
- shellcheck is not installed in this container; `bash -n` is checked in the tests. Please let CI/Bruce run shellcheck.

## Wanted IDs (for you to add)
- A unit check ID for `core/tests/test_install_progress.py` (a new `regression/ids` entry).
- A manual check: "Watch a first install on a fresh VM": lines appear before and during the database set-up and the ClamAV signature download, a 30-second "Still working" line names the pending containers in words, each phase ends with a "Finished" line, and the install still ends with its normal checks and exit code.

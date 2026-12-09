# Parked: nightly walkthrough on Bruce (owner, 2026-12-08 23:40 ET)

Owner: "if it won't run tonight without me going to the console, let's park this until tomorrow and come back to it. Put it in a separate file and session for me to pick up outside this."

## What the owner asked for
A job on Bruce (the owner's PC, WSL runner) that walks every page of the portal as every role, desktop and phone, and produces a report the owner can read: for each page the role (and persona) looking at it, the page's address, desktop and phone screenshots, and the automated layout check results. The owner reviews it for now; it may be handed to Claude later (so the data is also saved as structured JSON).

## Update (owner 2026-12-08 23:45 ET)
"Build it, I just can't execute it until I get to Bruce." The builder finishes it with the recommended choices: Microsoft's pinned Playwright Docker image; a second runner labelled `hoa-walk`; its own database port; the nightly schedule switched on by the repository variable NIGHTLY_WALK=on only after the owner installs the runner. It ships with 0.88.0. Only the owner's PC steps remain parked (sysadmin manual: "A second runner for the nightly walkthrough").

## State
- Builder session_017GZi7r3rWNoorgzroaiN1s, branch `claude/b088-nightly-walk` (from the 0.87.0 integration branch): stopped at a clean point; see HANDBACK_nightly_walk_088.md on that branch for what is done.
- Not part of 0.88.0 unless the owner says so.

## Decisions waiting for the owner
1. Browser: run the walkthrough inside Microsoft's pinned Playwright Docker image (recommended: nothing installed on Bruce, no sudo, updated by pin bumps), or install Playwright and Chromium once inside the `hoa-runner` WSL distribution (one sudo command; then kept up to date by hand).
2. A second self-hosted runner on Bruce, only for this job, so CI never waits behind it: same `hoa-runner` distribution, its own folder (e.g. `~/actions-runner-walk`), its own service, its own label (e.g. `hoa-walk`). The walkthrough's database gets its own port (not CI's 127.0.0.1:55432). The sysadmin manual's "CI on your PC" section must then drop "only one runner".
3. Schedule: nightly 2:31 AM ET on main, plus on demand (Actions, Run workflow, pick a branch) before a release's PR. Report kept 7 days as a GitHub artifact.

## Owner steps when picking this up (about 10 minutes, at the PC)
1. In the `hoa-runner` WSL distribution: `free -g` and `nproc`; if memory is tight, raise `memory=` in `%UserProfile%\.wslconfig`, then `wsl --shutdown` and start it again.
2. GitHub: Settings, Actions, Runners, New self-hosted runner (Linux x64). In `hoa-runner`, make a new folder (e.g. `~/actions-runner-walk`), follow GitHub's download and `config.sh` steps with a new runner name and the extra label `hoa-walk`, then install it as a service (`sudo ./svc.sh install && sudo ./svc.sh start`).
3. Tell the session below it's done; it finishes the workflow, runs it once on demand, and sends the report.

## The session to pick up
A separate session was created for this ("Parked: nightly walkthrough on Bruce"); it waits for the owner and does nothing until then.

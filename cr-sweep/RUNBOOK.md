# CodeRabbit whole-repo sweep: runbook

Prepared 2026-12-19 in the thread "Prepare CodeRabbit's whole-repo review". Scheduled start: Sunday
2026-12-20 2:00 AM ET (07:00 UTC), or sooner when Steve says go.

## One-command start

```
python3 -I /mnt/project-files/coderabbit-review/sweep.py start --repo /home/user/HOA-Portal
```

It fixes the snapshot (latest `origin/main`), opens the first review-only draft PR, asks CodeRabbit, and
steps for up to 8 minutes. After that, whoever drives it repeats:

```
python3 -I /mnt/project-files/coderabbit-review/sweep.py tick
```

at the `next_tick_utc` printed on its last line (a Claude session: `send_later` at that time). Every
line is JSON; any `alerts` (Critical, or Major that reads as security) go to the coordinator at once.
On a machine that stays up, `sweep.py run` loops by itself until done.

Other commands: `plan`, `dry-run`, `status`, `hold 30` (release thread about to ask CodeRabbit),
`pause` / `resume`, `report`, `issue <area> <F00N> [--security]`, `cleanup`.

## How it works

- 26 areas, most important first: sign-in and security, payments + autopay, ledger (2), pages without
  sign-in + every urls.py, who-sees-what scoping, governance and voting, mail and notices (2), uploads
  and PDFs, server scripts / Docker / CI (2), operations, community + AI (2), rest of core (2),
  templates and browser scripts (8), leftovers. Each 90 files or fewer (CodeRabbit skips over 100).
  Tests, migrations, docs, regression tooling and images are left out.
- Each area is one DRAFT PR from `claude/cr-sweep-head` into `claude/cr-sweep-base`: the base is the
  snapshot without the area's files, the head puts them back, so CodeRabbit sees only that area as new.
  Both branches only move forward (no force-push), one PR open at a time, closed (never merged) as soon
  as its findings are collected (no closing comment). Quiet: no assignee, no review request, only
  the "@coderabbitai review" ask; both sweep branches carry a quieter .coderabbit.yaml (no fortune,
  labels, suggested reviewers, related issues/PRs, effort, file summary, chat auto-reply), which CodeRabbit
  reads from the PR head, so release PRs keep main's config. Drafts run no CI (ci.yml), so nothing reaches Bruce; each PR costs
  about two seconds-long GitHub jobs (the draft ci-result and its re-run).
- Rate limits: a "Review rate limited" check run or a CodeRabbit rate-limit comment -> wait the time it
  names (+90 s), else 30/45/60 min, then ask again. No CodeRabbit check run 15 min after asking ->
  ask again after 20/40/60 min. A review still running after 75 min -> ask again. 8 asks without a
  review -> area marked failed, sweep moves on. "Skipped" for size -> area split in two.
- Release PRs go first: before each ask it checks every other open PR; if CodeRabbit is reviewing one,
  or one asked it within 25 min without a finished run, the sweep waits 5 min and checks again.
- Every step is logged in `RUNLOG.md` (start, finish, minutes, findings, each rate-limit wait).
  `report.md` has the area table, "How CodeRabbit rate-limited us" and every finding with its link.
  Raw findings per area: `findings/<area>.json`.

## Findings handling (the driving session)

1. After each area: read its findings. Genuine issue -> `sweep.py issue <area> <F00N>` (adds
   `--security` where relevant; labels catch-up, dedupes by marker). Check open issues first for the
   same problem. Wrong or style-only -> leave it in the report only.
2. Critical/High, or a plausible outsider exploit (owner data or money) -> message the coordinator at
   once (pre-production rule). Everything else waits for the catch-up builder.
3. At the end: `sweep.py cleanup` (closes any open sweep PR) and post `report.md`. Branch deletion is
   refused from the cloud: Steve runs the printed `git push origin --delete ...` on his PC.

## Never

Never mark a sweep PR ready, never merge it, never tick CodeRabbit's Autofix, never push to the sweep
branches while a sweep PR is open.

## Weekly incremental sweep (owner 2026-12-21: on Win11-VM or another small VM, no Claude needed)

- `sweep.py weekly`: reviews only files changed (added/modified/renamed) since the last sweep's snapshot,
  in the same areas (90 files max), with the same rate-limit waits and release-PR yielding. After each area
  it files ONE GitHub issue (labels catch-up, + security when a finding reads as security) listing every
  Critical/Major as a checkbox, deduped by `cr-sweep:<snapshot>:<area>`. The last swept commit is the
  `snapshot` in state.json (`seed SHA` sets it on a new host); older sweeps are kept in history/<commit>/.
- Progress, report and findings push to branch `claude/cr-sweep-state` after each step (failures logged in
  RUNLOG.md). A LOCK file stops two runners on one host driving the same sweep.
- Tasks (install-weekly.ps1): CR-Sweep-Weekly (Sundays 10 PM) and CR-Sweep-Resume (at logon, carries on an
  unfinished sweep after a restart). Pause: create C:\Projects\cr-sweep\PAUSE.
- Light: 1 CPU, 1 GB. Needs git, Python 3.11+ and gh signed in as Legal-Copy7045 (`gh auth login --web`).
- One-time setup, after the full sweep on Bruce has finished, in PowerShell on the VM:
  ```
  git clone https://github.com/Legal-Copy7045/HOA-Portal C:\Projects\cr-sweep-repo
  cmd /c "git -C C:\Projects\cr-sweep-repo show origin/claude/cr-sweep-state:cr-sweep/install-weekly.ps1 > %TEMP%\install-weekly.ps1"
  powershell -ExecutionPolicy Bypass -File $env:TEMP\install-weekly.ps1
  ```
  Then on Bruce remove the old task: `Unregister-ScheduledTask CR-Sweep -Confirm:$false`.

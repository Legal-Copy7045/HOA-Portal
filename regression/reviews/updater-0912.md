# 0.91.2 security review: the update agent (D206)

Run 2026-12-11 on `3cc52e5d` (0.91.2), the three reviewers (bugs, claims, exposure) briefed by `run.py brief`,
deepest on `git diff v0.91.0..HEAD`. Claims: all 52 held; bandit 0 issues; pip-audit no known vulnerabilities.
No high or medium findings.

| ID | Severity | Finding | Outcome |
|---|---|---|---|
| SEC-001, BUG-003, EXP-002 | low / info | A failed update was cleared whenever nothing was left to install, also while a commit ahead of the release ran (diverged, newer than release); an unsent failure email could be dropped | Fixed: cleared only when HEAD is exactly the release commit and web serves it; an unsent failure email is kept |
| BUG-001 | low | Not cleared on a non-main branch sitting at the release commit | Fixed: the branch no longer matters, only the commit |
| BUG-002 | low | A branch ahead of the newest release was offered the older release as an update | Fixed: "Newer than the release", installing goes back, with the migrations warning |
| BUG-004 | info | System status said "Up to date" beside a failed check; the agent's branch refusal is now unreachable | Fixed: headline says the check did not work; the refusal is kept as a commented guard |
| SEC-002 | info | R2-011 now rests on update-portal.sh (newest v* tag on main, or ALLOW_BRANCH) | Accepted as designed (D206) |
| EXP-001 | low | Install from a non-main branch can finish an earlier `--ref main` deploy newer than the release on offer | Fixed (owner 2026-12-11): from another branch, Install moves a local main that is ahead of the release back to it, so exactly the release shown is installed; the next release then comes as any update does |
| EXP-003 | info | No injection or XSS through check_error or TRACK | No action |

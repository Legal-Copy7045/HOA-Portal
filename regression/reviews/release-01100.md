# Security review: release 0.110.0 (`v0.109.0..claude/project-thread-nale4f`)

Release 0.110.0 (owner 2026-12-14/15): email vs paper mail icons and words (D-MAIL-ICONS), walk layout rules from the owner's reports, flow layout checks, sampled records, the one-off spacing guard, the pull-request walk gate on the owner's PC (D-WALK-GATE) and the faster walk. Three independent read-only reviewers (bugs, claims, exposure) on the release diff from `run.py brief` (full audit: a new minor version). Findings JSON: `regression/out/findings/release-01100-*.json`.

**Counts:** high 0, medium 1 (EXP-001; SEC-001 is the same), low 5, info 1. 52 of 52 claims held. bandit 0 issues, pip-audit clean.

## Fixed in 0.110.0

- **EXP-001 / SEC-001 (medium, part):** the pull-request walk installed Python into the runner's shared tool cache, which the nightly main walk (holding the `privacy` environment's PRIVACY_DENYLIST) uses next. The walk job now installs into a folder of its own (`AGENT_TOOLSDIRECTORY=$RUNNER_TEMP/walk-tools`) removed at the end, with the nightly's full sign-in file cleanup. Test `test_the_pr_walk_keeps_its_tools_and_sign_ins_to_itself`. The remaining question, whether the private terms stay on a runner that also runs branch code, is the owner's (below).
- **EXP-002 (low):** the nightly workflow's header, its `ref` input and development.md now say pull requests from own branches also run on hoa-walk.
- **BUG-001 (low):** a flow planned but never reported fails (`flows: <key> ran`) and the gate stops on it. Test `test_the_gate_stops_when_a_planned_flow_never_reported`.
- **BUG-002 (low):** lane servers and database copies are removed in a `finally`, whatever happened.
- **BUG-003 (low):** the dark pass runs after every flow, on settled data, also when no lane ran.
- **BUG-004 (info):** the flows' server writes `walk-flows-server.log` (the crawl's log is kept); a lane's port must be free.

## Accepted by the owner

- **EXP-001 (rest), SEC-001:** with Docker reachable from a job, branch code on hoa-walk could in theory reach what the nightly run later holds (PRIVACY_DENYLIST). The owner chose "Keep it on Bruce" (2026-12-15): only the owner and his Claude sessions can push branches; the tool-cache part is fixed above.

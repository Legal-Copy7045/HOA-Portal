# Security review: release 0.156.0 (`1669c277..claude/project-thread-w7wh64`)

Release 0.156.0 folds D-CI-HALF: the affected tests run first inside one full run, builders' pull requests sample the page sweeps, the demo rebuild tests wait for a demo change or the weekly run, and a release's fix push reruns only what it needs. It changes workflows and test tools only; no portal code.

The review ran on 2026-12-22: one independent read-only reviewer on the merged change (workflow permissions, untrusted values, the self-hosted runner, whether any path can leave a required test out), beside the two-pass stand-in review; the record is `regression/reviews/stand-in/claude-project-thread-w7wh64.json`.

**Counts (all reviewers, duplicates included):** high 0, medium 5, low 6, info 1. Workflow permissions, pinned actions, shell inputs, the record's path and the weekly, manual and readiness runs were checked and held.

## Fixed in this release

- **SIR-001 / SIR-501 / BUG-001 (medium):** a fix push changing a shared partial, form or sign-in template reran almost nothing (the list named a folder that does not exist). Any template outside an app with its own tests now runs everything.
- **SIR-503 (medium):** a fix push to a core command or regression tool reran only the guards. It now runs everything.
- **SIR-504 (medium):** a sweep case that failed on the last push could be sampled away, turning the pull request green. Last failures are always kept.
- **SIR-002 / SIR-502 / BUG-002 (low):** changes to the sweeps' own templates and views run every case.
- **SIR-506 (low):** a rerun that fell back to the whole suite is recorded and summarized as a full run.

- **SIR-101 (low, round 2 on the fixes):** GitHub runners keep no failure list, so there a pull request samples the same cases on every push.

- **CodeRabbit on PR 453 (3 major, 1 minor), all fixed:** two unit tests broke whenever a pull request left the demo tests out; a demo test that failed last time could be left out; a run in which a module failed to collect could count as a release's full run; skipped tests were counted as passed in the summary line. Also fixed from its architecture notes: a fix taken back after a green rerun now reruns the full run's failures, and a failure list that cannot be saved is removed.

## Not fixed here

- Issue #448: **SIR-505 (low)** slow-test order beside an oversized affected module; **SEC-001 (low)** the full-run record is unauthenticated state on the PC.
- **EXP-001 (info):** release pull requests leave the demo rebuild tests to the weekly run unless demo code changes; accepted by the owner (D-CI-HALF).

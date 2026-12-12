# Security review: release 0.102.0

Release 0.102.0 is one page width everywhere (PR 153: 1440 px pages, 290 px menu, "&" section headings, the `navWraps` walk check). The review ran on 2026-12-12 with three independent read-only reviewers (bugs, claims, exposure) from `run.py brief` (full audit, because 0.102 is a new minor version). It covered the changes since the last logged review, which include 0.101.0's late integration fixes.

**Counts:** high 0, medium 0, low 1, info 1. All 52 claims held. bandit and pip-audit are clean.

## Queued for the next release

- **BUG-001 (low):** ledger migration 0072, which moved the "operating" capital-contribution rule value to "reserve" (D-CAPRES), used a queryset update. As a result:
  - the rule's history shows no change;
  - its last editor and date still name the "operating" choice.

  A new migration or release task should record a history row and set the date. 0072 shipped in 0.101.0, so it is never edited again. Recorded in docs/claude/roadmap.md.

## Accepted (info)

- **EXP-000 (info):** no exposure findings in this range. Nothing new is reachable without signing in, and no changed code lets a user act beyond their role. The template, CSS and JS changes are presentation only.

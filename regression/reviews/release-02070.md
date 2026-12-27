# Security review: release 0.207.0 (`80b235a86...claude/project-thread-u6xv5o`)

The board's pages on a phone and with large text (styles, templates, form ids, the order of the live meeting page, report rows as cards), and the 1099 checklist's lines about Pennsylvania. No migration, permission, address, setting, workflow or dependency changed.

The review ran on 2026-12-26, scoped to this release's own changes. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`.

**Counts:** critical 0, high 0, medium 0, low 2, info 0. The 16 claims the change could touch were checked and held; no file behind the other 37 changed. bandit and pip-audit are clean.

## Fixed in 0.207.0

- **BUG-001 (low):** the address for mailing Pennsylvania's copy of the 1099s was only in a deadline that existing portals already have. The checklist, worked out on every view, now says the copy may be mailed, and the release note names the checklist.
- **BUG-002 (low):** filing by mail was offered without its condition. The texts now say it is for an association that doesn't have to file electronically. No address is given: the department's own papers give different ones.

Two fresh reviewers (design and line by line) read the joined version on 2026-12-27 (UTC): nothing new.

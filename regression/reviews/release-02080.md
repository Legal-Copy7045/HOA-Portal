# Security review: release 0.208.0 (`17805136b...claude/project-thread-8pnlt4`)

The best of the small points that the reviews of 0.189 to 0.204 left (D-SWEEP-LEFT-1227): emails the mail service refused are sent again, event changes told once, stopped announcement emails, words given back after a refusal, and small corrections. No migration, permission, sign-in rule, address or dependency changed.

Three rounds on 2026-12-26 and 2026-12-27, scoped to this release's own changes. Two independent read-only reviewers (design and line by line) read the first two; one read what the second round changed and how the branch fits with 0.205.0 to 0.207.0.

**Counts:** critical 0, high 0, medium 3, low 18, info 1; several were found by both reviewers.

## Fixed in 0.208.0

- **SIR-501 (medium):** any other email about a violation counted as its hearing or decision email, so the second try skipped that owner. Each owner has a job of their own now.
- **SIR-510, SIR-512 (medium):** owners whose email was stopped by a take-down or a correction were recorded and shown as emailed. The run and the page name who was not emailed.
- The 18 low ones: event changes within a day are told at once, once, and tried again; a stopped announcement says what happens when it is put back; each correction of an address is used once; the first-month list judges each seat and role by itself; no typed place reaches the server log.

The third look found nothing, nor did a fourth at the version joined with 0.206.0 and 0.207.0 as released (`e51d0f738`).

## Left

- **SIR-007 (info):** a second violation decision within 36 hours brings no phone notification; its email goes.

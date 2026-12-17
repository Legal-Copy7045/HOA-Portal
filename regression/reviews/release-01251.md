# Security review: release 0.125.1 (`v0.124.0..claude/project-thread-tkmp50`)

Release 0.125.1 (owner 2026-12-17, "run check tonight"): faster record chain sealing, the weekly full check and weekly scan fixes, inbox file downloads audited and sandboxed (2026-12-17 full check SEC-001), the simulation's certificate check. Three independent read-only reviewers (bugs; security claims, the whole codebase, bandit and pip-audit; exposure) on `run.py brief` (a full audit). All 52 claims held; bandit clean; pip-audit found no known vulnerabilities. The idle-table skip was traced: it skips only tables whose last seal, watermark and current highest key agree, so nothing is left unsealed and the chain is unchanged.

**Counts:** high 0, medium 0, low 2, info 5.

## Fixed in 0.125.1

- **BUG-001 (low):** the simulation's certificate check left out the section 5313 surplus credit, so a sold home holding one would be a false mismatch. It now subtracts it.
- **BUG-002 (low):** the simulation's 5 h limit left too little of the 330-minute job for set-up and the upload; now 4 h 40 min.
- **BUG-003 / EXP-001 (info):** an inbox file's stream is closed if the audit write fails.

## Accepted

- **EXP-002 (info):** the full-check artifact is kept 3 days instead of 1 (GitHub starts the Sunday run late); the privacy and file-type guard still checks everything uploaded.
- **EXP-003 (info):** the weekly scan's demo board cookie is masked, belongs to a throwaway site, and the raw ZAP report is never uploaded.

## Queued for the catch-up release

- **SEC-001 (info):** reword CLM-001 to name the public branding pictures (D87, D126, D182), home and the health check.

# Security review: release 0.154.0 (`v0.151.0...claude/project-thread-iq7b6n`)

Release 0.154.0 adds signature pictures (a handwriting style or a drawing), board letters (written, agreed by another board member, signed and mailed) and a public Verify page that checks a signed PDF or its code without signing in. It also corrects the e-signature consent wording to match D168 (no passkey check at signing) under a new consent version.

The review ran on 2026-12-21. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.154 is a new minor version), scoped to the release diff and the paths it calls, with most attention on the new anonymous page. The stand-in logic pass ran beside it; its record is `regression/reviews/stand-in/claude-project-thread-iq7b6n.json`.

**Counts:** high 0, medium 1 (stand-in SIR-501, functional: board-letter PostGrid pieces not tracked; catch-up #427), low 15, info 6. All 52 claims held. bandit and pip-audit are clean.

## Public Verify page

Rate limited per client before the body is read, the upload hashed in memory only, answers genuine or no match, CSRF checked inside the view after the upload handlers are set, behind the e-signature feature gate, listed in the URL matrix's public set. Codes carry about 49 bits and a no-match answer is the same whether or not a code exists.

## Catch-up (pre-production rule: edge cases, not blocking)

- #437 (security): EXP-001 per-address limit without IPv6 /64 grouping and one audit row per anonymous check; SEC-001 CLM-001 wording ("nothing stored"); EXP-002 CSRF and size-limit tests; EXP-003 board-only titles visible to code holders (by design).
- #436: board-letter and signing lows SIR-502..510, BUG-001..005.
- #427: SIR-501 PostGrid pieces for board letters.

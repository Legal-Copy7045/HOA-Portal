# Security review: release 0.179.7 (`30a71c95..claude/project-thread-6ztnve`)

Release 0.179.7: the older Gemini readers wait for a board member to confirm the key's paid plan, after a 14-day warning on a portal already in use.

The review ran on 2026-12-24. Independent read-only reviewers (design, claims and exposure) worked from the briefs, scoped to the change against 0.179.6 with 0.179.0; the whole codebase was audited for 0.179.4 the same day. A line-level logic pass ran beside them. The change had its own two rounds while it was built (`regression/reviews/stand-in/part38-paid.json`). The record is `regression/reviews/stand-in/claude-project-thread-6ztnve.json`.

**Counts:** critical 0, high 0, medium 1, low 4, info 4 in the first round; two more looks at the fixes found 1 medium, 3 low and 1 info more, each point counted once. All 12 claims this change can affect held. bandit is clean on the changed files, and pip-audit reports nothing beyond the recorded exception.

A fourth look, by a fresh reviewer at the release rebuilt on 0.179.6's final version (`d31dfc1e`), found nothing in the product and two points in tests (SIR-701 medium, SIR-702 low), both fixed. There the older readers also took over 0.179's rule that a paper is sent only with the key that was checked.

## Fixed in this release

- **SIR-501 (medium):** reading a scan again while Gemini can't be asked keeps the compared pages and the lines the board checked. Older than this release for a portal without a key. A second look at the first fix (SIR-101, SIR-601, medium) had it also cover a Gemini that is busy, and it leaves nothing for the worker to retry in vain (SIR-102, SIR-602, SIR-603, low).
- **EXP-001 (low):** a Gemini key saved or removed in the portal, or an answer of the board, ends the 14 days, so an older key left in the server's file is never used unconfirmed.
- **SEC-001, SEC-002, SIR-503 (low, info):** the runbook, the manuals and the security rules say when papers are sent.
- **SIR-502 (low):** Add a document says that a PDF statement can't be read before it offers the import.
- **SIR-001 (info):** the simulation's fake key counts as answered.

## Left for the catch-up releases (#612)

- SIR-201 (low) and SEC-003, EXP-002, SIR-202 (info).

## Accepted

- A Gemini key changed or first set in the server's `.env` during the 14 days can't be told from the one before, so it keeps the rest of them (D-AI-PAID-KEY-OLDER).

## Not reviewed

Nothing was sent to the real Gemini service.

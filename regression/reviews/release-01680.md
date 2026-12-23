# Security review: release 0.168.0 (`d574429a..claude/project-thread-gysts5`)

Release 0.168.0 brings review fixes to account recovery, suspension, the board agenda and its minutes, vendor checks and onboarding, the day of a sale, the replacement of the server's key and the Cloudflare set-up tool, and links that open System administration directly.

The review ran on 2026-12-22. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.167.0 as prepared; the codebase before it was audited for that release the same day. The stand-in review's logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-gysts5.json`. Each part of the release also had its own two-pass review when it was built.

**Counts (first round):** critical 0, high 0, medium 2, low 7. bandit is clean; pip-audit reports nothing beyond the recorded exception. The 23 claims the change could affect held; CLM-015 is made complete below.

**Limits:** Cloudflare was simulated; nothing was run against a real zone.

**Later rounds (the fixes, stand-in review, 2026-12-22):** round two found the fixes of SIR-501, SIR-503, SIR-505 and EXP-001 incomplete (1 medium, the rest low) and they were completed; round three found two low gaps, left for the catch-up.

## Fixed in this release

- **EXP-001 (medium; CLM-015):** the chair's executive session notes and loose action items showed in the live minutes to a member recused from one private item when another followed it. They are now withheld whole, as in the draft minutes.
- **SIR-501 (medium):** a page opened before a motion took new figures could still send the old wording, taken for the board's own. It is refused.
- **SIR-503 (low):** an item could be withdrawn while its live vote was open, and closing the vote adopted it.
- **SIR-502 (low):** agreeing a reply took the item's locks in the other order.
- **EXP-003 (low):** the middle owner of a home sold twice in one day saw the first seller's morning.
- **BUG-001, SIR-505 (low):** a Cloudflare rollback puts a name's records back when a write fails, and the plan lists the tunnel rules it removes and keeps those with only a path.
- **SIR-504 (low), in part:** finishing a recovery says that the notice is still being sent while tries are left.

## Left for a catch-up (#512)

- **EXP-002 (low):** the chair of a meeting reads the executive session notes about their own matter, also after it ended; a documented choice, put to the owner.
- **SIR-504 (low), the rest:** the finish link is still emailed for a recovery that can't be finished.
- **SIR-005 (low):** a home sold twice in one day has one recorded moment for that day, so the middle owner misses their own records of it.
- **SIR-521 and SIR-522 (low):** the shared executive notes in the live minutes are told apart by their headings; a chair who edits a heading can show the action items to a recused member, or hide later items from them.

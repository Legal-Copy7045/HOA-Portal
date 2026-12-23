# Security review: release 0.166.0 (`1f187767..claude/project-thread-tddbp0`)

Release 0.166.0 brings the fixes needed before the first monthly charge through the portal: balances held until then, yearly automatic payments, refunds of payments that moved to another account, homes with a sale recorded ahead, and the "present and voting" wording of board votes.

The review ran on 2026-12-22. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.165.0 as prepared; the codebase before it was audited for that release the same day. The stand-in review's logic pass ran beside them, and later rounds covered the fixes; the record is `regression/reviews/stand-in/claude-project-thread-tddbp0.json`. Both parts of the release also had their own two-pass reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 2, low 11, several of them the same finding from two reviewers. bandit is clean; pip-audit reports nothing beyond the recorded exception. Of the 21 claims checked, 19 held; CLM-004 and CLM-015 are fixed in code below.

**Limits:** Anthropic's published address ranges in the Cloudflare plan's new connector rule were not compared with the list on their site. The plan is applied by hand, never by a release. The automatic payment fixes were not tried against the real Stripe.

## Fixed in this release

- **SIR-501 (medium):** reminders, collection notices and mailed letters to current owners still asked for the balance held at go-live.
- **SEC-001 (medium; also BUG-001 and EXP-001):** a home's number in words before "yard" or "foot" still reached the AI.
- **SEC-002, BUG-002 (CLM-004):** an owner on a remembered device who joined the board kept that session for up to 15 minutes.
- **SEC-003 (CLM-015):** an account a payment had only passed through did not count as someone's own matter in its refund.
- **SEC-004:** the refund receipt of a moved payment showed its new readers the payer's total, method and surcharge.
- **SIR-502, SIR-503, SIR-504, SIR-505, BUG-003:** a second try promised for a month a yearly payment holds or for an amount the board must see first, a former owner's to-do that counted days from a held charge, and an email about a yearly payment that could go to someone who no longer pays for the home.

## Second round

Critical 0, high 0, medium 0, low 4, all fixed.

- **SIR-511, SIR-512:** the decline email still promised that second try, and a review the board had declined counted as an approved amount.
- **SIR-513, SIR-001:** the email about a moved payment's refund still carried the payer's card surcharge.
- **SIR-514:** the referral packet for counsel put the held balance in the amount past due.

## Third round

Critical 0, high 0, medium 0, low 1, fixed.

- **SIR-521, SIR-021:** the referral packet did not say so when the whole balance is held.

## Fourth round

Critical 0, high 0, medium 0, low 1, fixed.

- **SIR-541, SIR-041:** the packet's line on a held balance gave the wrong reason when the go-live period covers every charge.

## Fifth round

A closing pass over the fourth round's fix found nothing.

## Sixth round

A pass over the merge with 0.165.0's final version and the last corrections: critical 0, high 0, medium 0, low 1.

- The local test run, not a review, found that the Homes list failed to open when a home had a household member or tenant. Fixed before release.
- **SIR-601 (low):** one of two checks of the "present and voting" citation was left out for size; queued in #508.

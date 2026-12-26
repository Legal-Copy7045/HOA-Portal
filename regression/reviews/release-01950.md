# Review of 0.195.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up parts 42 and 47, on 0.194.0. The parts had their own review rounds before (`stand-in/part-42.json`, `stand-in/part47.json`).

**Counts:** critical 0, high 0, medium 1 (in the last read), low 7 (one in the second read, three in the third). All 53 claims held; for those whose code did not change, by a quick look at the code. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **Two statement lines that cancel out** on the day of a bank balance are unsure like any other, so the bank's next balance settles them (BUG-001).
- **A neighbor's page left open** while the project changed: its answer is refused, with the changed project shown again (EXP-001).
- **Cloudflare's way back** restores the domain's records also when the tunnel was deleted; before, it stopped with an error (EXP-002).

A second read of the fixes found one low point more, settled too: another mistake on the old page no longer makes it pass for the new one (recorded with EXP-001).

**After CodeRabbit's review** (9 points, 8 of them minor): keeping a paper form takes its locks in the same order as confirming one; an answer page from before this release counts as the first round; a held reply to an appeal notice gives its own reason; a project's 30 days for owners count from the day it was approved; a day's bank balance is one figure for the days on both its sides; the root-only lock checks have their own catalogue entry. A fresh read of these fixes found three low points, all settled (SIR-001 to SIR-003). A last read after 0.194.0 was merged in found one medium point, fixed: uploads and changed affected homes take the same lock first as an answer, so two people saving at once never wait for each other (SIR-004). That fix, and the scripts' lock helper going by who really runs it (CI's tests run without root), were read once more: nothing found.

## Left for later (#773)

A paper form signed before the project changed counts for the changed project when it is recorded afterward (the paper half of EXP-001). With it, from CodeRabbit: more than 32 possible totals of one day's unsure lines, the routes' order after Cloudflare's way back when a wildcard moved, and the year-end sweep's use of book cash while the bank's balance is unsure.

## Not tried

The server scripts on a real server, Cloudflare's way back on a real zone.

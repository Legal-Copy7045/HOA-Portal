# Review of 0.195.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up parts 42 and 47, on 0.194.0. The parts had their own review rounds before (`stand-in/part-42.json`, `stand-in/part47.json`).

**Counts:** critical 0, high 0, medium 0, low 4 (one in the second read). All 53 claims held; for those whose code did not change, by a quick look at the code. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **Two statement lines that cancel out** on the day of a bank balance are unsure like any other, so the bank's next balance settles them (BUG-001).
- **A neighbor's page left open** while the project changed: its answer is refused, with the changed project shown again (EXP-001).
- **Cloudflare's way back** restores the domain's records also when the tunnel was deleted; before, it stopped with an error (EXP-002).

A second read of the fixes found one low point more, settled too: another mistake on the old page no longer makes it pass for the new one (SIR-001).

## Left for later (#773)

A paper form signed before the project changed counts for the changed project when it is recorded afterward (the paper half of EXP-001).

## Not tried

The server scripts on a real server, Cloudflare's way back on a real zone.

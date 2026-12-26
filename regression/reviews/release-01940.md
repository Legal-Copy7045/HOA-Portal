# Review of 0.194.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up part 41 and the five files left from part 40, on 0.193.0. The part itself had two review rounds of eight findings before (`stand-in/part-41.json`).

**Counts:** critical 0, high 0, medium 0, low 7 (one found three times). All 53 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory. A second read of the fixes followed.

## Fixed in this release

- **Two packets, each on its own**: when an item is made private, a board packet that can't be built no longer keeps the owners' packet from being built again (BUG-003, SEC-001, EXP-002).
- **An item taken off a meeting first and then made private** leaves that meeting's packets too (EXP-001).
- **The note that an earlier meeting was never marked held** shows once, also when the only written consents are private (BUG-001).
- **"(could not join by phone)"** no longer counts someone as present in certified minutes (BUG-004).
- **The finance options note** gives the lien four years, as everywhere else (BUG-002).

## Not tried

A real server restart, restore or off-site bucket with a lock.

# Review of 0.194.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up part 41 and the five files left from part 40, on 0.193.0. The part itself had two review rounds of eight findings before (`stand-in/part-41.json`).

**Counts:** critical 0, high 0, medium 0, low 7 (one found three times). All 53 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory. A second read of the fixes followed, and two more after CodeRabbit's review (one low and one info fixed, one info left for later).

## Fixed in this release

- **Two packets, each on its own**: when an item is made private, a board packet that can't be built no longer keeps the owners' packet from being built again (BUG-003, SEC-001, EXP-002).
- **The note that an earlier meeting was never marked held** shows once, also when the only written consents are private (BUG-001).
- **"(could not join by phone)" and "(excused by phone)"** no longer count someone as present in certified minutes; "(not in person, but by phone)" does (BUG-004, SIR-001, SIR-002).
- **The finance options note** gives the lien four years, as everywhere else (BUG-002).

- **A packet drawn just before an item was made private** is never saved over the one made without it, and the owners' packet keeps its own papers when both are built again (CodeRabbit, SIR-004).
- **Minutes approved by a live vote** at a meeting held later than planned keep the day of the vote (SIR-501).
- From CodeRabbit too: a merge undone gives back the right end reason, the finance overview says when a rate is too high to charge, the privacy policy's wording on staff cell numbers, and a missing step in the restore runbook.

## Left for later (#771)

An item taken off a meeting first and only then made private stays in that meeting's owners' packet until it is built again (EXP-001). The first fix rebuilt every open meeting's packets, which would have published changes nobody chose to publish, so it was taken back (SIR-003). Four small points of CodeRabbit's are listed there too.

## Not tried

A real server restart, restore or off-site bucket with a lock.

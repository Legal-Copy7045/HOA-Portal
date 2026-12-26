# Review of 0.189.6 (2026-12-25)

Diff-scoped security review (bugs, claims, exposure) and the line-level logic pass of an owner's first day, part 2, and of a person looking at every document uploaded for an architectural request, on 0.189.5's branch. Two more rounds read the fixes.

**Counts, all rounds:** critical 0, high 0, medium 1, low 14, info 3. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **SIR-501 (medium; also BUG-001):** once the first charge had started, or with no date recorded, the invitation preview and its edit link showed the letter for new owners while most owners get the one for owners already here. Both now follow what most owners still without a login get.
- **SEC-001 (low):** the public texting terms said a code is always typed; they now say when none is asked (the same number confirmed by text for signing in within the last hour).
- **BUG-004 (low):** a township permit chosen but not uploaded was dropped without a word on Submit all Permits; the page now asks.
- **SIR-504 (low):** an owner whose permit was sent back was told to wait for the committee; they are now asked for the permit.
- The other low points: SEC-002, SIR-505, SIR-506, SIR-507, EXP-002 and SIR-701 (information).

- **From the outside review (all minor):** the decision email of a permit sent back meanwhile, a code used with another number typed beside it, letters counted by person, no first payment date promised for a home being sold, and the manual's words on the texted code.

## Left for the catch-up releases (#756)

BUG-002, BUG-003 with EXP-001, SIR-502, SIR-503, SIR-601 (low), SIR-602 (information), and three narrow timing points of the outside review.

## Not tried

A real phone for the first day's steps, and a printed letter with its code (MAN-1661).

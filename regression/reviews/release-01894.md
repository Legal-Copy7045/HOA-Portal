# Review of 0.189.4 (2026-12-25)

Full-scope security review (bugs, claims, exposure) and the line-level logic pass of the owner's first day (PR 717), on 0.189.3's branch. Three last reviewers read the fixes; the final one, on the finished branch, found nothing.

**Counts, with the reads of the fixes:** critical 0, high 0, medium 3, low 19, info 7. Two claims didn't hold, both known from 0.189.3: CLM-017 (matching a bank line, SEC-002) and CLM-003 (one history read the guard test doesn't see, SEC-003). bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **EXP-001 (medium):** after a co-owner left the deed, a home's shared letter could sign its holder up as an owner with a board or staff role. The code is now refused there while any other person's letter holds it.
- **SIR-501 (medium), FIX-003 (low):** a rented home's address typed on one line, without commas or with its unit first was not recognized, so the letter would have gone to the tenant unasked.
- **SIR-502, SIR-503, BUG-002, FIX-001, FIX-002 (low):** letters of a home after one of its owners leaves: not printed with a dead code, still known for the owner who stays, and marked as mailed for them.
- **SIR-504 to SIR-506, BUG-005, FIX-004, FIX-005 (low, info):** what a used, replaced or expired invitation and the password reset page say, and who is offered a new setup link.
- **SIR-508, BUG-004 (low):** the record of a letter to a home with a tenant is written once the letter is made; links owners send themselves don't use up the board's daily limit.
- **SIR-507, BUG-003, SEC-004, EXP-003 (low, info):** the release notes say which links stop working when an ownership ends.

## By design

BUG-001 (medium), SEC-001, EXP-002: first emails that come from the register import tell nobody, and a merge already tells the board (D-LETTER-TENANT, tested).

## Left for the catch-up releases

SEC-002 and SEC-003 (#751); SIR-509, SIR-510, LST-001 and LST-002 (#753). All low or info.

## Not tried

An owner's first day on a real iPhone and Android phone (MAN-1660), and a real letter through the print-and-mail service.

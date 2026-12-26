# Review of 0.201.0 (2026-12-26)

Diff-scoped security review (bugs, the line-level logic pass, claims, exposure) of sends that authorize their cost, bank charges that settle themselves and mailing prices that keep up, on 0.200.0. bandit found nothing; pip-audit nothing but the one accepted advisory; gitleaks and the privacy guard were clean.

**Counts:** critical 0, high 0, medium 7, low 24, info 4; several were found by more than one reviewer, so 5 different medium points. All 53 claims held.

## Fixed in this release

- **A difference beyond what the approvers may approve** could be booked by the automation. It now waits for a board member.
- **A PostGrid bill entered before its charge** could have its difference booked twice. The difference is matched right after its own mailing.
- **A PostGrid bill that lists no mailing** counted as within the tolerance. It waits for the board.
- **A mailing that costs far more than its estimate** was still approved by the send. A send now covers its estimate and up to half again, or $25 more.
- **Invoices held for a vendor** weren't approved when the board approved the vendor later. They are now.
- **A vendor's first bill** needs a second person, but a send approves the first bill of a mail service. Kept, because the portal works out the amount and the owner decided that the send authorizes it; now written down in the decisions.
- Lower charges keep the invoice's contract and due date; undoing one later still finds its invoice; part-paid invoices show their whole cost; a lowered tolerance counts at once.
- A price a person set isn't undone by a charge for letters sent before it, and a lower tolerance doesn't ask about a learned price again.
- The audit log says when the usual expense lines change.

Two more looks at these fixes found 2 medium and 11 smaller points in them. The mediums (a bill of several mailings charged one by one, also when it is entered later than its charges, counted its difference twice) are fixed: such a charge waits for a board member and says which invoice to void.

## Left

- Low points: #786.

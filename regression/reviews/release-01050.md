# Security review: release 0.105.0

Release 0.105.0 lets two board members reopen initial setup mode on any portal (D-SETUPREOPEN), closes the 0.104.0 review's EXP-004 (a typed matter refused under any other vote type) and fixes the test system's false disk warning (D-DISKEST) (PR 162).

**Counts (merged):** high 0, medium 2, low 6, info 2. 52 of 52 claims held. bandit is clean; pip-audit runs in CI's ci stage.

## Fixed in this release

- **EXP-001 (medium):** a reopened setup mode let any board member act alone, with no time limit. Owner decision (2026-12-13): only the two who reopened it act alone, and it ends after 72 hours.
- **BUG-001 (medium):** wording naming two typed matters could be filed under the weaker one. Such wording is now refused under every type ("hold a separate vote for each").
- **BUG-003 / EXP-004 (medium/low):** reopening stopped owners' payments without saying so. Owner decision: owners' payments and the payment sync keep working while reopened; disbursement checks and new live keys stay refused; the page and the board email say so.
- **BUG-002 (low):** a live meeting's owner vote took the first named type, and a Bylaws amendment named only in the motion was not caught. Both are now refused before the board votes.
- **SEC-001 / BUG-004 / EXP-002 (low):** a lapsed request could be agreed until the worker ran. `delayed.agree` refuses it.
- **EXP-003 / BUG-005 (low):** a request whose requester has left the board no longer reopens; requests are taken one at a time under a lock.
- **EXP-005 (low):** agreeing while viewing as someone else is refused for this kind.
- **EXP-006 (info):** the request is decided on its own page, never in a batch on Decisions waiting.
- **BUG-006 (info, unverified):** left as is: the approver is a board member, who holds the permission to start the run.

# Security review: release 0.183.1 (`v0.183.0..claude/project-thread-pj08ui`)

Release 0.183.1 is catch-up part 39: vendor approvals per version, papers of a member's own matter, half-restored servers, and tests near midnight.

The review ran on 2026-12-24 on the change against the prepared 0.183.0. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The part had three rounds of its own while it was built (`regression/reviews/stand-in/part39.json`). The record is `regression/reviews/stand-in/claude-project-thread-pj08ui.json`.

A second full round ran on 2026-12-25 on the release rebuilt on the final 0.183.0. All 26 claims it checked held.

**Counts, first round:** critical 0, high 0, medium 0, low 5, info 4 (two points were found by two reviewers). All 22 claims this change can affect held.

**Counts, second round:** critical 0, high 0, medium 1, low 2, info 2 (two points were found by two reviewers).

## Fixed in this release

- **SIR-501 (low):** a vendor who filled in the form could get a new name or email address between two approvals, and the first still counted.
- **SIR-502 (low):** two helpers taken off a list at once could end in an error page for one of the runners.
- **BUG-001 (low):** the nightly check of packets made a sole board member a copy without their own matter.
- **SEC-001, EXP-002 (low):** a packet the portal makes again stands in a board member's name. The audit log's line about it, which names nobody as its author, now says whose name was used.
- **SEC-002, EXP-004 (info):** the message about the kept settings file says what it holds and to delete it.
- **SIR-503, SIR-508 (medium):** a change added while rebuilding filed a board member's emailed reply to an appeal notice on the request, where the owner reads it, without a warning. The change was taken back out before release; such a reply waits in the Inbox, as before.
- **CodeRabbit, two Major points:** the fix of BUG-001 above also stopped the packet and the minutes from recording whose own matter an item is while that member sits on the board alone, so a second member's arrival would not have closed those papers to them. They record it again; only the nightly check passes a sole member over. The second was the first fix of SIR-504, below.
- **SIR-505, BUG-002 (info):** the page with the earlier certified minutes and the Verify page now say the same about it.
- **SIR-506 (info):** a weekly update of the intrusion monitoring alone could be reported as not checked.

A short third round read those last fixes: 4 low points, of which SIR-001 (the record was not made while the sole member had just passed the sign-in check) and SIR-002 (the masked copy kept a hash of a vendor's name and email) are fixed.

## Left for the catch-up releases

- **SIR-509, SIR-510 (low):** two narrower cases of a sole board member who is joined by a second one (#675).
- **SIR-504 (low):** in a masked test copy, a vendor that waits for its second approval starts again. Emptying the kept version there could stop the copy from being made, so it is hashed again instead (#615).
- **SIR-507 (low):** a packet the portal makes again overnight can carry the name of a serving member who did not build it; a separate audit line says so (#615).
- **EXP-001 (low):** an older stored version of a member's own packet copy still names a paper withheld from them since. The paper itself stays closed. Older than this release.

## Accepted

- **EXP-003 (info):** an update by hand with `--force`, or while a service is down, builds the release the server already runs again, also when that release was taken back. That is a repair, and the decision says so.

## Not reviewed

Nothing ran on a real server: not a restart during a kept update, not a half-finished restore, not the scan reader's container.

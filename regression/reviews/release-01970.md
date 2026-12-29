# Review of 0.197.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of catch-up part 44, on 0.196.0. The part had its own review rounds before (`stand-in/part44.json`).

**Counts:** critical 0, high 0, medium 1, low 11, info 2; three points were found more than once. All 53 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **The help assistant's own sentence** could still allow what the rule forbids when it said "without approval" or named a limit (BUG-001, medium), and refused a section number with three parts (BUG-002).
- **A person's private reply address** could show on a conversation with the lines quoted above their answer (SEC-001, EXP-001). It never worked without their own email address.
- **Only the portal's own stop link** reads "send STOP by email" (BUG-008, SEC-002, EXP-002).
- **Letters the mail service canceled**: also in a combined mailing (BUG-003), and those canceled before this release (BUG-004).
- **The agenda item of a referred request** keeps what the board wrote on it when its date is renewed (BUG-005).
- **An owner of two neighboring homes** counts as asked for both, also when one has answered (BUG-006).
- **An email with only another email attached** says so on the conversation (BUG-007), and one limit covers all the text of an email (EXP-003).

A second look at these fixes found 1 medium and 6 low points, all fixed too: exceptions and conditions in the assistant's check, single homes in a combined mailing, people's own plus addresses, forwarded text, and a reworded agenda item.

CodeRabbit's review of the draft (19 points) led to five more fixes: a notice that goes on after a stop never passes over an owner, a home added after the neighbor letters were prepared isn't counted as asked by them, the assistant says "with approval" only where the documents give one for the same thing, a condition in the rule is recognized again, and a cancellation names the event's present day. A fresh reviewer then found 1 medium (the assistant's approvals, fixed) and 3 low points.

The review of 0.198.0 found two more here, both fixed: adding a neighbor while files are added to the same request could end in a deadlock (from 0.195.0), and a home put back on the list counted as asked by an older letter.

## Left for later (#777)

Twelve low or very unlikely points: each change of an event's time or place sends an email at once (EXP-004), and the smaller ones from CodeRabbit and the last look.

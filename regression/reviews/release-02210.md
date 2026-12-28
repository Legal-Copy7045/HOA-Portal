# Security review: release 0.221.0 (`main...claude/project-thread-8pnlt4`)

Small faults left in announcements, reminders, invitations, letters, requests and sign-in (D-SWEEP-MESSAGES-1228). No migration, permission, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-28 (UTC); after the join with the releases before it, two fresh reviewers read it again.

**Counts:** critical 0, high 0, medium 0, low 13, info 4 (two low ones left on purpose, the others fixed).

## Fixed in 0.221.0

- **SIR-001, SIR-504 (low, info):** the refusal of a sign-in phone after "This wasn't me" was undone together with its audit record.
- **SIR-501 (low):** Invitations said not to mail a letter that a co-owner could still use.

## Left on purpose

- **SIR-502 (low):** a second day-before reminder when an event is moved and moved back while email is down.
- **SIR-503 (low):** a co-owner on the board gets no approval reminder while another owner's copy waits in the hold before go-live.

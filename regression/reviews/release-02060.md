# Security review: release 0.206.0 (`v0.205.0...claude/project-thread-neiy1c`)

The last fixes before the opening: when the days to fix a violation start, private agenda items in packets, what a raise leaves open for yearly payers, a yearly look at the county's records, and small points from earlier releases. Two small migrations (`compliance/0005_violation_sent_on`, `governance/0066_packet_agenda_items`); no new page, setting or outside service.

The review ran on 2026-12-27 (UTC), scoped to this release's own changes. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`. It followed two rounds of the independent review of the pull request and one by CodeRabbit.

**Counts:** critical 0, high 0, medium 0, low 4, info 0. All 53 claims held. bandit and pip-audit are clean.

## Fixed in 0.206.0

- **BUG-003 (low):** after the board declines a yearly payment, or its review runs out, the portal asks the owner again for what a raise left open.
- **BUG-001 (low), in part:** an email from the pre-launch hold that the mail service refuses is listed as failed again, except a document whose record of the send is taken back with it.

## Found before this review, fixed

- **High:** a former co-owner's account history listed entries posted after they left the deed. Never released.
- **Medium:** a letter to the seller, or an email the pre-launch hold kept, started the buyer's or owner's days to fix a violation; the amount named for the next yearly payment left out months not charged yet; board updates that waited for a digest could reach somebody who had left the board.

## Left for a catch-up release

- **SEC-001, BUG-002 (low):** a former owner who downloads their violation letter again reads the day the notice was recorded, not the day it was sent; the printed statement asks for what a raise left as past due, though it may wait for the yearly payment. Issue #806.

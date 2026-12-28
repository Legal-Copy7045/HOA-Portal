# Security review: release 0.220.0 (`main...claude/project-thread-8pnlt4`)

Small faults left in minutes, documents, home sales, violation notices, requests and backups (D-SWEEP-RECORDS-1228). No migration, permission, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-28 (UTC); after the join with the releases before it, two fresh reviewers read it again.

**Counts:** critical 0, high 0, medium 2, low 12, info 3 (all medium and low ones fixed).

## Fixed in 0.220.0

- **Medium:** the owner between two sales recorded late could read the first owner's notice in their own name; the sellers' requests closed at once for a sale dated ahead.
- **SIR-001 (low):** a co-owner who left could read the date and place of a hearing set afterward.
- **SIR-002, SIR-503 (low):** a flagged file was on record twice from two older forms.
- **SIR-003, SIR-504 (info, low):** a proxy taken back while its election ballot was being saved still voted; formal votes already held it.
- **SIR-501 (low):** a month charged again could go to a buyer who came after a time without an owner.
- **SIR-502 (low):** the seller's own request about the sale closed as declined although the sale was recorded.

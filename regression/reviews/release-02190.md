# Security review: release 0.219.0 (`main...claude/project-thread-8pnlt4`)

Small faults left in payments, late fees, statements and the books (D-SWEEP-MONEY-1228), and no balance stated before the old ones are loaded (D-BALANCE-UNKNOWN). No migration, permission, address or dependency changed. No new approval.

Two independent read-only reviewers (design and line by line) read the first version on 2026-12-28 (UTC); after the release was joined with 0.216.0, 0.217.0 and 0.218.0, two fresh reviewers read it again.

**Counts:** critical 0, high 0, medium 2, low 13, info 6 (all medium and low ones fixed).

## Fixed in 0.219.0

- **Medium:** a payment that cleared after the last day in time counted nowhere beside a refused one, so the month's fee was lost; one payment that can't be read stopped the day's reconciliation for every home.
- **Low, first round:** a payoff page looks at the same months as Late this month; a letter for a bounced statement waits no longer once a newer one went; the statement's "Pay by"; authorized costs judged once; the wording of the refund and payoff pages.
- **SIR-501 (low):** the check of a finished statement didn't know the words "Nothing to pay through the portal", so such a statement would have been held back from the mail service.
- **SIR-502 (low):** a payment from the last day in time that was entered the day after counted nowhere when the bank took it back.
- **SIR-503, SIR-001 (low, info):** the assistant said that nothing is owed before the older balances are loaded; the release notes now speak of what is stated in writing.
- **SIR-504 (info):** an email about an amount the board had approved said that it still had to.

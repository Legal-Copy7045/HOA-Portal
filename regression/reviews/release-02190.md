# Security review: release 0.219.0 (`main...claude/project-thread-8pnlt4`)

Small faults left in payments, late fees, statements and the books (D-SWEEP-MONEY-1228), no balance stated before the old ones are loaded (D-BALANCE-UNKNOWN), records, home sales and backups (D-SWEEP-RECORDS-1228), and messages, invitations and sign-in (D-SWEEP-MESSAGES-1228). No migration, permission, address or dependency changed. No new approval.

The release was built and reviewed in three parts. Two independent read-only reviewers (design and line by line) read the first version of each part on 2026-12-28 (UTC); after the join with 0.216.0 to 0.218.0, two fresh reviewers read each part again; and fresh reviewers read the three parts as one release.

**Counts:** critical 0, high 0, medium 4, low 41, info 20 (two low ones and two infos left on purpose, the others fixed). The numbers below start again in each part.

## Fixed: payments and the books

- **Medium:** a payment that cleared after the last day in time counted nowhere beside a refused one, so the month's fee was lost; one payment that can't be read stopped the day's reconciliation for every home.
- **Low, first round:** a payoff page looks at the same months as Late this month; a letter for a bounced statement waits no longer once a newer one went; the statement's "Pay by"; authorized costs judged once; the wording of the refund and payoff pages.
- **SIR-501 (low):** the check of a finished statement didn't know the words "Nothing to pay through the portal", so such a statement would have been held back from the mail service.
- **SIR-502 (low):** a payment from the last day in time that was entered the day after counted nowhere when the bank took it back.
- **SIR-503, SIR-001 (low, info):** the assistant said that nothing is owed before the older balances are loaded; the release notes now speak of what is stated in writing.
- **SIR-504 (info):** an email about an amount the board had approved said that it still had to.

## Fixed: records, home sales and backups

- **Medium:** the owner between two sales recorded late could read the first owner's notice in their own name; the sellers' requests closed at once for a sale dated ahead.
- **SIR-001 (low):** a co-owner who left could read the date and place of a hearing set afterward.
- **SIR-002, SIR-503 (low):** a flagged file was on record twice from two older forms.
- **SIR-003, SIR-504 (info, low):** a proxy taken back while its election ballot was being saved still voted; formal votes already held it.
- **SIR-501 (low):** a month charged again could go to a buyer who came after a time without an owner.
- **SIR-502 (low):** the seller's own request about the sale closed as declined although the sale was recorded.

## Fixed: messages, invitations and sign-in

- **SIR-001, SIR-504 (low, info):** the refusal of a sign-in phone after "This wasn't me" was undone together with its audit record.
- **SIR-501 (low):** Invitations said not to mail a letter that a co-owner could still use.

## Fixed: found when the three parts were read together

- **SIR-501 (low):** a bank payment refused at one home made the portal look four more months back at every home, and a refusal of long ago at another one then brought a late fee for that old month. Only a refusal since the start of last month, and since the automation was turned on, counts for those months.
- **SIR-001, SIR-502 (low, info):** the home page and the helper's "next payment" still said that nothing is due or owed while the older balances aren't loaded.
- **SIR-601 (low):** an election's page counted a home that got its first owner after Open voting in the quorum but not in its turnout.
- **SIR-602 to SIR-604, SIR-701 (info):** a version in the decisions, a blank line in the release notes, a test without its feature in the catalogue.

The last three reviewers (bugs, security claims, new code and deployment) read the whole release once more at its final code and found nothing. Bandit, pip-audit and gitleaks: clean. Of the 53 security claims, 22 were checked closely and 31 by sampling; code this release doesn't change was only sampled.

After the join with 0.218.0's last fixes, two reviewers read the final commit: one info (SIR-801).

Two checks that 0.218.0 left red on main are fixed with it: a condition in the install script that the shell checker refuses (same behavior), and a test's environment.

## Left on purpose

- **SIR-502 (low):** a second day-before reminder when an event is moved and moved back while email is down.
- **SIR-503 (low):** a co-owner on the board gets no approval reminder while another owner's copy waits in the hold before go-live.
- **SIR-702 (info):** an election page's count line and its no-quorum notice can differ by one home (only the display, #765).
- **SIR-801 (info):** a home on a payment plan can get a friendly reminder while one bank payment for the plan and for a later month is on its way (#825).

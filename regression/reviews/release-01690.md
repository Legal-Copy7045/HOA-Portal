# Security review: release 0.169.0 (`v0.168.0..claude/project-thread-9g664v`)

Release 0.169.0 brings catch-up parts 6 and 9: collection cases that stay with the owners they were opened for, former owners' refunds, automatic payments whose answer never came, invoices against approved estimates, voting links by email, and server scripts that put the old state back when a step fails.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.168.0 as prepared then. The stand-in review's logic pass ran beside them, and later rounds covered the fixes; the record is `regression/reviews/stand-in/claude-project-thread-9g664v.json`. Both parts also had their own two-pass reviews when they were built.

**Counts (first round):** critical 0, high 0, medium 4, low 14, several of them the same finding from two reviewers. bandit is clean. Of the 22 claims checked, 21 held; CLM-023 did not, because of SEC-003.

**Limits:** the server scripts were run against a stand-in for docker, not on a real server. The automatic payment fixes were not tried against the real Stripe.

## Fixed in this release

- **SIR-501, BUG-001, EXP-001 (medium; also SEC-002):** the referral packet of a case opened before this release named the buyers when the sale was recorded later with an earlier date.
- **EXP-002 (medium; also SEC-001, BUG-002):** a former owners' statement in that packet carried the current owners' past-due message, next charge and go-live line.
- **SIR-504:** when `.env` cannot be put back after a failed change of a server secret, the only copy of the old values is kept and named.
- **SIR-505, SIR-507:** a failed try of new off-site settings left the working bucket shown as not verified, and an update whose service came up late was recorded as failed.
- **SIR-506, BUG-005:** a quote entered while the page showed no vendor was saved for a vendor assigned meanwhile.
- **SIR-502:** the page, the manual and the change notes did not say how far an invoice may go over its approved estimate.
- **EXP-003:** the recheck of a pull request could run an older commit's job again after its new wait.

## Queued for catch-up (#516)

- **SEC-003, SIR-503, BUG-003 (low):** what the audit log says about voting links, a reminder's link counted as the opening link, and an automatic payment left open while the payment service refuses the key.

**BUG-004 (low)** needs nothing: it only applies where a live refund failed before this release, and live payments have never been on.

## Second round

Critical 0, high 0, medium 0, low 5, all fixed.

- **SIR-601, SIR-651:** the kept copy of the old server settings had a name the next run of the same script removes.
- **SIR-652:** a former owners' statement still said their credit pays the home's coming charges.
- **SIR-653:** the referral packet left out reminders sent to the sellers between the sale and its recording.
- **SIR-654:** the off-site set-up spoke of an earlier bucket when there was none.

## Third round

A pass over the merge with 0.168.0's final version and the last corrections: critical 0, high 0, medium 0, low 3, info 1, all queued in #516. Nothing of 0.168.0 was lost in the merge.

- **SIR-701:** a sale date corrected later moves the line between the sellers' and the buyers' reminders in the referral packet.
- **SIR-702:** a former owners' statement still prints the Pay online code and the automatic payment line.
- **SIR-703, SIR-704:** the other set-up scripts do not keep and name the copy of the old settings, and nothing says when to delete a kept copy.

## Fourth round

A pass over the fixes for the first full CI run (a shell condition, a link in the 1099 checklist, an alert's wording and a test helper) found nothing.

# Security review: release 0.163.0 (`5e386979..claude/project-thread-xyhj47`)

Release 0.163.0 lets a live Stripe key be saved before live payments are allowed, counts board invitations apart from homeowners, and carries catch-up fixes to volunteering, inspections, the weather page, voting emails and the System administration pages.

The review ran on 2026-12-22. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.161.0 and the paths it calls. The claims reviewer re-checked the 30 claims the change could affect. The stand-in review's logic pass ran beside them, and a second round (both passes) covered the fixes and the merge with 0.162.0; the record is `regression/reviews/stand-in/claude-project-thread-xyhj47.json`. The two folded branches had their own rounds before.

**Counts (first round, the three reviewers):** high 0, medium 3, low 7, info 0; the logic pass added 1 medium (the same fault as BUG-001), 4 low and 1 info. The second round found nothing above low. bandit is clean; pip-audit reports nothing beyond the recorded exception. All 30 claims held.

**Can a payment start with a live key while Allow live payments is off?** No. Every request to Stripe takes its key from `payments.providers.secret_key()`, which refuses a held key, on each retry too. Only the key's own test may use one, for two reads. One-time payments, saved banks, automatic payments and their retries, pay codes, the sync, setup mode (reopened too) and configuration import were each followed. A payment page an owner opened before a switch-off can still be paid for up to 24 hours (Stripe's page lifetime, older than this release); the switch page and the board's email say so.

## Fixed in this release

- **BUG-001 / SEC-002 / EXP-002 (medium):** `PAYMENTS_LIVE_ALLOWED=true` in the server's settings no longer allows live payments, so a key saved early never starts taking payments when setup mode ends. The setting can only hold payments back.
- **EXP-001 / SEC-003 (medium, low):** the switch page and a new email to the board say what still happens after a switch-off.
- **BUG-002 / SEC-001 / EXP-004 (low):** a setup mode that two board members reopened refuses a new live key whether live payments are on or off, and nobody approves a waiting Stripe change alone there.
- **BUG-003 / SIR-6004 (low):** switching live payments on is refused while the server's own setting holds them back.
- **SIR-6002, SIR-6005, SIR-6006 (low, info):** the banner and the board's emails match whether the key is in use.

## Catch-up (pre-production rule: low, not blocking)

- Issue #482: **EXP-003**, **SIR-6003**, **SIR-6102 / SIR-6601** (a saved Allowed under the server's hold), **SIR-6104 / SIR-6604**, **SIR-6105 / SIR-6602**.
- Issue #480: wording of the switch page and emails, and the fallback server script (**SIR-6101, SIR-6103, SIR-6603, SIR-6605, SIR-6606**).

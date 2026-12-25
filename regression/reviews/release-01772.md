# Security review: release 0.177.2 (`b49c9657..claude/project-thread-l2s07e`)

Release 0.177.2 holds catch-up part 31: vendor approvals say what changed, the runners of a volunteer list can take someone off it, a document sent for signature can always be completed, and corrections to opening balances, voting letters, scanned documents, server set-up scripts, restores and installs.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.177.1. A line-level logic pass ran beside them, and a second round read the fixes; the record is `regression/reviews/stand-in/claude-project-thread-l2s07e.json`.

**Counts:** critical 0, high 0, medium 1 (fixed), the rest low or info. All 29 claims held. bandit is clean, gitleaks finds nothing in the change, and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **SIR-501 (medium):** a vendor can also be approved on Decisions, where the line now says in short what the review page warns of: a new type of work, another vendor of the same name, details changed since it was sent, an earlier refusal.
- **EXP-001 (low):** a release taken back on GitHub is remembered with its commit, so the same name on other code later counts as a moved tag.
- **SIR-503 (low):** the review page counts the W-9 among what a new type of work asks for.
- **SIR-504, BUG-003 (low):** taking someone off a volunteer list keeps the yes of a request whose time has passed.
- **SIR-507 (low):** joining a list waits for a closing under way.
- **SIR-508, BUG-002 (low):** a file store move also says when the tunnel connector is not connected yet.

## Left for a catch-up (#580)

- **SIR-502 (low):** a change to a vendor's record while its review page is open is not compared.
- **SIR-506, EXP-003 (low):** a volunteer place ended to make room has no audit event of its own.
- **SIR-509, BUG-001 (low):** an update run by hand can still install a release taken back on GitHub.
- **EXP-002 (low, older), SIR-510 (low):** after a restore and its way back both fail, the site opens on the half-restored database, and a restart starts the worker.
- **SIR-505, SIR-553 (low):** who is taken off a volunteer list and joins again the same day is not asked again; a request for today without a time still loses the yes.
- **SIR-551 (low):** the line on Decisions does not mention an expired insurance certificate.
- **SIR-9002 (info):** two check descriptions still say codes by phone come "after go-live".

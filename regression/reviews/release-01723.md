# Security review: release 0.172.3 (`e6ef8436..claude/project-thread-gr2edl`)

Release 0.172.3 shows the deciding button to whoever started a step wherever its approval rule lets them finish it alone, and asks for the sign-in check when it is pressed (D-CHECK-ASKED); and it reworks the weather page's charts, details and next-hour sentence.

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.172.2; the codebase before it was audited the same day. The stand-in review ran beside them in four rounds; the record is `regression/reviews/stand-in/claude-project-thread-gr2edl.json`. The approval change also had its own two-pass review when it was built (`claude-project-thread-qr54kl.json`).

**Counts:** critical 0, high 0, medium 6 (none a security matter: a placeholder in the release notes, a test left behind, the weather sentence), the rest low or info. All 17 claims the change touches held. bandit is clean; pip-audit reports nothing beyond the recorded exception.

**Looked at closely:** charge-backs, journal entries, Stripe differences and loans between funds now let the person who started them finish alone where the approval rule allows it. Before, they always refused. Each keeps its permission, asks for a passkey or app check every time, and is recorded as approved alone. A charge-back on one's own home stays refused, by the page and by the service, with a test.

## Fixed in this release

- **SEC-001 (low):** approving one's own waiting step alone asks for the check also when the rule's own fresh check is off.
- **BUG-003, SIR-605 (low):** a charge-back finished alone is checked against the ownership account it posts to, not one looked up again.
- **BUG-001, BUG-002, SIR-602 (low):** change orders, capital projects and capital contributions follow the same rule; nobody is offered a Decline or Reject the service refuses.
- **SIR-604, SIR-611, SIR-902, SIR-904, SIR-905, SIR-953 (low):** words that say what will happen, and who is waited for.
- **SIR-502, SIR-606, SIR-1002 (medium) and the lows beside them:** the next hour is told in the order it happens, each strength with its own type.

## Left for a catch-up (#556)

- **SIR-603, SEC-002 (low):** the only board member still has to do the check first for a matter of their own. It refuses safely.
- **SIR-903 (low, older):** proposing alone under a rule set to one person doesn't ask for the check while the rule's own check is off.
- **SIR-506 (low, not verified):** each minute's own probability is not used.
- **SIR-1005..1007 (low, mostly older):** a few steps that are already decided can still ask for the check before saying so. Nothing is approved wrongly.
- **SIR-1008 (low):** a closed project still shows Approve on a waiting change order; pressing it is refused.
- **BUG-005 (low):** one stray minute of sleet can announce a wintry mix too early on the weather page.

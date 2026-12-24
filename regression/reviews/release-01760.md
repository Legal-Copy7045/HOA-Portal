# Security review: release 0.176.0 (`9bcf5e6d..claude/project-thread-d0qp7b`)

Release 0.176.0 lets owners end automatic payments and remove a saved bank while online payments are off, says plainly when no payment is taken, and holds corrections to texts, paper mail, volunteer sign-up, statements and the password lockout (what was left of the reviews of 0.158 to 0.164).

The review ran on 2026-12-23. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.175.1; the codebase before it was audited the same day. A line-level logic pass ran beside them; the record is `regression/reviews/stand-in/claude-project-thread-d0qp7b.json`.

**Counts:** critical 0, high 0, medium 0, the rest low or information. All 53 claims hold; the ones this change touches were checked in depth. bandit is clean and pip-audit reports nothing beyond the recorded exception.

## Fixed in this release

- **BUG-001, EXP-001, SIR-504 (low):** with no usable Stripe key, ending automatic payments or a saved bank no longer promises removal at the payment provider, and the missed removal is recorded.
- **SIR-501 (low):** a board meeting on an appeal is offered only the outcomes an appeal can have.
- **SIR-502 (low):** closing volunteer sign-up locks the turns before their offers, as accepting an offer does.
- **SIR-503 (low):** offers left on an activity closed before this release end when sign-up opens again.
- **SIR-505 (low):** a delivery check cut off half way no longer gives an error page.
- **SIR-506 (information):** only the change that saved the waiting live key says that no payment is taken with it.
- **SEC-001 (information):** the security reference names the two calls that end something as uses of a held key.

## Left for a catch-up (#568)

- **BUG-002 (low):** an urgent text released from the pre-launch hold is not in the month's count of urgent texts.

# Security review: release 0.96.0 (`v0.95.0...claude/project-thread-i8q3e0`)

Release 0.96.0 is PR 123 (the 0.91.0 walk's layout and contrast fixes and the walk's fresh-check list, D168), the neutral label for a login with no person record (0.93.0 review EXP-002/BUG-003), autopay leaving out a Pay now bank payment still processing (0.92.0 review BUG-005), and one live-refresh request at a time on the live meeting screens (the walk's live meeting flow timed out in the 0.93 to 0.95 runs).

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.96 is a new minor version; 28 files).

**Counts:** high 0, medium 1 (found by two reviewers), low 4, info 2. All 52 claims held; bandit and pip-audit are clean. No new anonymous route, outbound call, view-level permission change or fresh-check change; no page builds a name from an email address any more.

## Fixed in 0.96.0

- **BUG-001 / EXP-001 (medium):** autopay subtracted every one-time bank payment still processing from the month's charge, even one the owner chose for a fine, an older month or an installment; that payment pays its own charges when it clears, so the month was under-charged, never charged again, and could draw a late fee. Fix: each processing payment is posted in memory as it will be (chosen charges first, then the rule, `ledger.allocation.on_the_way_to`), and only what reaches the charges this autopay charge collects, or stays as credit, is left out. Tests `test_a_bank_payment_chosen_for_a_fine_leaves_the_monthly_charge_alone`, `test_what_a_chosen_bank_payment_leaves_over_still_counts`, `test_a_pay_now_bank_payment_still_processing_is_not_charged_again` (a typed amount that pays older charges first leaves the month alone).
- **BUG-004 / EXP-002 (low / info):** a live refresh that never answered kept the in-flight guard on, stopping refreshes until reload. Fix: the request is given up after 15 seconds (AbortController). Node test `a refresh that never answers is given up`.
- **SEC-001 (low, walk tooling):** the walk's fresh-check list also matched a key change's page and the extra tunnel connectors page, which open without a check by design. Fix: both left out; `core/tests/test_walk_fresh_pages.py` now checks every server-secret page against the task registry's fresh flag, both ways. **SEC-002 (info):** Make this the production site and Use preview ask on opening and are now on the list.
- **BUG-003 (low, part):** emails greeted a login with no name as "Hello Account holder (no name on record)," and the RSVP email read "Account from your household". Fix: those leave the name out (`core.people.known_name`). Test `test_emails_greet_a_login_with_no_name_without_the_label`.

## Queued (docs/claude/roadmap.md)

- **BUG-002 (low):** a processing bank payment that fails after the 7-day charge window leaves that month uncharged (the owner is emailed that it is still due).
- **BUG-003 (low, rest):** several nameless logins (server-made sysadmins) show the same label on audit and approval pages; joins 0.93.0 EXP-001 (add a short login hint).

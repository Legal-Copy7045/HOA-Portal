# Security review: release 0.122.0 (`v0.121.0..claude/project-thread-ixquzm`)

Release 0.122.0 (owner 2026-12-16): finance fix 2 (finance review F7-F10, F13-F15, D-FIN-REVIEW-2). Three independent read-only reviewers (bugs; security claims, the whole codebase, bandit and pip-audit; exposure) on `run.py brief` (a full audit: 0.122 is new since the last full audit at 0.119.0). All 52 claims held; bandit clean; pip-audit found no known vulnerabilities.

**Counts:** high 0, medium 0, low 4, info 3.

## Fixed in 0.122.0

- **BUG-001 (low):** the guard that stops a balance sheet account changing once a month is closed judged the account by its first digit, so an unnumbered receivable or cash account could be switched. It now uses the chart account's kind and the key's standard account. Test `test_balance_sheet_account_cannot_change_once_a_month_is_closed`.
- **BUG-002 (low, also Aikido):** investments bought before the books started opened under their stored label, while the journal shows history under each account's label now (`chart.renames`), so a renamed investment account showed on two lines. The opening now follows the rename. Test `test_investment_bought_before_the_books_start_opens_as_an_asset`.
- **BUG-003 (low, part):** the closed-months check's help suggested an adjusting entry would clear the difference; it now says to put the setting back, or explain the difference (a second board member agrees) and correct it in an open month.
- **EXP-002 (info):** an out-of-range fiscal year on the allowance action gave a server error; it is now a 404.

## Queued for the catch-up release

- **BUG-003 (rest):** an agreed note on a closed month's difference is asked again at every later close; carry it forward while the amount is unchanged.
- **BUG-004 / SEC-001 (info):** the closed-months check rebuilds the journal on each close page view, and the first view after the upgrade writes the baseline for months closed before 0.122 (append-only, allowed). Do the backfill once (a command or on close) and cache the check per request.
- **EXP-001 (low, not 0.122 code):** the heartbeat ping URL is checked by name, not resolved and pinned like the mail-server tests; the egress firewall blocks private ranges on the VM.

# Security review: release 0.127.0 (`v0.126.0..claude/project-thread-735e4z`)

Release 0.127.0 (owner 2026-12-17): board pages draw in under a second (D-SPEED-NAV). One diff-scoped, read-only review of the release diff (12 files: arc/services.py, core/my_items.py, core/request_cache.py, core/scoping_allowlist.yaml, ledger/books/journal.py, ledger/books/statements.py, ledger/services.py, operations/spending.py and tests) by a fresh reviewer that had not written the code, covering bugs, security claims and exposure. bandit (-ll) clean; pip-audit found no known vulnerabilities.

**Counts:** high 0, medium 0, low 1 (fixed), info 1 (accepted).

## Findings

- BUG-001 (low, fixed): the request cache and `activity_by_month` docstrings named test files that do not exist; they now name `core/tests/test_query_budget.py` and `core/tests/test_board_page_speed.py`.
- BUG-002 (info, accepted): `budget_position(exclude_invoice=)` subtracts the invoice from the object already read. If a second approver approves the same invoice in the same moment, the first may see a one-off over-budget note request; the locked re-check refuses the second approval anyway and the audit's warnings come from the locked row.

## What the reviewer checked

- The My items budget memo is a new dict per call, built only after `invoice.approve`, holding community-wide figures only; nothing outlives the call.
- Exclusion arithmetic matches the old query (category, approved or paid, dated in the fiscal year), books and invoices-only paths.
- `activity_by_month`: start clamped to the day after the books' start like `activity()`; months before the books stay empty; month edges inclusive; every journal source dates its lines inside the span it reads, so one reading split by month equals a reading per month.
- ARC recusal: the shared reviewer list only narrows; `is_recused` is still checked per request; only roles are cached per login.
- `UNREMEMBERED_WRITES` lists only `core.dashboardvisit`, which nothing remembered reads (guard test); every other write still clears the request cache.
- Scoping allowlist entry for `activity_by_month` matches its `@internal` decorator. No append-only record is written, edited or deleted.

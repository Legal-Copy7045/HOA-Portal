# Security review: release 0.112.0 (`v0.109.0..claude/project-thread-fayyy8`)

Release 0.112.0 (owner 2026-12-15): close the imported history in one go (D-HISTORY-CLOSE). Two independent read-only reviewers (bugs; security and exposure) on the release diff. bandit: 0 issues in the changed files.

**Counts:** high 0, medium 5, low 9.

## Fixed in 0.112.0

- **SEC-001 / BUG-003 (medium):** the range could reach the portal's own months and years, closing them without their checks, and history-year closes read as modified cash. Only months of the history before the books start close here (`plan`: choices end before `funds.first_month()`); year closes record the basis in force like `close_year`. Tests `test_the_portals_own_months_never_close_here`, `test_two_board_members_close_it_all_at_once` (basis).
- **BUG-001 (medium):** a refused or impossible step 2 did not stop the close, then locked step 2 for good. Refused unless step 2 has nothing left to do. Test `test_step_two_must_be_done_not_just_refused`.
- **BUG-002 (medium):** a history close did not lock the books' start and opening balances. `periods.any_closed_after` counts any history close. Test `test_history_closes_are_not_the_portals_own`.
- **BUG-003 (medium):** owner annual accounting, letters' latest closed year, the money position's last closed month and Finance overview read history closes as the portal's. `periods.own_closes` / `last_closed_month` leave them out. Same test.
- **BUG-004 / BUG-008 (low):** inflated exception counts and live counts in the plan key: gone with the history-only range.
- **SEC-002 (low):** no fresh check: `books.close_history` now asks one by default. Test `test_a_fresh_check_is_asked`.
- **SEC-003 (low):** one event per closed period (`books.period_closed`, how=past) besides the request's.
- **SEC-004 (low):** heavy page for readers: no per-month evaluation any more.
- **BUG-005 (low):** a closed month's recorded basis is kept on re-import; a correction moving a budget row out of a closed year is refused; ask/confirm take the import's advisory lock.
- **BUG-006 (low):** a fiscal year the history starts part-way through stays open. Test `test_a_year_the_history_starts_part_way_through_stays_open`.
- **BUG-007 (low):** the plan key hashes the full month and year lists.

## Accepted

- Re-mapping categories of closed history (presentation of the unaudited layer, no figure changes).

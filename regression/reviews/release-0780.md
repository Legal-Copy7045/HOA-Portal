# 0.78.0 security review and bug review

Diff-scoped review, 2026-12-05 (fresh Opus reviewer, read-only), of claude/integ-078 (b078-admin-menu, b078-search). New tests: core/tests/test_admin_menu_078.py and analytics/tests/test_search_insight.py, 81 passed.

## Admin menu: no findings

Every moved committee setup page and action enforces `committee.manage` in the view and again in the service (create, activate/retire, appoint, end membership, settings, sender-name decision); the settings form and sender decision render only with `setup=True` and the permission. My committees reads only the actor's current memberships on active committees (`committee.mine`, members only). The `/committees/` forward and every post-action redirect use named URLs (no `next` or Referer): no open redirect. `?manage=1` changes a heading only for someone who already holds the page's permission. The Sysadmin activity log keeps `audit.view_sysadmin_activity`; new menu rows and shortcuts are filtered by `allowed()`.

## Search insight

- R-1 (low, fixed): the word cleaner dropped only decimal digits, so numerals such as Chinese numerals, Roman-numeral characters and fractions passed. Now any `isnumeric()` character or a full-width at sign drops the word; tested.
- R-2 (low, fixed): the 3-search threshold counted searches, not people, so one person repeating a name 3 times on one day could list it. A word is now listed only after 3 or more searches on at least 2 different days; tested.
- R-3 (info, owner accepted 2026-12-05: "It's acceptable- only the board can see it"): a surname searched 3 or more times (on 2 or more days) is shown to the board (board only, 90 days, no role or device).
- R-4 (info): the session holds up to 200 result paths, replaced on each search; it cannot grow without limit or reach another user; a forged Referer only miscounts the person's own searches.
- R-5 (info): the CSV export carries counts masked with `shown()` and never words; shares and splits use the small-number hiding.
- R-6 (info): no raw query stored, logged or audited; a failed write never breaks search; nothing recorded when Site use recording is off, for HTMX or previews; the migration is additive.

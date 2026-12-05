# Hand-back: search insight on Site use (part search_insight)

Branch: `claude/b078-search` (last commit: the one adding this file).

## What was built (roadmap "Search insight on Site use", owner 2026-12-05)

- **Recording** (`core/search_views.py` -> `analytics.services.note_search` -> `analytics/recorder.py`):
  the search page hands its query to Site use, which keeps only the cleaned words and the
  result paths by search area on the request; the existing after-response recorder writes
  the counts (same closer, own savepoint, never slows or breaks the page). There is no
  global search type-ahead in the portal (only the search page and the navbar box that
  submits to it), so recording is from the search page only.
  - Daily counts in the existing `DailyCount` table, new kinds: `search`, `search_empty`
    (found nothing), `search_opened` (a result opened, once per search), `search_result`
    (each opened result, by area key: lots, people, documents, requests, ...). By role
    group and phone/computer, kept 13 months, in the CSV export with the usual masking.
  - Words in a new `SearchWord` table (day, word, found, count; nothing else), one upsert
    per word, cleaned before storing: lower-cased, trimmed, anything with a digit (numbers,
    house/lot/account numbers, phone-like text), an `@` (email) or not plainly a word (web
    addresses, codes) dropped; each word once; at most 8 per search. Kept 90 days
    (the existing daily `prune_site_use` job deletes them).
  - "Opened": a page opened with a same-site Referer from the search page whose path was a
    result of the person's last search (paths held in their own session until their next
    search; no ids or text go into the counts).
  - Nothing is recorded when `SITE_USE_RECORDING` is off, while previewing as an owner or
    demo-switched, for short/empty searches, or for HTMX fragments.
- **Site use page**: a Search section (board only, `analytics.view`, as the page): searches
  in the range; share with no results; share where a result was opened; results opened by
  type (area label); searches per day by role and by phone/computer (`shown_parts`); the
  words searched and the words of searches that found nothing, each shown only when 3 or
  more searches used it (top 50). Shares are hidden (en dash) when the part or the rest is
  under 3 (`shown_split`). Words are not filtered by role/device (not stored with them) and
  the page says so; words older than 90 days are never shown.
- **Clarity**: already off on any address with a query string; new end-to-end test with
  Clarity on that `/search/?q=...` loads no Clarity and keeps the site's CSP.
- Wording: Site use subtitle, the Settings hub description and the setup wizard's Site use
  step now mention searches and the 90-day words; job health label shortened to
  "Deleting old site use counts and search words". `docs/claude/security.md` has the rule.

## Owner choices made (conservative)

- Words are never in the CSV export (page only, and only at 3+).
- Words are stored without role or device (so the role/device filters do not narrow them).
- Words containing any digit are dropped whole (e.g. "A12345"), not stripped of digits.
- Opened-result types are the search areas' own labels (Homes, People, Documents,
  Requests, Pages, Help, ...).
- No new setting: the existing Site use recording switch governs search insight, so the
  setup wizard step text was updated rather than adding a setting.

## regression/ids/unit.yaml (new lines, unnumbered)

40 node ids, all in `analytics/tests/test_search_insight.py`:

```
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[case-and-spaces]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[each-word-once]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[house-number]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[lot-number]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[email]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[phones]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[phone-word]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[account-number]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[web-address]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[punctuation]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[apostrophe-and-hyphen]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[too-short]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[too-long]"
"analytics/tests/test_search_insight.py::test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones[at-most-8]"
"analytics/tests/test_search_insight.py::test_a_search_records_its_cleaned_words_and_counts_by_role_and_device"
"analytics/tests/test_search_insight.py::test_no_person_account_or_lot_is_stored_with_a_word_or_count"
"analytics/tests/test_search_insight.py::test_a_search_with_no_results_is_counted_and_its_words_kept_apart"
"analytics/tests/test_search_insight.py::test_a_too_short_or_empty_search_is_not_counted"
"analytics/tests/test_search_insight.py::test_words_are_written_with_one_upsert_per_day"
"analytics/tests/test_search_insight.py::test_opening_a_result_counts_once_per_search_and_by_type"
"analytics/tests/test_search_insight.py::test_a_board_member_opening_a_home_counts_as_a_home"
"analytics/tests/test_search_insight.py::test_opening_without_a_search_counts_nothing"
"analytics/tests/test_search_insight.py::test_nothing_is_recorded_when_site_use_is_off"
"analytics/tests/test_search_insight.py::test_the_board_previewing_as_an_owner_is_not_counted"
"analytics/tests/test_search_insight.py::test_a_failed_word_write_never_breaks_the_search"
"analytics/tests/test_search_insight.py::test_logs_and_audit_carry_no_search_text"
"analytics/tests/test_search_insight.py::test_a_word_is_shown_only_when_3_or_more_searches_used_it"
"analytics/tests/test_search_insight.py::test_small_numbers_are_hidden_in_the_search_section"
"analytics/tests/test_search_insight.py::test_no_results_and_opened_shares"
"analytics/tests/test_search_insight.py::test_the_page_shows_the_search_section"
"analytics/tests/test_search_insight.py::test_the_csv_export_includes_search_counts_but_no_words"
"analytics/tests/test_search_insight.py::test_only_the_board_sees_the_search_section[owner]"
"analytics/tests/test_search_insight.py::test_only_the_board_sees_the_search_section[manager]"
"analytics/tests/test_search_insight.py::test_only_the_board_sees_the_search_section[auditor]"
"analytics/tests/test_search_insight.py::test_only_the_board_sees_the_search_section[sysadmin]"
"analytics/tests/test_search_insight.py::test_only_the_board_sees_the_search_section[arc]"
"analytics/tests/test_search_insight.py::test_words_are_deleted_after_90_days_and_counts_kept_13_months"
"analytics/tests/test_search_insight.py::test_the_daily_job_deletes_old_words"
"analytics/tests/test_search_insight.py::test_words_older_than_90_days_are_not_shown_even_if_not_yet_deleted"
"analytics/tests/test_search_insight.py::test_clarity_never_loads_on_the_search_page_with_a_query"
```

## regression/manual.yaml

```yaml
- key: search insight on site use
  check: "On a test box with fictional data, run several searches as an owner (phone) and a board member (desktop), some finding nothing, open a few results; next day Site use shows the Search section with searches per day by role and device, the no-results and opened shares, results opened by type, and only words used in 3 or more searches; a search with an email address, phone number or house number shows none of those in the word lists; it reads clearly at 390 px (MAN-590)."
  steps: "Test box; owner and board logins; search e.g. 'pool' three times, 'zzqx' three times, 'pat@example.com 610-555-0142 12 Maple'; open a result; board, Settings, Site use, Search section on desktop and at 390 px."
  last: "not done yet"
```

## CHANGELOG lines

- Site use has a Search section for the board: how many searches are made each day by role and on phones or computers, how many find nothing, how often a result is opened and which kind (home, person, document, request and so on), and the words people search for.
- Search words are kept lower-cased with numbers, email addresses and phone numbers removed before anything is saved, are shown only when 3 or more searches used the same word, never record who searched, and are deleted after 90 days; search counts are kept 13 months like the rest of Site use.

## Tests run

- `pytest analytics` (all of Site use plus the 40 new tests): 76 passed.
- Every test that mentions a page, template, wording or list I changed (analytics, Clarity, all setup wizard tests, core search, URL matrix, US English, menus/navigation, health, walkthroughs 05x, monitoring, addresses, regression simulation): 2661 passed, 0 failed.
- `python3 regression/run.py --stage ci`: 14 passed, 0 failed.
- `ruff check analytics core community/setup.py` and `ruff format --check`: clean. `ruff check .` reports one E501 that is already on main (`community/tests/test_config_transfer.py:32`), not touched here.

## Left undone / notes for the integrator

- `regression/catalogue/search_insight_078.yaml` references the new unit ids and the manual
  key `search insight on site use`; the catalogue check will pass once the ids and the
  manual entry above are added.
- Migration `analytics/0002_search_insight` (choices on DailyCount.kind; new SearchWord).

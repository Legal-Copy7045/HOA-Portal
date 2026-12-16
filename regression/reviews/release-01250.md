# Security review: release 0.125.0 (`v0.119.1..claude/project-thread-m9d9x0`)

Release 0.125.0 (owner 2026-12-16, D-TAX-FORM): the tax worksheet states the federal form the association files (rule `tax.federal_form`), adds the 85% residential-lots test (rule `tax.nonresidential_lots`), labels each figure with its box or line on the 2026 Form 1120-H and links the IRS form. Three independent read-only reviewers (bugs, claims scoped to the change, exposure) on the diff against main 0.119.1.

**Counts:** high 0, medium 0, low 4, info 6. Claims: all held (52 portal claims, the CHANGELOG entry, D-TAX-FORM, files nothing, no TIN). bandit (ledger/books, community): no issues. pip-audit --strict: no known vulnerabilities.

## Fixed in 0.125.0

- **EXP-001 (low):** a Unicode digit such as "²" in "Lots not for residences" passed `isdigit()` and made `int()` fail on the worksheet, its downloads and the year close. Lot numbers are now ASCII digits only, and the rule refuses anything but lot numbers when saved (`LOT_NUMBER_RULES`). Tests `test_only_plain_lot_numbers_are_saved`, `test_a_lot_number_list_takes_only_lot_numbers`.
- **BUG-001 (low):** a share between 84.5% and 85% read "85% · Fail". The percent is rounded down. Test `test_a_failing_share_never_reads_as_85_percent`.
- **BUG-003 (low):** the heading named Form 1120-H above the warning that it is not available. In a failing year the heading is just "Federal tax return". Test `test_a_failing_year_heading_names_no_form_and_the_csv_has_the_link`.
- **BUG-004 (info):** ranges and suffixed entries were silently ignored. They are refused on save, and a number with no lot is shown beside the 85% test ("not lots here").
- **BUG-005 (info):** a board that records Form 1120 no longer gets the 1120-H test items at year close. Test `test_a_recorded_form_1120_raises_no_close_items`.
- **SEC-001 (info):** the CSV now carries the IRS form link too.
- **SEC-002 (info):** the comparison text says the board records the form; the portal files nothing.

## Accepted

- **BUG-002 (low):** an earlier year's worksheet reads today's form choice and lots (as the tax rate rule already did). Closed years keep their year-end package as filed; a "from fiscal year" for the choice can come later if the board ever changes form.

## Exposure

EXP-002, EXP-003 (info, no change): the page and downloads stay board and auditor only; board-entered text is escaped on the page, never written to the PDF or CSV unescaped, and CSV cells go through `safe_cell`; the irs.gov link is a constant with `noopener noreferrer`, needs no CSP change and the server makes no outbound request.

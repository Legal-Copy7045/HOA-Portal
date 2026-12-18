# Historic data exchange format (version 2)

The contract between any tool that exports the association's pre-portal history (for
example the "Where our money stands" spend analysis built from the management company's
monthly reports) and the portal's **Historic data import**. Both sides follow this file.
Version 2 (owner decision 2026-11-29, D139) adds the reporting basis and the reconciling
items; **version 1 packages are still accepted** (see [Version 1](#version-1-still-accepted)).

Data stays out of the repository: real figures live only in the exported files and the
portal on the association's server. **No personal data**: no owner names, home addresses,
account numbers, phone numbers or emails anywhere in the files.

## Package

One `.zip` named `historic-<from YYYY-MM>-<to YYYY-MM>.zip` holding UTF-8 CSV files with a
header row (comma separated, `"` quoting, `.` decimal point, no thousands separators,
amounts as positive decimals with exactly two places unless a file or kind says otherwise
(see [Credits and reversals](#credits-and-reversals-signed-lines) and `reconciling.csv`),
`YYYY-MM` months, `YYYY-MM-DD` dates) and a `manifest.json`. An `.xlsx` with one sheet per
CSV (same names and columns) and a `manifest` sheet is accepted too. Files that have no
data may be left out.

| File | One row per | Columns |
|---|---|---|
| `lines.csv` | income or spending line in a month | `row_id, month, fund, kind, category_code, category_name, amount, description, source_ref` |
| `balances.csv` | bank account at a month end | `row_id, month, account, as_of, bank_balance` |
| `budgets.csv` | budget line (per month, or annual) | `row_id, fiscal_year, month, fund, kind, category_code, category_name, amount` |
| `collections.csv` | month | `row_id, month, homes_total, homes_billed, homes_paid, assessment_amount, prepaid_total, prepaid_homes, owed_total` |
| `reconciling.csv` | item explaining a fund's bank against its books at a month end (version 2, optional) | `row_id, month, fund, item, amount, description, source_ref` |
| `manifest.json` | package | see below |

Values:

- `fund`: `operating` or `reserve`. `account`: `operating` or `reserve` (bank accounts).
- `kind`: `income`, `expense`, or `transfer_in` / `transfer_out` (between funds; a transfer
  appears once on each side with the same `source_ref`).
- `category_code`: a short stable code for the category as the source names it (e.g.
  `lawn-care`, `snow-removal`, `insurance`, `management`, `admin-fees`, `assessments`,
  `initiation-fees`, `interest`, `reimbursements`, `other`). The portal maps each code to its
  chart of accounts once and remembers the mapping. `category_name` is the source's label.
- `month` in `budgets.csv`: `1`–`12`, or empty for an annual amount spread evenly.
- `source_ref`: where the figure came from (e.g. `Management company monthly report 2026-10 p.3`).
  It is shown to the board as evidence; it may name the management company, never a person.
- `bank_balance` may carry a minus sign (an overdrawn account).
- `amount` in `lines.csv` may carry a minus sign on an `income` or `expense` line only: a
  credit or reversal of that category (below). `budgets.csv` and `collections.csv` stay
  positive-only.

### Credits and reversals (signed lines)

Owner decision 2026-11-29 (D139). The management company's reports contain credits and
reversals: negative expenses and negative income. They are coded **on their own category,
with a negative amount**, never as a positive amount on the opposite kind (that would
inflate both income and spending).

- Applies to `lines.csv` (and the workbook's `lines` sheet), kind `income` or `expense`.
- `amount`: an optional leading minus, exactly two decimal places, no `+`, no thousands
  separators, and **never zero** (`0.00` and `-0.00` are refused: leave the line out).
- `transfer_in` and `transfer_out` stay positive-only and refuse a minus sign as before.
- A negative amount lowers its category's total for the month and the year, so a category
  can show a lower total, or a total below zero, which the portal shows as such. In the
  bank-against-books check a negative expense raises the books' closing and a negative
  income lowers it (flows are income − spending).
- The import preview and review list every negative line under "Credits and reversals
  (N)" (month, fund, kind, category, amount, description, source) before the board
  imports. Re-imports work by `row_id` as always: a row whose amount changes sign is a
  changed value, offered as a correction.

```csv
row_id,month,fund,kind,category_code,category_name,amount,description,source_ref
lines:2026-02:operating:expense:snow-removal:1,2026-02,operating,expense,snow-removal,Snow removal,4100.00,February plowing,Management company monthly report 2026-02 p.3
lines:2026-03:operating:expense:snow-removal:1,2026-03,operating,expense,snow-removal,Snow removal,-2050.00,February charge partly backed out,Management company monthly report 2026-03 p.3
lines:2026-03:operating:expense:insurance:1,2026-03,operating,expense,insurance,Insurance,-893.75,Premium reclassified to prepaid,Management company monthly report 2026-03 p.3
lines:2026-03:operating:income:other:1,2026-03,operating,income,other,Miscellaneous income,-24.73,Miscellaneous income reversed,Management company monthly report 2026-03 p.2
```

**Version.** Signed income and expense lines are part of format version 2 **from portal
0.51.0**; the manifest's `version` stays `2`. Older portals refuse a signed line with a
plain message ("amounts are written as positive decimals..."), so an exporter should
check the portal's version (shown on System administration) before sending signed lines to it.

### `reconciling.csv` (version 2)

Why a fund's bank balance differs from its books at a month end, one row per item.

- `item`: one of `receivables`, `payables`, `prepaids`, `uncleared_checks`,
  `deposits_in_transit`, `interfund` (the interfund due-to / due-from accounts), `equity`,
  `other`. An exporter that sends interfund amounts as `other` with a description is
  accepted.
- `amount`: a **signed** decimal with exactly two places (`-12.50`, `350.00`, `0.00`; no
  `+`, no thousands separators). **Positive means the bank is higher than the books** for
  that fund at that month end. Besides this file, a signed amount is allowed only on an
  overdrawn `bank_balance` and on an income or expense line (a credit or reversal, from
  0.51.0); a minus sign anywhere else is refused. Unlike a line, a reconciling amount may
  be `0.00`.
- `description` and `source_ref`: as in `lines.csv`, and refused the same way when they
  look like personal data.
- **Each reconciling amount is the month's change (movement), not the outstanding
  position; opening is the previous month's bank balance.** For example, interfund moving
  from +2,380.00 at one month end to −2,948.00 at the next is one row of −5,328.00 in the
  later month, and the rows of a month are the changes in receivables, prepaids, payables
  and the other items during that month.

### `row_id` — what makes re-importing safe

Every row has a `row_id` that is **stable across exports**: exporting the same source again
must give the same `row_id` for the same figure. Build it from the row's identity, not its
position: e.g. `lines:2026-10:operating:expense:lawn-care:1` (the last part numbers several
lines of the same category in the same month in source order), `balances:2026-10:reserve`,
`budgets:2026:3:operating:expense:snow-removal`, `collections:2026-10`,
`reconciling:2026-10:operating:receivables:1`.

The portal's import, for each row of every file (`reconciling.csv` included):

- **New `row_id`** → added.
- **Same `row_id`, same values** → skipped (already imported). Importing the same package, or
  a later package that overlaps earlier months, only ever adds the new rows.
- **Same `row_id`, different values** → *not* overwritten: shown as a correction for a board
  member to accept (kept as a new version with a reason; the earlier value stays on record)
  or reject.
- **`row_id` missing from a later package** → nothing is deleted; listed as "not in this
  export" for information.

## `manifest.json`

```json
{
  "format": "hoa-historic",
  "version": 2,
  "basis": "accrual",
  "association": "Example Homeowners' Association",
  "source": "Management company monthly financial reports",
  "period_start": "2023-10",
  "period_end": "2026-10",
  "generated_at": "2026-11-29T03:50:00Z",
  "generated_by": "spend-analysis export",
  "unaudited": true,
  "files": {
    "lines.csv": {"rows": 412, "sha256": "…"},
    "balances.csv": {"rows": 74, "sha256": "…"},
    "reconciling.csv": {"rows": 58, "sha256": "…"}
  }
}
```

- `version`: `2` (or `1`, below). Any other version is refused.
- `basis` (version 2, **required**): `accrual` or `modified_cash`, exactly so (lower case).
  Missing, empty or anything else refuses the package with a plain message.
- `files`: every CSV in the package, `reconciling.csv` included, with its row count and
  SHA-256.

The import checks the format, the version, the basis, every file's row count and SHA-256,
and refuses the package if they do not match. In the workbook the manifest is a sheet of
key / value rows (`format`, `version`, `basis`, the period, the labels, and each sheet's
row count under its CSV name, e.g. `reconciling.csv`); a workbook carries no SHA-256 per
sheet, and the workbook's own SHA-256 is recorded.

## Checks the import makes (and an exporter can make first)

- **Bank against books**, for each fund and month that has an opening and a closing bank
  balance:
  - opening = the previous month's bank balance (the version 1 rule; the previous
    month's reconciling items play no part, since each item is that month's change);
  - books closing = opening + income + transfers in − spending − transfers out;
  - difference = bank balance − books closing − the sum of this month's reconciling items.

  Within $0.01 the month is shown as **reconciled**. Otherwise it is shown as
  "accrual against bank: $X unexplained" (for a `modified_cash` package "modified cash
  against bank", for version 1 "books against bank (basis not stated)"). A difference is
  shown, **never refused and never plugged**: the import adds no balancing figure. Without
  reconciling items this is the version 1 check (opening + money in and out = closing bank
  balance).
- A board member may **note** an unexplained month with a reason (e.g. "rounding: the
  reserve page reports interest in whole dollars"), several at once, or all differences
  under $1 as rounding with one confirmation. Each fund's month gets its own append-only
  note (who, when, the reason, the difference it was made on). A note changes no figure;
  it holds while the difference stays the same.
- The import summary says "N months differ before explanations, M after, K noted" (each
  fund's month counted once).
- A fund balance below zero is flagged for an explanation (e.g. reserve, Jun–Dec 2025).
- Months are continuous from `period_start` to `period_end`.
- At go-live, the last historic month's closing balances should equal the portal's opening
  balances.

## The basis of every month

Every imported month carries its basis: the basis its package's manifest states
(`accrual` or `modified_cash`), or "not stated" for a version 1 package. A later package
stating a basis records it for the months it covers (the preview says when that changes a
month's basis); a version 1 package never replaces a stated basis. Wherever historic
figures sit next to the portal's own (Where our money stands, Finance insights, their
charts and tables), the basis of each side is shown, and the pages say when they differ.

## Version 1 (still accepted)

A version 1 package is the same without `basis` and without `reconciling.csv`:
`"version": 1`, the four files `lines.csv`, `balances.csv`, `budgets.csv` and
`collections.csv`. It is accepted; its months carry "basis not stated", and since it has
no reconciling items, every difference is shown as unexplained. A version 1 manifest that
lists `reconciling.csv` is refused (that file is part of version 2).

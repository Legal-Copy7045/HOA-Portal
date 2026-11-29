# Historic data exchange format (version 1)

The contract between any tool that exports the association's pre-portal history (for
example the "Where our money stands" spend analysis built from the management company's
monthly reports) and the portal's **Historic data import**. Both sides follow this file.

Data stays out of the repository: real figures live only in the exported files and the
portal on the association's server. **No personal data**: no owner names, home addresses,
account numbers, phone numbers or emails anywhere in the files.

## Package

One `.zip` named `historic-<from YYYY-MM>-<to YYYY-MM>.zip` holding UTF-8 CSV files with a
header row (comma separated, `"` quoting, `.` decimal point, no thousands separators,
amounts as positive decimals with exactly two places, `YYYY-MM` months, `YYYY-MM-DD` dates)
and a `manifest.json`. An `.xlsx` with one sheet per CSV (same names and columns) is accepted
too. Files that have no data may be left out.

| File | One row per | Columns |
|---|---|---|
| `lines.csv` | income or spending line in a month | `row_id, month, fund, kind, category_code, category_name, amount, description, source_ref` |
| `balances.csv` | bank account at a month end | `row_id, month, account, as_of, bank_balance` |
| `budgets.csv` | budget line (per month, or annual) | `row_id, fiscal_year, month, fund, kind, category_code, category_name, amount` |
| `collections.csv` | month | `row_id, month, homes_total, homes_billed, homes_paid, assessment_amount, prepaid_total, prepaid_homes, owed_total` |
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

### `row_id` — what makes re-importing safe

Every row has a `row_id` that is **stable across exports**: exporting the same source again
must give the same `row_id` for the same figure. Build it from the row's identity, not its
position: e.g. `lines:2026-10:operating:expense:lawn-care:1` (the last part numbers several
lines of the same category in the same month in source order), `balances:2026-10:reserve`,
`budgets:2026:3:operating:expense:snow-removal`, `collections:2026-10`.

The portal's import, for each row:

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
  "version": 1,
  "association": "Oak Creek Farms Homeowners' Association",
  "source": "Management company monthly financial reports",
  "period_start": "2023-10",
  "period_end": "2026-10",
  "generated_at": "2026-11-29T03:50:00Z",
  "generated_by": "spend-analysis export",
  "unaudited": true,
  "files": {
    "lines.csv": {"rows": 412, "sha256": "…"},
    "balances.csv": {"rows": 74, "sha256": "…"}
  }
}
```

The import checks the format and version, every file's row count and SHA-256, and refuses
the package if they do not match.

## Checks the import makes (and an exporter can make first)

- For each fund and month: opening balance + income + transfers in − spending − transfers
  out = closing bank balance, within $0.01. Differences are shown, not refused.
- A fund balance below zero is flagged for an explanation (e.g. reserve, Jun–Dec 2025).
- Months are continuous from `period_start` to `period_end`.
- At go-live, the last historic month's closing balances should equal the portal's opening
  balances.

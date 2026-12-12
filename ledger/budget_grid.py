"""The budget page's month grid, shaped for display (owner, 2026-11-29: "can we
get rid of the scroll bars").

Pure presentation over ``services.budget_vs_actual`` and
``budget_versions.summary``: every figure is the report's own integer cents.
The only rounding is the whole-dollar text of a month or quarter cell
(``dollars``); its exact amount goes in the cell's ``title`` and every total
keeps its cents. The template renders months, quarters and phone cards from
these rows and CSS container queries show the one that fits (``need_class``),
so nothing is cut off behind a scroll bar.
"""

from __future__ import annotations

import calendar
import datetime

from core.money import format_cents

QUARTERS = ("Q1", "Q2", "Q3", "Q4")
# Widths (rem) a grid may need before its twelve months are shown; site.css has
# one rule per step ("Budget grid"). Wider than the last step: quarters always.
NEED_STEPS = tuple(range(40, 91))
# Measured at 1170 px (Chromium, system font) and rounded up so the estimate
# errs towards quarters: rem per character and per cell of a month amount
# (.74rem tabular digits), of a total (.78rem, cents), and the line name.
MONTH_CHAR_REM, MONTH_CELL_REM = 0.43, 0.4
TOTAL_CHAR_REM, TOTAL_CELL_REM = 0.47, 0.45
NAME_REM = 5.6


def dollars(cents: int) -> str:
    """Whole dollars for a month cell: $416.66 -> "$417" (half away from zero)."""
    whole = (abs(cents) + 50) // 100
    sign = "-" if cents < 0 and whole else ""
    return f"{sign}${whole:,}"


def quarter_sums(values: list[int]) -> list[int]:
    """Four sums of three fiscal months each, in exact cents."""
    return [sum(values[q * 3 : q * 3 + 3]) for q in range(4)]


def _month_label(y: int, m: int) -> dict:
    return {"short": calendar.month_abbr[m], "long": f"{calendar.month_name[m]} {y}"}


def _quarter_label(months: list[tuple[int, int]], q: int) -> dict:
    (y1, m1), (y3, m3) = months[q * 3], months[q * 3 + 2]
    span = f"{calendar.month_abbr[m1]}\u2013{calendar.month_abbr[m3]}"
    years = f"{y1}" if y1 == y3 else f"{y1}\u2013{y3}"
    return {"short": QUARTERS[q], "span": span, "long": f"{span} {years}"}


def _cell(planned: int, actual: int | None, reached: bool) -> dict:
    return {
        "planned": planned,
        "planned_text": dollars(planned),
        "planned_exact": format_cents(planned),
        "actual": actual,
        "actual_text": dollars(actual) if actual is not None else "",
        "actual_exact": format_cents(actual) if actual is not None else "",
        # Months not reached yet show the plan alone (their actual is zero);
        # a month reached, or one with anything recorded, shows its actual.
        "show_actual": actual is not None and (reached or actual != 0),
    }


def need_rem(month_texts: list[str], total_columns: list[list[str]]) -> float:
    """The width (rem) twelve month cells need beside the line name and the
    total columns, from the longest amount text in each."""
    month_chars = max((len(t) for t in month_texts), default=4)
    need = NAME_REM + 12 * (month_chars * MONTH_CHAR_REM + MONTH_CELL_REM)
    for column in total_columns:
        chars = max((len(t) for t in column), default=6)
        need += chars * TOTAL_CHAR_REM + TOTAL_CELL_REM
    return need


def need_class(month_texts: list[str], total_columns: list[list[str]]) -> str:
    """The CSS class naming the smallest step at least as wide as the grid
    needs; months show only in a container that wide."""
    need = need_rem(month_texts, total_columns)
    for step in NEED_STEPS:
        if need <= step:
            return f"bg-need-{step}"
    return "bg-need-max"


def lines(report: dict, today: datetime.date) -> dict:
    """Budget lines by month and by quarter, planned and actual in one row."""
    months = report["months"]
    reached = [(y, m) <= (today.year, today.month) for y, m in months]
    q_reached = [reached[q * 3] for q in range(4)]
    rows, texts, budget_texts, variance_texts = [], [], [], []
    # Owner 2026-12-12: income first, then the expenses, the reserve
    # contribution last (the order the budget is read in).
    ordered = sorted(
        report["rows"],
        key=lambda r: (
            getattr(r["line"], "kind", "") != "income",
            bool(getattr(r["line"], "role", "")),
        ),
    )

    def group(r):
        line = r["line"]
        if getattr(line, "kind", "") == "income":
            return "income"
        return "reserve" if getattr(line, "role", "") else "expense"

    previous = None
    for r in ordered:
        planned, actual = r["planned"], r["actual"]
        # A line between the income, the expenses and the reserve contribution.
        this_group = group(r)
        group_start = previous is not None and this_group != previous
        previous = this_group
        cells = [_cell(planned[i], actual[i], reached[i]) for i in range(12)]
        qp, qa = quarter_sums(planned), quarter_sums(actual)
        rows.append(
            {
                "line": r["line"],
                "group": this_group,
                "group_start": group_start,
                "months": cells,
                "quarters": [_cell(qp[q], qa[q], q_reached[q]) for q in range(4)],
                "by_month": [{"label": _month_label(*months[i]), **cells[i]} for i in range(12)],
                "planned_total": r["planned_total"],
                "actual_total": r["actual_total"],
                "variance": r["variance"],
            }
        )
        texts += [c["planned_text"] for c in cells] + [c["actual_text"] for c in cells]
        budget_texts += [format_cents(r["planned_total"]), format_cents(r["actual_total"])]
        variance_texts.append(format_cents(r["variance"]))
    # WD-BOARD-038: a year not started yet has nothing to compare, so no
    # variance column (it only repeated the budget as a negative).
    started = any(reached)
    return {
        "month_labels": [_month_label(y, m) for y, m in months],
        "quarter_labels": [_quarter_label(months, q) for q in range(4)],
        "rows": rows,
        "started": started,
        "need": need_class(texts, [budget_texts, variance_texts] if started else [budget_texts]),
    }


BALANCE_ROWS = (
    ("income", "income_total", "Operating income", ""),
    ("expense", "expense_total", "Operating expenses", ""),
    ("reserve", "reserve_total", "Reserve contribution (equity, to the reserve account)", ""),
    (
        "reserve_income",
        "reserve_income_total",
        "Capital contributions (reserve fund income, apart)",
        "budget-capital-reserve",
    ),
    ("net", "net_total", "Left over (zero when balanced)", "budget-net"),
    ("month_totals", None, "Total per month (all lines)", ""),
)


def balance(bal: dict, months: list[tuple[int, int]], align: dict | None = None) -> dict:
    """The operating budget by month and by quarter (D115), one row per figure.
    ``align``: the line grid above (``lines``), whose months-or-quarters
    choice and Variance column this one follows so the columns line up
    (owner 2026-12-12)."""
    rows, texts, total_texts = [], [], []
    for key, total_key, label, testid in BALANCE_ROWS:
        if key == "reserve_income" and not bal.get(total_key):
            continue  # only when the budget has reserve-bound capital contributions
        values = bal[key]
        cells = [_cell(values[i], None, False) for i in range(12)]
        total = bal[total_key] if total_key else None
        rows.append(
            {
                "key": key,
                "label": label,
                "testid": testid,
                "muted": key == "month_totals",
                "group_start": key == "net",
                "months": cells,
                "quarters": [_cell(c, None, False) for c in quarter_sums(values)],
                "by_month": [{"label": _month_label(*months[i]), **cells[i]} for i in range(12)],
                "total": total,
            }
        )
        texts += [c["planned_text"] for c in cells]
        if total is not None:
            total_texts.append(format_cents(total))
    return {
        "month_labels": [_month_label(y, m) for y, m in months],
        "quarter_labels": [_quarter_label(months, q) for q in range(4)],
        "rows": rows,
        "need": align["need"] if align else need_class(texts, [total_texts]),
        "started": bool(align and align.get("started")),
    }

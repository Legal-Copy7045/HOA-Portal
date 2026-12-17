"""The draft budget's line edit forms (owner, 2026-11-29: seasonal lines).

Each line shows its name, its year and twelve month boxes labelled by the
fiscal year's months, with "Left to place" rendered here from the same rule
the page's script uses (``budget_versions.placement``), so it reads without
script too. A refused save comes back with what was typed (``typed``).

Type and Category (owner, 2026-11-30: "just one category for the right
type"): every form that adds or edits a line has a Type (the model's
``kind``) and ONE Category select. Its options carry their list in the value
(``income:<source>``, ``expense:<category id>``) so the server takes only the
list matching the Type and refuses the other (``resolve``). Without script the
select shows both lists under their own group headings, the line's type
first; ``static/js/budget-line.js`` keeps only the options for the chosen
Type and swaps them when it changes.
"""

from __future__ import annotations

import calendar

from core.money import format_cents, parse_cents
from ledger import budget_versions
from ledger.models import IncomeSource, LineKind
from ledger.services import LedgerError

INCOME = "income:"
EXPENSE = "expense:"
NEEDS = {
    LineKind.EXPENSE: "Expense lines need an expense category.",
    LineKind.INCOME: "Income lines need an income source.",
}

TONES = {
    "even": "neutral",
    "total": "neutral",
    "left": "info",
    "over": "warning",
    "placed": "success",
}


def _plain(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100}.{cents % 100:02d}"


def _parse(text: str) -> int | None:
    try:
        return parse_cents(text) if (text or "").strip() else None
    except ValueError:
        return None


ACCOUNT = "a"  # expense:a<chart account id>: an account not yet an expense line


def _income_options() -> list[tuple[str, str]]:
    """The income sources, each with the chart account its money is booked to
    (owner 2026-12-16: the budget's categories are the chart's)."""
    from ledger.models import FEE_INCOME_KEYS, AccountingSetup

    gl = AccountingSetup.get().accounts()
    accounts = {
        IncomeSource.ASSESSMENTS: gl.get("assessment"),
        IncomeSource.RESALE_FEES: gl.get("resale_fee"),
        IncomeSource.SPECIAL: gl.get("special_assess"),
        IncomeSource.OTHER: "every other owner fee and income without a line of its own",
        # D-FEES: each fee's own account.
        **{source: gl.get(keys[0]) for source, keys in FEE_INCOME_KEYS.items()},
    }
    out = []
    for value, label in IncomeSource.choices:
        where = accounts.get(value)
        out.append((f"{INCOME}{value}", f"{label} · {where}" if where else label))
    return out


def _expense_groups(keep=None) -> list[tuple[str, list[tuple[str, str]]]]:
    """The chart's operating expense accounts under their headings
    (``chart.budget_expense_groups``); an edited line keeps its current
    category even if it is no longer offered."""
    from ledger import chart

    out, seen = [], set()
    for heading, items in chart.budget_expense_groups():
        options = []
        for account, line in items:
            if line is not None:
                seen.add(line.pk)
                options.append((f"{EXPENSE}{line.pk}", account.label))
            else:
                options.append((f"{EXPENSE}{ACCOUNT}{account.pk}", account.label))
        out.append((heading, options))
    if keep is not None and keep.pk not in seen:
        out.insert(0, ("This line's category", [(f"{EXPENSE}{keep.pk}", str(keep))]))
    return out


def category_groups(kind: str = LineKind.EXPENSE, keep=None) -> list[tuple[str, list]]:
    """The one Category select's lists: the chart's expense accounts under
    their headings and the income sources, the list for ``kind`` first."""
    income = [("Income", _income_options())]
    expense = _expense_groups(keep)
    return income + expense if kind == LineKind.INCOME else expense + income


def category_value(line) -> str:
    if line.kind == LineKind.INCOME:
        return f"{INCOME}{line.income_source}" if line.income_source else ""
    return f"{EXPENSE}{line.category_id}" if line.category_id else ""


def resolve(kind: str, value: str, *, keep=None, actor=None, request=None, create=True):
    """(category, income_source) for a line of type ``kind`` from the one
    Category value; a value from the other list, or none, is refused with the
    message for the type. ``keep`` is an edited line's current category (kept
    even if since retired). A chart account not yet an expense line becomes
    one for ``actor`` (``chart.expense_line_for``); with ``create=False``
    (showing a refused form again) it is only checked, never made."""
    from operations.models import ExpenseCategory

    value = (value or "").strip()
    if kind == LineKind.INCOME:
        source = value[len(INCOME) :] if value.startswith(INCOME) else ""
        if source not in IncomeSource.values:
            raise LedgerError(NEEDS[LineKind.INCOME])
        return None, source
    if kind == LineKind.EXPENSE:
        pk = value[len(EXPENSE) :] if value.startswith(EXPENSE) else ""
        if pk.startswith(ACCOUNT) and pk[len(ACCOUNT) :].isdigit():
            # A chart account that is not yet an expense line: it becomes one.
            from ledger import chart

            account = chart.get(int(pk[len(ACCOUNT) :]))
            if account is None or (actor is None and create):
                raise LedgerError(NEEDS[LineKind.EXPENSE])
            if not create:
                return None, ""
            try:
                return chart.expense_line_for(account, actor=actor, request=request), ""
            except chart.ChartError as exc:
                raise LedgerError(str(exc)) from exc
        if not pk.isdigit():
            raise LedgerError(NEEDS[LineKind.EXPENSE])
        if keep is not None and keep.pk == int(pk):
            return keep, ""
        from ledger import chart

        # Only an expense line the list offers (its chart account is one a
        # budget may use): a forged or stale value naming a reserve or
        # retired account is refused (PR 187 review).
        offered = {
            line.pk for _account, line in chart.budget_expense_accounts() if line is not None
        }
        category = ExpenseCategory.objects.filter(active=True, pk=int(pk)).first()
        if category is None:
            raise LedgerError(NEEDS[LineKind.EXPENSE])
        if category.pk not in offered:
            raise LedgerError("Choose an expense account from the chart of accounts.")
        return category, ""
    raise LedgerError("Choose the line's type: income or expense.")


def typed_from(post) -> dict:
    """What a person typed into one line's form, to show it again."""
    return {
        "kind": post.get("kind", ""),
        "category": post.get("category", ""),
        "name": post.get("name", ""),
        "annual": (post.get("annual") or "").strip(),
        "months": [(post.get(f"m{i}") or "").strip() for i in range(1, 13)],
    }


def rows(lines, months: list[tuple[int, int]], typed: dict | None = None) -> list[dict]:
    """One form per line. ``typed`` maps a line's id to what was typed and
    the refusal: {"name", "annual", "months", "error"}."""
    typed = typed or {}
    out = []
    for line in lines:
        t = typed.get(line.pk)
        kind, category = line.kind, category_value(line)
        if t is not None and t.get("kind") in LineKind.values:
            kind, category = t["kind"], t.get("category", "")
        if t is None:
            name = line.name
            annual = _plain(line.annual_cents)
            values = [_plain(c) for c in line.month_cents] if line.month_cents else [""] * 12
        else:
            name, annual, values = t["name"], t["annual"], t["months"]
        p = budget_versions.placement(_parse(annual), [_parse(v) for v in values])
        out.append(
            {
                "line": line,
                "name": name,
                # A role line (the reserve contribution) keeps its type.
                "typed": not line.role,
                "kind": kind,
                "kinds": LineKind.choices,
                "category": category,
                "groups": category_groups(kind, keep=line.category),
                "annual": annual,
                "boxes": [
                    {
                        "n": i + 1,
                        "label": calendar.month_abbr[m],
                        "long": f"{calendar.month_name[m]} {y}",
                        "value": values[i],
                    }
                    for i, (y, m) in enumerate(months)
                ],
                "placed": p,
                "placed_text": budget_versions.placement_text(p),
                "placed_tone": TONES[p["state"]],
                "error": (t or {}).get("error", ""),
            }
        )
    return out


# --- New lines in a restatement (owner, 2026-11-30: "To restate a budget I need
# to be able to add lines") ------------------------------------------------------------------

NEW_ROWS = 3  # blank rows rendered for "Add another line" without script
MAX_NEW_ROWS = 30


def new_line_rows(typed: list[dict] | None = None) -> list[dict]:
    """The restatement's "Add a line" rows: what was typed (a refused
    restatement), topped up to ``NEW_ROWS`` blank rows."""
    rows = [dict(r) for r in (typed or [])]
    while len(rows) < NEW_ROWS:
        rows.append({"kind": LineKind.EXPENSE, "name": "", "annual": "", "category": ""})
    for n, row in enumerate(rows, 1):
        row["n"] = n
        row["kinds"] = LineKind.choices
        row["groups"] = category_groups(row.get("kind") or LineKind.EXPENSE)
        row.setdefault("error", "")
    return rows


def parse_new_lines(
    post, *, actor=None, request=None, create=True
) -> tuple[list[dict], list[dict], bool]:
    """(new_lines for ``budget_versions.restate``, the rows as typed, any
    refused). A row with no name, amount or category is blank and ignored;
    the category comes only from the list matching the row's Type.
    ``create=False`` checks the rows without making any expense line (a
    refused restatement shown again, full check 2026-12-17 BUG-001)."""
    specs, typed, refused = [], [], False
    for n in range(1, MAX_NEW_ROWS + 1):
        keys = [f"new{n}_{k}" for k in ("kind", "name", "annual", "category")]
        if not any(k in post for k in keys):
            continue
        row = {
            "kind": post.get(keys[0], "") or LineKind.EXPENSE,
            "name": (post.get(keys[1]) or "").strip(),
            "annual": (post.get(keys[2]) or "").strip(),
            "category": (post.get(keys[3]) or "").strip(),
        }
        if not (row["name"] or row["annual"] or row["category"]):
            continue
        typed.append(row)
        try:
            if not row["name"]:
                raise LedgerError("A new line needs a name.")
            cents = parse_cents(row["annual"]) if row["annual"] else 0
            if cents <= 0:
                raise LedgerError("A new line needs an amount for the year.")
            category, source = resolve(
                row["kind"], row["category"], actor=actor, request=request, create=create
            )
        except LedgerError as exc:  # before ValueError: LedgerError is one
            row["error"] = str(exc)
            refused = True
            continue
        except ValueError:
            row["error"] = "Check the amount: a number like 1200 or 416.66."
            refused = True
            continue
        specs.append(
            {
                "kind": row["kind"],
                "name": row["name"],
                "annual_cents": cents,
                "category": category,
                "income_source": source,
            }
        )
    return specs, typed, refused


# --- Restating an adopted budget (owner 2026-12-15: "Restating should open up
# the lines as they are today") -------------------------------------------------------------


def _restate_editable(line) -> bool:
    """Lines the board types in a restatement: not the reserve contribution
    (the rest) nor the assessment income (amount x homes x months)."""
    return not budget_versions.is_rest_line(line) and not (
        line.kind == LineKind.INCOME and line.income_source == IncomeSource.ASSESSMENTS
    )


def locked_months(budget) -> int:
    """How many of the fiscal year's months have begun: locked as budgeted
    (owner chose 2026-12-15, accounting practice)."""
    import datetime

    from django.utils import timezone

    from ledger.services import fiscal_months

    today = timezone.localdate()
    this = datetime.date(today.year, today.month, 1)
    return sum(1 for y, m in fiscal_months(budget.fiscal_year) if datetime.date(y, m, 1) <= this)


def restate_typed(post) -> dict:
    """What was typed into the restatement's line editor, by line id, to
    show it again after a refusal."""
    out = {}
    for key in post:
        if key.startswith("ry_"):
            pk = key[3:]
            if pk.isdigit():
                out[int(pk)] = {
                    "year": (post.get(key) or "").strip(),
                    "months": [(post.get(f"rm_{pk}_{n}") or "").strip() for n in range(1, 13)],
                }
    return out


def restated_months(budget, post, effective) -> dict[int, list[int]]:
    """Each editable line's twelve months as the restatement sets them: the
    month boxes from the effective month on when any was changed, else a
    changed year spread evenly over those months (the draft's rule). Months
    before the effective month keep their figures. Only changed lines."""
    from ledger.services import fiscal_months

    keys = fiscal_months(budget.fiscal_year)
    try:
        start = keys.index((effective.year, effective.month))
    except ValueError as exc:
        raise LedgerError("The effective month must be in the budget's fiscal year.") from exc
    out = {}
    for line in budget_versions.lines_of(budget):
        if not _restate_editable(line) or f"ry_{line.pk}" not in post:
            continue
        old = line.monthly_cents()
        typed = []
        for n in range(1, 13):
            raw = (post.get(f"rm_{line.pk}_{n}") or "").strip()
            if n - 1 < start or not raw:
                typed.append(old[n - 1] if n - 1 < start else 0)
                continue
            value = _parse(raw)
            if value is None or value < 0:
                raise LedgerError(f"{line.name}: enter each month as an amount like 125.00.")
            typed.append(value)
        months_changed = typed[start:] != old[start:]
        year = _parse(post.get(f"ry_{line.pk}") or "")
        if months_changed:
            if year is not None and year != line.annual_cents and year != sum(typed):
                raise LedgerError(
                    f"{line.name}: the months add up to {format_cents(sum(typed))} but the "
                    f"year says {format_cents(year)}. Change the months or the year, not both "
                    "(a changed year alone is spread over the open months)."
                )
            months = typed
        elif year is not None and year != line.annual_cents:
            months = budget_versions._restated_months(old, year, start)
        else:
            continue
        out[line.pk] = months
    return out


def restate_rows(budget, typed: dict | None, actuals: dict | None) -> list[dict]:
    """The restatement editor's lines: every line with its year and months,
    months that have begun locked (with what was actually spent or received
    beside them, read-only), the assessment income and the reserve
    contribution shown but not typed."""
    from ledger.services import fiscal_months

    typed = typed or {}
    actuals = actuals or {}
    months = fiscal_months(budget.fiscal_year)
    locked = locked_months(budget)
    out = []
    for line in budget_versions.lines_of(budget):
        old = line.monthly_cents()
        t = typed.get(line.pk)
        editable = _restate_editable(line)
        values = t["months"] if t and editable else [_plain(c) for c in old]
        actual = actuals.get(line.pk) or [None] * 12
        out.append(
            {
                "line": line,
                "editable": editable,
                "kind_label": line.get_kind_display(),
                "category_label": (
                    line.get_income_source_display()
                    if line.kind == LineKind.INCOME
                    else (line.category.name if line.category_id else "")
                ),
                "year": t["year"] if t and editable else _plain(line.annual_cents),
                "follows": (
                    "the rest of the assessment"
                    if budget_versions.is_rest_line(line)
                    else "the monthly amount x homes expected to pay"
                )
                if not editable
                else "",
                "boxes": [
                    {
                        "n": i + 1,
                        "label": calendar.month_abbr[m],
                        "long": f"{calendar.month_name[m]} {y}",
                        "value": values[i],
                        "locked": i < locked,
                        "actual": _plain(actual[i]) if i < locked and actual[i] is not None else "",
                    }
                    for i, (y, m) in enumerate(months)
                ],
            }
        )
    return out

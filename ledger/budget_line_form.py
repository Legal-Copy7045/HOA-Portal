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

from core.money import parse_cents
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


def _categories(keep=None):
    from operations.models import ExpenseCategory

    qs = ExpenseCategory.objects.filter(active=True)
    cats = list(qs.order_by("name"))
    if keep is not None and all(c.pk != keep.pk for c in cats):
        cats.append(keep)  # an edited line keeps its retired category
    return cats


def category_groups(kind: str = LineKind.EXPENSE, keep=None) -> list[tuple[str, list]]:
    """The one Category select's two lists, the list for ``kind`` first."""
    income = ("Income sources", [(f"{INCOME}{v}", label) for v, label in IncomeSource.choices])
    expense = ("Expense categories", [(f"{EXPENSE}{c.pk}", c.name) for c in _categories(keep)])
    return [income, expense] if kind == LineKind.INCOME else [expense, income]


def category_value(line) -> str:
    if line.kind == LineKind.INCOME:
        return f"{INCOME}{line.income_source}" if line.income_source else ""
    return f"{EXPENSE}{line.category_id}" if line.category_id else ""


def resolve(kind: str, value: str, *, keep=None):
    """(category, income_source) for a line of type ``kind`` from the one
    Category value; a value from the other list, or none, is refused with the
    message for the type. ``keep`` is an edited line's current category (kept
    even if since retired)."""
    from operations.models import ExpenseCategory

    value = (value or "").strip()
    if kind == LineKind.INCOME:
        source = value[len(INCOME) :] if value.startswith(INCOME) else ""
        if source not in IncomeSource.values:
            raise LedgerError(NEEDS[LineKind.INCOME])
        return None, source
    if kind == LineKind.EXPENSE:
        pk = value[len(EXPENSE) :] if value.startswith(EXPENSE) else ""
        if not pk.isdigit():
            raise LedgerError(NEEDS[LineKind.EXPENSE])
        if keep is not None and keep.pk == int(pk):
            return keep, ""
        category = ExpenseCategory.objects.filter(active=True, pk=int(pk)).first()
        if category is None:
            raise LedgerError(NEEDS[LineKind.EXPENSE])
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


def parse_new_lines(post) -> tuple[list[dict], list[dict], bool]:
    """(new_lines for ``budget_versions.restate``, the rows as typed, any
    refused). A row with no name, amount or category is blank and ignored;
    the category comes only from the list matching the row's Type."""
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
            category, source = resolve(row["kind"], row["category"])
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

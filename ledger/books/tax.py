"""Year-end tax documents (D71-tax): the Form 1120-H worksheet, the 1099
totals with an IRS IRIS upload file and recipient copies, and the filing
deadlines on Recurring deadlines.

Nothing is filed with any agency, and the IRS form itself is not filled in:
these are worksheets the tax preparer or a board member copies from. The
portal never stores full taxpayer identification numbers (the association's
EIN or a vendor's TIN): every TIN column is left empty for the person
completing the filing in IRIS (vendor tax forms, 0.55: only the TIN type and,
for board readers, the last four digits from the W-9 round, to match it).
Card payments are left out (the processor files Form 1099-K). Every figure
comes from the books (``statements``); the rate, the threshold and what does
not count towards the 90% test are rules with citations. Have the tax
preparer confirm the form and every figure.
"""

from __future__ import annotations

import csv
import datetime
import io
import re

from django.utils import timezone

from audit.services import record_event
from community.rules import rule, rule_with_citation
from core import needs, pdf
from core.lists import safe_cell
from core.money import format_cents
from core.policy import SYSTEM, require
from core.scoping import internal
from ledger.books import periods, statements

CAVEAT = "Worksheet only: confirm every figure with your tax preparer. The portal files nothing."
FORM_LABELS = {"1120h": "Form 1120-H", "1120": "Form 1120"}
# The IRS's current fillable form (owner 2026-12-16): the worksheet's boxes and
# lines follow it; copy each figure onto it.
FORM_URL = "https://www.irs.gov/pub/irs-pdf/f1120h.pdf"
ASSOCIATION_TYPE = "Residential real estate association"


def chosen_form() -> str:
    """The federal return the association files, for reminders and headings
    (rule ``tax.federal_form``; Aikido PR 186: one source for every place)."""
    chosen = rule("tax.federal_form")
    return FORM_LABELS.get(chosen if isinstance(chosen, str) else "", FORM_LABELS["1120h"])


def line_ref(n: str) -> str:
    """ "Box B" for the lettered boxes at the top of the form, else "Line 2"."""
    return f"Box {n}" if n.isalpha() else f"Line {n}"


def _user(actor):
    return None if actor is SYSTEM else actor


def _c(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}" if cents >= 0 else f"-{_c(-cents)}"


def _prefixes(text: str) -> list[str]:
    return [p for p in (text or "").replace(",", " ").split() if p]


def _matches(account: str, prefixes: list[str]) -> bool:
    return any(account.startswith(p) for p in prefixes)


# --- The first year: months before the books ------------------------------------------------------


@internal("books: the months a tax year is missing")
def missing_months(start: datetime.date, end: datetime.date) -> dict | None:
    """The months of ``start``..``end`` from before the books, or None when they cover it
    all (#655 point 3). ``history``: what the imported history holds for all of those
    months, never added to the worksheet by itself."""
    from ledger.books import funds

    first = funds.first_month()
    if first is None or first <= start or start > timezone.localdate():
        return None
    last = min(first - datetime.timedelta(days=1), end)
    span = (
        f"{start:%B}"
        if (start.year, start.month) == (last.year, last.month)
        else f"{start:%B} to {last:%B}"
        if start.year == last.year
        else f"{start:%B %Y} to {last:%B}"
    )
    out = {
        "months": f"{span} {last.year}",
        "from": f"{first:%B} {first.day}, {first.year}",
        "history": _history_for(start, last),
    }
    out["text"] = (
        f"The books start on {out['from']}, so {out['months']} "
        f"{'is' if ' to ' not in span else 'are'} not in these figures. Add what the "
        "association received and spent before then"
    )
    if out["history"]:
        h = out["history"]
        out["text"] += (
            f" (the imported history has {format_cents(h['income'])} received and "
            f"{format_cents(h['expense'])} spent)"
        )
    out["text"] += ", bank interest included, before you file."
    return out


def _history_for(start: datetime.date, last: datetime.date) -> dict | None:
    from ledger.historic import services as historic
    from ledger.historic.models import HistoricFile

    # A correction can move a row to another month, so the newest version comes first.
    newest = [
        r
        for r in historic.current_records(HistoricFile.LINES).values()
        if r.month and start <= r.month <= last
    ]
    months = {r.month for r in newest}
    day, wanted = start, set()
    while day <= last:
        wanted.add(day)
        day = periods.next_month(day)
    if not newest or wanted - months:
        return None
    totals = {"income": 0, "expense": 0}
    for r in newest:
        kind = r.values.get("kind")
        if kind in totals:
            totals[kind] += r.values.get("amount") or 0
    return totals


# --- Form 1120-H ---------------------------------------------------------------------------------


# Shown on the page, the CSV and the PDF beside the 90% test.
RESERVE_LINE = (
    "Moved to the reserve this year: not an expenditure, Treas. Reg. § 1.528-6(a) "
    "(left out of Boxes C and D; counted when the reserve spends it)"
)


@internal("books: form_1120h")
def form_1120h(fiscal_year: int) -> dict:
    """Form 1120-H line by line from the books, with the two qualification
    tests (IRC § 528(c)): at least 60% of gross income is exempt-function
    income, and at least 90% of expenditures are for acquiring, building,
    managing, maintaining and caring for association property (money moved
    to the reserve is not an expenditure until it is spent, Treas. Reg.
    § 1.528-6(a), so it is shown apart and left out of Boxes C and D); and the 85%
    test (Treas. Reg. § 1.528-4(c)): at least 85% of the lots are for
    residences. ``choice`` says which form the association files."""
    t = statements.tax_worksheet(fiscal_year)
    basis = t["basis"]  # the year's official basis (D138)
    start, end = periods.year_bounds(fiscal_year)
    stmt = statements.income_statement(start, end, basis=basis)
    from ledger.books.models import GLCategory

    interest_accounts = set(
        GLCategory.objects.filter(name__icontains="interest", kind="income").values_list(
            "account", flat=True
        )
    )
    interest = sum(c for a, c in t["other_income_rows"] if a in interest_accounts)
    # Insurance claim proceeds (0.55) repay the cost of a repair: kept out of
    # gross income here and shown apart for the preparer to confirm.
    proceeds_accounts = set(
        GLCategory.objects.filter(key="insurance_proceeds").values_list("account", flat=True)
    )
    proceeds = sum(c for a, c in t["other_income_rows"] if a in proceeds_accounts)
    other = t["other_income_cents"] - interest - proceeds
    gross = interest + other  # lines 1-7: income other than exempt-function income
    deductions = 0  # line 15: expenses directly connected with that income
    before = gross - deductions
    specific = min(10000, max(before, 0))  # line 18: $100 specific deduction
    taxable = max(before - specific, 0)
    rate_bp, rate_cite = rule_with_citation("tax.hoa_rate_bp")
    rate_bp = int(rate_bp if rate_bp is not None else 3000)
    tax = (taxable * rate_bp + 5000) // 10000  # rounded to the cent, half up
    # The 90% test.
    excluded = _prefixes(rule("tax.nonqualifying_accounts") or "")
    expense_rows = stmt["expense_rows"]
    reserves = max(
        0, -statements.income_statement(start, end, "operating", basis)["transfers_total"]
    )
    # Charges written off (0.55.0) are not money spent: a bad debt is income
    # that never came, so it is left out of both sides of the 90% test and
    # shown on its own line for the preparer.
    from ledger.books.closed_figures import accounts_of
    from ledger.models import AccountingSetup

    bad_debt_accounts = accounts_of("bad_debt", AccountingSetup.get().accounts())
    bad_debt = sum(r["total"] for r in expense_rows if r["account"] in bad_debt_accounts)
    expense_rows = [r for r in expense_rows if r["account"] not in bad_debt_accounts]
    # Money moved to the reserve is not spent yet (Treas. Reg. § 1.528-6(a):
    # "transfers of funds to be held to meet future costs shall not be taken
    # into account as expenditures"); what the reserve pays for is in the
    # expense rows of the year it is spent.
    total_spent = sum(r["total"] for r in expense_rows)
    not_property = sum(r["total"] for r in expense_rows if _matches(r["account"], excluded))
    qualifying = total_spent - not_property
    receipts = t["exempt_function_cents"] + gross
    sixty = receipts == 0 or t["exempt_function_cents"] * 100 >= 60 * receipts
    ninety = total_spent == 0 or qualifying * 100 >= 90 * total_spent
    homes = residential_test()
    # Boxes and lines as numbered on the 2026 Form 1120-H (checked against
    # FORM_URL, 2026-12-16; the IRS may renumber a later revision).
    lines = [
        ("B", "Total exempt function income (60% gross income test)", t["exempt_function_cents"]),
        ("C", "Total expenditures for the 90% expenditure test", qualifying),
        ("D", "Association's total expenditures for the tax year", total_spent),
        ("2", "Taxable interest", interest),
        ("7", "Other income (non-exempt)", other),
        ("8", "Gross income (lines 1 through 7)", gross),
        ("15", "Other deductions directly connected with that income", deductions),
        ("16", "Total deductions", deductions),
        ("17", "Taxable income before the specific deduction", before),
        ("18", "Specific deduction (at most $100)", specific),
        ("19", "Taxable income", taxable),
        ("20", f"Tax ({rate_bp / 100:g}% of line 19)", tax),
        ("22", "Total tax (line 20 less any tax credits on line 21)", tax),
    ]
    result = {
        "fiscal_year": fiscal_year,
        "closed": periods.is_closed_period(periods.year_key(fiscal_year), "year"),
        "insurance_proceeds_cents": proceeds,
        "exempt_function_cents": t["exempt_function_cents"],
        "lines": lines,
        "gross_income_cents": gross,
        "taxable_cents": taxable,
        "tax_cents": tax,
        "rate_bp": rate_bp,
        "rate_citation": rate_cite,
        "receipts_cents": receipts,
        "sixty": {
            "passes": sixty,
            "percent": round(t["exempt_function_cents"] * 100 / receipts) if receipts else None,
        },
        "ninety": {
            "passes": ninety,
            "percent": round(qualifying * 100 / total_spent) if total_spent else None,
            "qualifying_cents": qualifying,
            "total_cents": total_spent,
            "reserves_cents": reserves,
            "excluded_cents": not_property,
        },
        "eighty_five": homes,
        "bad_debt_cents": bad_debt,
        "reserve_line": RESERVE_LINE,
        "qualifies": sixty and ninety and homes["passes"],
        "basis": basis,
        "basis_note": t["basis_note"],
        "caveat": CAVEAT,
        "form_url": FORM_URL,
        "line_rows": [(line_ref(n), label, cents) for n, label, cents in lines],
        "association_type": ASSOCIATION_TYPE,
        "due": filing_due(fiscal_year),
    }
    result["missing"] = missing_months(start, end)
    result["choice"] = form_choice(result)
    # Aikido PR 186: with Form 1120 recorded, every heading says these 1120-H
    # figures are for reference only.
    result["title"] = (
        "Form 1120-H worksheet"
        if result["choice"]["key"] == "1120h"
        else "Form 1120-H reference worksheet (the association files Form 1120)"
    )
    result["comparison"] = compare_forms(
        result,
        expense_total=stmt["expense_total"],
        interest_cents=interest,
        other_cents=other,
        deductions_cents=deductions,
    )
    return result


def _lot_numbers(text: str) -> set[int]:
    # ASCII digits only (0.125 review EXP-001: int() refuses "²", which isdigit accepts).
    return {int(p) for p in _prefixes(text) if p.isascii() and p.isdigit()}


def residential_test() -> dict:
    """The 85% test (IRC § 528(c)(1), Treas. Reg. § 1.528-4(c)): at least
    85% of the lots are for residences. Every lot counts as one unless the
    rule ``tax.nonresidential_lots`` lists its number."""
    from community.models import Lot

    numbers = set(Lot.objects.unscoped("tax: lot count").values_list("number", flat=True))
    listed = _lot_numbers(rule("tax.nonresidential_lots") or "")
    other = listed & numbers
    homes = len(numbers) - len(other)
    total = len(numbers)
    return {
        "passes": total == 0 or homes * 100 >= 85 * total,
        # Rounded down (0.125 review BUG-001): a failing share never reads as 85%.
        "percent": homes * 100 // total if total else None,
        "homes": homes,
        "lots": total,
        "unknown": sorted(listed - numbers),
    }


def form_choice(w: dict) -> dict:
    """The federal form the association files (rule ``tax.federal_form``)
    and what the year's tests say about it, in one sentence for the top of
    the worksheet (D-TAX-FORM, owner 2026-12-16)."""
    from community.rules import rule_origin

    chosen, citation = rule_with_citation("tax.federal_form")
    chosen = chosen if chosen in FORM_LABELS else "1120h"
    recorded = rule_origin("tax.federal_form") == "recorded"
    form = FORM_LABELS[chosen]
    who = "the board's choice" if recorded else "the portal's default until the board records one"
    failing = [
        name
        for name, test in (("60%", w["sixty"]), ("90%", w["ninety"]), ("85%", w["eighty_five"]))
        if not test["passes"]
    ]
    if chosen == "1120h" and not failing:
        tone = "success"
        text = f"Files {form} ({who}): all three tests pass this year."
        if w.get("missing"):
            tone = "warning"
            text = (
                f"Files {form} ({who}): all three tests pass on the months in the books, but "
                f"{w['missing']['months']} is missing. Check the tests on the whole year."
            )
    elif chosen == "1120h":
        tone = "warning"
        text = (
            f"{form} is not available this year: the {' and '.join(failing)} "
            f"{'test fails' if len(failing) == 1 else 'tests fail'}. File Form 1120 instead, "
            "and ask the tax preparer."
        )
        if w.get("missing"):
            text = (
                f"{form}: the {' and '.join(failing)} "
                f"{'test fails' if len(failing) == 1 else 'tests fail'} on the months in the "
                f"books, but {w['missing']['months']} is missing. Check the tests on the whole "
                "year before you choose between it and Form 1120."
            )
    else:
        tone = "info"
        text = (
            f"Files {form} ({who}). The Form 1120-H figures below are for reference; the "
            "Form 1120 estimates are under Compare with Form 1120."
        )
    return {
        "form": form,
        "key": chosen,
        "recorded": recorded,
        "citation": citation if recorded else "",
        "tone": tone,
        "text": text,
        "failing": failing,
    }


# --- Form 1120 against Form 1120-H (0.55) ---------------------------------------------------------

CORPORATE_RATE_BP = 2100  # IRC § 11(b): 21% flat
CORPORATE_RATE_CITE = "IRC § 11(b)"
ASK_ACCOUNTANT = (
    "Estimates only, to talk through with your accountant: the choice between Form 1120-H and "
    "Form 1120 is made each year, and Form 1120 depends on elections and facts the books do not "
    "hold. The board records the form the association files; the portal files nothing."
)


def _tax(taxable: int, rate_bp: int) -> int:
    return (max(taxable, 0) * rate_bp + 5000) // 10000


def compare_forms(
    w: dict, *, expense_total: int, interest_cents: int, other_cents: int, deductions_cents: int
) -> dict:
    """The year's federal tax estimated under Form 1120-H and under Form
    1120, with the assumptions each rests on.

    Form 1120-H (IRC § 528): the worksheet above, the rate rule on its
    non-exempt income after the $100 specific deduction.

    Form 1120, two cases. With the Rev. Rul. 70-604 election (the members
    vote to apply the year's excess membership income to next year's
    assessments, or it is refunded), only non-member income is taxed, at
    the 21% corporate rate, less the expenses directly connected with it;
    there is no $100 deduction, and IRC § 277 lets membership expenses be
    deducted only against membership income. Without the election, the
    year's membership surplus (exempt-function income less the year's
    expenses, when positive) is taxed too."""
    non_member = interest_cents + other_cents
    taxable_1120 = max(non_member - deductions_cents, 0)
    surplus = max(w["exempt_function_cents"] - expense_total, 0)
    rows = [
        {
            "form": "Form 1120-H",
            "taxable_cents": w["taxable_cents"],
            "rate_bp": w["rate_bp"],
            "tax_cents": w["tax_cents"],
            "assumptions": [
                "The association qualifies (the 60%, 90% and 85% tests above)"
                + ("" if w["qualifies"] else ": a test fails this year"),
                "Only non-exempt income is taxed (bank interest and other income), less the "
                "$100 specific deduction",
                f"Rate {w['rate_bp'] / 100:g}%"
                + (f" ({w['rate_citation']})" if w["rate_citation"] else " (IRC § 528(b))"),
                "Simple to file; no election, no carryover of losses",
            ],
            "available": w["qualifies"],
        },
        {
            "form": "Form 1120, with the Rev. Rul. 70-604 election",
            "taxable_cents": taxable_1120,
            "rate_bp": CORPORATE_RATE_BP,
            "tax_cents": _tax(taxable_1120, CORPORATE_RATE_BP),
            "assumptions": [
                "The members adopt the Rev. Rul. 70-604 resolution: the year's excess "
                "membership income is applied to next year's assessments (or refunded), so "
                "it is not taxed",
                "Non-member income (bank interest and other income) is taxed, less expenses "
                "directly connected with it; no $100 specific deduction",
                "Membership expenses are deducted only against membership income (IRC § 277)",
                f"Rate {CORPORATE_RATE_BP / 100:g}% ({CORPORATE_RATE_CITE})",
            ],
            "available": True,
        },
        {
            "form": "Form 1120, without the election",
            "taxable_cents": taxable_1120 + surplus,
            "rate_bp": CORPORATE_RATE_BP,
            "tax_cents": _tax(taxable_1120 + surplus, CORPORATE_RATE_BP),
            "assumptions": [
                "As above, and the year's membership surplus is taxed too: exempt-function "
                f"income less the year's expenses ({format_cents(surplus)} this year)",
                "Reserve contributions held for capital replacement may be treated as capital "
                "contributions and left out: the accountant decides",
            ],
            "available": True,
        },
    ]
    offered = [r for r in rows if r["available"]]
    lowest = min(offered, key=lambda r: r["tax_cents"]) if offered else None
    return {
        "rows": rows,
        "lowest": lowest["form"] if lowest else "",
        "insurance_proceeds_cents": w["insurance_proceeds_cents"],
        "notes": [
            "Federal tax only; state tax is not estimated.",
            "Insurance claim proceeds that repay a repair are left out of gross income in "
            "every column (ask the accountant to confirm)."
            if w["insurance_proceeds_cents"]
            else "",
        ],
        "ask": ASK_ACCOUNTANT,
    }


def comparison_rows(w: dict) -> list[list[str]]:
    c = w["comparison"]
    out = [["Form 1120 against Form 1120-H (estimates; ask your accountant)"]]
    out.append(["Form", "Taxable income", "Rate", "Estimated tax", "Assumptions"])
    for r in c["rows"]:
        out.append(
            [
                r["form"],
                _c(r["taxable_cents"]),
                f"{r['rate_bp'] / 100:g}%",
                _c(r["tax_cents"]),
                safe_cell("; ".join(r["assumptions"])),
            ]
        )
    out.append([c["ask"]])
    return out


def filing_due(fiscal_year: int) -> datetime.date:
    """The 15th day of the 4th month after the fiscal year ends (IRC § 6072(a))."""
    _start, end = periods.year_bounds(fiscal_year)
    day = end.replace(day=1)
    for _ in range(4):
        day = periods.next_month(day)
    return day.replace(day=15)


def _homes_text(h: dict) -> str:
    return f"{h['homes']} of {h['lots']} lots" if h["lots"] else "no lots yet"


def _homes_row(w: dict) -> list[str]:
    h = w["eighty_five"]
    return [
        f"85% test: lots for residences ({_homes_text(h)})",
        f"{h['percent']}%" if h["percent"] is not None else "",
        "pass" if h["passes"] else "FAIL",
    ]


def worksheet_rows(w: dict) -> list[list[str]]:
    rows = [
        [
            w.get("title", "Form 1120-H worksheet"),
            f"Fiscal year {w['fiscal_year']}",
            "closed" if w["closed"] else "not closed",
        ],
        [w["choice"]["text"]],
        *([[w["missing"]["text"]]] if w.get("missing") else []),
        [w["caveat"]],
        [w["basis_note"]],
        [],
        ["Exempt-function income (not reported as gross income)", _c(w["exempt_function_cents"])],
        [f"Box A (type of association): {w['association_type']}"],
        [f"Copy each figure to its box or line on the IRS form: {w['form_url']}"],
        ["Form 1120-H box or line", "Description", "Amount"],
    ]
    rows += [[line_ref(n), label, _c(cents)] for n, label, cents in w["lines"]]
    s, n = w["sixty"], w["ninety"]
    rows += [
        [],
        [
            "60% test: exempt-function income share of gross receipts",
            f"{s['percent']}%" if s["percent"] is not None else "",
            "pass" if s["passes"] else "FAIL",
        ],
        [
            "90% test: spending on association property",
            f"{n['percent']}%" if n["percent"] is not None else "",
            "pass" if n["passes"] else "FAIL",
        ],
        _homes_row(w),
        ["Spending counted", _c(n["total_cents"]), ""],
        ["Of which not for association property", _c(n["excluded_cents"]), ""],
        [RESERVE_LINE, _c(n["reserves_cents"]), ""],
        [
            "Bad debt written off (not spending; left out of the 90% test)",
            _c(w.get("bad_debt_cents", 0)),
            "",
        ],
        ["Rate", f"{w['rate_bp'] / 100:g}%", w["rate_citation"]],
        ["Due", w["due"].isoformat(), "IRC § 6072(a); Form 1120-H instructions"],
    ]
    if w["insurance_proceeds_cents"]:
        rows.append(
            [
                "Insurance claim proceeds left out of gross income (a repair repaid)",
                _c(w["insurance_proceeds_cents"]),
                "ask the tax preparer",
            ]
        )
    if w.get("comparison"):
        rows += [[], *comparison_rows(w)]
    return rows


def worksheet_paragraphs(w: dict) -> list[tuple[str, str]]:
    from community.models import CommunityProfile

    def row(label, value=""):
        return pdf.label_values(pdf.plain(label), value)  # the shared grid (D180)

    out = [
        *pdf.letterhead(CommunityProfile.get().legal_name),
        ("heading", f"{w.get('title', 'Form 1120-H worksheet')}, fiscal year {w['fiscal_year']}"),
        ("normal", "Closed books" if w["closed"] else "NOT CLOSED: figures may still change."),
        ("normal", w["choice"]["text"]),
        *([("normal", w["missing"]["text"])] if w.get("missing") else []),
        ("small", w["caveat"]),
        ("small", w["basis_note"]),
        ("normal", ""),
        ("row", row("Exempt-function income", format_cents(w["exempt_function_cents"]))),
        ("normal", ""),
    ]
    out.append(("row", row("Box A: type of association", w["association_type"])))
    out += [("row", row(f"{line_ref(n)}: {label}", format_cents(c))) for n, label, c in w["lines"]]
    out.append(("small", f"Copy each figure to its box or line on the IRS form: {w['form_url']}"))
    s, n = w["sixty"], w["ninety"]
    out += [
        ("normal", ""),
        ("subheading", "Qualification tests (IRC § 528(c))"),
        (
            "row",
            row(
                "60% exempt-function income",
                f"{s['percent']}% " + ("pass" if s["passes"] else "FAIL")
                if s["percent"] is not None
                else "pass",
            ),
        ),
        (
            "row",
            row(
                "90% spending on association property",
                f"{n['percent']}% " + ("pass" if n["passes"] else "FAIL")
                if n["percent"] is not None
                else "pass",
            ),
        ),
        (
            "row",
            row(
                f"85% lots for residences ({_homes_text(w['eighty_five'])})",
                f"{w['eighty_five']['percent']}% "
                + ("pass" if w["eighty_five"]["passes"] else "FAIL")
                if w["eighty_five"]["percent"] is not None
                else "pass",
            ),
        ),
        ("row", row(RESERVE_LINE, format_cents(n.get("reserves_cents", 0)))),
        (
            "row",
            row(
                "Bad debt written off (not in the 90% test)",
                format_cents(w.get("bad_debt_cents", 0)),
            ),
        ),
        (
            "small",
            f"Due {w['due']:%B %-d, %Y} (IRC § 6072(a)). Rate: {w['rate_bp'] / 100:g}%"
            + (f" ({w['rate_citation']})" if w["rate_citation"] else "")
            + ".",
        ),
    ]
    c = w.get("comparison")
    if c:
        out += [("normal", ""), ("subheading", "Form 1120 against Form 1120-H (estimates)")]
        for r in c["rows"]:
            out.append(("row", row(r["form"], format_cents(r["tax_cents"]))))
            out.append(
                (
                    "small",
                    f"Taxable {format_cents(r['taxable_cents'])} at {r['rate_bp'] / 100:g}%. "
                    + "; ".join(r["assumptions"])
                    + ".",
                )
            )
        out += [("small", n) for n in c["notes"] if n]
        out.append(("normal", c["ask"]))
    return out


# --- 1099s ---------------------------------------------------------------------------------------


def w9_on_file(vendor) -> bool:
    """Is the vendor's W-9 on file? The one place the 1099 checks ask: vendor
    onboarding's answer (D79), which falls back to the vendor's own "W-9 on
    file" tick for vendors older than onboarding."""
    from operations import vendor_onboarding

    return vendor_onboarding.w9_on_file(vendor)


def needs_1099(vendor) -> bool:
    """Is the vendor one that gets a 1099 at all? Vendor onboarding's entity
    type decides (D79); unknown (a vendor older than onboarding, or no entity
    type given) counts as yes, so the treasurer reviews it."""
    from operations import vendor_onboarding

    eligible = vendor_onboarding.eligible_for_1099(vendor)
    return True if eligible is None else bool(eligible)


@internal("books: vendor_1099s")
def vendor_1099s(year: int) -> list[dict]:
    """Vendors paid at or over the threshold in the calendar year, split into
    1099-NEC (services) and 1099-MISC, each amount in its own box: rents
    (box 1, the expense category codes in ``tax.1099_rent_categories``) and
    other income (box 3, those in ``tax.1099_misc_categories``). A code on
    both lists is rent."""
    from django.db.models import Sum

    from ledger.accounting import paid_to_vendors, vendor_1099_totals
    from operations import vendor_onboarding
    from operations.models import PaymentMethod

    rent_codes = set(_prefixes(rule("tax.1099_rent_categories") or ""))
    other_codes = set(_prefixes(rule("tax.1099_misc_categories") or "")) - rent_codes

    payments = paid_to_vendors(year)

    def paid(vendor, codes) -> int:
        return (
            payments.filter(invoice__vendor=vendor, invoice__category__code__in=list(codes))
            .exclude(method=PaymentMethod.CARD)
            .aggregate(s=Sum("amount_cents"))["s"]
            or 0
        )

    out = []
    for row in vendor_1099_totals(year):
        if not row["listed"]:
            continue
        rent = paid(row["vendor"], rent_codes)
        other = paid(row["vendor"], other_codes)
        profile = vendor_onboarding.profile_of(row["vendor"])
        out.append(
            {
                "vendor": row["vendor"],
                "total_cents": row["total_cents"],
                "card_cents": row["card_cents"],
                "nec_cents": row["total_cents"] - rent - other,
                "misc_cents": rent + other,
                "rent_cents": rent,  # 1099-MISC box 1
                "other_cents": other,  # 1099-MISC box 3
                "w9": row["w9"],
                "w9_received_on": vendor_onboarding.w9_received_on(row["vendor"]),
                "entity_known": vendor_onboarding.eligible_for_1099(row["vendor"]) is not None,
                # From the approved W-9 (vendor onboarding), else the vendor record.
                "name": (profile.legal_name if profile else "") or row["vendor"].name,
                "business": profile.dba if profile else "",
                "entity": profile.get_entity_type_display() if profile else "",
                "tin_type": profile.tin_type if profile else "",
                "tin_last4": profile.tin_last4 if profile else "",
            }
        )
    return out


# IRS IRIS (Information Returns Intake System) CSV bulk upload: one row per
# recipient. The TIN columns are left empty (the TIN type comes from the W-9
# round): the portal stores no full TINs.
IRIS_HEADER = [
    "Form Type",
    "Tax Year",
    "Payer Name",
    "Payer TIN",
    "Recipient TIN Type",
    "Recipient TIN",
    "Recipient Business Name",
    "Recipient Address",
    "Account Number",
    "Box 1 Amount",
    "Box 3 Amount",
    "Box 4 Federal Income Tax Withheld",
]


def _address(vendor) -> str:
    return " ".join((vendor.address or "").split())[:120]


_CITY_LINE = re.compile(
    r"^(?P<city>.+?),?\s+(?P<state>[A-Za-z]{2})\.?\s+(?P<zip>\d{5}(?:-\d{4})?)$"
)


def split_address(text: str) -> tuple[str, str, str, str]:
    """(street, city, state, ZIP) from a typed address whose last line reads
    "City, ST 12345" (filing services take them apart). Anything else stays
    whole in the street column for the preparer to complete."""
    lines = [" ".join(line.split()) for line in (text or "").splitlines() if line.strip()]
    if len(lines) == 1 and "," in lines[0]:
        # One line: "1 Demo Lane, Nowhere, PA 19000".
        head, _sep, tail = lines[0].partition(",")
        lines = [head.strip(), tail.strip()]
    if len(lines) >= 2:
        m = _CITY_LINE.match(lines[-1])
        if m:
            return (", ".join(lines[:-1])[:120], m["city"][:60], m["state"].upper(), m["zip"])
    return (" ".join(lines)[:120], "", "", "")


# The 1099 list for an accountant or a filing service: one row per vendor,
# both forms' amounts, the W-9's name and classification. The TIN column has
# the last four digits only (to match the W-9; board readers only): the full
# number is completed from the W-9 by whoever files.
FILING_HEADER = [
    "Tax Year",
    "Recipient Name",
    "Recipient Business Name",
    "Tax Classification",
    "TIN Type",
    "TIN Last 4 (match to the W-9)",
    "Address",
    "City",
    "State",
    "ZIP",
    "1099-NEC Box 1 Nonemployee Compensation",
    "1099-MISC Box 1 Rents",
    "1099-MISC Box 3 Other Income",
    "Account Number",
    "W-9 On File",
    "W-9 Received",
    "Paid By Card (left out)",
]
TIN_LABELS = {"ssn": "SSN", "ein": "EIN"}


def filing_rows(year: int, *, show_last4: bool) -> list[list[str]]:
    out = []
    for r in vendor_1099s(year):
        v = r["vendor"]
        street, city, state, zip_code = split_address(v.address or "")
        out.append(
            [
                str(year),
                r["name"],
                r["business"],
                r["entity"],
                TIN_LABELS.get(r["tin_type"], ""),
                r["tin_last4"] if show_last4 else "",
                street,
                city,
                state,
                zip_code,
                _c(r["nec_cents"]) if r["nec_cents"] else "",
                _c(r["rent_cents"]) if r["rent_cents"] else "",
                _c(r["other_cents"]) if r["other_cents"] else "",
                f"V{v.pk}",
                "yes" if r["w9"] else "no",
                r["w9_received_on"].isoformat() if r["w9_received_on"] else "",
                _c(r["card_cents"]) if r["card_cents"] else "",
            ]
        )
    return out


def filing_csv(year: int, *, actor, request=None) -> bytes:
    """The 1099 list as a CSV for the accountant or a filing service. Audited
    as ``tax.exported`` (format ``1099_csv``, the count; never names)."""
    from core import policy

    require(actor, "tax.view")
    rows = filing_rows(year, show_last4=policy.can(actor, "vendor.w9_view"))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(FILING_HEADER)
    money = {10, 11, 12, 16}
    for row in rows:
        w.writerow([c if i in money else safe_cell(c) for i, c in enumerate(row)])
    _audit("1099_csv", year, len(rows), actor, request)
    return buf.getvalue().encode()


def checklist_1099(year: int, *, today: datetime.date | None = None) -> list[dict]:
    """The January steps for the year's 1099s (due January 31 of the next
    year, IRC § 6071(c)): ``done`` True, False, or None when only a person
    can tell."""
    from audit.models import AuditEvent

    today = today or timezone.localdate()
    rows = vendor_1099s(year)
    missing = [r["name"] for r in rows if not r["w9"]]
    unknown = [r["name"] for r in rows if not r["entity_known"]]
    from ledger.accounting import vendor_1099_totals

    card = sum(r["card_cents"] for r in vendor_1099_totals(year))
    exported = AuditEvent.objects.filter(
        action="tax.exported",
        metadata__year=year,
        metadata__format__in=["1099_csv", "iris_csv"],
    ).exists()
    due = datetime.date(year + 1, 1, 31)
    boxes = []
    if (rule("tax.1099_misc_categories") or "").strip() and not (
        rule("tax.1099_rent_categories") or ""
    ).strip():
        # Until rents had a list of their own, this list's help named rent.
        boxes = [
            {
                "label": "Rents are on their own list (Form 1099-MISC, box 1)",
                "done": None,
                "detail": needs.rule(
                    "The 1099-MISC categories are filed as other income (box 3). If one is "
                    "rent, move it to the rents list.",
                    "tax.1099_rent_categories",
                ),
            }
        ]
    return [
        {
            "label": "A W-9 on file for every vendor on the list",
            "done": not missing,
            "detail": ("Missing: " + ", ".join(missing)) if missing else f"{len(rows)} vendor(s)",
        },
        {
            "label": "Tax classification known for every vendor on the list",
            "done": not unknown,
            "detail": ("Not known yet (counted as reportable): " + ", ".join(unknown))
            if unknown
            else "From each vendor's W-9",
        },
        {
            "label": "Card payments left out (the card processor reports them on Form 1099-K)",
            "done": True,
            "detail": f"{format_cents(card)} paid by card" if card else "No card payments",
        },
        {
            "label": "Filing CSV or IRIS file downloaded for the preparer or filing service",
            "done": exported,
            "detail": "Downloaded" if exported else "Use the buttons below",
        },
        {
            "label": f"Recipient copies sent and the forms filed with the IRS by {due:%B %-d, %Y}",
            "done": None,
            "detail": "Overdue" if today > due else "Confirm with your tax preparer",
        },
        {
            "label": f"Pennsylvania's copy of each form it asks for filed by {due:%B %-d, %Y}",
            "done": None,
            "detail": "Overdue"
            if today > due
            else "For Pennsylvania income of individuals, partnerships and single-member LLCs, "
            "with the PA Department of Revenue in myPATH; the IRS filing does not replace it. "
            "An association that doesn't have to file electronically may mail the copy "
            "instead: ask the department for the address, its own papers give more than one",
        },
        {
            "label": "Pennsylvania tax withheld from vendors who live outside Pennsylvania",
            "done": None,
            "detail": "For an individual or a single-member LLC owned by one, paid for work in "
            "Pennsylvania; optional for a vendor paid less than $5,000 in the year. Ask your tax "
            "preparer before the first payment",
        },
        {
            "label": "The association's IRS online filing (IRIS) access code works",
            "done": None,
            "detail": "A new code can take 45 days: apply by December 1",
        },
        *_before_the_portal(year),
        *_paid_without_a_bill(year),
        *boxes,
    ]


# Paid to a bank or a government: never a 1099.
NO_1099_CATEGORIES = ("bank_fees", "processing_fees", "taxes", "penalties_paid")


def _paid_without_a_bill(year: int) -> list[dict]:
    """Money out booked to a cost straight from the bank line, with no invoice:
    the list above reads invoices, so it can't know who was paid (#825, #830)."""
    from django.db.models import Count, Sum

    from ledger.books.models import CategoryKind, GLEntry
    from operations.models import ServiceTopUp

    found = (
        GLEntry.objects.filter(
            posted_on__year=year,
            amount_cents__lt=0,
            category__kind=CategoryKind.EXPENSE,
            reverses__isnull=True,
            reversed_by__isnull=True,
        )
        .exclude(category__key__in=NO_1099_CATEGORIES)
        .exclude(pk__in=ServiceTopUp.objects.values("entry"))
        .aggregate(n=Count("pk"), cents=Sum("amount_cents"))
    )
    if not found["n"]:
        return []
    return [
        {
            "label": f"Payments without an invoice checked: {found['n']}, "
            f"{format_cents(-found['cents'])} in all",
            "done": None,
            "detail": "They were booked straight from the bank lines, so they are not in this "
            "list. Look through the cost accounts in the General ledger. For a person or firm "
            "that may need a form, add what they were paid to their total",
        }
    ]


def _before_the_portal(year: int) -> list[dict]:
    """In the portal's first year, and any year before it, what the previous
    manager paid counts toward the same 1099s and is not recorded here."""
    if not _paid_elsewhere(year):
        return []
    return [
        {
            "label": f"Vendor payments made outside the portal in {year} added",
            "done": None,
            "detail": "Ask the previous manager for each vendor's total, how it was paid, the W-9, "
            "and whether they file any 1099 themselves. Count both parts "
            "together before deciding who needs a form",
        }
    ]


def _paid_elsewhere(year: int) -> bool:
    """Whether some or all of the year's vendor payments were made before the
    portal kept the books (no start of the books yet: all of them so far)."""
    from ledger.books import funds

    start = funds.books_start()
    return start is None or year <= start.year


def my_items(user, today: datetime.date | None = None) -> list:
    """In January, the board's "Forms 1099" checklist item for the year
    just ended (due January 31; the deadline also sits on Recurring
    deadlines and the governance calendar)."""
    from django.urls import reverse

    from core import policy
    from core.features import enabled
    from core.my_items import Item

    today = today or timezone.localdate()
    if today.month != 1 or not enabled("financial_statements"):
        return []
    if not (policy.can(user, "tax.view") and policy.can(user, "books.manage")):
        return []
    year = today.year - 1
    steps = checklist_1099(year, today=today)
    open_steps = [s for s in steps if s["done"] is not True]
    rows = vendor_1099s(year)
    missing = sum(1 for r in rows if not r["w9"])
    detail = f"{len(rows)} vendor{'s' if len(rows) != 1 else ''} on the list"
    if not rows and _paid_elsewhere(year):
        detail = (
            f"The portal may not have all vendor payments for {year}: ask the previous manager "
            "who files these forms, and for each vendor's total and W-9"
        )
    if missing:
        detail += f" · {missing} without a W-9"
    detail += f" · {len(open_steps)} step{'s' if len(open_steps) != 1 else ''} open"
    fiscal = periods.fiscal_year_of(datetime.date(year, 12, 31))
    return [
        Item(
            "Recurring deadlines",
            f"Forms 1099 for {year}: due January 31",
            detail,
            reverse("tax_worksheet") + f"?year={fiscal}#form-1099",
            "warning" if missing else "info",
            datetime.date(year + 1, 1, 31),
        )
    ]


@internal("books: iris_rows")
def iris_rows(year: int) -> list[list[str]]:
    from community.models import CommunityProfile

    payer = CommunityProfile.get().legal_name
    out = []
    for r in vendor_1099s(year):
        v = r["vendor"]
        for form, box1, box3 in (
            ("1099-NEC", r["nec_cents"], 0),
            ("1099-MISC", r["rent_cents"], r["other_cents"]),
        ):
            # A box below zero (a check of an earlier year voided this year) stays empty, as
            # on the recipient's copy; the worksheet still shows it (#524).
            if box1 > 0 or box3 > 0:
                out.append(
                    [
                        form,
                        str(year),
                        payer,
                        "",
                        TIN_LABELS.get(r["tin_type"], ""),
                        "",
                        r["name"],
                        _address(v),
                        f"V{v.pk}",
                        _c(box1) if box1 > 0 else "",
                        _c(box3) if box3 > 0 else "",
                        "",
                    ]
                )
    return out


def iris_csv(year: int, *, actor, request=None) -> bytes:
    require(actor, "tax.view")
    rows = iris_rows(year)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(IRIS_HEADER)
    for row in rows:
        w.writerow([c if i in (9, 10) else safe_cell(c) for i, c in enumerate(row)])
    _audit("iris_csv", year, len(rows), actor, request)
    return buf.getvalue().encode()


@internal("books: recipient_paragraphs")
def recipient_paragraphs(year: int) -> list[tuple[str, str]]:
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    out: list[tuple[str, str]] = []
    for r in vendor_1099s(year):
        v = r["vendor"]
        # House style (0.58.0): each recipient's copies on their own sheet,
        # the letterhead and the recipient at the envelope window.
        if out:
            out.append(("pagebreak", ""))
        lines = [x for x in (v.address or "").splitlines() if x.strip()]
        out += [*pdf.letterhead(profile.legal_name)]
        out += pdf.address_block([pdf.plain(r["name"]), *[pdf.plain(x) for x in lines]])
        for form, box, cents in (
            ("1099-NEC", "Box 1 Nonemployee compensation", r["nec_cents"]),
            ("1099-MISC", "Box 1 Rents", r["rent_cents"]),
            (
                "1099-MISC",
                "Box 3 Other income (or the box your preparer names)",
                r["other_cents"],
            ),
        ):
            if cents <= 0:
                continue
            out += [
                ("heading", f"Form {form} information, {year}: copy for the recipient"),
                (
                    "small",
                    "Not the official IRS form. Taxpayer identification numbers are not "
                    "kept by the association and are completed by the preparer.",
                ),
                ("normal", ""),
                ("normal", pdf.plain(f"Payer: {profile.legal_name}")),
                ("normal", "Payer's TIN: (completed by the preparer)"),
                ("normal", pdf.plain(f"Recipient: {r['name']}")),
                ("normal", pdf.plain(f"Recipient's address: {_address(v) or '(none on file)'}")),
                ("normal", "Recipient's TIN: (from the W-9; not kept by the association)"),
                ("normal", f"Account number: V{v.pk}"),
                ("big", f"{box}: {format_cents(cents)}"),
                ("normal", ""),
                ("rule", ""),
            ]
    if not out:
        out = [
            *pdf.letterhead(profile.legal_name),
            ("heading", f"Form 1099 copies, {year}"),
            ("normal", "No vendor at or over the threshold."),
        ]
    return out


def recipient_pdf(year: int, *, actor, request=None) -> bytes:
    require(actor, "tax.view")
    # Vendors' copies: no prefer-email box (core.pdf).
    paras = [*recipient_paragraphs(year), *pdf.prefer_email_box("tax_form")]
    data = pdf.render(paras, title=f"1099 recipient copies {year}")
    _audit("1099_pdf", year, len(vendor_1099s(year)), actor, request)
    return data


# --- Filing deadlines ----------------------------------------------------------------------------

DEADLINES = [
    # title, category, (month, day) or None for the 1120-H due date, citation, notes
    (
        "Federal Form 1120-H (or 1120) for the association",
        "tax",
        None,
        "IRC § 528, § 6072(a); Form 1120-H instructions",
        "Due the 15th day of the 4th month after the fiscal year ends. Figures: Finance > Tax "
        "worksheet. Confirm with your tax preparer.",
    ),
    (
        "Forms 1099-NEC and 1099-MISC to vendors and the IRS (IRIS)",
        "tax",
        (1, 31),
        "IRC § 6041, § 6071(c); IRS Instructions for Forms 1099-MISC and 1099-NEC",
        "Recipient copies and the IRIS upload from Finance > Tax worksheet; add the TINs from "
        "the W-9s in IRIS. Confirm with your tax preparer.",
    ),
    (
        "Pennsylvania's copy of the Forms 1099 (PA Department of Revenue)",
        "tax",
        (1, 31),
        "PA Department of Revenue, Personal Income Tax Bulletin 2023-01",
        "File in myPATH a copy of each federal Form 1099-NEC and 1099-MISC for Pennsylvania income "
        "of an individual, a partnership or a single-member LLC. The IRS filing does not "
        "replace it. An association that doesn't have to file electronically may mail the copy "
        "instead: ask the department for the address. Confirm with your tax preparer.",
    ),
    (
        "IRS online filing (IRIS) access code for the Forms 1099",
        "tax",
        (12, 1),
        "IRS Publication 5718 (IRIS)",
        "Sign in to IRIS and check that the association's access code (Transmitter Control Code) "
        "works. A new one can take 45 days.",
    ),
    (
        "PA Department of State annual report (nonprofit corporation)",
        "corporate",
        (6, 30),
        "15 Pa.C.S. § 146 (annual report)",
        "Filed online with the PA Department of State. Confirm the due date and any other "
        "state filing with your preparer.",
    ),
]


PA_1099_BULLETIN = (
    "https://www.pa.gov/content/dam/copapwp-pagov/en/revenue/documents/taxlawpoliciesbulletinsnotices"
    "/taxbulletins/pit/documents/pit_bulletin_2023-01.pdf"
)

# Where each filing's form is and where it is filed (owner, 0.47.1). External links are the
# official IRS and Pennsylvania Department of State pages; in-portal links name the worksheet
# section that holds the figures.
FILING_LINKS = {
    "Federal Form 1120-H (or 1120) for the association": [
        ("Form 1120-H and instructions (IRS)", "https://www.irs.gov/forms-pubs/about-form-1120-h"),
        (
            "Where to file or e-file (IRS)",
            "https://www.irs.gov/filing/where-to-file-your-taxes-for-form-1120-h",
        ),
        ("Instructions (IRS)", "https://www.irs.gov/instructions/i1120h"),
        ("Figures: Form 1120-H above", "#form-1120h"),
    ],
    "Forms 1099-NEC and 1099-MISC to vendors and the IRS (IRIS)": [
        ("File in IRIS (IRS)", "https://www.irs.gov/filing/e-file-information-returns-with-iris"),
        ("Form 1099-NEC instructions (IRS)", "https://www.irs.gov/forms-pubs/about-form-1099-nec"),
        ("Figures and IRIS file: 1099s above", "#form-1099"),
    ],
    "Pennsylvania's copy of the Forms 1099 (PA Department of Revenue)": [
        ("File in myPATH (PA Department of Revenue)", "https://mypath.pa.gov/"),
        (
            "Who must file (PA Department of Revenue)",
            PA_1099_BULLETIN,
        ),
        ("Figures: 1099s above", "#form-1099"),
    ],
    "IRS online filing (IRIS) access code for the Forms 1099": [
        (
            "Apply for or check the code (IRS)",
            "https://www.irs.gov/filing/e-file-information-returns-with-iris",
        ),
    ],
    "PA Department of State annual report (nonprofit corporation)": [
        ("File the annual report (PA Department of State)", "https://file.dos.pa.gov/"),
        (
            "About annual reports (PA Department of State)",
            "https://www.pa.gov/agencies/dos/programs/business/types-of-filings-and-registrations/annual-reports.html",
        ),
    ],
}


def filing_links(title: str) -> list[tuple[str, str]]:
    return FILING_LINKS.get(title, [])


def ensure_deadlines(*, actor, fiscal_year: int | None = None, request=None) -> int:
    """Put the filings on Recurring deadlines (once; idempotent by title).
    An existing Pennsylvania annual report item is kept."""
    from operations.models import ComplianceItem
    from operations.services import save_compliance_item

    require(actor, "compliance.manage")
    today = timezone.localdate()
    fy = fiscal_year if fiscal_year is not None else periods.fiscal_year_of(today) - 1
    added = 0
    for title, category, when, citation, notes in DEADLINES:
        if (
            ComplianceItem.objects.unscoped("ensure deadlines: compliance items")
            .filter(title=title)
            .exists()
        ):
            continue
        if (
            category == "corporate"
            and ComplianceItem.objects.unscoped("ensure deadlines: compliance items")
            .filter(category="corporate", title__icontains="annual report")
            .exists()
        ):
            continue
        if when is None:
            due = filing_due(fy)
        else:
            due = datetime.date(today.year, *when)
            if due < today:
                due = datetime.date(today.year + 1, *when)
        fields = {
            "title": title,
            "category": category,
            "due_on": due,
            "recurrence": "annual",
            "remind_days": 45,
            "notes": notes,
            "citation": citation,
            "active": True,
        }
        if actor is SYSTEM:  # the year close: audited below as one event
            ComplianceItem.objects.unscoped("ensure deadlines: compliance items").create(
                **fields, anchor_day=due.day
            )
        else:
            save_compliance_item(actor=actor, request=request, **fields)
        added += 1
    if added:
        record_event(
            "tax.deadlines_added", actor=_user(actor), request=request, metadata={"count": added}
        )
    return added


@internal("books: deadline_rows")
def deadline_rows() -> list[list[str]]:
    from operations.models import ComplianceItem

    return [
        [i.title, i.due_on.isoformat(), i.get_recurrence_display(), i.citation]
        for i in ComplianceItem.objects.unscoped("deadline rows: compliance items").filter(
            active=True, category__in=["tax", "corporate"]
        )
    ]


def _audit(fmt: str, year: int, count: int, actor, request) -> None:
    from ledger.books import basis

    metadata = {"year": year, "format": fmt, "count": count}
    if fmt.startswith("worksheet"):  # the worksheet states its basis (D138)
        metadata["basis"] = basis.official_basis(year)
    record_event("tax.exported", actor=_user(actor), request=request, metadata=metadata)


def worksheet_csv(fiscal_year: int, *, actor, request=None) -> bytes:
    require(actor, "tax.view")
    buf = io.StringIO()
    w = csv.writer(buf)
    for row in worksheet_rows(form_1120h(fiscal_year)):
        w.writerow([safe_cell(c) for c in row])
    _audit("worksheet_csv", fiscal_year, 1, actor, request)
    return buf.getvalue().encode()


def worksheet_pdf(fiscal_year: int, *, actor, request=None) -> bytes:
    require(actor, "tax.view")
    data = pdf.render(
        worksheet_paragraphs(form_1120h(fiscal_year)), title=f"Form 1120-H worksheet {fiscal_year}"
    )
    _audit("worksheet_pdf", fiscal_year, 1, actor, request)
    return data


@internal("books: package_files")
def package_files(fiscal_year: int) -> dict[str, bytes]:
    """The tax/ folder of the year-end package (no audit of its own: the
    package build is audited)."""
    w = form_1120h(fiscal_year)
    _start, end = periods.year_bounds(fiscal_year)
    year = end.year  # 1099s are by calendar year: the one the fiscal year ends in

    def to_csv(header, rows):
        buf = io.StringIO()
        wr = csv.writer(buf)
        if header:
            wr.writerow(header)
        for r in rows:
            wr.writerow([safe_cell(str(c)) for c in r])
        return buf.getvalue().encode()

    return {
        "tax/form-1120-h-worksheet.csv": to_csv(None, worksheet_rows(w)),
        "tax/form-1120-h-worksheet.pdf": pdf.render(
            worksheet_paragraphs(w), title="Form 1120-H worksheet"
        ),
        f"tax/1099-iris-upload-{year}.csv": to_csv(IRIS_HEADER, iris_rows(year)),
        f"tax/1099-recipient-copies-{year}.pdf": pdf.render(
            recipient_paragraphs(year), title="1099 recipient copies"
        ),
        "tax/filing-deadlines.csv": to_csv(
            ["Filing", "Due", "Repeats", "Citation"], deadline_rows()
        ),
    }

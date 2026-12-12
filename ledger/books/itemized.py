"""The itemized accounting, nine months actual plus three estimated (G-03,
owner 2026-12-12: "Build G-03 as a 9+3 to meet the requirement while we try
and change it").

Oak Creek's Declaration (§ 8.8) has the association give owners an itemized
accounting of the year 55 days before the next fiscal year starts, when the
year is not over. So the accounting shows, line by line of the adopted
budget, the first nine months' actual figures (the books, on the year's
official basis, D138) and the last three months as budgeted, their sum as the
estimated year, and the difference from the budget. Actual figures no budget
line covers are listed as unbudgeted (no estimate is added for them).

Publishing files the PDF in Documents for every owner (folder ``FOLDER``) and
is recorded; a later publish of the same year adds a new version, so the
history stays. Nothing per home is shown. The base calendar reminds the board
(``opcal.accounting_days``).
"""

from __future__ import annotations

import datetime

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.money import format_cents
from core.policy import require
from core.scoping import system_access
from ledger.books import periods, statements

ACTUAL_MONTHS = 9
FOLDER = "Annual accounting"
VIEW = "statements.view"  # as Financial statements
PUBLISH = "budget.adopt"  # the board, as for adopting the budget it is measured against


class ItemizedError(ValueError):
    pass


def title_for(fiscal_year: int) -> str:
    return f"Itemized accounting FY{fiscal_year} (9 months actual, 3 estimated)"


def _today() -> datetime.date:
    return timezone.localdate()


def cutoff(fiscal_year: int) -> datetime.date:
    """The last day of the ninth month of the fiscal year."""
    start, _end = periods.year_bounds(fiscal_year)
    month = start.month - 1 + ACTUAL_MONTHS
    first_after = datetime.date(start.year + month // 12, month % 12 + 1, 1)
    return first_after - datetime.timedelta(days=1)


def accounting(fiscal_year: int, *, actor) -> dict:
    """The nine-plus-three figures for ``fiscal_year``."""
    require(actor, VIEW)
    from ledger.models import Budget, BudgetStatus, LineKind

    through = cutoff(fiscal_year)
    with system_access("books: itemized accounting"):
        bva = statements.budget_vs_actual(fiscal_year, through=through)
        budget = Budget.objects.filter(fiscal_year=fiscal_year, status=BudgetStatus.ADOPTED).first()
        lines = list(budget.lines.select_related("category")) if budget else []
    rows = []
    for line, row in zip(lines, bva["rows"], strict=False):
        plan = line.monthly_cents()
        actual = sum(row["actual"][:ACTUAL_MONTHS])
        estimate = sum(plan[ACTUAL_MONTHS:12])
        budgeted = sum(plan[:12])
        rows.append(
            {
                "name": row["name"],
                "kind": row["kind"],
                "budget": budgeted,
                "actual": actual,
                "estimate": estimate,
                "year": actual + estimate,
                "difference": actual + estimate - budgeted,
            }
        )
    unbudgeted = [
        {
            "name": r["name"],
            "kind": r["kind"],
            "budget": 0,
            "actual": r["actual_total"],
            "estimate": 0,
            "year": r["actual_total"],
            "difference": r["actual_total"],
        }
        for r in bva["unbudgeted"]
        if r["actual_total"]
    ]

    def total(kind, field):
        return sum(r[field] for r in rows + unbudgeted if r["kind"] == kind)

    fields = ("budget", "actual", "estimate", "year", "difference")
    totals = {
        kind: {f: total(kind, f) for f in fields} for kind in (LineKind.INCOME, LineKind.EXPENSE)
    }
    net = {f: totals[LineKind.INCOME][f] - totals[LineKind.EXPENSE][f] for f in fields}
    start, end = periods.year_bounds(fiscal_year)
    return {
        "fiscal_year": fiscal_year,
        "start": start,
        "end": end,
        "through": through,
        "basis": bva["basis"],
        "budget": budget,
        "income": [r for r in rows + unbudgeted if r["kind"] == LineKind.INCOME],
        "expenses": [r for r in rows + unbudgeted if r["kind"] == LineKind.EXPENSE],
        "totals": totals,
        "net": net,
    }


def paragraphs(a: dict) -> list:
    """The PDF's content (core.pdf paragraphs, the statements' table grid)."""
    from community.models import CommunityProfile
    from ledger.models import LineKind

    cols = ("budget", "actual", "estimate", "year", "difference")

    def row(label, r):
        return pdf.label_values(pdf.plain(label), *(format_cents(r[f]) for f in cols), value_w=11)

    out = [
        *pdf.letterhead(CommunityProfile.get().legal_name),
        ("heading", title_for(a["fiscal_year"])),
        (
            "normal",
            f"Fiscal year {a['start']:%B %-d, %Y} to {a['end']:%B %-d, %Y}. Actual income and "
            f"expenses are from the association's books through {a['through']:%B %-d, %Y} "
            f"({a['basis'].replace('_', ' ')} basis); the last three months are the adopted "
            "budget's figures. The year is not over, so the year column is an estimate. "
            "Nothing per home is shown.",
        ),
        ("normal", ""),
        (
            "rowhead",
            pdf.label_values(
                "", "Budget", "9 months", "3 months", "Year", "Difference", value_w=11
            ),
        ),
    ]
    for kind, title, rows in (
        (LineKind.INCOME, "Income", a["income"]),
        (LineKind.EXPENSE, "Expenses", a["expenses"]),
    ):
        out.append(("subheading", title))
        out.extend(("row", row(f"  {r['name']}", r)) for r in rows)
        out.append(("rowhead", row(f"Total {title.lower()}", a["totals"][kind])))
    out.append(("rowhead", row("Income less expenses", a["net"])))
    out.append(
        (
            "small",
            "9 months: actual, from the books. 3 months: the adopted budget's figures. Year: "
            "the two added. Difference: the year against the budget. The final figures follow "
            "in the annual financial statements after the year closes.",
        )
    )
    return out


def pdf_bytes(a: dict) -> bytes:
    return pdf.render(paragraphs(a), title=title_for(a["fiscal_year"]))


def _folder():
    from core.policy import SYSTEM
    from documents import services as documents
    from documents.models import Folder, Visibility

    existing = Folder.objects.filter(parent__isnull=True, name=FOLDER).first()
    if existing is not None:
        if existing.visibility != Visibility.OWNERS:
            raise ItemizedError(
                f'The "{FOLDER}" folder is not open to all owners; ask a board member to fix it.'
            )
        return existing
    return documents.create_folder(name=FOLDER, visibility=Visibility.OWNERS, actor=SYSTEM)


def published(fiscal_year: int):
    from documents.models import Document

    with system_access("books: itemized accounting"):
        return (
            Document.objects.unscoped("itemized accounting")
            .filter(folder__parent__isnull=True, folder__name=FOLDER, title=title_for(fiscal_year))
            .first()
        )


def publish(fiscal_year: int, *, actor, request=None):
    """File the accounting in Documents for every owner; returns the document."""
    require(actor, PUBLISH)
    from core.policy import SYSTEM
    from documents import services as documents
    from documents.models import Category

    a = accounting(fiscal_year, actor=actor)
    if a["budget"] is None:
        raise ItemizedError(f"FY{fiscal_year} has no adopted budget to measure against.")
    # Owners get it only once its nine actual months are over (0.103.0 review
    # BUG-003); the board can read the page and PDF before then.
    through = cutoff(fiscal_year)
    if _today() <= through:
        raise ItemizedError(
            f"The nine actual months end on {through:%B} {through.day}, {through.year}: "
            "publish it to owners after that."
        )
    upload = SimpleUploadedFile(
        f"itemized-accounting-fy{fiscal_year}.pdf", pdf_bytes(a), content_type="application/pdf"
    )
    with transaction.atomic():
        earlier = published(fiscal_year)
        try:
            if earlier is not None:
                documents.add_version(earlier, file=upload, note="Published again", actor=SYSTEM)
                document = earlier
            else:
                document = documents.create_document(
                    title=title_for(fiscal_year),
                    category=Category.FINANCIAL,
                    visibility="owners",
                    folder=_folder(),
                    file=upload,
                    description=(
                        "Nine months of actual income and expenses and the last three months "
                        "from the budget, line by line, before the year ends."
                    ),
                    dated_on=a["through"],
                    actor=SYSTEM,
                )
        except documents.DocumentError as exc:
            raise ItemizedError(str(exc)) from exc
        document.refresh_from_db()
        record_event(
            "books.itemized_accounting_published",
            actor=actor,
            request=request,
            target=document,
            metadata={
                "fiscal_year": fiscal_year,
                "version": document.current_version.number,
                "basis": a["basis"],
            },
        )
    return document

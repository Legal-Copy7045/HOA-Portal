"""The general ledger (0.54.0): every posting of the books by account and
date, with a running balance per account. Read-only, built on the one
journal (``ledger.accounting.journal_lines`` through ``journal.journal``,
with the books' opening lines and the interfund lines the balances use), so
its figures are the statements' figures: there is no second ledger.

Basis (D138): the fiscal year's official basis unless the page asks for the
other, which is labelled supplementary. The historic layer (D129) is never
part of the books; it can be listed on its own ("Historic (unaudited)"),
never mixed with postings.

Balances are shown the way each account normally runs: debit less credit for
assets and expenses, credit less debit for liabilities, fund balance and
income. Integer cents throughout.
"""

from __future__ import annotations

import csv
import datetime
import io
import re
from collections import defaultdict
from dataclasses import dataclass, field

from django.urls import reverse

from audit.services import record_event
from core.policy import SYSTEM, require
from core.scoping import system_access
from ledger import chart
from ledger.books import funds, journal

# source key -> (label, journals)
SOURCES = {
    "owner": (
        "Owner accounts",
        {"Owner payments", "Owner charges", "Owner credits", "Disbursements"},
    ),
    "invoices": ("Invoices", {"Vendor payments", "Vendor invoices", "Prepaid expenses"}),
    "bank": ("Bank", {"Bank"}),
    "stripe": ("Stripe", {"Online payments"}),
    # Journal entries and opening balances: every other journal, so a new kind
    # of entry is listed without changing this file.
    "journal": ("Journal entries", set()),
    "historic": ("Historic (unaudited)", set()),
}
SOURCE_CHOICES = [(k, label) for k, (label, _j) in SOURCES.items()]
DEBIT_NORMAL = {"asset", "expense"}


def source_of(journal_name: str) -> str:
    for key, (_label, journals) in SOURCES.items():
        if journal_name in journals:
            return key
    return "journal"


@dataclass
class Row:
    date: datetime.date
    journal: str
    ref: str
    memo: str
    fund: str
    debit: int
    credit: int
    lot_number: str = ""
    balance: int = 0
    url: str = ""


@dataclass
class AccountBlock:
    label: str
    number: str
    name: str
    kind: str
    opening: int = 0
    rows: list = field(default_factory=list)
    debit: int = 0
    credit: int = 0
    closing: int = 0


def _signed(kind: str, debit: int, credit: int) -> int:
    return debit - credit if kind in DEBIT_NORMAL else credit - debit


_REF = re.compile(r"^([A-Z]+)(\d+)")


def _links(rows: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """(journal, ref) -> the page of the record behind it."""
    from ledger.books.models import InvoiceAccrual
    from ledger.models import LedgerEntry
    from operations.models import InvoicePayment

    want: dict[str, set[int]] = defaultdict(set)
    for _j, ref in rows:
        m = _REF.match(ref or "")
        if m:
            want[m.group(1)].add(int(m.group(2)))
    with system_access("general ledger: links"):
        lots = dict(LedgerEntry.objects.filter(pk__in=want["L"]).values_list("pk", "lot_id"))
    payments = dict(InvoicePayment.objects.filter(pk__in=want["P"]).values_list("pk", "invoice_id"))
    accruals = dict(InvoiceAccrual.objects.filter(pk__in=want["A"]).values_list("pk", "invoice_id"))
    out = {}
    for j, ref in rows:
        m = _REF.match(ref or "")
        if not m:
            continue
        prefix, pk = m.group(1), int(m.group(2))
        url = ""
        if prefix == "L" and pk in lots:
            url = reverse("lot_ledger", args=[lots[pk]])
        elif prefix == "P" and pk in payments:
            url = reverse("invoice_detail", args=[payments[pk]])
        elif prefix == "A" and pk in accruals:
            url = reverse("invoice_detail", args=[accruals[pk]])
        elif prefix in ("S", "E", "O") or (prefix == "B" and j == "Online payments"):
            url = reverse("online_payments")
        elif prefix == "B":
            url = reverse("books_coding")
        elif prefix == "K":
            url = reverse("disbursements")
        elif prefix in ("OB", "OPEN"):
            url = reverse("books_accounts")
        if url:
            out[(j, ref)] = url
    return out


def _historic_lines(start, end, fund: str) -> list[journal.JLine]:
    """The imported income and spending lines of the months in range, as
    one-sided lines (expense a debit, income a credit; a credit or reversal
    the other way, D139)."""
    from ledger.historic import services as historic

    maps = historic.mapping()
    out = []
    for n, v in enumerate(historic.current_values("lines")):
        month = v.get("month")
        if v.get("kind") not in ("income", "expense") or not month or not v.get("amount"):
            continue
        if isinstance(month, str):
            year, mm = month.split("-")[:2]
            month = datetime.date(int(year), int(mm), 1)
        if not (start.replace(day=1) <= month <= end) or (fund and v.get("fund") != fund):
            continue
        cents = v["amount"]
        debit = cents if v["kind"] == "expense" else -cents
        out.append(
            journal.JLine(
                month,
                "Historic (unaudited)",
                f"H{month:%Y-%m}",
                historic.account_for(v, maps),
                max(debit, 0),
                max(-debit, 0),
                (v.get("description") or v.get("category_name") or "")[:120],
                "",
                v.get("fund") or "operating",
                v["kind"],
                -(n + 1),
            )
        )
    return out


def build(
    *,
    start: datetime.date,
    end: datetime.date,
    basis: str,
    account: chart.ChartAccount | None = None,
    fund: str = "",
    source: str = "",
) -> dict:
    """The ledger for ``start`` to ``end``: accounts in chart order, each with
    its balance before ``start``, its lines with a running balance, totals
    and its balance at ``end``. ``account`` includes the accounts under it."""
    first = funds.books_start()
    if source == "historic":
        lines, before = _historic_lines(start, end, fund), []
    elif first is None or end < first:
        return {"blocks": [], "debit": 0, "credit": 0, "no_books": first is None}
    else:
        everything = journal.with_interfund(
            journal.opening_lines()
            + journal.journal(first + datetime.timedelta(days=1), end, basis)
        )
        if fund:
            everything = [x for x in everything if x.fund == fund]
        before = [x for x in everything if x.date < start] if not source else []
        lines = [x for x in everything if x.date >= start]
        if source:
            lines = [x for x in lines if source_of(x.journal) == source]
    index = chart._index()
    keep = None
    if account is not None:
        ids = chart.descendant_ids(account)
        keep = {label for label, a in index.items() if a.pk in ids}
    blocks: dict[str, AccountBlock] = {}

    def block(line) -> AccountBlock | None:
        if keep is not None and line.account not in keep:
            return None
        if line.account not in blocks:
            a = index.get(line.account)
            kind = a.kind if a else line.account_kind
            blocks[line.account] = AccountBlock(
                label=line.account,
                number=(a.number or "") if a else "",
                name=a.name if a else line.account,
                kind=kind,
            )
        return blocks[line.account]

    for x in before:
        b = block(x)
        if b is not None:
            b.opening += _signed(b.kind, x.debit, x.credit)
    ordered = sorted(lines, key=lambda x: (x.date, x.journal, x.ref, x.pair))
    links = _links([(x.journal, x.ref) for x in ordered]) if source != "historic" else {}
    hist_url = reverse("historic_lines") if source == "historic" else ""
    for x in ordered:
        b = block(x)
        if b is None:
            continue
        b.rows.append(
            Row(
                x.date,
                x.journal,
                x.ref,
                x.memo,
                x.fund,
                x.debit,
                x.credit,
                x.lot_number,
                url=links.get((x.journal, x.ref), hist_url),
            )
        )
    order = {a.label: i for i, (a, _d) in enumerate(chart.tree())}
    out = sorted(blocks.values(), key=lambda b: (order.get(b.label, 10**6), b.label))
    for b in out:
        running = b.opening
        for r in b.rows:
            running += _signed(b.kind, r.debit, r.credit)
            r.balance = running
            b.debit += r.debit
            b.credit += r.credit
        b.closing = running
    return {
        "blocks": out,
        "debit": sum(b.debit for b in out),
        "credit": sum(b.credit for b in out),
        "no_books": False,
    }


HEADER = [
    "Account number",
    "Account",
    "Date",
    "Journal",
    "Reference",
    "Memo",
    "Fund",
    "Debit",
    "Credit",
    "Balance",
    "Lot number",
]


def _cents(v: int) -> str:
    return f"{v // 100}.{v % 100:02d}" if v >= 0 else f"-{_cents(-v)}"


def export_csv(data: dict, *, actor, request=None, basis: str = "") -> bytes:
    """The ledger shown, as CSV: an opening line, every posting and a closing
    line per account. Owners appear by address in the memo and lot number
    last, as in the journal export (D40)."""
    from core.lists import safe_cell  # text cells never run as formulas (C5)

    require(actor, "books.view")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HEADER)
    rows = 0
    for b in data["blocks"]:
        w.writerow(
            [
                safe_cell(b.number),
                safe_cell(b.name),
                "",
                "",
                "",
                "Balance before",
                "",
                "",
                "",
                _cents(b.opening),
                "",
            ]
        )
        for r in b.rows:
            w.writerow(
                [
                    safe_cell(b.number),
                    safe_cell(b.name),
                    r.date.isoformat(),
                    safe_cell(r.journal),
                    safe_cell(r.ref),
                    safe_cell(r.memo),
                    safe_cell(r.fund),
                    _cents(r.debit) if r.debit else "",
                    _cents(r.credit) if r.credit else "",
                    _cents(r.balance),
                    r.lot_number,
                ]
            )
            rows += 1
        w.writerow(
            [
                safe_cell(b.number),
                safe_cell(b.name),
                "",
                "",
                "",
                "Balance at the end",
                "",
                _cents(b.debit),
                _cents(b.credit),
                _cents(b.closing),
                "",
            ]
        )
    record_event(
        "books.general_ledger_exported",
        actor=None if actor is SYSTEM else actor,
        request=request,
        metadata={"accounts": len(data["blocks"]), "lines": rows, "basis": basis},
    )
    return buf.getvalue().encode("utf-8")

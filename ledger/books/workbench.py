"""Find the difference: the reconciliation workbench for one bank account and
one month (D123; owner, 2026-11-29: "an option to go to a transactions list
to look for discrepancies").

Bank lines (feed and imports, with their source and import batch) and the
book's cash items side by side for the month, the unmatched ones marked on
both sides, and totals that add up to the month-end difference:

    difference = bank lines not in the books + what no line explains

(items in transit are already part of the reconciliation, so they are shown
but are not a cause). Suggestions: a line and an item the matching rules
pair (owner money only with its reference, never on the amount alone); one
unmatched line equal to the difference; two whose sum is; lines that look
twice in the books, and imports made despite warnings (both lead to the
import, where a board member can reverse it); and an opening balance that
does not agree with the bank's balance at the books' start.
"""

from __future__ import annotations

import datetime
from collections import defaultdict
from dataclasses import dataclass, field

from core.money import format_cents
from core.scoping import internal
from ledger.books import coding, funds, journal, periods

PAIR_LIMIT = 200  # unmatched lines searched for a pair (n² at most 40,000)


def direction(difference: int) -> str:
    """The difference in words, once and with its direction."""
    if difference < 0:
        return f"books are {format_cents(-difference)} higher than the bank"
    return f"bank is {format_cents(difference)} higher than the books"


def opening_gap(setup) -> int | None:
    """The bank's balance at the books' start less the opening balance in
    the books (None when the bank's balance then is not known)."""
    start = funds.books_start()
    if start is None:
        return None
    bank, _source = journal.bank_balance(setup.connection, start)
    if bank is None:
        bank = _first_statement_opening(setup)
    if bank is None:
        return None
    return bank - (setup.opening_balance_cents or 0)


def _first_statement_opening(setup) -> int | None:
    from ledger.bankfeeds.models import ImportStatus, StatementImport

    first = (
        StatementImport.objects.filter(
            connection_id=setup.connection_id,
            status=ImportStatus.COMMITTED,
            opening_cents__isnull=False,
            period_start__isnull=False,
        )
        .exclude(batch__reversal__isnull=False)
        .order_by("period_start", "id")
        .first()
    )
    start = funds.books_start()
    if first is None or start is None or first.period_start > start + datetime.timedelta(days=1):
        return None
    return first.opening_cents


@dataclass
class Filters:
    unmatched_only: bool = False
    min_cents: int | None = None
    max_cents: int | None = None
    since: datetime.date | None = None
    until: datetime.date | None = None
    source: str = ""

    def keep(self, on, cents, source="", handled=False) -> bool:
        if self.unmatched_only and handled:
            return False
        if self.min_cents is not None and abs(cents) < self.min_cents:
            return False
        if self.max_cents is not None and abs(cents) > self.max_cents:
            return False
        if self.since and on < self.since:
            return False
        if self.until and on > self.until:
            return False
        return not (self.source and source and source != self.source)


@dataclass
class Bench:
    setup: object
    period: str
    start: datetime.date
    end: datetime.date
    rec: object
    lines: list = field(default_factory=list)
    items: list = field(default_factory=list)
    unmatched_bank_total: int = 0
    unexplained: int = 0
    in_transit: int = 0
    suggestions: list = field(default_factory=list)
    sources: list = field(default_factory=list)

    @property
    def difference(self) -> int | None:
        return self.rec.difference

    @property
    def words(self) -> str:
        return direction(self.difference) if self.difference else "it reconciles"


KIND_WORDS = {
    "deposit": "Deposit",
    "payout": "Stripe payout",
    "payment": "Vendor payment",
    "returned": "Returned payment",
    "check": "Check to an owner",
    "check_void": "Voided check",
    "gl": "Coded bank line",
    "opening_fix": "Opening balance correction",
    "investment": "Investment",
}


@internal("books: reconciliation workbench")
def build(setup, key: str, filters: Filters | None = None) -> Bench:
    from ledger.bankfeeds.matching import active_matches, suggestions
    from ledger.bankfeeds.services import live_lines

    filters = filters or Filters()
    start, end = periods.month_bounds(key)
    items = journal.cash_items(max(end, start))
    rec = journal.reconcile_account(setup, end, items)
    bench = Bench(setup=setup, period=key, start=start, end=end, rec=rec)
    handled = coding.handled_line_ids()
    matched_to = {
        line: (kind, obj, pk)
        for pk, line, kind, obj in active_matches().values_list(
            "pk", "transaction_id", "kind", "object_id"
        )
    }
    books_start = funds.books_start() or datetime.date(1900, 1, 1)
    # Every unhandled line since the books' start is part of the difference,
    # whichever month it is in.
    unhandled = [
        x
        for x in coding.unhandled_lines(through=end, connection_ids={setup.connection_id})
        if x.posted_on > books_start
    ]
    bench.unmatched_bank_total = sum(x.amount_cents for x in unhandled)
    bench.unexplained = (rec.difference or 0) - bench.unmatched_bank_total
    bench.in_transit = rec.outstanding_in + rec.outstanding_out - rec.bank_ahead
    month_lines = list(
        live_lines()
        .filter(connection_id=setup.connection_id, posted_on__range=(start, end))
        .select_related("statement_import")
        .order_by("posted_on", "id")
    )
    shown_ids = {x.pk for x in month_lines}
    month_lines += [x for x in unhandled if x.pk not in shown_ids]  # earlier months too
    bench.sources = sorted({x.source for x in month_lines})
    for x in sorted(month_lines, key=lambda x: (x.posted_on, x.pk)):
        is_handled = x.pk in handled
        if not filters.keep(x.posted_on, x.amount_cents, x.source, is_handled):
            continue
        bench.lines.append(
            {
                "line": x,
                "handled": is_handled,
                "match": matched_to.get(x.pk),
                "batch_import": x.statement_import_id,
                "earlier": x.posted_on < start,
            }
        )
    outstanding = {(i.kind, i.object_id) for i in rec.outstanding}
    for i in items:
        if i.connection_id != setup.connection_id or i.kind == "gl":
            continue
        open_ = (i.kind, i.object_id) in outstanding
        if not (start <= i.on <= end or open_):
            continue
        if not filters.keep(i.on, i.amount_cents, "", not open_):
            continue
        bench.items.append(
            {"item": i, "label": KIND_WORDS.get(i.kind, i.kind), "outstanding": open_}
        )
    bench.suggestions = _suggestions(bench, unhandled, suggestions)
    return bench


def _suggestions(bench: Bench, unhandled: list, suggest) -> list[dict]:
    out: list[dict] = []
    diff = bench.difference or 0
    referenced = set()
    for row in suggest(unhandled):
        line = row["line"]
        if row["candidates"]:
            referenced.add(line.pk)
        for c in row["candidates"][:1]:
            out.append(
                {
                    "kind": "match",
                    "text": f"{line.posted_on:%b %-d} {format_cents(line.amount_cents)} may be "
                    f"{c.label} of {c.on:%b %-d}.",
                    "line": row["line"],
                    "candidate": c,
                }
            )
    # A deposit without a reference whose text names an owner (0.48.0):
    # suggested only, confirmed by a board member with one click.
    from ledger.bankfeeds import owner_hints

    for row in owner_hints.suggestions(unhandled, referenced=referenced):
        line, hint = row["line"], row["hint"]
        out.append(
            {
                "kind": "owner",
                "text": f"{line.posted_on:%b %-d} {format_cents(line.amount_cents)} names "
                f"{hint.why_words}: it may be a payment from account {hint.account_number} "
                f"({hint.lot_label}).",
                "line": line,
                "hint": hint,
            }
        )
    if diff:
        singles = [x for x in unhandled if x.amount_cents == diff]
        for x in singles[:3]:
            out.append(
                {
                    "kind": "single",
                    "text": f"The bank line of {x.posted_on:%b %-d} "
                    f"({format_cents(x.amount_cents)}) alone is the whole difference: it is not "
                    "in the books.",
                    "line": x,
                }
            )
        if not singles:
            pool = unhandled[:PAIR_LIMIT]
            seen: dict = {}
            for x in pool:
                other = seen.get(diff - x.amount_cents)
                if other is not None:
                    out.append(
                        {
                            "kind": "pair",
                            "text": f"The lines of {other.posted_on:%b %-d} and "
                            f"{x.posted_on:%b %-d} together are the difference.",
                            "line": x,
                            "other": other,
                        }
                    )
                    break
                seen.setdefault(x.amount_cents, x)
    out += _twice(bench)
    gap = opening_gap(bench.setup)
    if diff and gap is not None and gap == diff:
        out.append(
            {
                "kind": "opening",
                "text": "The difference equals the gap between the books' opening balance and "
                "the bank's balance at the books' start: the opening balance may be wrong.",
            }
        )
    return out


def _twice(bench: Bench) -> list[dict]:
    """Lines that look twice in the books (same date, amount, text and check
    number from different imports or the feed), and imports made despite
    warnings: both lead to the import, where it can be reversed."""
    from ledger.bankfeeds.models import ImportBatch
    from ledger.bankfeeds.services import live_lines

    groups: dict = defaultdict(list)
    for x in live_lines().filter(
        connection_id=bench.setup.connection_id, posted_on__range=(bench.start, bench.end)
    ):
        key = (x.posted_on, x.amount_cents, (x.description or "").casefold(), x.check_number)
        groups[key].append(x)
    out = []
    for (day, cents, _t, _c), rows in groups.items():
        origins = {(x.source, x.statement_import_id) for x in rows}
        if len(rows) > 1 and len(origins) > 1:
            imported = next((x.statement_import_id for x in rows if x.statement_import_id), None)
            out.append(
                {
                    "kind": "twice",
                    "text": f"{len(rows)} lines of {format_cents(cents)} on {day:%b %-d} with the "
                    "same text came from different sources: one may be a duplicate.",
                    "import_id": imported,
                }
            )
    for b in ImportBatch.objects.filter(
        connection_id=bench.setup.connection_id,
        reversal__isnull=True,
        first_date__lte=bench.end,
        last_date__gte=bench.start,
    ).exclude(warnings=[]):
        out.append(
            {
                "kind": "warned",
                "text": f"An import of {b.committed_at:%b %-d} was confirmed despite warnings: "
                + " ".join(b.warnings)[:300],
                "import_id": b.statement_id,
            }
        )
    return out

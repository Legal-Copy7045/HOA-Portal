"""Opening balances carried over from the previous manager (G4, go-live
plan; owner 2026-12-21: on April 1 "Acri's final balances are loaded as
opening balances").

Each home's balance on the hand-over day comes from the previous manager's
final ledger as a CSV file with three columns: the home (its lot number or
street address), the amount owed and the amount paid ahead. The board
records the as-of day (the day the balances are true at the end of,
usually the books' start date) and the citation (the resolution that loads
them).

* **Dry run first**: the file is read and checked row by row (an unknown or
  repeated home, an amount that is not money, a negative amount, a home
  already loaded) and the totals shown. Nothing is posted.
* **Two board members**: the board member who checked it sends it, and a
  different board member posts it (approval rule ``ledger.opening_import``,
  ``core.delayed`` kind ``ledger.opening_import``), as the rule's fallbacks
  allow. The rows travel in the proposal itself (home ids and cents only),
  so what is posted is exactly what was checked.
* **Posted by the system** on each home's account: an amount owed is a
  charge "Balance carried over from the previous manager", an amount paid
  ahead a credit with the same words, both dated the as-of day, with the
  citation in the description and the reference ``opening:<id>``.
  Append-only like every ledger entry; a mistake is corrected by reversing
  the entry (D146), never by editing it. A home that already has a carried
  balance is refused, so a file cannot be posted twice.
* Dated on or before the books' start, the balances are the opening
  receivables (opening statements read them; the go-live grace period holds
  them, ``ledger/go_live.py``), never income of the portal's first month.
* Audited with counts and totals only; the file itself is not kept.
"""

from __future__ import annotations

import csv
import datetime
import io
from dataclasses import dataclass, field

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core import policy
from core.money import format_cents, parse_cents
from core.scoping import system_access

PERMISSION = "ledger.credit_owner"  # the board
RULE = "ledger.opening_import"
KIND = "ledger.opening_import"
REF_PREFIX = "opening:"
WORDS = "Balance carried over from the previous manager"
MAX_BYTES = 200_000
MAX_ROWS = 2000


class ImportError_(Exception):
    """A refusal; the message is safe to show."""


@dataclass
class Row:
    line: int
    home: str
    lot_id: int | None = None
    label: str = ""
    owed_cents: int = 0
    prepaid_cents: int = 0
    problem: str = ""


@dataclass
class Check:
    rows: list[Row] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # homes with no row

    @property
    def good(self) -> list[Row]:
        return [r for r in self.rows if not r.problem]

    @property
    def ok(self) -> bool:
        return bool(self.good) and not self.problems and all(not r.problem for r in self.rows)

    @property
    def owed_cents(self) -> int:
        return sum(r.owed_cents for r in self.good)

    @property
    def prepaid_cents(self) -> int:
        return sum(r.prepaid_cents for r in self.good)

    @property
    def homes(self) -> int:
        return sum(1 for r in self.good if r.owed_cents or r.prepaid_cents)


def _lots() -> dict:
    from community.models import Lot

    with system_access("opening balances: homes"):
        lots = list(Lot.objects.all())
    by = {}
    for lot in lots:
        by[str(lot.number)] = lot
        by[_norm(lot.street_address)] = lot
    return by


def _norm(text: str) -> str:
    return " ".join((text or "").lower().replace(".", " ").replace(",", " ").split())


def loaded_lot_ids() -> set[int]:
    """Homes that already carry a balance from an earlier import (posted and
    not reversed)."""
    from ledger.models import LedgerEntry

    with system_access("opening balances: already loaded"):
        return set(
            LedgerEntry.objects.unscoped("opening balances")
            .filter(reference__startswith=REF_PREFIX, reversed_by__isnull=True)
            .values_list("lot_id", flat=True)
        )


def _amount(text: str) -> int:
    text = (text or "").strip()
    if not text:
        return 0
    value = parse_cents(text)
    if value < 0:
        raise ValueError("an amount can't be negative (owed and paid ahead are separate columns)")
    return value


def check(data: bytes, *, as_of: datetime.date | None) -> Check:
    """Read and check the file; posts nothing."""
    out = Check()
    if as_of is None:
        out.problems.append("Enter the as-of day: the day the balances are true at the end of.")
    elif as_of > timezone.localdate():
        out.problems.append("The as-of day can't be in the future.")
    if not data:
        out.problems.append("Choose the CSV file from the previous manager.")
        return out
    if len(data) > MAX_BYTES:
        out.problems.append("The file is too large for one association's balances.")
        return out
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        out.problems.append("Save the file as CSV (UTF-8) and try again.")
        return out
    reader = csv.reader(io.StringIO(text))
    lots = _lots()
    loaded = loaded_lot_ids()
    seen: set[int] = set()
    for number, cells in enumerate(reader, start=1):
        if not any(c.strip() for c in cells):
            continue
        if number == 1 and cells and not _looks_like_money(cells[1:3]):
            continue  # the header row
        if len(out.rows) >= MAX_ROWS:
            out.problems.append("Too many rows.")
            break
        cells = [*cells, "", "", ""][:3]
        row = Row(line=number, home=cells[0].strip()[:80])
        lot = lots.get(row.home) or lots.get(_norm(row.home))
        try:
            row.owed_cents = _amount(cells[1])
            row.prepaid_cents = _amount(cells[2])
        except ValueError as exc:
            row.problem = f"Amount: {exc}."
        if lot is None:
            row.problem = row.problem or "No home with this lot number or street address."
        else:
            row.lot_id, row.label = lot.pk, lot.label
            if lot.pk in seen:
                row.problem = row.problem or "This home is listed twice."
            elif lot.pk in loaded:
                row.problem = row.problem or "This home already has a carried-over balance."
            seen.add(lot.pk)
        if not row.problem and row.owed_cents and row.prepaid_cents:
            out.warnings.append(
                f"Line {number} ({row.label}) has both an amount owed and an amount paid ahead; "
                "both are posted."
            )
        out.rows.append(row)
    if not out.rows:
        out.problems.append("The file has no rows.")
    out.missing = sorted(
        {lot.label for lot in lots.values() if lot.pk not in seen and lot.pk not in loaded}
    )
    if as_of is not None:
        from ledger.books.funds import books_start

        start = books_start()
        if start is not None and as_of > start:
            out.warnings.append(
                f"The as-of day is after the books' start ({start:%B} {start.day}, {start.year}): "
                "the balances will count in the portal's own books, not as opening balances."
            )
    return out


def _looks_like_money(cells) -> bool:
    for cell in cells:
        try:
            _amount(cell)
        except ValueError:
            return False
    return True


def pending():
    from core import delayed

    found = delayed.open_actions(KIND)
    return found[0] if found else None


def lines_of(result: Check) -> list[list[int]]:
    """The checked rows to post: [home id, owed cents, paid-ahead cents]."""
    return [
        [r.lot_id, r.owed_cents, r.prepaid_cents]
        for r in result.good
        if r.owed_cents or r.prepaid_cents
    ]


def _clean_lines(lines) -> list[tuple[int, int, int]]:
    """Checked again when sent (they come back from the session)."""
    from community.models import Lot

    try:
        out = [(int(a), int(b), int(c)) for a, b, c in lines]
    except (TypeError, ValueError) as exc:
        raise ImportError_("Check the file again.") from exc
    if not out or len(out) > MAX_ROWS or any(o < 0 or p < 0 for _l, o, p in out):
        raise ImportError_("Check the file again.")
    ids = [x[0] for x in out]
    if len(set(ids)) != len(ids):
        raise ImportError_("Check the file again.")
    with system_access("opening balances: homes"):
        if Lot.objects.filter(pk__in=ids).count() != len(ids):
            raise ImportError_("Check the file again.")
    if set(ids) & loaded_lot_ids():
        raise ImportError_("A home in it already has a carried-over balance: check the file again.")
    return out


def send(*, actor, request=None, lines, as_of: datetime.date, citation: str):
    """The board member who checked the file sends it; a different board
    member posts it."""
    from core import approval_rules, demo_mode
    from core.locks import lock

    policy.require(actor, PERMISSION)
    if not policy.roles_for(actor).has(policy.BOARD):
        raise ImportError_("Only a board member loads opening balances.")
    demo_mode.refuse_switched(request, error=ImportError_)
    citation = " ".join((citation or "").split())[:120]
    if not citation:
        raise ImportError_("Enter the citation: the board resolution that loads these balances.")
    if as_of is None or as_of > timezone.localdate():
        raise ImportError_("Check the file again.")
    approval_rules.require_fresh(RULE, request, error=ImportError_)
    with transaction.atomic():
        lock("ledger.opening_import", 1)
        rows = _clean_lines(lines)
        if pending() is not None:
            raise ImportError_("Opening balances are already waiting for a second board member.")
        owed = sum(o for _l, o, _p in rows)
        prepaid = sum(p for _l, _o, p in rows)
        action = approval_rules.propose(
            RULE,
            KIND,
            actor=actor,
            request=request,
            payload={
                "as_of": as_of.isoformat(),
                "citation": citation,
                "lines": [list(r) for r in rows],
            },
            summary=(
                f"Post opening balances for {len(rows)} home{'s' if len(rows) != 1 else ''}: "
                f"{format_cents(owed)} owed, {format_cents(prepaid)} paid ahead, as of "
                f"{as_of:%B} {as_of.day}, {as_of.year}"
            ),
            delay_hours=0,
        )
        from audit.services import record_event

        record_event(
            "ledger.opening_import_sent",
            actor=actor,
            request=request,
            metadata={
                "delayed_id": action.pk,
                "homes": len(rows),
                "owed_cents": owed,
                "prepaid_cents": prepaid,
            },
        )
    return action


def _apply(action) -> str:
    """A different board member agreed: post every line as the system."""
    from community.models import Lot
    from ledger import services

    payload = action.payload or {}
    try:
        as_of = datetime.date.fromisoformat(payload["as_of"])
        citation = str(payload["citation"])[:120]
        lines = [(int(a), int(b), int(c)) for a, b, c in payload["lines"]]
    except (KeyError, TypeError, ValueError):
        return "The proposal's rows could not be read; nothing was posted."
    loaded = loaded_lot_ids()
    clash = [lot_id for lot_id, _o, _p in lines if lot_id in loaded]
    if clash:
        return "A home in it already has a carried-over balance; nothing was posted."
    ref = f"{REF_PREFIX}{action.pk}"
    day = f"{as_of:%B} {as_of.day}, {as_of.year}"
    words = f"{WORDS} (as of {day}; {citation})"[:200]
    with system_access("opening balances: post"):
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=[x[0] for x in lines])}
    if len(lots) != len({x[0] for x in lines}):
        return "A home in it no longer exists; nothing was posted."
    try:
        with transaction.atomic():
            owed, prepaid = _post_lines(lines, lots, as_of=as_of, words=words, ref=ref)
    except services.LedgerError as exc:
        return f"Nothing was posted: {exc}"
    from audit.services import record_event

    record_event(
        "ledger.opening_import_posted",
        actor=policy.SYSTEM,
        metadata={
            "delayed_id": action.pk,
            "homes": len(lines),
            "owed_cents": owed,
            "prepaid_cents": prepaid,
        },
    )
    return ""


def _post_lines(lines, lots, *, as_of, words: str, ref: str) -> tuple[int, int]:
    from ledger import services
    from ledger.models import EntryKind

    owed = prepaid = 0
    for lot_id, owed_cents, prepaid_cents in lines:
        lot = lots[lot_id]
        if owed_cents > 0:
            services.post_charge(
                lot=lot,
                kind=EntryKind.OTHER_CHARGE,
                amount_cents=owed_cents,
                description=words,
                posted_on=as_of,
                actor=policy.SYSTEM,
                reference=ref,
            )
            owed += owed_cents
        if prepaid_cents > 0:
            services.post_credit(
                lot=lot,
                amount_cents=prepaid_cents,
                description=words,
                actor=policy.SYSTEM,
                posted_on=as_of,
                reference=ref,
            )
            prepaid += prepaid_cents
    return owed, prepaid


def _url(action) -> str:
    return reverse("ledger_opening_import")


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply,
            url=_url,
            area="Books",
            rule_key=RULE,
            refuse_switched=True,
            expires_hours=7 * 24,
        ),
    )


def posted(limit: int = 100) -> list:
    """The carried-over balances on record (board page), newest first."""
    from ledger.models import LedgerEntry

    with system_access("opening balances: list"):
        return list(
            LedgerEntry.objects.unscoped("opening balances")
            .filter(reference__startswith=REF_PREFIX)
            .select_related("lot")
            .order_by("-created_at", "-id")[:limit]
        )

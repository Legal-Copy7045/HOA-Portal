"""Opening balances carried over at the hand-over (G4, go-live
plan; owner 2026-12-21: on April 1 the final balances handed over are
loaded as opening balances).

Each home's balance on the hand-over day comes from the final ledger
handed over as a CSV file with three columns: the home (its lot number or
street address), the amount owed and the amount paid ahead. The board
records the as-of day (the day the balances are true at the end of,
usually the books' start date) and the citation (the resolution that loads
them).

* **Dry run first**: the file is read and checked row by row (an unknown or
  repeated home, an amount that is not money, a negative amount) and the
  totals shown; a home already loaded is left out. Nothing is posted.
* **Two board members**: the board member who checked it sends it, and a
  different board member posts it (approval rule ``ledger.opening_import``,
  ``core.delayed`` kind ``ledger.opening_import``), as the rule's fallbacks
  allow. The rows travel in the proposal itself (home ids and cents only),
  so what is posted is exactly what was checked.
* **Posted by the system** on each home's account: an amount owed is a
  charge "Opening balance carried over", an amount paid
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
WORDS = "Opening balance carried over"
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
    skipped: str = ""  # already loaded by an earlier import: left out, not a problem


@dataclass
class Check:
    rows: list[Row] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # homes with no row

    @property
    def good(self) -> list[Row]:
        return [r for r in self.rows if not r.problem and not r.skipped]

    @property
    def ok(self) -> bool:
        return bool(self.homes) and not self.problems and all(not r.problem for r in self.rows)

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
        if _norm(lot.street_address):  # never a blank key (release stand-in SIR-504)
            by[_norm(lot.street_address)] = lot
    return by


def _norm(text: str) -> str:
    return " ".join((text or "").lower().replace(".", " ").replace(",", " ").split())


# Release 0.155 stand-in SIR-502: a closed month refuses the posting, so the
# dry run and the send say so before a second board member agrees.
CLOSED_WORDS = (
    "The as-of day is in a closed month ({month}): choose a day in an open month, or reopen "
    "that month first."
)


def closed_month(day: datetime.date) -> bool:
    from ledger.books.periods import is_closed

    return is_closed(day)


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


def part_reversed_lot_ids(loaded: set[int]) -> set[int]:
    """Of the homes still loaded, those with one of the two entries of one import reversed:
    the other has to be reversed too before the home is loaded again (catch-up #426). A
    whole import reversed and loaded again is fine."""
    from ledger.models import LedgerEntry

    with system_access("opening balances: already loaded"):
        rows = list(
            LedgerEntry.objects.unscoped("opening balances")
            .filter(reference__startswith=REF_PREFIX, reverses__isnull=True, lot_id__in=loaded)
            .values_list("lot_id", "reference", "reversed_by", "moved_to")
        )
    # One moved to another owner's account by a backdated sale is still loaded (#609).
    undone = {(lot, ref) for lot, ref, reversal, moved in rows if reversal and not moved}
    return {lot for lot, ref, reversal, _moved in rows if not reversal and (lot, ref) in undone}


PART_REVERSED = (
    "Left out: part of an earlier import is still on the account. Reverse that entry too, "
    "then check the file again."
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
    from payments.opening_hold import refuse_file

    out = Check()
    if problem := refuse_file():
        out.problems.append(problem)
    if as_of is None:
        out.problems.append("Enter the as-of day: the day the balances are true at the end of.")
    elif as_of > timezone.localdate():
        out.problems.append("The as-of day can't be in the future.")
    elif closed_month(as_of):
        out.problems.append(CLOSED_WORDS.format(month=f"{as_of:%B %Y}"))
    if not data:
        out.problems.append("Choose the opening balances CSV file.")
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
    part = part_reversed_lot_ids(loaded)
    seen: set[int] = set()
    for number, cells in enumerate(reader, start=1):
        if not any(c.strip() for c in cells):
            continue
        if (
            number == 1
            and cells
            and not _looks_like_money(cells[1:3])
            and not (lots.get(cells[0].strip()) or lots.get(_norm(cells[0])))
        ):
            continue  # the header row (a first row naming a home is checked; SIR-003)
        if len(out.rows) >= MAX_ROWS:
            out.problems.append("Too many rows.")
            break
        cells = [*cells, "", "", ""][:3]
        row = Row(line=number, home=cells[0].strip()[:80])
        # Looked up in full: only what the page shows is cut (#452).
        home = cells[0].strip()
        lot = (lots.get(home) or lots.get(_norm(home))) if _norm(home) else None
        try:
            row.owed_cents = _amount(cells[1])
            row.prepaid_cents = _amount(cells[2])
        except ValueError as exc:
            row.problem = f"Amount: {exc}."
        if lot is None:
            row.problem = row.problem or (
                "No home with this lot number or street address."
                if _norm(row.home)
                else "The home is blank: enter its lot number or street address."
            )
        else:
            row.lot_id, row.label = lot.pk, lot.label
            if lot.pk in seen:
                row.problem = row.problem or "This home is listed twice."
            elif lot.pk in loaded:
                # Board members' own homes are loaded by others in a second
                # pass (D65), so the same file can be checked again: a home
                # already loaded is left out, never posted twice.
                row.skipped = PART_REVERSED if lot.pk in part else "Already loaded: left out."
            seen.add(lot.pk)
        if not row.problem and not row.skipped and row.owed_cents and row.prepaid_cents:
            out.warnings.append(
                f"Line {number} ({row.label}) has both an amount owed and an amount paid ahead; "
                "both are posted."
            )
        out.rows.append(row)
    if not out.rows:
        out.problems.append("The file has no rows.")
    elif not out.problems and not any(r.problem for r in out.rows) and not out.homes:
        # Release 0.155 stand-in SIR-508: say why there is nothing to send.
        out.problems.append(
            "Nothing to post: every home in the file is already loaded or has no balance."
        )
    out.missing = sorted(
        {lot.label for lot in lots.values() if lot.pk not in seen and lot.pk not in loaded}
    )
    if as_of is not None:
        _warn_no_account(out, as_of)
        from ledger.books.funds import books_start

        start = books_start()
        if start is not None and as_of > start:
            out.warnings.append(
                f"The as-of day is after the books' start ({start:%B} {start.day}, {start.year}): "
                "the balances will count in the portal's own books, not as opening balances."
            )
    return out


def _warn_no_account(out: Check, as_of: datetime.date) -> None:
    """A balance dated before any owner's account covers the day is posted to none, so
    no owner sees it (catch-up #440 BUG-002)."""
    from ledger.accounts import account_on

    homes = [
        r.label
        for r in out.rows
        if r.lot_id
        and not r.problem
        and not r.skipped
        and (r.owed_cents or r.prepaid_cents)
        and account_on(r.lot_id, as_of) is None
    ]
    if homes:
        out.warnings.append(
            f"No owner account covers {as_of:%B} {as_of.day}, {as_of.year} for: "
            f"{', '.join(homes)}. The balance would show on no owner's account: check the "
            "owners' start dates in Homes, or use a later as-of day."
        )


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


def own_lot_ids(actor, lot_ids, as_of: datetime.date | None = None) -> set[int]:
    """The homes in ``lot_ids`` that are the actor's own (D65): a board member
    never posts their own home's balance, neither sending nor agreeing. A home
    they owned on ``as_of`` and have sold since is theirs too, as is one whose
    account that day they were ever on the deed of: the balance lands there."""
    from core import conflicts
    from ledger.accounts import account_on

    roles = policy.roles_for(actor)
    deeds = conflicts.deed_account_ids(actor) if as_of is not None else frozenset()
    return {
        lot_id
        for lot_id in lot_ids
        if conflicts.party_to_lots(actor, [lot_id], as_of, roles=roles)
        or (deeds and account_on(lot_id, as_of) in deeds)
    }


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
    if closed_month(as_of):
        raise ImportError_(CLOSED_WORDS.format(month=f"{as_of:%B %Y}"))
    approval_rules.require_fresh(RULE, request, error=ImportError_)
    with transaction.atomic():
        lock("ledger.opening_import", 1)
        rows = _clean_lines(lines)
        if pending() is not None:
            raise ImportError_("Opening balances are already waiting for a second board member.")
        from payments.opening_hold import refuse_file

        if problem := refuse_file():
            raise ImportError_(problem)
        mine = own_lot_ids(actor, [r[0] for r in rows], as_of)
        rows = [r for r in rows if r[0] not in mine]
        if not rows:
            raise ImportError_(
                "Every home in the file is your own: a different board member loads it. If "
                "no other board member can, it waits until one joins the board."
            )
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
                "own_left_out": sorted(mine),
            },
            summary=(
                f"Post opening balances for {len(rows)} home{'s' if len(rows) != 1 else ''}: "
                f"{format_cents(owed)} owed, {format_cents(prepaid)} paid ahead, as of "
                f"{as_of:%B} {as_of.day}, {as_of.year}"
                + (
                    f" ({len(mine)} of your own home{'s' if len(mine) != 1 else ''} left out "
                    "for another board member)"
                    if mine
                    else ""
                )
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


def _the_two_are_the_board(sender, agreer) -> bool:
    """The sender and the member who agreed are the board's only two members today."""
    from core import capacity, sole_board

    two = {getattr(capacity.person_of(u), "pk", None) for u in (sender, agreer)}
    return None not in two and len(two) == 2 and sole_board._board_people() == two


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
    # Whoever agreed never posts their own home's balance (D65): it is left
    # out, for another board member to load.
    agreed_by = [e.by for e in action.events.all() if e.kind == "approved" and e.by is not None]
    # With two board members nobody else could ever agree to the home of the
    # one who agrees (the sender's own are left out already), and it would
    # wait for good with its automatic payments (D-OPENING-TWO): the other
    # member checked and sent that amount, so it is posted. Only while those
    # two are the whole board: with a third member, that one agrees.
    if agreed_by and not _the_two_are_the_board(action.proposed_by, agreed_by[-1]):
        mine = own_lot_ids(agreed_by[-1], [x[0] for x in lines], as_of)
        lines = [x for x in lines if x[0] not in mine]
        if not lines:
            return (
                "Every home in it is your own: a different board member agrees; nothing was "
                "posted. If no other board member can, it waits until one joins the board."
            )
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


def agreed(entry) -> bool:
    """A balance this import posted: two board members agreed it (or the fallback the
    approval rule allows). The reference alone is not enough: people type those too."""
    return entry.posted_by_id is None and entry.reference.startswith(REF_PREFIX)


def _url(action) -> str:
    return reverse("ledger_opening_import")


def _left_out(action) -> str:
    """For the board's "Took effect" email: the homes of the file still without their
    balance (the sender's own, and those of whoever agreed; catch-up #426)."""
    from community.models import Lot

    payload = action.payload or {}
    waiting = {int(x) for x in payload.get("own_left_out", [])}
    waiting |= {int(line[0]) for line in payload.get("lines", [])}
    waiting -= loaded_lot_ids()
    if not waiting:
        return ""
    with system_access("opening balances: homes"):
        labels = sorted(lot.label for lot in Lot.objects.filter(pk__in=waiting))
    return (
        f"Still to load, as a board member never posts their own home's balance: "
        f"{', '.join(labels)}. Another board member checks the same file again to load "
        f"{'them' if len(labels) != 1 else 'it'}."
    )


def register_delayed() -> None:
    from core import delayed

    delayed.register(
        KIND,
        delayed.Handler(
            apply=_apply,
            url=_url,
            applied_note=_left_out,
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


def waiting_lines(action, viewer) -> list[dict]:
    """Each home's line in a waiting proposal, for the board member asked to
    agree (0.15x review SIR-001: they check every line, not only the totals);
    their own homes are marked and left out when they agree."""
    from community.models import Lot

    try:
        lines = [(int(a), int(b), int(c)) for a, b, c in (action.payload or {}).get("lines", [])]
        as_of = datetime.date.fromisoformat((action.payload or {}).get("as_of", ""))
    except (TypeError, ValueError):
        return []
    with system_access("opening balances: waiting"):
        labels = {lot.pk: lot.label for lot in Lot.objects.filter(pk__in=[x[0] for x in lines])}
    mine = own_lot_ids(viewer, [x[0] for x in lines], as_of)
    return [
        {
            "label": labels.get(lot_id, "A home no longer on record"),
            "owed_cents": owed,
            "prepaid_cents": prepaid,
            "yours": lot_id in mine,
        }
        for lot_id, owed, prepaid in lines
    ]

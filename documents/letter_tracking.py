"""Where a mailed board letter is (D-LETTER-TRACK, owner 2026-12-29): on its way,
delivered, or returned, as PostGrid reports it.

``read_all`` is part of ``comms.print_mail.poll`` (every 3 hours, pull only): each piece
of a letter mailed live is read until it is delivered for certain, came back or was
canceled, for at most ``print_mail.POLL_DAYS`` days. "Completed" is PostGrid's guess that
a First-Class piece has arrived, and mail can still come back after it, so it doesn't
end the reading. A test-mode send mails nothing and is never followed.

A piece that came back, was refused or lost, or that PostGrid canceled, waits on the
letter's page and in My items until a board member records that they dealt with it.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from audit.services import record_event
from comms import postgrid
from core import policy
from core.locks import lock
from documents.models import (
    BoardLetter,
    BoardLetterEvent,
    BoardLetterEventKind,
    BoardLetterTracking,
)

STATUS, IMB, CARRIER, CHECKED = (
    BoardLetterTracking.STATUS,
    BoardLetterTracking.IMB,
    BoardLetterTracking.CARRIER,
    BoardLetterTracking.CHECKED,
)
DELIVERED, CANCELED = "delivered", "cancelled"
DEALT_WITH = "dealt_with"
# The carrier's words for certified mail (PostGrid's guide "Carrier tracking").
CAME_BACK = ("return", "returned", postgrid.RETURNED, "refused")
MISSING = ("lost", "failure", CANCELED)  # over once the carrier has it again
NOT_KEPT = ("", "unknown")
LABEL = "label_created"  # nothing scanned yet; kept for its tracking number
CARRIER_WORDS = {
    DELIVERED: "Delivered",
    "return": "Returned to the association",
    "returned": "Returned to the association",
    postgrid.RETURNED: "Returned to the association",
    "refused": "Refused by the recipient",
    "lost": "Lost by USPS",
    "failure": "USPS could not deliver it",
    CANCELED: "Canceled by USPS",
}
USPS_URL = "https://tools.usps.com/go/TrackConfirmAction?tLabels="

BACK_Q = (
    Q(field=IMB, value=postgrid.RETURNED)
    | Q(field=CARRIER, value__in=CAME_BACK)
    | Q(field=STATUS, value=CANCELED)
)


def _mailed():
    return BoardLetterEvent.objects.filter(kind=BoardLetterEventKind.MAILED_SERVICE, live=True)


# --- Reading PostGrid ---------------------------------------------------------------------


@dataclass
class Read:
    checked: int = 0
    new: int = 0
    failure: str = ""


def open_orders() -> list[tuple[BoardLetterEvent, str]]:
    """The pieces still followed: (the letter's mailing event, PostGrid's order)."""
    from comms.print_mail import POLL_DAYS

    since = timezone.now() - datetime.timedelta(days=POLL_DAYS)
    events = list(_mailed().filter(at__gte=since))
    if not events:
        return []
    over = set(
        BoardLetterTracking.objects.filter(
            BACK_Q | Q(field=CARRIER, value=DELIVERED), event__in=events
        ).values_list("order_id", flat=True)
    )
    return [(e, order) for e in events for order in e.provider_orders.split() if order not in over]


def read_all() -> Read:
    """Read every piece still followed once; one that can't be read never stops the others."""
    out = Read()
    if not postgrid.config().live:  # a test key can't read what a live one mailed
        return out
    for event, order_id in open_orders():
        try:
            order = postgrid.get_letter(order_id)
        except postgrid.PostGridError as exc:
            out.failure = exc.code
            if exc.code in postgrid.KEY_GONE:
                break
            continue
        out.checked += 1
        out.new += _keep(event, order_id, STATUS, order.status)
        out.new += _keep(event, order_id, IMB, order.imb_status)
        # The number can be there before the first scan.
        carrier = order.carrier_status
        if carrier in NOT_KEPT and order.tracking_number:
            carrier = LABEL
        out.new += _keep(event, order_id, CARRIER, carrier, order.tracking_number)
    return out


def _keep(event, order_id: str, field_: str, value: str, tracking: str = "") -> bool:
    """One answer, kept when it differs from the last one of its kind."""
    if value in NOT_KEPT:
        return False
    value, tracking = value[:40], tracking[:40]
    with transaction.atomic():
        lock(BoardLetter, event.letter_id)  # takes turns with "I dealt with it"
        rows = BoardLetterTracking.objects.filter(order_id=order_id, field=field_)
        last = rows.order_by("-pk").first()
        if value == LABEL and last is not None:  # one answer without a status hides no scan
            value = last.value
        if last is not None and last.value == value and tracking in ("", last.tracking_number):
            return False
        BoardLetterTracking.objects.create(
            event=event,
            order_id=order_id,
            field=field_,
            value=value,
            tracking_number=tracking,
        )
    return True


# --- What the pages say -------------------------------------------------------------------


@dataclass
class Piece:
    order_id: str
    certified: bool
    words: str = "Handed to PostGrid"
    at: datetime.datetime | None = None
    tracking: str = ""
    delivered: bool = False
    canceled: bool = False  # PostGrid never mailed it
    trouble: BoardLetterTracking | None = None  # it came back, is missing or was canceled
    checked: BoardLetterTracking | None = None

    @property
    def waiting(self) -> bool:
        """Nobody dealt with the newest trouble yet."""
        return self.trouble is not None and (
            self.checked is None or self.checked.pk < self.trouble.pk
        )

    @property
    def copy(self) -> str:
        return "Certified" if self.certified else "First-Class"

    @property
    def tracking_url(self) -> str:
        return f"{USPS_URL}{self.tracking}" if self.tracking else ""


@dataclass
class Tracking:
    pieces: list[Piece] = field(default_factory=list)

    @property
    def waiting(self) -> list[Piece]:
        return [p for p in self.pieces if p.waiting]

    @property
    def words(self) -> str:
        """One line for the list: what went wrong first, else the certified piece."""
        first = next((p for p in self.pieces if p.waiting), None)
        first = first or next((p for p in self.pieces if p.trouble), None)
        first = first or next(iter(self.pieces), None)
        return first.words if first else ""

    @property
    def seen(self) -> str:
        """What "I dealt with it" is about: exactly what the page showed."""
        return " ".join(str(p.trouble.pk) for p in self.waiting)

    @property
    def trouble(self) -> bool:
        return any(p.trouble for p in self.pieces)


def _piece(order_id: str, certified: bool, rows: list[BoardLetterTracking]) -> Piece:
    out = Piece(order_id, certified)
    last: dict[str, BoardLetterTracking] = {}
    for row in rows:
        last[row.field] = row
        out.tracking = row.tracking_number or out.tracking
    out.checked = last.get(CHECKED)
    out.delivered = any(r.field == CARRIER and r.value == DELIVERED for r in rows)

    def found(field_: str, values) -> BoardLetterTracking | None:
        return next((r for r in reversed(rows) if r.field == field_ and r.value in values), None)

    canceled = found(STATUS, (CANCELED,))
    out.trouble = canceled or found(CARRIER, CAME_BACK) or found(IMB, (postgrid.RETURNED,))
    carrier = last.get(CARRIER)
    if out.trouble is None and carrier is not None and carrier.value in MISSING:
        out.trouble = carrier
    out.canceled = canceled is not None
    # The carrier's own word before PostGrid's guess that it arrived.
    if carrier is not None and carrier.value == LABEL:
        carrier = None
    completed = found(STATUS, ("completed",))
    shown = out.trouble or carrier or completed or last.get(IMB) or last.get(STATUS)
    if shown is None:
        return out
    out.at = shown.recorded_at
    if out.canceled:
        out.words = "Not mailed: PostGrid canceled it"
    elif shown.field == CARRIER:
        plain = shown.value.replace("_", " ").capitalize()
        out.words = CARRIER_WORDS.get(shown.value, plain)
    else:
        out.words = postgrid.STATUS_WORDS.get(shown.value, shown.value)
    return out


def of_events(events) -> dict[int, Tracking]:
    """The pieces of each letter mailed live, by letter, read in one pass."""
    from documents.board_letters import FIRST_CLASS

    events = [e for e in events if e.kind == BoardLetterEventKind.MAILED_SERVICE and e.live]
    if not events:
        return {}
    rows: dict[str, list[BoardLetterTracking]] = {}
    for row in BoardLetterTracking.objects.filter(event__in=events):
        rows.setdefault(row.order_id, []).append(row)
    out = {}
    for event in events:
        # Certified goes first, then its First-Class copy (``board_letters._copies``).
        certified = event.mail_class != FIRST_CLASS
        out[event.letter_id] = Tracking(
            [
                _piece(order, certified and n == 0, rows.get(order, []))
                for n, order in enumerate(event.provider_orders.split())
            ]
        )
    return out


def of_letter(st) -> Tracking | None:
    """The pieces of a letter (``board_letters.LetterState``); None unless PostGrid mailed it."""
    return of_events([st.end]).get(st.letter.pk) if st.end is not None else None


def waiting_q() -> Exists:
    """Letters with a piece nobody dealt with yet, as a condition on ``BoardLetter``: part of
    the caller's own query, because My items is read on every page."""
    same = BoardLetterTracking.objects.filter(order_id=OuterRef("order_id"))
    # Missing until the carrier says anything else of it, as in ``_piece``.
    later = same.filter(field=CARRIER, pk__gt=OuterRef("pk")).exclude(value__in=MISSING)
    trouble = BACK_Q | (Q(field=CARRIER, value__in=MISSING) & ~Exists(later))
    dealt = same.filter(field=CHECKED, pk__gt=OuterRef("pk"))
    return Exists(
        BoardLetterTracking.objects.filter(trouble, ~Exists(dealt), event__letter=OuterRef("pk"))
    )


# --- Dealt with ---------------------------------------------------------------------------


def dealt_with(letter: BoardLetter, *, actor, seen: str, request=None) -> int:
    """A board member checked the address of a piece that came back, or saw that one was
    not mailed: its reminder ends. ``seen``: what the page showed
    (``Tracking.seen``); a piece that came back since keeps waiting. Returns how many
    pieces still wait."""
    from documents import board_letters as bl

    policy.require(actor, "mail.print")
    own = bl._refuse_own(letter, actor=actor, action="returned_checked", request=request)
    with transaction.atomic():
        lock(BoardLetter, letter.pk)
        st = bl.state(letter)
        track = of_letter(st)
        shown = set(seen.split())
        done = [p for p in track.waiting if str(p.trouble.pk) in shown] if track else []
        if not done:
            raise bl.LetterError("Nothing of this letter waits for that now.")
        for piece in done:
            # Always a row of its own: the piece may have been dealt with before (``_keep``
            # leaves out what repeats).
            BoardLetterTracking.objects.create(
                event=st.end,
                order_id=piece.order_id,
                field=CHECKED,
                value=DEALT_WITH,
                recorded_by=actor,
            )
        record_event(
            "board_letter.returned_checked",
            actor=actor,
            request=request,
            target=letter,
            metadata={"letter_id": letter.pk, "count": len(done)},
        )
        bl._alone(own, letter, actor=actor, action="returned_checked", request=request)
    return len(track.waiting) - len(done)

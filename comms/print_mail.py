"""Paper mail through the print-and-mail service (D-POSTGRID, optional feature
``print_mail_service``).

A prepared Paper mail mailing (comms/papermail.py) can be sent through
PostGrid (comms/postgrid.py) instead of printed here:

* ``plan(mailing)``: each letter as the service would print it (the
  portal's own letter, without the barcode, plus the service's address page),
  its copies (a notice whose wording says "certified and regular mail" goes
  as two: certified, with an electronic return receipt unless switched off,
  and First-Class) and the estimated cost from the board's price rules
  (``print_mail.*``).
* ``send(mailing, ...)``: board or manager (``mail.print``), never on a
  collection letter about one's own home (D65). Every letter is sent first;
  if one fails, the ones already accepted are cancelled (PostGrid can cancel
  before printing) and nothing is recorded. Then, in one transaction: the
  append-only ``ProviderMailing`` and its ``ProviderPiece`` rows, the
  mailing's "mailed" record (so it cannot also be marked mailed by hand),
  and, with a live key, the service's invoice for the estimated cost on the
  expense line the person chose; it goes through the normal invoice approval
  (the manager never approves). Last, outside that transaction, a collection
  notice's cost is charged to the owner's account where the board's rule
  allows (ledger/collection_costs.py); a refusal there leaves the mailing
  sent and says why. A test key mails nothing: no invoice, no charge.
* ``poll()``: the worker reads the status of letters not yet final (pull
  only); each new status is stored once (``ProviderPieceEvent``). A letter
  USPS returns to the association is a My item until someone records that
  the address was checked.

Audit: counts, ids and amounts only. Nothing here logs a name or address.
"""

from __future__ import annotations

import datetime
import re
import uuid
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from comms import papermail, postgrid
from comms.models import (
    CaseLetterCopy,
    Mailing,
    PrintMailState,
    ProviderMailing,
    ProviderPiece,
    ProviderPieceEvent,
)
from core import locks
from core.policy import require
from core.scoping import system_access

FEATURE = "print_mail_service"
POLL_DAYS = 60  # a letter not final after this long is no longer read


class PrintMailError(ValueError):
    """A refusal with a message safe to show."""


def feature_on(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


def active() -> bool:
    return feature_on() and postgrid.config().configured


# --- Prices -------------------------------------------------------------------------------


def price(pages: int, copy: str, *, receipt: bool) -> int:
    """Cents for one piece of ``pages`` pages (plus the service's address
    page), from the board's price rules."""
    from community.rules import rule

    letter = int(rule("print_mail.letter_cents") or 0)
    extra = int(rule("print_mail.extra_page_cents") or 0)
    cents = letter + extra * max(pages, 1)  # pages after the address page
    if copy == ProviderPiece.CERTIFIED:
        key = "print_mail.certified_receipt_cents" if receipt else "print_mail.certified_cents"
        cents += int(rule(key) or 0)
    return cents


# --- Plan ---------------------------------------------------------------------------------


@dataclass
class PlannedPiece:
    group: int
    lot: object
    copy: str
    mailing_class: str
    pages: int
    cost_cents: int


@dataclass
class Plan:
    pieces: list[PlannedPiece] = field(default_factory=list)
    letters: int = 0
    problems: list[str] = field(default_factory=list)
    certified: bool = False

    @property
    def total_cents(self) -> int:
        return sum(p.cost_cents for p in self.pieces)


def _copies(certified: bool, receipt: bool) -> list[tuple[str, str]]:
    if not certified:
        return [(ProviderPiece.REGULAR, postgrid.FIRST_CLASS)]
    return [
        (
            ProviderPiece.CERTIFIED,
            postgrid.CERTIFIED_RECEIPT if receipt else postgrid.CERTIFIED,
        ),
        (ProviderPiece.REGULAR, postgrid.FIRST_CLASS),
    ]


def sender_address() -> postgrid.Address | None:
    name, lines = papermail.return_lines()
    body = lines[1:] if len(lines) > 1 else lines
    for end in range(len(body), 0, -1):
        found = postgrid.parse_address(name, body[max(0, end - 3) : end], company=True)
        if found:
            return found
    return None


def _recipient(letter: dict) -> postgrid.Address | None:
    return postgrid.parse_address(letter["owner_names"], letter["address"].splitlines())


def plan(mailing: Mailing, *, receipt: bool = True, render: bool = False) -> Plan:
    """What sending ``mailing`` through the service would mail and cost.
    ``render`` makes each letter's PDF to count its pages (otherwise one page
    is assumed per letter for the estimate)."""
    certified = papermail.certified(mailing)
    out = Plan(certified=certified)
    letters = papermail.letters(mailing)
    out.letters = len(letters)
    if sender_address() is None:
        out.problems.append(
            "The association's return address could not be read: on Letters and certificates, "
            'put the street and the "City, ST 12345" line in the letterhead or the remit-to '
            "address."
        )
    for letter in letters:
        if _recipient(letter) is None:
            out.problems.append(
                f"The mailing address for {letter['lot'].label} does not read as a US address "
                '(street, then "City, ST 12345"): fix it on the home\'s page, or print this '
                "mailing instead."
            )
            continue
        pages = papermail.one_letter_pdf(mailing, letter)[1] if render else 1
        for copy, mailing_class in _copies(certified, receipt):
            out.pieces.append(
                PlannedPiece(
                    group=letter["index"],
                    lot=letter["lot"],
                    copy=copy,
                    mailing_class=mailing_class,
                    pages=pages,
                    cost_cents=price(pages, copy, receipt=receipt),
                )
            )
    return out


def provider_mailing(mailing: Mailing) -> ProviderMailing | None:
    with system_access("service mailing"):
        return ProviderMailing.objects.filter(mailing=mailing).first()


def case_letter(mailing: Mailing):
    """The collection-case letter this mailing carries, if any."""
    with system_access("case letter copy"):
        row = CaseLetterCopy.objects.filter(mailing=mailing).select_related("letter").first()
    return row.letter if row else None


def default_category():
    """An active expense line named for postage, printing or mail, if any."""
    from operations.models import ExpenseCategory

    for c in ExpenseCategory.objects.filter(active=True).order_by("code"):
        if re.search(r"postage|printing|mail", c.name, re.I):
            return c
    return None


def _vendor(*, actor, request):
    from operations import services as ops
    from operations.models import Vendor

    found = Vendor.objects.filter(name__iexact="PostGrid").order_by("id").first()
    if found:
        return found
    return ops.save_vendor(
        actor=actor,
        request=request,
        name="PostGrid",
        services="Print and mail service",
        notes="Added by the portal when paper mail was first sent through PostGrid.",
    )


# --- Send ---------------------------------------------------------------------------------


@dataclass
class Result:
    provider_mailing: ProviderMailing
    live: bool
    pieces: int
    estimated_cents: int
    invoice: object = None
    charged_cents: int = 0
    charge_problem: str = ""


def _refuse_own(mailing: Mailing, actor, request) -> None:
    letter = case_letter(mailing)
    if letter is None:
        return
    from core import conflicts

    with system_access("own matter: case of the letter"):
        case = letter.case
    conflicts.refuse(
        actor, case, area="collection", action="service_send", request=request, error=PrintMailError
    )


def send(
    mailing: Mailing,
    *,
    actor,
    category=None,
    receipt: bool = True,
    double_sided: bool = False,
    request=None,
) -> Result:
    require(actor, "mail.print")
    if not feature_on(request):
        raise PrintMailError("The print and mail service is switched off (Features).")
    cfg = postgrid.config()
    if not cfg.configured:
        raise PrintMailError(f"PostGrid cannot be used: {cfg.problem}.")
    _refuse_own(mailing, actor, request)
    if papermail.closing_event(mailing) is not None:
        raise PrintMailError("This mailing is already marked as mailed or not sent.")
    if provider_mailing(mailing) is not None:
        raise PrintMailError("This mailing was already sent through the service.")
    live = cfg.live
    if live and category is None:
        raise PrintMailError("Choose the expense line for the service's invoice.")
    sender = sender_address()
    the_plan = plan(mailing, receipt=receipt, render=False)
    if the_plan.problems:
        raise PrintMailError(" ".join(the_plan.problems))
    if not the_plan.pieces:
        raise PrintMailError("This mailing has no letters to send.")
    letters = {letter["index"]: letter for letter in papermail.letters(mailing)}

    # 1. Every letter to the service; on a failure, cancel what was accepted.
    sent: list[tuple[PlannedPiece, str, str]] = []
    try:
        for piece in the_plan.pieces:
            letter = letters[piece.group]
            pdf_bytes, pages = papermail.one_letter_pdf(mailing, letter)
            piece.pages = pages
            piece.cost_cents = price(pages, piece.copy, receipt=receipt)
            key = uuid.uuid4().hex
            order = _create_with_retry(
                to=_recipient(letter),
                sender=sender,
                pdf_bytes=pdf_bytes,
                mailing_class=piece.mailing_class,
                double_sided=double_sided,
                idempotency_key=key,
                description=f"Paper mail {mailing.pk}, letter {piece.group + 1} ({piece.copy})",
                metadata={"mailing": str(mailing.pk), "letter": str(piece.group)},
            )
            if order.live != live:
                raise postgrid.PostGridError("mode")
            sent.append((piece, key, order.id))
    except postgrid.PostGridError as exc:
        cancelled = _cancel_all([order_id for _p, _k, order_id in sent])
        note = ""
        if sent:
            note = (
                f" {cancelled} of {len(sent)} letter(s) already accepted were cancelled"
                + ("" if cancelled == len(sent) else "; cancel the rest on PostGrid's dashboard")
                + "."
            )
        raise PrintMailError(f"PostGrid: {exc.words}.{note} Nothing was recorded.") from exc

    estimated = sum(p.cost_cents for p, _k, _o in sent)
    # 2. Record it all at once.
    with transaction.atomic():
        locks.lock(Mailing, mailing.pk)
        if papermail.closing_event(mailing) is not None or provider_mailing(mailing):
            raise PrintMailError("This mailing was marked meanwhile; cancel on PostGrid.")
        invoice = None
        if live and estimated > 0:
            from operations import services as ops

            invoice = ops.create_invoice(
                vendor=_vendor(actor=actor, request=request),
                number=f"PG-{mailing.pk}",
                invoice_date=timezone.localdate(),
                amount_cents=estimated,
                category=category,
                description=(
                    f"Print and mail: {len(sent)} piece(s) of paper mail {mailing.pk}, "
                    "estimated from the price rules; check against PostGrid's monthly bill."
                ),
                actor=actor,
                request=request,
            )
        row = ProviderMailing.objects.create(
            mailing=mailing,
            live=live,
            certified_receipt=receipt,
            double_sided=double_sided,
            pieces_count=len(sent),
            estimated_cents=estimated,
            category=category,
            invoice=invoice,
            sent_by=actor,
        )
        for piece, key, order_id in sent:
            created = ProviderPiece.objects.create(
                provider_mailing=row,
                group=piece.group,
                lot_id=piece.lot.pk,
                copy=piece.copy,
                mailing_class=piece.mailing_class,
                idempotency_key=key,
                order_id=order_id,
                pages=piece.pages,
                cost_cents=piece.cost_cents,
            )
            ProviderPieceEvent.objects.create(
                piece=created, field=ProviderPieceEvent.STATUS, value="ready"
            )
        if live:
            papermail.record_mailed(
                mailing, actor=actor, mailed_on=timezone.localdate(), request=request
            )
        else:
            # Test mode: nothing was mailed, so the mailing is closed as not sent.
            papermail.record_mailed(mailing, actor=actor, discard=True, request=request)
        record_event(
            "mailing.service_sent",
            actor=actor,
            request=request,
            target=mailing,
            metadata={
                "letters": the_plan.letters,
                "pieces": len(sent),
                "live": live,
                "estimated_cents": estimated,
                "invoice_id": invoice.pk if invoice else None,
            },
        )
    result = Result(row, live, len(sent), estimated, invoice)

    # 3. A collection notice's cost on the owner's account, where allowed.
    letter = case_letter(mailing)
    if letter is not None and live:
        from ledger import collection_costs

        ok, _citation = collection_costs.allowed()
        if ok:
            try:
                collection_costs.charge(
                    letter,
                    estimated,
                    how="service",
                    mailing_id=mailing.pk,
                    actor=actor,
                    request=request,
                )
                result.charged_cents = estimated
            except collection_costs.MailingCostError as exc:
                result.charge_problem = str(exc)
        else:
            result.charge_problem = collection_costs.explanation()
    return result


def _create_with_retry(**kwargs) -> postgrid.Order:
    """One retry with the same idempotency key after a network or server
    error: PostGrid answers it with the first order, never a second one."""
    try:
        return postgrid.create_letter(**kwargs)
    except postgrid.PostGridError as exc:
        if not exc.transient:
            raise
        return postgrid.create_letter(**kwargs)


def _cancel_all(order_ids: list[str]) -> int:
    done = 0
    for order_id in order_ids:
        try:
            postgrid.cancel_letter(order_id)
            done += 1
        except postgrid.PostGridError:
            continue
    return done


# --- Status -------------------------------------------------------------------------------


def _record(
    piece: ProviderPiece, field_: str, value: str, tracking: str = "", recorded_by=None
) -> bool:
    if not value:
        return False
    if ProviderPieceEvent.objects.filter(piece=piece, field=field_, value=value).exists():
        return False
    try:
        with transaction.atomic():
            ProviderPieceEvent.objects.create(
                piece=piece,
                field=field_,
                value=value[:40],
                tracking_number=tracking[:40],
                recorded_by=recorded_by,
            )
    except IntegrityError:
        return False
    return True


def open_pieces() -> list[ProviderPiece]:
    since = timezone.now() - datetime.timedelta(days=POLL_DAYS)
    with system_access("service pieces"):
        final = ProviderPieceEvent.objects.filter(
            field=ProviderPieceEvent.STATUS, value__in=postgrid.FINAL_STATUSES
        ).values("piece_id")
        return list(ProviderPiece.objects.filter(created_at__gte=since).exclude(pk__in=final))


def poll() -> dict:
    """Read every letter not yet final once; store each new status once."""
    state = PrintMailState.get()
    state.last_poll_at = timezone.now()
    new = checked = 0
    failure = ""
    with system_access("service status"):
        for piece in open_pieces():
            try:
                order = postgrid.get_letter(piece.order_id)
            except postgrid.PostGridError as exc:
                failure = exc.code
                if exc.code in ("auth", "bad_key", "not_configured"):
                    break
                continue
            checked += 1
            new += _record(piece, ProviderPieceEvent.STATUS, order.status)
            new += _record(piece, ProviderPieceEvent.IMB, order.imb_status)
            new += _record(
                piece, ProviderPieceEvent.CARRIER, order.carrier_status, order.tracking_number
            )
    state.last_checked = checked
    if failure:
        state.last_failure_at, state.last_failure = timezone.now(), failure
    else:
        state.last_success_at = timezone.now()
    state.save()
    return {"checked": checked, "new": new, "failure": failure}


def piece_rows(row: ProviderMailing) -> list[dict]:
    """For the mailing page: each piece with its latest words and tracking."""
    from community.models import Lot

    with system_access("service pieces"):
        pieces = list(ProviderPiece.objects.filter(provider_mailing=row))
        events = list(
            ProviderPieceEvent.objects.filter(piece__in=[p.pk for p in pieces]).order_by(
                "recorded_at", "id"
            )
        )
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    by_piece: dict[int, list] = {}
    for e in events:
        by_piece.setdefault(e.piece_id, []).append(e)
    out = []
    for p in pieces:
        own = by_piece.get(p.pk, [])
        status = [e for e in own if e.field == ProviderPieceEvent.STATUS]
        imb = [e for e in own if e.field == ProviderPieceEvent.IMB]
        tracking = next((e.tracking_number for e in reversed(own) if e.tracking_number), "")
        latest = (imb or status)[-1].value if (imb or status) else ""
        out.append(
            {
                "piece": p,
                "lot": lots.get(p.lot_id),
                "words": postgrid.STATUS_WORDS.get(latest, latest or "Sent"),
                "returned": any(e.value == postgrid.RETURNED for e in imb),
                "checked": any(e.field == ProviderPieceEvent.CHECKED for e in own),
                "tracking": tracking,
            }
        )
    return out


def returned_pieces() -> list[dict]:
    """Letters USPS returned to the association, not yet marked checked."""
    with system_access("service pieces"):
        returned = set(
            ProviderPieceEvent.objects.filter(
                field=ProviderPieceEvent.IMB, value=postgrid.RETURNED
            ).values_list("piece_id", flat=True)
        )
        checked = set(
            ProviderPieceEvent.objects.filter(
                field=ProviderPieceEvent.CHECKED, piece_id__in=returned
            ).values_list("piece_id", flat=True)
        )
        pieces = list(
            ProviderPiece.objects.filter(pk__in=returned - checked).select_related(
                "provider_mailing"
            )
        )
    from community.models import Lot

    with system_access("homes of returned letters"):
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in={p.lot_id for p in pieces})}
    return [{"piece": p, "lot": lots.get(p.lot_id)} for p in pieces]


def mark_checked(piece: ProviderPiece, *, actor, request=None) -> None:
    require(actor, "mail.print")
    with system_access("service pieces"):
        returned = ProviderPieceEvent.objects.filter(
            piece=piece, field=ProviderPieceEvent.IMB, value=postgrid.RETURNED
        ).exists()
        if not returned:
            raise PrintMailError("This letter was not returned.")
        if not _record(piece, ProviderPieceEvent.CHECKED, "address_checked", recorded_by=actor):
            raise PrintMailError("Already marked.")
    record_event(
        "mailing.service_checked",
        actor=actor,
        request=request,
        target=piece.provider_mailing.mailing,
        metadata={"piece_id": piece.pk},
    )


def status_summary() -> dict:
    """Counts only, for System status."""
    state = PrintMailState.get()
    with system_access("service status"):
        sent = ProviderMailing.objects.count()
    return {
        "configured": postgrid.config().configured,
        "test_mode": postgrid.test_mode(),
        "mailings": sent,
        "open": len(open_pieces()),
        "returned": len(returned_pieces()),
        "last_success_at": state.last_success_at,
        "last_failure_at": state.last_failure_at,
        "last_failure": postgrid.FAILURE_WORDS.get(state.last_failure, state.last_failure),
    }

"""A recorded sale moves to another day, or doesn't happen (D-SALE-MOVED).

Closings slip, fall through, or get recorded on the wrong home. The board
changes the sale from the home's page, in one step:

* **another day**: the same new owners, on the same account, from that day;
  the previous owners own the home until then, on their own account;
* **called off**: the new owners never owned the home and the previous owners
  carry on as if nothing had been recorded.

Nothing is deleted: a sale called off stays in the ownership history as one
that ended the day it began, which every other part of the portal reads as
never held. Monthly charges already posted follow the home's owners as after
any change of dates (``ledger.services.account_periods_change``). The capital
contribution follows the sale's day, or is taken back when the sale is called
off. The owners on both sides are emailed, since they were told of the sale.

Board only, never by someone who is buying or selling the home (D65).
"""

from __future__ import annotations

import datetime
import logging
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone

from community import services
from community.models import Account, AccountContact, Lot, Ownership, today
from community.services import CommunityError
from core import conflicts
from core.policy import SYSTEM
from core.scoping import internal, system_access

logger = logging.getLogger(__name__)

# How long after its day a sale can still be changed here.
CHANGE_DAYS = 180


@dataclass
class Sale:
    """The home's latest recorded sale."""

    lot: Lot
    on: datetime.date
    account: Account  # the new owners'
    seller_account: Account | None  # None: nobody owned the home before
    buyers: list[Ownership] = field(default_factory=list)
    sellers: list[Ownership] = field(default_factory=list)

    @property
    def started(self) -> bool:
        return self.on <= today()

    @property
    def buyer_names(self) -> str:
        return services._names(list(dict.fromkeys(o.person.display_name for o in self.buyers)))

    @property
    def seller_names(self) -> str:
        return services._names(list(dict.fromkeys(o.person.display_name for o in self.sellers)))


@internal("community accounts")
def latest(lot: Lot) -> Sale | None:
    """The home's latest sale while it can still be changed, or None."""
    held = Account.objects.filter(lot_id=lot.pk).filter(
        Q(closed_on__isnull=True) | ~Q(closed_on=F("opened_on"))
    )
    rows = list(held.order_by("-opened_on", "-id")[:2])
    if not rows or rows[0].opened_on < today() - datetime.timedelta(days=CHANGE_DAYS):
        return None
    account = rows[0]
    on = account.opened_on
    before = rows[1] if len(rows) > 1 else None
    if account.closed_on is not None:
        return None  # those owners have an end date of their own
    if before is not None and before.closed_on != on:
        before = None  # the home had no owner in between

    def owners(of, **when):
        return list(
            Ownership.objects.filter(account=of, **when)
            .exclude(end_date=F("start_date"))
            .select_related("person", "person__user")
            .order_by("start_date", "pk")
        )

    buyers = owners(account)
    if not any(o.start_date == on for o in buyers):
        return None
    sellers = owners(before, end_date=on) if before is not None else []
    if before is not None and not sellers:
        return None
    return Sale(lot, on, account, before, buyers, sellers)


def guard(actor, lot: Lot, sale: Sale | None = None, request=None) -> None:
    """Board only; nobody changes a sale they are a party to (D65)."""
    services._authorize(actor, "ownership.manage")
    parties = [a for a in (sale.account, sale.seller_account) if a is not None] if sale else []
    for matter in parties or [lot]:
        conflicts.refuse(
            actor,
            matter,
            area="account",
            action="change_sale",
            request=request,
            error=CommunityError,
        )


def for_page(user, lot: Lot) -> Sale | None:
    """The sale the home's page offers to change, for this board member."""
    sale = latest(lot)
    if sale is None:
        return None
    parties = [a for a in (sale.account, sale.seller_account) if a is not None]
    if any(conflicts.bars_decision(user, a) for a in parties):
        return None
    return sale


def change(
    lot: Lot,
    *,
    to: datetime.date | None,
    expected: datetime.date,
    account_id: int | None = None,
    tell: bool = True,
    actor,
    request=None,
) -> dict:
    """Move the home's latest sale to the day ``to``, or call it off (None).
    ``expected`` and ``account_id``: the day and the new owners' account the
    page showed. Returns {"sale", "to", "told", "not_told", "letter"} (names of
    the owners emailed and of those to tell by hand; whether a waiting letter
    was taken out of Paper mail), and "held": those whose email the pre-launch
    message hold keeps for now."""
    from ledger.services import payments_stay_on

    guard(actor, lot, latest(lot), request)
    theirs: list[int] = []  # the buyers' account: their own payments stay on it
    with (
        transaction.atomic(),
        system_access("change a recorded sale"),
        payments_stay_on(theirs),
        services._periods_change(lot.pk, actor=actor, request=request),
    ):
        Lot.objects.select_for_update().get(pk=lot.pk)
        sale = latest(lot)
        if (
            sale is None
            or sale.on != expected
            or (account_id is not None and sale.account.pk != account_id)
        ):
            raise CommunityError("This home's sale changed since you opened the page. Check again.")
        guard(actor, lot, sale, request)  # the owners as they are now
        theirs.append(sale.account.pk)
        _keep_records(sale, to)  # reads the dates as they were
        _refuse_date(sale, to)
        _refuse_first_charges(sale)
        if to is None:
            _void_buyers(sale)
        else:
            _move_buyers(sale, to)
        _sellers_until(sale, to)
        services._invalidate_roles()
        if to is not None:
            from ledger.services import move_capital_contribution

            move_capital_contribution(sale.account.pk, to, actor=actor)
        _access_follows(sale, to, actor=actor, request=request)
        # A notice of the old date still waiting to be printed is not mailed.
        letter = _discard_letters(sale, request=request)
        services._audit(
            "ownership.sale_changed",
            actor=actor,
            request=request,
            target=lot,
            metadata={
                "lot_id": lot.pk,
                "old_date": services._iso(sale.on),
                "new_date": services._iso(to),
                "account_id": sale.account.pk,
                "seller_account_id": sale.seller_account.pk if sale.seller_account else None,
            },
        )
    if to is not None:
        from ledger.services import post_first_month

        post_first_month(lot, actor=actor, request=request)
    told, held, not_told = _tell(sale, to) if tell else ([], [], [])
    return {
        "sale": sale,
        "to": to,
        "told": told,
        "held": held,
        "not_told": not_told,
        "letter": letter,
    }


def _refuse_date(sale: Sale, to: datetime.date | None) -> None:
    if to is None:
        return
    if to == sale.on:
        raise CommunityError("That is the day already recorded. Enter the new day.")
    for o in (
        Ownership.objects.filter(lot=sale.lot)
        .exclude(account=sale.account)
        .exclude(end_date=F("start_date"))
    ):
        if o.start_date >= to:
            raise CommunityError(
                "A previous owner's time on this home began on "
                f"{services._long_date(o.start_date)}. Enter a later day."
            )
        # One who left before this sale: another owner's day, never changed by it.
        if o.end_date is not None and to < o.end_date < sale.on:
            raise CommunityError(
                f"A previous owner had the home until {services._long_date(o.end_date)}. "
                "Enter that day or a later one."
            )
    for o in sale.buyers:
        if o.end_date is not None and o.end_date <= to:
            raise CommunityError(
                f"One of the new owners left the home on {services._long_date(o.end_date)}. "
                "Enter a day before that."
            )


def _refuse_first_charges(sale: Sale) -> None:
    """With no owner before, a monthly charge already posted has nowhere to go."""
    if sale.seller_account is not None:
        return
    from ledger.models import EntryKind, LedgerEntry

    if LedgerEntry.objects.filter(
        account=sale.account, kind=EntryKind.ASSESSMENT, reversed_by__isnull=True
    ).exists():
        raise CommunityError(
            "These are the home's first owners and a monthly charge is already on their account. "
            "Reverse that charge on the home's account page first, then change the sale."
        )


def _void_buyers(sale: Sale) -> None:
    """They never owned the home: every record on their account ends as it began."""
    for o in sale.buyers:
        # One added after the sale too: nobody's time outlasts the account's.
        o.start_date = o.end_date = sale.on
        o.save(update_fields=["start_date", "end_date"])
    AccountContact.objects.filter(account=sale.account).filter(
        Q(end_date__isnull=True) | Q(end_date__gt=F("start_date"))
    ).update(end_date=F("start_date"))
    services._close_account(sale.account.pk, sale.on)
    Account.objects.filter(pk=sale.account.pk).update(called_off_at=timezone.now())


def _keep_records(sale: Sale, to: datetime.date | None) -> None:
    """Who was the owner on record until this change, where the new dates say
    otherwise (``Lot.record_spans``, D-SALE-CHANGED-ERA): what either side filed or was
    sent then stays theirs, and the other side never reads it. A time kept by an
    earlier change stays as it was."""
    from core.policy import read_spans

    now = timezone.now()
    recorded = min(o.created_at for o in sale.buyers)

    def begins(day: datetime.date) -> datetime.datetime:
        # From when the portal has the new owners on record: the day of the sale, or
        # when it was recorded, if that was later (D-SALE-RECORDED-LATE).
        midnight = datetime.datetime.combine(
            day, datetime.time.min, tzinfo=timezone.get_current_timezone()
        )
        return min(max(recorded, midnight), now)

    was, will = begins(sale.on), now if to is None else begins(to)
    if was < will:  # the new owners, until this very change
        account, first, until = sale.account, was, now
    elif will < was and sale.seller_account is not None:
        account, first, until = sale.seller_account, will, was  # the previous ones
    else:
        return
    lot = Lot.objects.get(pk=sale.lot.pk)
    kept = sorted(read_spans(lot.record_spans), key=lambda s: s[1])
    new = []
    for _account, start, end in kept:
        if start >= until or end <= first:
            continue
        if first < start:
            new.append((account.pk, first, start))
        first = max(first, end)
    if first < until:
        new.append((account.pk, first, until))
    lot.record_spans = [
        {"account": a, "from": start.isoformat(), "until": end.isoformat()}
        for a, start, end in sorted([*kept, *new], key=lambda s: s[1])
    ]
    lot.save(update_fields=["record_spans"])


def _move_buyers(sale: Sale, to: datetime.date) -> None:
    for o in sale.buyers:
        if o.start_date == sale.on or o.start_date < to:
            o.start_date = to
            o.save(update_fields=["start_date"])
    # Their household starts with them; someone whose time ended before never does.
    contacts = AccountContact.objects.filter(account=sale.account).exclude(end_date=F("start_date"))
    moving = list(
        contacts.filter(Q(start_date=sale.on) | Q(start_date__lt=to)).values_list("pk", flat=True)
    )
    AccountContact.objects.filter(pk__in=moving, end_date__isnull=False).update(
        end_date=Greatest(F("end_date"), to), start_date=to
    )
    AccountContact.objects.filter(pk__in=moving, end_date__isnull=True).update(start_date=to)
    Account.objects.filter(pk=sale.account.pk).update(opened_on=to)


def _sellers_until(sale: Sale, to: datetime.date | None) -> None:
    """The previous owners own the home until ``to`` (None: they carry on), on
    their own account, with the household and tenants the sale took off it."""
    if sale.seller_account is None:
        return
    contacts = AccountContact.objects.filter(account=sale.seller_account, end_date=sale.on).exclude(
        person_id__in=[o.person_id for o in sale.sellers]
    )
    # Taken off by the sale itself, never by a person that day or since (a sale
    # recorded late cuts back whoever was taken off after its day).
    from audit.models import AuditEvent

    by_hand = AuditEvent.objects.filter(
        action="account.contact_ended",
        target_type=sale.seller_account._meta.label_lower,
        target_id=str(sale.seller_account.pk),
        occurred_at__date__gte=sale.on,
    ).values_list("metadata__person_id", flat=True)
    back = list(contacts.exclude(person_id__in=list(by_hand)).values_list("pk", flat=True))
    for o in sale.sellers:
        o.end_date = to
        o.save(update_fields=["end_date"])
    services._sync_account_closing(sale.seller_account.pk)
    AccountContact.objects.filter(pk__in=back).update(
        end_date=None if to is None else Greatest(F("start_date"), to)
    )


def _access_follows(sale: Sale, to: datetime.date | None, *, actor, request) -> None:
    """What a change of owners always brings, for whoever no longer owns the
    home today; each step is one the transfer itself takes."""
    from accounts.services import close_invitations_of_called_off_sale, close_letters_of_ended_owner

    now = today()
    if sale.started and (to is None or to > now):
        services._revoke_pay_codes(sale.account.pk, "owner_left", actor, request)
    if to is None:
        for person_id in {o.person_id for o in sale.buyers}:
            close_letters_of_ended_owner(person_id, sale.lot.pk, actor=actor, request=request)
            close_invitations_of_called_off_sale(person_id, actor=actor, request=request)
    elif to <= now and not sale.started and sale.seller_account is not None:
        # Moved forward to a day that has come: the sale takes effect now.
        for person_id in {o.person_id for o in sale.sellers}:
            close_letters_of_ended_owner(person_id, sale.lot.pk, actor=actor, request=request)
        services._revoke_pay_codes(sale.seller_account.pk, "owner_left", actor, request)
        services._close_sellers_requests(sale.seller_account.pk, actor=actor, request=request)
        services._close_sellers_matters(sale.lot, to)
    transaction.on_commit(services._open_turns_of_leavers)


def _discard_letters(sale: Sale, *, request) -> bool:
    """The "Your home's transfer is recorded" letter still waiting in Paper
    mail is taken out. Whether there was one."""
    from comms import papermail
    from community.transfer_flow import LETTER_SUBJECT

    gone = False
    for mailing in papermail.open_mailings():
        if mailing.only_lot_id != sale.lot.pk or mailing.subject != LETTER_SUBJECT:
            continue
        try:
            with transaction.atomic():
                papermail.record_mailed(mailing, actor=SYSTEM, discard=True, request=request)
        except papermail.PaperMailError:
            continue  # with the mail service already: it can't be called back
        gone = True
    return gone


# --- Telling the owners --------------------------------------------------------------


def _paragraphs(sale: Sale, to: datetime.date | None, *, seller: bool) -> list[str]:
    from core import pdf

    street = sale.lot.street_address
    was = services._long_date(sale.on)
    if to is None:
        paras = [
            f"The association had recorded a transfer of {street} on {was}. That transfer has "
            "been called off in our records."
        ]
        if seller:
            paras.append(
                "You are still the owner on record, and your account carries on as before. "
                "Please disregard our earlier notice about the transfer."
            )
        else:
            paras.append(
                "You are not recorded as an owner of this home, and nothing is due from you for it."
            )
    else:
        now = services._long_date(to)
        paras = [f"The transfer of {street} is now recorded for {now}, not {was}."]
        if seller:
            paras.append(
                f"You are the owner on record until {now}, and your account carries on until "
                "then. This replaces the date in our earlier notice."
            )
        else:
            paras.append(f"You are the owner on record from {now}.")
    if seller and sale.started and (to is None or to > today()):
        paras.append(
            "Automatic payments and saved bank details ended when the earlier date passed. If you "
            "used them, please set them up again under My account. Requests that were waiting for "
            "an answer were closed too: please send again any you still need."
        )
    elif seller and to is None:
        paras.append(
            "If you pay automatically, please check under My account that it is still set up."
        )
    paras.append(f"For any question, contact {pdf.letter_contact()}.")
    return paras


CHANGE_ABOUT = "sale_change"  # comms.mailhold_release.FORMER_OWNER_AREAS


def _tell(sale: Sale, to: datetime.date | None) -> tuple[list[str], list[str], list[str]]:
    """Email both sides (after the change is saved: mail trouble never undoes
    it). Returns the names emailed, the names whose email the pre-launch
    message hold keeps (it goes out when mail opens), and the names nobody
    could email."""
    from comms import mailhold
    from community.transfer_flow import seller_emails

    told, held, not_told, seen = [], [], [], set()
    for ownership, seller in [(o, True) for o in sale.sellers] + [(o, False) for o in sale.buyers]:
        person = ownership.person
        if person.pk in seen:
            continue
        seen.add(person.pk)
        try:
            addresses = seller_emails(person)
            if not addresses:
                raise ValueError("no email")
            last = mailhold.last_held()
            _send(sale, person, addresses, _paragraphs(sale, to, seller=seller), to is None)
            if mailhold.held_since(last):
                held.append(person.display_name)
                continue
            told.append(person.display_name)
            note_told(sale.lot.pk, person.pk)  # also of an earlier change
        except Exception as exc:
            logger.warning("sale_change.notice_failed", extra={"exc_type": type(exc).__name__})
            not_told.append(person.display_name)
    return told, held, not_told


def _changed_on(lot_id: int):
    """When the home's sale was last changed, or None."""
    from audit.models import AuditEvent

    events = AuditEvent.objects.filter(action="ownership.sale_changed", metadata__lot_id=lot_id)
    return events.order_by("-occurred_at").values_list("occurred_at", flat=True).first()


def note_told(lot_id: int, person_id: int, *, written_at=None) -> None:
    """An email with the sale's present day went to this person: My items never asks the
    board to tell them. ``written_at``: when one the message hold kept was written; it says
    nothing of a change made since."""
    changed = _changed_on(lot_id)
    if written_at is not None and changed is not None and changed > written_at:
        return
    with system_access("a changed sale nobody was told of"):
        lot = Lot.objects.filter(pk=lot_id).first()
    if lot is not None:
        services._audit(
            "ownership.sale_change_told",
            actor=SYSTEM,
            request=None,
            target=lot,
            metadata={"lot_id": lot_id, "person_id": person_id},
        )


def _send(sale: Sale, person, addresses: list[str], paras: list[str], called_off: bool) -> None:
    from django.core.mail import EmailMessage

    from core.email import NOTICE, mail_about, mail_kind

    what = "the transfer of your home is called off" if called_off else "a new transfer date"
    body = "\n\n".join([f"Dear {person.display_name},", *paras, f"-- \n{settings.SITE_NAME}"])
    for address in addresses:
        message = EmailMessage(subject=f"{settings.SITE_NAME}: {what}", body=body, to=[address])
        # Named, so that one the hold keeps still goes to people who are no owner any
        # more, and the board is asked to tell them when it never goes: each by name, as
        # two of them may share an address.
        with mail_kind(NOTICE), mail_about(CHANGE_ABOUT, f"{sale.lot.pk}.{person.pk}"):
            message.send()


def not_emailed(lot_id: int, person_id: int | None) -> bool:
    """The hold kept the email about a changed sale and it will never go (not
    chosen when mail opened, or kept too long): My items asks the board to tell
    that person another way, until a member says they did."""
    from audit.models import AuditEvent

    lot = Lot.objects.unscoped("a changed sale nobody was told of").filter(pk=lot_id).first()
    if lot is None or person_id is None or (lot_id, person_id) in untold(lot_id):
        return False
    told = AuditEvent.objects.filter(
        action="ownership.sale_change_told",
        metadata__lot_id=lot_id,
        metadata__person_id=person_id,
        occurred_at__gte=_changed_on(lot_id) or lot.created_at,
    )
    if told.exists():
        return False  # a later email reached them with the day the sale has now
    services._audit(
        "ownership.sale_change_not_told",
        actor=SYSTEM,
        request=None,
        target=lot,
        metadata={"lot_id": lot_id, "person_id": person_id},
    )
    return True


def untold(
    lot_id: int | None = None, *, events: list | None = None
) -> dict[tuple[int, int], datetime.date | None]:
    """{(lot id, person id): the sale's new day, None when it was called off} for the
    people still to be told by hand."""
    from audit.models import AuditEvent
    from community.transfer_flow import told_events

    out: dict[tuple[int, int], None] = {}
    for action, meta in told_events(lot_id) if events is None else events:
        key = (int(meta.get("lot_id") or 0), int(meta.get("person_id") or 0))
        if action == "ownership.sale_change_not_told":
            out[key] = None
        elif action == "ownership.sale_change_told":
            out.pop(key, None)
    if not out:
        return {}
    # The day the sale has now, however long ago it was changed: an email is kept for as
    # long as these lines last.
    days = {
        int(meta["lot_id"]): meta.get("new_date") or None
        for meta in AuditEvent.objects.filter(
            action="ownership.sale_changed", metadata__lot_id__in=[home for home, _p in out]
        )
        .order_by("occurred_at", "id")
        .values_list("metadata", flat=True)
    }
    return {
        key: datetime.date.fromisoformat(day) if (day := days.get(key[0])) else None for key in out
    }


def news_mark(day: datetime.date | None) -> str:
    """What the page told the board member to pass on, for its form to send back."""
    return day.isoformat() if day else "called_off"


def told_by_hand(lot: Lot, person, *, news: str, actor, request=None) -> bool:
    """A board member told them another way: the line leaves My items. False, and nothing
    is recorded, when ``news`` (``news_mark``) is no longer what they need to hear."""
    from community import transfer_flow

    transfer_flow.guard(actor, lot, request)
    with transaction.atomic(), system_access("told of a changed sale by hand"):
        Lot.objects.select_for_update().get(pk=lot.pk)  # as ``change`` does
        waits = untold(lot.pk)
        key = (lot.pk, person.pk)
        if key not in waits or news != news_mark(waits[key]):
            return False
        services._audit(
            "ownership.sale_change_told",
            actor=actor,
            request=request,
            target=lot,
            metadata={"lot_id": lot.pk, "person_id": person.pk},
        )
    return True


def amount_note(sale: Sale, to: datetime.date) -> str:
    """When the capital contribution depends on the monthly amount and that
    differs on the new day: the board is told, since the recorded one stays."""
    from core.money import format_cents
    from ledger.capital_contribution import recorded_amount, was_exempt
    from ledger.services import capital_contribution_terms

    recorded = recorded_amount(sale.account.pk)
    terms = capital_contribution_terms(to)
    due = terms.amount_cents if terms else 0
    if recorded is None:
        if not due or was_exempt(sale.account.pk):
            return ""
        return (
            f"For the new day a capital contribution of {format_cents(due)} is due. None was "
            "recorded with this sale: charge it on the new owners' account."
        )
    if recorded == due:
        return ""
    return (
        f"The capital contribution stays at {format_cents(recorded)} as recorded. For the new day "
        f"it works out at {format_cents(due)}: adjust the new owners' account if you agreed that."
    )

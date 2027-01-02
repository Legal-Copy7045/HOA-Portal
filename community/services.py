"""The only supported way to change community records (CLAUDE.md rule 1).

Every public function here:

* checks permission through core.policy first (views and commands pass the
  logged-in user; trusted internal code passes ``core.policy.SYSTEM``);
* refuses self-grants: nobody records an ownership, seat, office or role for
  themselves (decision D4). Ending one's own record (e.g. resigning) is allowed;
* runs in one transaction, locking the rows it changes;
* writes an audit event for each change.
"""

from __future__ import annotations

import contextlib
import datetime
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.http import HttpRequest
from django.utils import timezone

from audit.models import Channel
from audit.services import record_event
from community.models import (
    Account,
    AccountContact,
    AppointedBy,
    BoardSeat,
    ContactKind,
    ContactMethod,
    ContactMethodKind,
    Lot,
    Office,
    OfficeHolding,
    Ownership,
    OwnershipType,
    Person,
    Role,
    RoleAssignment,
    SeatEndReason,
    SeatType,
    open_account_q,
    today,
)
from core.policy import SYSTEM, can, require, roles_for
from core.policy import invalidate_roles as _invalidate_roles
from core.scoping import internal, system_access

logger = logging.getLogger(__name__)


class CommunityError(ValueError):
    """A request that breaks a community rule. The message is safe to show."""


def _user(actor):
    """The User to store/audit, or None for SYSTEM."""
    return None if actor is SYSTEM else actor


def _authorize(actor, action: str) -> None:
    if actor is None:
        raise CommunityError("An actor is required (pass request.user or core.policy.SYSTEM).")
    require(actor, action)


def _refuse_real_login(person_id) -> None:
    """Demo mode (D97): a persona never changes a real login's powers."""
    from core.demo_mode import refuse_real_target

    refuse_real_target(person_id=person_id, error=CommunityError)


def _refuse_own_proposal(nominated_by_id) -> None:
    """Demo mode (D97; review SEC-002, 0.45.0): a persona never approves what
    the real user behind the switch proposed as themselves."""
    from core.demo_mode import refuse_own_proposal

    refuse_own_proposal(nominated_by_id, error=CommunityError)


# What the sole board member may record for themselves (D177); never a board
# seat (seats come from elections and appointments) or a staff role.
SOLE_BOARD_SELF = {"an ownership": "ownership", "an account contact": "account_contact",
                   "an office": "office"}  # fmt: skip


def _sole_self_grant_refusal(what: str, person: Person, lot) -> str:
    """Why the sole board member may not record ``what`` for themselves on
    ``lot`` ("" when they may). Review 0.84.0 M3: never another household's
    home: an ownership only on a home with no current owner (the register
    import's own home is one), an account contact only on a home they own."""
    if what == "an office":
        return ""
    if lot is None:
        return "Only on a home: record it from the home's page."
    with system_access("sole board: self-grant lot"):
        owners = set(Ownership.objects.active().filter(lot=lot).values_list("person_id", flat=True))
    if what == "an ownership" and owners:
        return (
            "This home already has owners on record, so you cannot add yourself as its owner. "
            "If you bought it, record the sale as a transfer from its owners, or ask another "
            "board member."
        )
    if what == "an account contact" and person.pk not in owners:
        return (
            "You can add yourself as a contact only on a home you own. Ask the home's owners "
            "to add you, or another board member."
        )
    return ""


def _refuse_self_grant(actor, person: Person, what: str, request=None, *, lot=None) -> None:
    if actor is SYSTEM:
        return
    _refuse_real_login(person.pk)
    with system_access("self-grant check"):
        mine = Person.objects.filter(user=actor).values_list("pk", flat=True).first()
    if mine is not None and mine == person.pk:
        from core import sole_board

        request = request if request is not None else sole_board.current_request()
        if what in SOLE_BOARD_SELF and sole_board.may_act_alone(actor, request):
            problem = _sole_self_grant_refusal(what, person, lot)
            if problem:
                _audit(
                    "sole_board.self_grant_refused",
                    actor=actor,
                    request=request,
                    target=lot,
                    metadata={"what": SOLE_BOARD_SELF[what]},
                )
                raise CommunityError(problem)
            sole_board.record(
                actor,
                request,
                f"self_grant.{SOLE_BOARD_SELF[what]}",
                lot if lot is not None else person,
                area="self-grant",
            )
            return
        words = f"You cannot record {what} for yourself; ask another board member."
        if what in SOLE_BOARD_SELF and sole_board.applies(actor):
            from core import fresh_resume

            offered = fresh_resume.offer(sole_board.fresh_needed_words(), request=request)
            words = f"{words} {offered}"
        raise CommunityError(words)


def _audit(action: str, *, actor, request, target, metadata) -> None:
    record_event(
        action,
        actor=_user(actor),
        request=request,
        target=target,
        metadata=metadata,
        channel=Channel.WEB if request is not None else Channel.CLI,
    )


def _iso(value: datetime.date | None) -> str | None:
    return value.isoformat() if value else None


# --- People -------------------------------------------------------------------


def name_key(name: str) -> str:
    """A name compared ignoring case, spacing, punctuation and a "(demo)"
    mark: the rule for finding the same person by name (Add a person's
    duplicate warning; the register import's email fill-in, D54 addendum)."""
    import re as _re
    import unicodedata as _unicode

    name = _re.sub(r"\(demo\)", "", _unicode.normalize("NFKC", name or "").lower())
    return " ".join(_re.sub(r"[\W_]+", " ", name).split())  # letters of every alphabet


def similar_people(*, display_name: str, email: str = "", actor) -> list:
    """People already recorded who may be the same person (owner 2026-12-02:
    Add a person warns before a duplicate): the same email (any case), or the
    same name ignoring case, spacing, punctuation and a "(demo)" mark."""
    _authorize(actor, "person.manage")
    norm = name_key
    wanted_name = norm(display_name)
    wanted_email = (email or "").strip().lower()
    out = []
    people = Person.objects.for_user(actor).filter(merged_into__isnull=True)  # D-MERGE
    for person in people.only("pk", "display_name", "email", "user_id"):
        same_email = wanted_email and (person.email or "").strip().lower() == wanted_email
        same_name = wanted_name and norm(person.display_name) == wanted_name
        if same_email or same_name:
            out.append(person)
    return out[:10]


def record_person(
    *, display_name: str, email: str = "", actor, request: HttpRequest | None = None
) -> Person:
    _authorize(actor, "person.manage")
    display_name = (display_name or "").strip()
    if not display_name:
        raise CommunityError("A name is required.")
    with transaction.atomic(), system_access("record_person"):
        person = Person.objects.create(display_name=display_name, email=(email or "").strip())
        _audit(
            "person.recorded",
            actor=actor,
            request=request,
            target=person,
            metadata={"person_id": person.pk},
        )
    return person


def record_lot(
    *,
    number: int,
    street_address: str,
    actor,
    request: HttpRequest | None = None,
    allow_blank: bool = False,
) -> Lot:
    """A new home on the register (the register import, D54). Lots are never
    deleted; an existing number is refused. ``allow_blank``: a home with no
    owner yet that is still being built has no address yet (owner
    2026-12-07); it shows as "Lot N (no address yet)"."""
    _authorize(actor, "ownership.manage")
    street_address = " ".join((street_address or "").split())[:200]
    if not 1 <= int(number) <= 9999:
        raise CommunityError("A lot number is a whole number from 1 to 9999.")
    if not street_address and not allow_blank:
        raise CommunityError("A home needs its street address.")
    with transaction.atomic(), system_access("record_lot"):
        if Lot.objects.filter(number=number).exists():
            raise CommunityError("That lot number is already on the register.")
        lot = Lot.objects.create(number=number, street_address=street_address)
        _audit(
            "lot.recorded", actor=actor, request=request, target=lot, metadata={"lot_id": lot.pk}
        )
    return lot


def record_imported_contact(
    person: Person,
    *,
    phone: str = "",
    mailing: dict | None = None,
    via: str = "register_import",
    actor,
    request: HttpRequest | None = None,
) -> None:
    """Contact details from the register import (D54), or from Transfer to
    new owner (``via="transfer"``), for a person just recorded: a phone on
    their Phone list, and a mailing address for post when one is given.
    Never overwrites a choice the person made: a mailing address is set only
    while they have none."""
    from community.models import ContactProfile

    _authorize(actor, "person.manage")
    with transaction.atomic(), system_access("record imported contact"):
        if phone:
            phone = _valid_phone(phone.strip())
            if not _phone_on_list(person, phone):
                ContactMethod.objects.create(
                    person=person, kind=ContactMethodKind.PHONE, value=phone[:300]
                )
                _sync_profile_phone(person.pk)
                _audit(
                    "contact.method_added",
                    actor=actor,
                    request=request,
                    target=person,
                    metadata={"kind": ContactMethodKind.PHONE},
                )
        if mailing:
            profile = ContactProfile.objects.filter(person=person).first() or ContactProfile(
                person=person
            )
            if profile.mail_to_home is None and not profile.mail_street:
                profile.mail_to_home = False
                profile.mail_street = mailing["street"][:200]
                profile.mail_city = mailing["city"][:80]
                profile.mail_state = mailing["state"]
                profile.mail_zip = mailing["zip"]
                profile.save()
                _audit(
                    "profile.updated",
                    actor=actor,
                    request=request,
                    target=profile,
                    metadata={
                        "mailing": "other",
                        "via": "transfer" if via == "transfer" else "register_import",
                    },
                )


# --- Ownership ----------------------------------------------------------------


def record_ownership(
    *,
    person: Person,
    lot: Lot,
    start_date: datetime.date,
    ownership_type: str = OwnershipType.SOLE,
    actor,
    request: HttpRequest | None = None,
    stays: bool = False,
) -> Ownership:
    """``stays``: a transfer re-records an owner who was on the deed the day
    before (adding a spouse, a trust). They never stopped owning, so their
    delivery choice is kept and no welcome-after-sale letter goes to them or anyone
    recorded with them that way (#706)."""
    _authorize(actor, "ownership.manage")
    _refuse_own_account(actor, lot, "record_ownership", request)
    if ownership_type not in OwnershipType.values:
        raise CommunityError("Unknown ownership type.")
    _refuse_self_grant(actor, person, "an ownership", request, lot=lot)
    try:
        with (
            transaction.atomic(),
            system_access("record_ownership"),
            _periods_change(lot.pk, actor=actor, request=request),
        ):
            if not stays:
                _reset_delivery_on_becoming_owner(person, actor=actor, request=request)
            account = _account_for(lot, start_date)
            _refuse_before_sale(account)
            ownership = Ownership.objects.create(
                person=person,
                lot=lot,
                account=account,
                start_date=start_date,
                ownership_type=ownership_type,
                recorded_by=_user(actor),
            )
            # An owner who stays keeps an account open whose closing was planned.
            _sync_account_closing(account.pk)
            _audit(
                "ownership.recorded",
                actor=actor,
                request=request,
                target=ownership,
                metadata={
                    "lot_id": lot.pk,
                    "person_id": person.pk,
                    "ownership_type": ownership_type,
                    "start_date": _iso(start_date),
                },
            )
    except IntegrityError as exc:
        raise CommunityError("That person already owns this home during that period.") from exc
    if not stays:
        _welcome_after_sale(ownership)
    # D175 addendum: a first owner arriving after this month was posted gets
    # this month's prorated charge now (never an earlier month's).
    from ledger import services as ledger_services

    ledger_services.post_first_month(lot, actor=actor, request=request)
    return ownership


def _reset_delivery_on_becoming_owner(person: Person, *, actor, request=None) -> None:
    """A delivery choice made before owning a home (as a household member or
    contact) does not carry over to ownership (D183, owner 2026-12-08): when
    someone who owns no home today becomes an owner (a deed, a transfer, an
    approved add-owner request, a register import, all through
    ``record_ownership``), they are asked again at their next sign-in. An
    email choice becomes "never answered" (notices by mail until they choose);
    a mail choice stays mail meanwhile (release review B7: never mail to email
    without their choice). Inside the caller's transaction; audited with ids
    only."""
    from community.models import ContactProfile

    if Ownership.objects.active().filter(person=person).exists():
        return
    profile = ContactProfile.objects.select_for_update().filter(person=person).first()
    if profile is None:
        return
    had = delivery_choice(profile)
    if not had:
        return
    if had == POST:
        # 0.86.0 release review (B7): mail stays the interim choice while they
        # are asked again; never moved from mail to email without choosing.
        profile.delivery_reset_at = timezone.now()
        profile.save(update_fields=["delivery_reset_at", "updated_at"])
    else:
        profile.electronic_notice_consent = False
        profile.consent_changed_at = None
        profile.delivery_reset_at = timezone.now()
        profile.save(
            update_fields=[
                "electronic_notice_consent",
                "consent_changed_at",
                "delivery_reset_at",
                "updated_at",
            ]
        )
    _audit(
        "profile.delivery_reset",
        actor=actor,
        request=request,
        target=profile,
        metadata={"person_id": person.pk, "had": had},
    )


def letter_after_sale(ownership: Ownership) -> bool:
    """Whether recording this ownership emails the welcome letter (``welcome.after_sale``).
    Not a sale when nobody owned the home before, or when someone who did is on the deed
    with the new owner (a spouse or a trust added by a transfer that keeps the owner, #706)."""
    from community import welcome_letter

    if not welcome_letter.after_sale_enabled():
        return False
    with system_access("welcome after sale"):
        others = Ownership.objects.filter(lot_id=ownership.lot_id).exclude(
            person_id=ownership.person_id
        )
        before = set(
            others.filter(start_date__lt=ownership.start_date).values_list("person_id", flat=True)
        )
        stays = others.filter(start_date=ownership.start_date, person_id__in=before).exists()
        # On the deed until this very day themselves: the owner who stays (#746).
        theirs = (
            Ownership.objects.filter(
                lot_id=ownership.lot_id,
                person_id=ownership.person_id,
                start_date__lt=ownership.start_date,
            )
            .filter(Q(end_date__isnull=True) | Q(end_date__gte=ownership.start_date))
            .exists()
        )
    return bool(before) and not stays and not theirs


def _welcome_after_sale(ownership: Ownership) -> None:
    """After a sale, email the welcome letter to the new owner who already has a login,
    when the board switched ``welcome.after_sale`` on (D157). Sent after commit, when
    everyone on the deed is recorded; a mail failure never undoes the ownership, but the
    transfer page says it (``ownership.letter_failed``)."""
    from community import welcome_letter

    ownership.letter_failed = False
    if not welcome_letter.after_sale_enabled():
        return
    with system_access("welcome after sale"):
        person = Person.objects.select_related("user").get(pk=ownership.person_id)
        lot = Lot.objects.get(pk=ownership.lot_id)

    def send():
        if not letter_after_sale(ownership):
            return
        try:
            ownership.letter_failed = not welcome_letter.send_after_sale(person, lot)
        except Exception as exc:  # mail trouble never undoes the sale
            ownership.letter_failed = True
            logger.warning("welcome.after_sale_failed", extra={"exc_type": type(exc).__name__})

    transaction.on_commit(send)


def _open_turns_of_leavers() -> None:
    """After a sale is saved: volunteer turns held by someone who can no
    longer take part open again and the committee is told (#706). Never
    undoes the sale; the daily volunteering run does the same."""
    from core import features

    if not features.enabled("volunteering"):
        return
    try:
        from operations.volunteering import release_departed

        release_departed()
    except Exception as exc:
        logger.warning(
            "volunteer.release_after_sale_failed", extra={"exc_type": type(exc).__name__}
        )


def end_ownership(
    ownership: Ownership,
    *,
    end_date: datetime.date | None = None,
    actor,
    request: HttpRequest | None = None,
    leaves: bool = True,
) -> Ownership:
    """End an ownership. With the default (today) access stops immediately.
    ``leaves`` False: the same person is recorded again from that day."""
    _authorize(actor, "ownership.manage")
    _refuse_own_account(actor, ownership, "end_ownership", request)
    end_date = end_date or today()
    with (
        transaction.atomic(),
        system_access("end_ownership"),
        _periods_change(ownership.lot_id, actor=actor, request=request),
    ):
        ownership = Ownership.objects.select_for_update().get(pk=ownership.pk)
        if ownership.end_date is not None and ownership.end_date <= end_date:
            raise CommunityError("This ownership has already ended.")
        if end_date < ownership.start_date:
            raise CommunityError("An ownership cannot end before it starts.")
        ownership.end_date = end_date
        ownership.save(update_fields=["end_date"])
        # A contact record from before they were on the deed ends with it
        # (release 0.158 review BUG-001): it would leave them the account.
        AccountContact.objects.filter(
            Q(end_date__isnull=True) | Q(end_date__gt=end_date),
            account_id=ownership.account_id,
            person_id=ownership.person_id,
            start_date__lte=end_date,
        ).update(end_date=end_date)
        _invalidate_roles()
        _sync_account_closing(ownership.account_id)
        if leaves and end_date <= today():
            from accounts.services import close_letters_of_ended_owner

            close_letters_of_ended_owner(
                ownership.person_id, ownership.lot_id, actor=actor, request=request
            )
            _revoke_pay_codes(ownership.account_id, "owner_left", actor, request)
            transaction.on_commit(_open_turns_of_leavers)
        _audit(
            "ownership.ended",
            actor=actor,
            request=request,
            target=ownership,
            metadata={
                "lot_id": ownership.lot_id,
                "person_id": ownership.person_id,
                "end_date": _iso(end_date),
            },
        )
    return ownership


def transfer_lot(
    lot: Lot,
    *,
    new_owners: Sequence[Person],
    transfer_date: datetime.date | None = None,
    ownership_type: str | None = None,
    contribution: dict | None = None,
    actor,
    request: HttpRequest | None = None,
) -> list[Ownership]:
    """End every ownership active on ``transfer_date`` and record the new owners.

    Previous owners lose access from ``transfer_date`` (today by default, so
    immediately). History stays on the lot.

    A sale (the buyers get a new ownership account) keeps the capital
    contribution the governing rules set (0.55.0): ``contribution`` says how
    it is settled (``method``: charge, closing or exempt, with
    ``check_reference``, ``exemption`` and ``exemption_reason``), in the same
    transaction (``ledger.services.record_capital_contribution``).
    """
    _authorize(actor, "ownership.manage")
    _refuse_own_account(actor, lot, "transfer", request)
    transfer_date = transfer_date or today()
    if not new_owners:
        raise CommunityError("A transfer needs at least one new owner.")
    if len({p.pk for p in new_owners}) != len(new_owners):
        raise CommunityError("Each new owner may be listed only once.")
    if ownership_type is None:
        ownership_type = OwnershipType.SOLE if len(new_owners) == 1 else OwnershipType.JOINT
    with transaction.atomic():
        created, current, continuing = _transfer(
            lot, new_owners, transfer_date, ownership_type, actor=actor, request=request
        )
        if not continuing and created:
            from ledger.services import LedgerError, record_capital_contribution

            try:
                record_capital_contribution(
                    lot=lot,
                    account=created[0].account,
                    seller_account=Account.objects.unscoped("transfer: seller account")
                    .filter(pk=current[0].account_id)
                    .first()
                    if current
                    else None,
                    transfer_date=transfer_date,
                    **(contribution or {}),
                    actor=actor,
                    request=request,
                )
            except LedgerError as exc:
                raise CommunityError(str(exc)) from exc
            # 0.88.0: the owners' "Sale to a new owner" request closes.
            close_transfer_requests(lot, actor=actor, request=request)
            # Dated ahead, the sellers own it until then: the daily pass closes them that day.
            if current and transfer_date <= today():
                _close_sellers_requests(current[0].account_id, actor=actor, request=request)
            # Review 12-25 (#706): the sellers' open ARC requests close, and an
            # open violation notice waits for a notice of the buyer's own.
            _close_sellers_matters(lot, transfer_date)
    return created


def _close_sellers_matters(lot: Lot, transfer_date: datetime.date) -> None:
    """What a sale leaves behind in architectural review and violations, taken
    care of by the portal itself (each audited as a workflow step, with ids
    only): nothing is approved for a former owner, and the buyer is never held
    to a notice in the seller's name."""
    from arc import services as arc_services
    from compliance import services as compliance_services

    arc_services.close_for_sale(lot, sold_on=transfer_date)
    compliance_services.home_sold(lot)


def _transfer(lot, new_owners, transfer_date, ownership_type, *, actor, request):
    with (
        transaction.atomic(),
        system_access("transfer_lot"),
        _periods_change(lot.pk, actor=actor, request=request),
    ):
        Lot.objects.select_for_update().get(pk=lot.pk)
        current = list(Ownership.objects.select_for_update().filter(lot=lot).active(transfer_date))
        continuing = {o.person_id for o in current} & {p.pk for p in new_owners}
        if (
            continuing
            and all(o.end_date is None for o in current)
            and {(o.person_id, o.ownership_type) for o in current}
            == {(p.pk, ownership_type) for p in new_owners}
        ):
            # A sale recorded ahead reads so on a later day: nothing would change
            # (D-SALE-MOVED). One whose end is planned may be kept on this way.
            raise CommunityError(
                f"These people already own the home on {_long_date(transfer_date)}, so nothing "
                "would change. To move a sale to another day, use Change this sale on the "
                "home's page."
            )
        old_account = Account.objects.get(pk=current[0].account_id) if current else None
        if old_account is not None and continuing:
            _refuse_before_sale(old_account)
        elif old_account is not None:
            _refuse_later_owners(old_account, transfer_date)
        if not continuing:  # also when nobody owns the home that day (SIR-506)
            _refuse_later_sale(lot, transfer_date, sold=old_account)
        # The household's contacts and tenants open now: kept when the
        # household continues (CodeRabbit sweep: ending the last old
        # ownership closed the account and ended them all).
        kept_contacts = (
            list(
                # Locked, so one removed at this moment is either left out here
                # or removed after (#461).
                AccountContact.objects.select_for_update()
                .filter(
                    # Also those a closing planned for later would have ended.
                    Q(end_date__isnull=True)
                    | Q(end_date=old_account.closed_on, end_date__gt=today()),
                    account_id=old_account.pk,
                )
                # Someone who is or becomes an owner is not kept as a contact:
                # their access ends with their ownership (stand-in SIR-507;
                # release 0.158 review BUG-001: a co-owner leaving the deed).
                .exclude(person_id__in={o.person_id for o in current} | {p.pk for p in new_owners})
                .values_list("pk", flat=True)
            )
            if continuing
            else []
        )
        for ownership in current:
            end_ownership(
                ownership,
                end_date=transfer_date,
                actor=actor,
                request=request,
                leaves=ownership.person_id not in continuing,
            )
        if continuing:
            # Re-recording the same household (adding a spouse, a trust): the
            # account carries on. A sale gives the buyers a new account.
            _reopen_account(current[0].account_id)
            if kept_contacts:
                AccountContact.objects.filter(pk__in=kept_contacts).update(end_date=None)
                _invalidate_roles()
        created = [
            record_ownership(
                person=person,
                lot=lot,
                start_date=transfer_date,
                ownership_type=ownership_type,
                actor=actor,
                request=request,
                stays=person.pk in continuing,
            )
            for person in new_owners
        ]
        _audit(
            "ownership.transferred",
            actor=actor,
            request=request,
            target=lot,
            metadata={
                "lot_id": lot.pk,
                "transfer_date": _iso(transfer_date),
                "ended_count": len(current),
                "new_owner_count": len(created),
            },
        )
    return created, current, continuing


# --- Accounts (Milestone 3) -------------------------------------------------------


def _long_date(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _revoke_pay_codes(account_id, reason: str, actor, request) -> None:
    """Statement pay codes someone who left may have seen (#457 EXP-001)."""
    from payments.services import revoke_pay_codes

    revoke_pay_codes(
        account_id, reason=reason, actor=None if actor is SYSTEM else actor, request=request
    )


def _revoke_codes_sent_to(person: Person, actor, request) -> None:
    """The email on record changed: codes sent to the earlier address, perhaps
    a stranger's, stop working (0.161 review EXP-002). Inside the caller's
    ``system_access``."""
    accounts = set()
    for model in (Ownership, AccountContact):
        accounts |= set(
            model.objects.filter(person=person).active().values_list("account_id", flat=True)
        )
    for account_id in sorted(pk for pk in accounts if pk):
        _revoke_pay_codes(account_id, "email_changed", actor, request)


def _periods_change(lot_id: int, *, actor, request):
    """Ownership changes move account periods; entries already posted for a
    period that now belongs to another account follow it (D34-fixmoney-1)."""
    from ledger.services import account_periods_change

    return account_periods_change(lot_id, actor=actor, request=request)


@internal("community accounts")
def _next_account_number(lot: Lot) -> str:
    seq = Account.objects.filter(lot=lot).count() + 1
    number = f"{lot.number:03d}-{seq:02d}"
    while Account.objects.filter(number=number).exists():
        seq += 1
        number = f"{lot.number:03d}-{seq:02d}"
    return number


@internal("community accounts")
def _account_for(lot: Lot, on: datetime.date) -> Account:
    """The lot's account open on ``on``, or a new one starting then."""
    account = (
        Account.objects.select_for_update()
        .filter(lot=lot, opened_on__lte=on)
        .filter(Q(closed_on__isnull=True) | Q(closed_on__gt=on))
        .first()
    )
    if account is None:
        # A co-owner whose deed date is earlier than the current account's
        # opening (e.g. recorded later, or a register import) joins the open
        # account, which then counts from that earlier date - as long as no
        # earlier, closed account covers it. An account whose closing is only
        # planned is still open (#458); one that ended the day it began was
        # never held, and stays with the sale that fell through.
        current = (
            Account.objects.select_for_update()
            .exclude(closed_on=F("opened_on"))
            .filter(Q(closed_on__isnull=True) | Q(closed_on__gt=today()))
            .filter(lot=lot, opened_on__gt=on)
            .order_by("opened_on", "id")
            .first()
        )
        if current is not None:
            earlier = (
                Account.objects.filter(lot=lot, closed_on__gt=on, opened_on__lt=current.opened_on)
                .exclude(closed_on=F("opened_on"))
                .order_by("-closed_on")
                .first()
            )
            if earlier is not None:
                raise CommunityError(
                    "This home had other owners after that date. Enter a date on or after "
                    f"{_long_date(earlier.closed_on)}."
                )
            Account.objects.filter(pk=current.pk).update(opened_on=on)
            current.opened_on = on
            return current
        account = Account.objects.create(lot=lot, number=_next_account_number(lot), opened_on=on)
    return account


@internal("community accounts")
def _account_after(account: Account) -> Account | None:
    """The next owners' account, when ``account`` closes with a recorded sale.
    One that ended the day it began was never held: that sale fell through, and
    the owners before it may carry on (SIR-1001)."""
    if account.closed_on is None:
        return None
    return (
        Account.objects.filter(lot_id=account.lot_id, opened_on__gte=account.closed_on)
        .exclude(pk=account.pk)
        .exclude(closed_on=F("opened_on"))
        .order_by("opened_on", "id")
        .first()
    )


def _refuse_before_sale(account: Account) -> None:
    """An owner without an end date can't join an account the home was already
    sold from: they would own it beside the buyers, on the sellers' account."""
    after = _account_after(account)
    if after is not None:
        raise CommunityError(
            f"This home went to new owners on {_long_date(after.opened_on)}. Enter a date on "
            "or after that day."
        )


@internal("community accounts")
def _refuse_later_owners(account: Account, transfer_date: datetime.date) -> None:
    """A sale can't be dated before an owner of the sold account began: they
    would stay on it, and the buyers would join them there."""
    later = (
        Ownership.objects.filter(account_id=account.pk, start_date__gt=transfer_date)
        .filter(Q(end_date__isnull=True) | Q(end_date__gt=F("start_date")))
        .order_by("-start_date")
        .first()
    )
    if later is not None:
        began = _long_date(later.start_date)
        raise CommunityError(
            f"An owner on this home's account began on {began}, after this transfer date. "
            f"Use a later transfer date, or first end that ownership on {began}."
        )


@internal("community accounts")
def _refuse_later_sale(
    lot: Lot, transfer_date: datetime.date, *, sold: Account | None = None
) -> None:
    """A sale can't be slipped in before one already recorded: its buyers would
    join the later buyers' account (0.161 review BUG-003)."""
    later = (
        Account.objects.filter(lot_id=lot.pk, opened_on__gt=transfer_date)
        .exclude(pk=sold.pk if sold else None)
        .exclude(closed_on=F("opened_on"))
        .order_by("opened_on", "id")
        .first()
    )
    if later is not None:
        raise CommunityError(
            f"A sale of this home on {_long_date(later.opened_on)} is already recorded. Use that "
            f"day or a later one, or first end those owners on {_long_date(later.opened_on)}."
        )


@internal("community accounts")
def _sync_account_closing(account_id: int | None) -> None:
    """Work out an account's closing date again after any change to its
    owners (#458): the latest day one of them leaves, or none while one has
    no end date. Its contacts and tenants leave with it."""
    if account_id is None:
        return
    account = Account.objects.select_for_update().get(pk=account_id)
    rows = list(
        Ownership.objects.filter(account_id=account_id).values_list("start_date", "end_date")
    )
    # An ownership ended on the day it began was never held.
    ends = [end for start, end in rows if end != start] or [end for _start, end in rows]
    if not ends:
        return
    old = account.closed_on
    new = None if None in ends else max(*ends, account.opened_on)
    longer = old is not None and (new is None or new > old)
    if longer:
        # Never past the next owners' account.
        after = _account_after(account)
        if after is not None:
            new = after.opened_on if new is None else min(new, after.opened_on)
            longer = new > old
    if new != old:
        fields = {"closed_on": new}
        if new is None:
            fields["closed_recorded_at"] = None
        elif not longer:
            fields["closed_recorded_at"] = timezone.now()
        Account.objects.filter(pk=account_id).update(**fields)
    contacts = AccountContact.objects.filter(account_id=account_id)
    if longer and old > today():
        # Only a closing that was still ahead is taken back: a contact who has
        # already lost access never gets it again without the board adding them.
        owners = Ownership.objects.filter(account_id=account_id).filter(
            Q(end_date__isnull=True) | Q(end_date__gt=today())
        )
        contacts.filter(end_date=old).exclude(
            person_id__in=list(owners.values_list("person_id", flat=True))
        ).update(end_date=new)
    if new is not None:
        # One added for after the closing never starts.
        contacts.filter(Q(end_date__isnull=True) | Q(end_date__gt=new)).exclude(
            end_date=F("start_date")
        ).update(end_date=Greatest(F("start_date"), new))
    _invalidate_roles()


def refresh_account_closings(account_ids, *, actor, request=None) -> None:
    """After a merge of two person records (or its undo) moved ownerships:
    their accounts' closing dates follow (#458)."""
    for account in Account.objects.unscoped("closing dates after a merge").filter(
        pk__in={pk for pk in account_ids if pk}
    ):
        with (
            transaction.atomic(),
            system_access("closing dates after a merge"),
            _periods_change(account.lot_id, actor=actor, request=request),
        ):
            _sync_account_closing(account.pk)


@internal("community accounts")
def _reopen_account(account_id: int | None) -> None:
    if account_id is not None:
        Account.objects.filter(pk=account_id).update(closed_on=None, closed_recorded_at=None)


@internal("community accounts")
def _close_account(account_id: int, on: datetime.date) -> None:
    """A sale that fell through: its account ends the day it began (never held)."""
    Account.objects.filter(pk=account_id).update(
        opened_on=on, closed_on=on, closed_recorded_at=timezone.now()
    )


def set_account_number(account: Account, number: str, *, actor, request=None) -> Account:
    """Use the management company's account number (shown on statements)."""
    _authorize(actor, "account.manage")
    # Never on one's own home's account (D65, Aikido #29): the number goes
    # on its statements and payment slips.
    _refuse_own_account(actor, account, "number_set", request)
    number = (number or "").strip()
    if not number or len(number) > 40:
        raise CommunityError("Enter the account number (up to 40 characters).")
    with system_access("set account number"):
        if Account.objects.filter(number=number).exclude(pk=account.pk).exists():
            raise CommunityError("Another account already has that number.")
        Account.objects.filter(pk=account.pk).update(number=number)
    _audit("account.number_set", actor=actor, request=request, target=account, metadata={})
    account.number = number
    return account


def add_account_contact(
    account: Account,
    *,
    person: Person,
    kind: str,
    start_date: datetime.date | None = None,
    actor,
    request=None,
) -> AccountContact:
    """Add an authorized contact, a view-only contact or a tenant. Access
    comes from the kind; a login still needs a board invitation."""
    _authorize(actor, "account.manage")
    if kind not in ContactKind.values:
        raise CommunityError("Choose what type of contact this is.")
    with system_access("add account contact: lot"):
        contact_lot = account.lot
    _refuse_self_grant(actor, person, "an account contact", request, lot=contact_lot)
    _refuse_own_account(actor, account, "contact_add", request)
    if not account.is_active:
        raise CommunityError("This account is dormant; contacts go on the current account.")
    with system_access("add account contact"):
        if Ownership.objects.filter(account=account, person=person).active().exists():
            raise CommunityError("That person is already an owner on this account.")
        try:
            with transaction.atomic():
                start = start_date or today()
                # With a sale already planned they leave with the account.
                closes = Account.objects.select_for_update().get(pk=account.pk).closed_on
                if closes is not None and closes <= start:
                    raise CommunityError(
                        f"This account closes on {_long_date(closes)}: contacts from that day "
                        "go on the new owners' account."
                    )
                contact = AccountContact.objects.create(
                    account=account,
                    person=person,
                    kind=kind,
                    start_date=start,
                    end_date=closes,
                    recorded_by=_user(actor),
                )
        except IntegrityError as exc:
            raise CommunityError("That person is already on this account.") from exc
    _audit(
        "account.contact_added",
        actor=actor,
        request=request,
        target=account,
        metadata={"person_id": person.pk, "kind": kind},
    )
    return contact


def _refuse_own_account(actor, matter, action: str, request=None) -> None:
    """Own matters (D65): the people on one's own home's account change only
    through an owner request another board member decides (D41)."""
    from core import conflicts

    conflicts.refuse(
        actor, matter, area="account", action=action, request=request, error=CommunityError
    )


def end_account_contact(contact: AccountContact, *, actor, request=None) -> AccountContact:
    _authorize(actor, "account.manage")
    with system_access("own account check"):
        account = contact.account
    _refuse_own_account(actor, account, "contact_end", request)
    with transaction.atomic(), system_access("end account contact"):
        # Also one who would leave later with a planned sale (#458).
        ended = (
            AccountContact.objects.filter(pk=contact.pk)
            .filter(Q(end_date__isnull=True) | Q(end_date__gt=today()))
            .exclude(end_date=F("start_date"))
            .update(end_date=Greatest(F("start_date"), today()))
        )
        _invalidate_roles()
        if ended and contact.start_date <= today():  # one not on it yet saw nothing
            _revoke_pay_codes(contact.account_id, "contact_ended", actor, request)
    if not ended:
        return contact  # already off the account: nothing to record
    _audit(
        "account.contact_ended",
        actor=actor,
        request=request,
        target=contact.account,
        metadata={"person_id": contact.person_id, "kind": contact.kind},
    )
    return contact


def _may_edit_methods(actor, person_id: int) -> None:
    if actor is not SYSTEM and not (_person_of(actor) == person_id or can(actor, "person.manage")):
        raise PermissionDenied("contact_method")
    _refuse_read_only(actor)
    _refuse_if_locked(actor, "contact details")


def _refuse_if_locked(actor, what: str) -> None:
    """D58: contact details, notices and account changes stay as they were
    for a while after a self-service recovery."""
    from accounts.recovery import refuse_if_locked

    refuse_if_locked(actor, what, CommunityError)


def _valid_phone(value: str) -> str:
    """A phone number in any common US form, stored as E.164 (+12155550100;
    core/phones.py, 0.48.0); another country's number with its + code."""
    from core import phones

    try:
        number = phones.normalize(value)
    except phones.PhoneError as exc:
        raise CommunityError(str(exc)) from exc
    if not number:
        raise CommunityError(f"Enter a phone number, for example {phones.EXAMPLE}.")
    return number


def _phone_on_list(person, number: str) -> bool:
    """Whether ``number`` (E.164) is already on the Phone list, also as a
    number typed in another form before 0.48.0 (kept as typed, no rewrite)."""
    from core import phones

    values = ContactMethod.objects.filter(person=person, kind=ContactMethodKind.PHONE)
    return any(phones.tel(v) == number for v in values.values_list("value", flat=True))


def own_first_phone(user) -> str:
    """The first number on this login's own Phone list (as typed), for a
    form to start from (owner 2026-12-02: "Get your sign-in code" starts
    from the person's phone record). Read only; the person's own data."""
    from core.scoping import system_access

    with system_access("own phone for a form"):
        return (
            ContactMethod.objects.filter(person__user=user, kind=ContactMethodKind.PHONE)
            .order_by("id")
            .values_list("value", flat=True)
            .first()
        ) or ""


def _sync_profile_phone(person_id: int) -> None:
    """ContactProfile.phone mirrors the first number on the Phone list, so
    the directory and printed forms keep reading one phone (D44)."""
    from community.models import ContactProfile

    first = (
        ContactMethod.objects.filter(person_id=person_id, kind=ContactMethodKind.PHONE)
        .order_by("id")
        .values_list("value", flat=True)
        .first()
    ) or ""
    profile = ContactProfile.objects.filter(person_id=person_id).first()
    if profile is None and not first:
        return
    if profile is None:
        profile = ContactProfile(person_id=person_id)
    if profile.phone != first:
        profile.phone = first[:40]
        profile.save()


def add_contact_method(
    person: Person,
    *,
    kind: str,
    value: str,
    label: str = "",
    notices: bool = False,
    phone_type: str = "",
    actor,
    request: HttpRequest | None = None,
    untyped: bool = False,
) -> ContactMethod:
    """The person themselves (or the board) adds another email or a phone.
    ``untyped``: a phone with no Cell/Home/Work (the register import's "Use
    the file's": the register has no type column, D54 addendum).

    Mailing addresses are no longer list entries (D44): each person has one
    postal address, set with ``set_mailing_address``. Adding a phone never
    turns on text alerts (those need a texted code, comms.sms)."""
    from community.models import ContactProfile, PhoneType

    _may_edit_methods(actor, person.pk)
    by_staff = _refuse_staff_change_without_fresh(actor, person.pk, request)
    if by_staff:
        _refuse_after_own_reset(actor, person, request)
    value = (value or "").strip()
    if kind == ContactMethodKind.ADDRESS:
        raise CommunityError("Mailing addresses go in the Mailing address section.")
    if kind not in ContactMethodKind.values or not value or len(value) > 300:
        raise CommunityError("Choose a type and enter the details.")
    if kind == ContactMethodKind.EMAIL:
        from django.core.validators import validate_email

        try:
            validate_email(value)
        except ValidationError as exc:
            raise CommunityError("Enter a valid email address.") from exc
        phone_type = ""
        _refuse_stale_email_change(request, person.user_id)
    else:
        value = _valid_phone(value)
        if phone_type not in PhoneType.values and not (
            (actor is SYSTEM or untyped) and not phone_type
        ):
            raise CommunityError("Choose Cell, Home or Work.")
        notices = False
    with transaction.atomic(), system_access("add contact method"):
        if ContactMethod.objects.filter(person=person).count() >= 10:
            raise CommunityError("Ten extra contact details is the most.")
        sign_in = person.user.email.lower() if person.user_id else ""
        if (
            ContactMethod.objects.filter(person=person, kind=kind, value__iexact=value).exists()
            or value.lower() == sign_in
            or (kind == ContactMethodKind.PHONE and _phone_on_list(person, value))
        ):
            raise CommunityError("That is already on your list.")
        if notices:
            # Extra notice addresses only for people who chose email notices.
            notices = ContactProfile.objects.filter(
                person=person, electronic_notice_consent=True
            ).exists()
        method = ContactMethod.objects.create(
            person=person,
            kind=kind,
            value=value,
            label=label.strip()[:60],
            notices=notices,
            phone_type=phone_type,
        )
        if kind == ContactMethodKind.PHONE:
            _sync_profile_phone(person.pk)
    _audit(
        "contact.method_added",
        actor=actor,
        request=request,
        target=person,
        metadata={"kind": kind, **({"by_staff": True} if by_staff else {})},
    )
    if by_staff:
        _staff_change_notice(person, kind, "added", actor=actor, request=request)
    else:
        _contact_change_notice(person.user_id, kind)
    return method


def set_method_notices(
    method: ContactMethod, *, notices: bool, actor, request: HttpRequest | None = None
) -> ContactMethod:
    """ "Also send official notices here" on one of the person's extra emails."""
    from community.models import ContactProfile

    _may_edit_methods(actor, method.person_id)
    if method.kind != ContactMethodKind.EMAIL:
        raise CommunityError("Only email addresses receive notices.")
    # As adding or removing an email (EXP-003, Aikido #58).
    _refuse_stale_email_change(request, method.person.user_id)
    with transaction.atomic(), system_access("set method notices"):
        if (
            notices
            and not ContactProfile.objects.filter(
                person_id=method.person_id, electronic_notice_consent=True
            ).exists()
        ):
            raise CommunityError("Choose email for official notices first.")
        row = ContactMethod.objects.select_for_update().get(pk=method.pk)
        row.notices = notices
        row.save(update_fields=["notices"])
        method.notices = notices
    _audit(
        "contact.method_changed",
        actor=actor,
        request=request,
        target=method.person,
        metadata={"kind": method.kind, "notices": notices},
    )
    return method


def remove_contact_method(
    method: ContactMethod, *, actor, request: HttpRequest | None = None
) -> None:
    _may_edit_methods(actor, method.person_id)
    by_staff = _refuse_staff_change_without_fresh(actor, method.person_id, request)
    if by_staff:
        _refuse_after_own_reset(actor, method.person, request)
    if method.kind == ContactMethodKind.EMAIL:
        _refuse_stale_email_change(request, method.person.user_id)
    with transaction.atomic(), system_access("remove contact method"):
        row = ContactMethod.objects.filter(pk=method.pk).first()
        if row is not None:
            row.delete()  # through the model, so the change history keeps a copy
        if method.kind == ContactMethodKind.PHONE:
            _sync_profile_phone(method.person_id)
    _audit(
        "contact.method_removed",
        actor=actor,
        request=request,
        target=method.person,
        metadata={"kind": method.kind, **({"by_staff": True} if by_staff else {})},
    )
    if by_staff:
        _staff_change_notice(
            method.person, method.kind, "removed", old=method.value, actor=actor, request=request
        )
        return
    _contact_change_notice(
        method.person.user_id,
        method.kind,
        removed=method.value if method.kind == ContactMethodKind.EMAIL else "",
    )


class FreshCheckNeeded(CommunityError):
    """EXP-003: a phone-code login changes its emails only after a fresh check."""


class StaffFreshCheckNeeded(FreshCheckNeeded):
    """0.59.0: a board member (or anyone but the person) changes someone
    else's email addresses or phones only with a fresh passkey or
    authenticator-app check of their own (core/fresh_mfa.py)."""


def _refuse_staff_change_without_fresh(actor, person_id: int, request) -> bool:
    """True when ``actor`` changes someone else's contact details (then only
    with a fresh second factor in this request's session; refused and
    audited otherwise). False for the person themselves and for SYSTEM."""
    if actor is SYSTEM or _person_of(actor) == person_id:
        return False
    from core import fresh_mfa

    user = getattr(request, "user", None) if request is not None else None
    if (
        user is None
        or getattr(user, "pk", None) != getattr(actor, "pk", None)
        or not fresh_mfa.is_fresh(request)
    ):
        from audit.models import Outcome

        record_event(
            "contact.staff_change_refused",
            actor=_user(actor),
            request=request,
            outcome=Outcome.DENIED,
            metadata={"person_id": person_id, "reason": "not_fresh"},
            channel=Channel.WEB if request is not None else Channel.CLI,
        )
        raise StaffFreshCheckNeeded(
            fresh_mfa.refusal(
                request,
                "Confirm it's you with your passkey or authenticator app to finish the change.",
            )
        )
    return True


OWN_RESET_PENDING = (
    "You approved a sign-in reset for this person and its code has not been used yet. "
    "Another board member makes this change, or make it once the code is used or expires."
)


def _refuse_after_own_reset(actor, person, request) -> None:
    """C-7 (D193 addendum): a board member who approved this person's sign-in
    reset may not change their email, phone or mailing address while the
    reset code is still usable (refused and audited, ids only)."""
    from accounts.mfa_reset import approved_reset_pending

    if actor is SYSTEM or not person.user_id:
        return
    if not approved_reset_pending(_user(actor), person.user_id):
        return
    from audit.models import Outcome

    record_event(
        "contact.staff_change_refused",
        actor=_user(actor),
        request=request,
        outcome=Outcome.DENIED,
        metadata={"person_id": person.pk, "reason": "own_reset_pending"},
        channel=Channel.WEB if request is not None else Channel.CLI,
    )
    raise CommunityError(OWN_RESET_PENDING)


STAFF_CHANGE_WORDS = {
    (ContactMethodKind.EMAIL, "added"): "an email address was added to your record",
    (ContactMethodKind.EMAIL, "removed"): "an email address was removed from your record",
    (ContactMethodKind.EMAIL, "signin"): "the email address you sign in with was changed",
    (ContactMethodKind.PHONE, "added"): "a phone number was added to your record",
    (ContactMethodKind.PHONE, "removed"): "a phone number was removed from your record",
    ("name", "changed"): "your name on the association's records was changed",
    (ContactMethodKind.ADDRESS, "changed"): "your mailing address was changed",
}


def _staff_change_notice(
    person: Person, kind: str, change: str, *, old: str = "", also=(), actor, request, extra=None
) -> int:
    """0.59.0: someone other than the person changed their email addresses
    or phones. Every email on file (the new one included) and a removed
    address hear of it; by text (when texts are set up) a removed number,
    their opted-in text number and their sign-in phone. The message names
    who made the change but carries no address or number; the audit has
    ids and counts only."""
    from accounts.services import signin_phone_number
    from comms import mailhold, sms
    from comms.notify import send_now
    from core.site_name import short_name

    with system_access("staff contact change notice"):
        person = Person.objects.select_related("user").get(pk=person.pk)
        if person.user_id:
            emails, text_number = recovery_contacts(person.user)
            signin_number = signin_phone_number(person.user)
        else:
            emails = sorted(
                {e.strip().lower() for e in [person.email, *_person_emails(person)] if e}
            )
            text_number, signin_number = "", ""
    if kind == ContactMethodKind.EMAIL and old and "@" in old:
        emails = sorted(set(emails) | {old.strip().lower()})
    emails = sorted(set(emails) | set(also))
    words = STAFF_CHANGE_WORDS.get((kind, change), "your contact details were changed")
    by = _person_name(actor)
    when = timezone.localtime().strftime("%B %-d, %Y at %-I:%M %p")
    if emails:
        # Out at once while sign-ups are open under the hold, like the
        # invitation a changed address may get (release 0.158 review SEC-001).
        with mailhold.security_notice():
            send_now(
                emails,
                subject=f"[{short_name()}] Your contact details were changed",
                body=(
                    f"On {when}, {words}. The change was made by {by} for the association.\n\n"
                    "If you asked for this, there is nothing to do.\n\n"
                    "If you did not ask for this, please contact the board right away.\n\n"
                    f"-- \n{settings.SITE_NAME}"
                ),
            )
    old_phone = ""
    if kind == ContactMethodKind.PHONE and old:
        from core import phones

        old_phone = phones.tel(old) or ""
    numbers = list(dict.fromkeys(n for n in (old_phone, text_number, signin_number) if n))
    texted = 0
    if numbers and sms.available() and sms.can_send():
        body = (
            f"{settings.SITE_NAME}: {words} by the association. "
            "If you did not ask for this, contact the board right away."
        )

        def go():
            for number in numbers:
                with mailhold.security_notice(), contextlib.suppress(sms.SmsError):
                    sms.provider().send(number, body)

        transaction.on_commit(go)
        texted = len(numbers)
    _audit(
        "contact.staff_change_notice",
        actor=actor,
        request=request,
        target=person,
        metadata={
            "person_id": person.pk,
            "kind": kind,
            "change": change,
            "emails": len(emails),
            "texts": texted,
            **(extra or {}),
        },
    )
    return len(emails)


def _person_emails(person: Person) -> list[str]:
    return list(
        ContactMethod.objects.filter(person=person, kind=ContactMethodKind.EMAIL).values_list(
            "value", flat=True
        )
    )


def _person_name(actor) -> str:
    with system_access("staff contact change notice"):
        name = Person.objects.filter(user=actor).values_list("display_name", flat=True).first()
    return name or "a board member"


def _refuse_stale_email_change(request, user_id) -> None:
    from accounts.services import email_change_needs_fresh

    if user_id and email_change_needs_fresh(request, user_id):
        raise FreshCheckNeeded(
            "Confirm it's you first (a new code to your phone, or your passkey or app): "
            "nothing was changed."
        )


def _contact_change_notice(user_id, kind: str, *, removed: str = "") -> None:
    """D164: people who sign in with codes by phone hear of every added or
    removed email or phone (accounts.services.notify_contact_change); a
    removed email is told too (EXP-003)."""
    if not user_id:
        return
    from accounts.models import User
    from accounts.services import notify_contact_change

    user = User.objects.filter(pk=user_id).first()
    notify_contact_change(
        user,
        "email" if kind == ContactMethodKind.EMAIL else "contact_phone",
        also_emails=(removed,) if removed else (),
    )


# --- Official notices and the mailing address for post (D44) ---------------------------

US_STATES = [
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "DC",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "PR",
    "VI",
    "GU",
    "AS",
    "MP",
    "AA",
    "AE",
    "AP",
]


def _own_profile(user, reason: str):
    """(person, profile locked for update) of this login; call inside atomic()."""
    from community.models import ContactProfile

    with system_access(reason):
        person = Person.objects.filter(user=user).first()
        if person is None:
            raise CommunityError("Your login is not linked to a person yet.")
        profile, _ = ContactProfile.objects.select_for_update().get_or_create(person=person)
    return person, profile


def record_notice_choice(
    *, user, consent: bool, via: str = "profile", request: HttpRequest | None = None
):
    """The person's own answer, their one delivery choice (0.86.0): official
    notices, statements and letters by email (True) or by post.

    Either answer is recorded with the time and the wording version shown
    (community.notices), so the association can show what was agreed; the
    sign-up step and the My items to-do stop once there is an answer."""
    from community.notices import CONSENT_VERSION

    _refuse_read_only(user)
    _refuse_if_locked(user, "notice choice")
    with transaction.atomic():
        _person, profile = _own_profile(user, "record notice choice")
        changed = profile.electronic_notice_consent != bool(consent)
        profile.electronic_notice_consent = bool(consent)
        profile.consent_changed_at = timezone.now()
        profile.notice_consent_version = CONSENT_VERSION
        profile.delivery_reset_at = None
        profile.save()
        _audit(
            "profile.updated",
            actor=user,
            request=request,
            target=profile,
            metadata={
                "notice_consent": bool(consent),
                "consent_changed": changed,
                "notice_consent_version": CONSENT_VERSION,
                "via": "signup" if via == "signup" else "profile",
            },
        )
    return profile


def set_mailing_address(
    *,
    user,
    to_home: bool,
    street: str = "",
    unit: str = "",
    city: str = "",
    state: str = "PA",
    zip_code: str = "",
    home=None,
    request: HttpRequest | None = None,
):
    """The one postal address for this person's paper notices and letters:
    their home's address, or a structured address they enter. ``home``: which
    of their current homes (``current_homes``) post goes to (0.86.0); None
    means each letter goes to the home it is about."""
    import re

    _refuse_read_only(user)
    _refuse_if_locked(user, "mailing address")
    home_id = getattr(home, "pk", home)
    street, unit, city = (" ".join((v or "").split()) for v in (street, unit, city))
    state = (state or "").strip().upper()
    zip_code = (zip_code or "").strip()
    if not to_home:
        problems = []
        if not street:
            problems.append("Enter the street address.")
        if not city:
            problems.append("Enter the city or town.")
        if state not in US_STATES:
            problems.append("Choose a state.")
        if not re.fullmatch(r"[0-9]{5}(-?[0-9]{4})?", zip_code):
            problems.append("Enter a 5-digit ZIP code (or ZIP+4, like 19380-1234).")
        if problems:
            raise CommunityError(" ".join(problems))
        if len(zip_code) == 9:
            zip_code = f"{zip_code[:5]}-{zip_code[5:]}"
    with transaction.atomic():
        person, profile = _own_profile(user, "set mailing address")
        if (
            to_home
            and home_id is not None
            and home_id not in {lot.pk for lot in current_homes(person)}
        ):
            raise CommunityError("Choose one of your own homes.")
        profile.mail_to_home = bool(to_home)
        profile.mail_lot_id = home_id if to_home else None
        if not to_home:
            profile.mail_street, profile.mail_unit = street[:200], unit[:60]
            profile.mail_city, profile.mail_state, profile.mail_zip = city[:80], state, zip_code
        profile.save()
        _audit(
            "profile.updated",
            actor=user,
            request=request,
            target=profile,
            metadata={"mailing": "home" if to_home else "other", "via": "profile"},
        )
    return profile


def current_homes(person) -> list[Lot]:
    """The homes "Same as my home's address" may name (0.86.0, owner
    2026-12-08): every home the person is a current owner of on the deed,
    then every home where they are a current household member on its
    account; never a home they sold or left. Sorted by lot number. Internal:
    the person's own page or a service acting for them calls it."""
    if person is None:
        return []
    with system_access("current homes"):
        lot_ids = set(
            Ownership.objects.active().filter(person=person).values_list("lot_id", flat=True)
        )
        lot_ids |= set(
            AccountContact.objects.active()
            .filter(open_account_q(), person=person, kind=ContactKind.AUTHORIZED)
            .values_list("account__lot_id", flat=True)
        )
        return list(Lot.objects.filter(pk__in=lot_ids).order_by("number"))


def parse_postal_lines(text: str) -> dict | None:
    """A typed US postal address as structured fields ({street, unit, city,
    state, zip_code}): the street on the first line, an optional second line
    (unit), then "City, ST 12345"; None when it does not read as one."""
    import re

    lines = [" ".join(x.split()) for x in (text or "").splitlines() if x.strip()]
    if lines and lines[-1].upper() in ("USA", "US", "UNITED STATES"):
        lines = lines[:-1]
    if not 2 <= len(lines) <= 3:
        return None
    found = re.fullmatch(r"(.+?),?\s+([A-Za-z]{2})\.?\s+([0-9]{5}(?:-?[0-9]{4})?)", lines[-1])
    if not found or found.group(2).upper() not in US_STATES:
        return None
    zip_code = found.group(3)
    if len(zip_code) == 9:
        zip_code = f"{zip_code[:5]}-{zip_code[5:]}"
    return {
        "street": lines[0][:200],
        "unit": (lines[1] if len(lines) == 3 else "")[:60],
        "city": found.group(1).strip(" ,")[:80],
        "state": found.group(2).upper(),
        "zip_code": zip_code,
    }


MAILING_VIAS = ("person_page", "transfer", "register_import")


def record_mailing_address(
    person: Person,
    *,
    to_home: bool = False,
    street: str = "",
    unit: str = "",
    city: str = "",
    state: str = "PA",
    zip_code: str = "",
    actor,
    request: HttpRequest | None = None,
    via: str = "person_page",
    fresh_checked: bool = False,
) -> dict:
    """The board records a person's mailing address for post (D44's one
    postal address, the person page's "Mailing address for post"): from the
    person page, or the forwarding address typed for a leaving owner in
    Transfer to new owner (owner 2026-12-02, ``via="transfer"``). Board only
    (``person.manage``), never on one's own record (My profile is for that,
    D65). The previous address stays in the record's change history.
    Returns {"changed", "previous", "now"} (letter lines). Audit: ids only.

    Owner 2026-12-02: like other staff contact changes (0.59.0) it needs a
    fresh passkey or app check in this request (``fresh_checked``: the
    caller's own step already asked, as Transfer to new owner's Confirm), and
    the person is told: at every email on file (and by text where texts are
    set up), naming who made the change, never the address; without an
    email, one short letter to the old address unless that is a home they
    left, else to the new one."""
    import re

    require(actor, "person.manage")
    if _user(actor) is not None and person.user_id and person.user_id == _user(actor).pk:
        raise CommunityError("Change your own mailing address on My profile.")
    if not fresh_checked:
        _refuse_staff_change_without_fresh(actor, person.pk, request)
    _refuse_after_own_reset(actor, person, request)
    street, unit, city = (" ".join((v or "").split()) for v in (street, unit, city))
    state = (state or "").strip().upper()
    zip_code = (zip_code or "").strip()
    if not to_home:
        problems = []
        if not street:
            problems.append("Enter the street address.")
        if not city:
            problems.append("Enter the city or town.")
        if state not in US_STATES:
            problems.append("Choose a state.")
        if not re.fullmatch(r"[0-9]{5}(-?[0-9]{4})?", zip_code):
            problems.append("Enter a 5-digit ZIP code (or ZIP+4, like 19380-1234).")
        if problems:
            raise CommunityError(" ".join(problems))
        if len(zip_code) == 9:
            zip_code = f"{zip_code[:5]}-{zip_code[5:]}"
    from community.models import ContactProfile

    with transaction.atomic(), system_access("board records a mailing address"):
        previous, _source = postal_address(person)
        profile = ContactProfile.objects.select_for_update().filter(
            person=person
        ).first() or ContactProfile(person=person)
        before = (
            profile.mail_to_home,
            profile.mail_lot_id,
            profile.mail_street,
            profile.mail_unit,
            profile.mail_city,
            profile.mail_state,
            profile.mail_zip,
        )
        profile.mail_to_home = bool(to_home)
        profile.mail_lot_id = None  # the board's "home's address": each home's own
        if not to_home:
            profile.mail_street, profile.mail_unit = street[:200], unit[:60]
            profile.mail_city, profile.mail_state, profile.mail_zip = city[:80], state, zip_code
        after = (
            profile.mail_to_home,
            profile.mail_lot_id,
            profile.mail_street,
            profile.mail_unit,
            profile.mail_city,
            profile.mail_state,
            profile.mail_zip,
        )
        changed = before != after or profile.pk is None
        if changed:
            profile.save()  # the change history keeps the previous address
        now, _source = postal_address(person)
    if changed:
        _audit(
            "contact.mailing_address_recorded",
            actor=actor,
            request=request,
            target=person,
            metadata={
                "person_id": person.pk,
                "via": via if via in MAILING_VIAS else "person_page",
                "mailing": "home" if to_home else "other",
                "replaced": bool(previous.strip()) and previous.strip() != now.strip(),
            },
        )
        if actor is not SYSTEM and _person_of(actor) != person.pk:
            _address_change_notice(
                person, previous.strip(), now.strip(), actor=actor, request=request
            )
    return {"changed": changed, "previous": previous.strip(), "now": now.strip()}


def _address_change_notice(person: Person, previous: str, now: str, *, actor, request) -> None:
    """Someone else changed this person's mailing address for post: the
    0.59.0 staff-change notice (emails, texts; who, never the address).
    With no email on file, one short letter in house style through Paper
    mail: to the old address unless it is a home they left (never the sold
    home), else to the new one (owner 2026-12-02)."""
    import logging

    emails = 0
    try:
        emails = _staff_change_notice(
            person, ContactMethodKind.ADDRESS, "changed", actor=actor, request=request
        )
    except Exception as exc:  # telling them never undoes the change
        logging.getLogger(__name__).warning(
            "contact.address_notice_failed", extra={"exc_type": type(exc).__name__}
        )
    if emails:
        return
    from community.transfer_flow import is_sold_home

    with system_access("address change letter"):
        owned = list(
            Ownership.objects.filter(person=person).select_related("lot").order_by("-start_date")
        )
    if not owned:
        return  # no home to file a letter under
    left = [o.lot for o in owned if o.end_date is not None and o.end_date <= timezone.localdate()]
    to = previous if previous and not any(is_sold_home(previous, lot) for lot in left) else now
    if not to or any(is_sold_home(to, lot) for lot in left):
        return
    mailing_id = _address_change_letter(person, owned[0].lot, to, actor=actor, request=request)
    record_event(
        "contact.address_change_letter",
        actor=_user(actor),
        request=request,
        target=person,
        metadata={
            "person_id": person.pk,
            "mailing_id": mailing_id,
            "to": "old" if to == previous else "new",
        },
    )


def _address_change_letter(person, lot, address: str, *, actor, request) -> int | None:
    import logging

    from comms import papermail
    from comms import services as comms

    if not can(actor, "mail.print"):
        return None
    by = _person_name(actor)
    when = timezone.localtime().strftime("%B %-d, %Y")
    from community.models import CommunityProfile

    contact = CommunityProfile.get().letter_contact or "the board"
    try:
        mailing = papermail.create_mailing(
            actor=actor,
            defaults=papermail.source_defaults(),
            subject="Your mailing address was changed",
            body=(
                f"On {when}, your mailing address with the association was changed by "
                f"{by} for the association.\n\n"
                "If you asked for this, there is nothing to do.\n\n"
                f"If you didn't, please contact {contact} right away."
            ),
            lot_id=lot.pk,
            groups=[
                {
                    "lot": lot,
                    "people": [person.pk],
                    "names": [person.display_name],
                    "owner_names": person.display_name,
                    "address": address,
                    "fixed": True,
                }
            ],
            request=request,
        )
    except papermail.PaperMailError as exc:
        logging.getLogger(__name__).warning(
            "contact.address_letter_failed", extra={"exc_type": type(exc).__name__}
        )
        return None
    comms.send_if_service_ready(mailing.pk, actor=actor, request=request)
    return mailing.pk


def structured_address(profile) -> str:
    """The structured mailing address as letter lines ("" if none)."""
    if not profile or not profile.mail_street:
        return ""
    first = profile.mail_street + (f", {profile.mail_unit}" if profile.mail_unit else "")
    second = f"{profile.mail_city}, {profile.mail_state} {profile.mail_zip}".strip()
    return f"{first}\n{second}"


def old_address(person_id: int, profile=None) -> str:
    """Mailing address typed before D44 (free text or an old list entry)."""
    if profile is not None and profile.mailing_address.strip():
        return profile.mailing_address.strip()
    with system_access("old mailing address"):
        value = (
            ContactMethod.objects.filter(person_id=person_id, kind=ContactMethodKind.ADDRESS)
            .order_by("id")
            .values_list("value", flat=True)
            .first()
        )
    return (value or "").strip()


_UNREAD = object()


def postal_address(
    person: Person, lot: Lot | None = None, *, profile=_UNREAD, old=_UNREAD, left=None, past=False
) -> tuple[str, str]:
    """(address, source) for paper notices and letters to this person.

    The structured address they entered first; if they chose their home's
    address, that; otherwise an address typed before D44; otherwise the
    home's address. ``source`` is "structured", "home", "old" or "none".
    A caller listing many people passes what it read for all of them at once
    (``profile``, ``old`` the address typed before D44, ``left`` whether they
    left ``lot``), so the list costs no query per person (0.88.0). ``past``: a letter
    already mailed, whose typed address stays as it was then."""
    from community.models import ContactProfile

    with system_access("postal address"):
        if profile is _UNREAD:
            profile = ContactProfile.objects.filter(person=person).first()
        if lot is None:
            own = Ownership.objects.active().filter(person=person).select_related("lot").first()
            lot = own.lot if own else None
        if profile is not None and profile.mail_to_home and profile.mail_lot_id:
            # The home they picked (0.86.0), while it is still one of theirs.
            chosen = next((h for h in current_homes(person) if h.pk == profile.mail_lot_id), None)
            if chosen is not None:
                return home_mailing_address(chosen), "home"
        if lot is None and profile is not None and profile.mail_to_home:
            # A household member's home (0.86.0): they own none.
            lot = next(iter(current_homes(person)), None)
    home = home_mailing_address(lot) if lot else ""

    def gone() -> bool:
        return _left_home(person, lot) if left is None else left

    def sold(address: str) -> bool:
        """They typed the home's address as their own, then sold or left it (D-RIGHT-HOME)."""
        from community.right_home import at_home

        return (
            not past
            and lot is not None
            and at_home(address, lot.street_address)
            and gone()
            and all(h.pk != lot.pk for h in current_homes(person))
        )

    if profile and profile.mail_to_home is False and profile.mail_street:
        typed = structured_address(profile)
        return ("", "none") if sold(typed) else (typed, "structured")

    if not (profile and profile.mail_to_home):
        if old is _UNREAD or (profile is not None and profile.mailing_address.strip()):
            old = old_address(person.pk, profile)
        old = (old or "").strip()
        same_street = (
            old
            and lot is not None
            and " ".join(old.split()) == " ".join((lot.street_address or "").split())
        )
        if same_street and home and home != old and not gone():
            # The home's street typed as their address: mail it as the home's,
            # with the homes' town, state and ZIP (Community settings).
            return home, "home"
        if old:
            return ("", "none") if sold(old) else (old, "old")
    if home and gone():
        # Never post to a home they sold or left (D167, 0.58 addendum): a
        # former owner with no address of their own has none.
        return "", "none"
    return home, ("home" if home else "none")


def home_mailing_address(lot: Lot) -> str:
    """The home's address as a letter mailed to the home prints it: its
    street, then the town, state and ZIP every home shares (Community
    settings, 0.64.1) when the street is a single line without one. Screens
    and labels keep the street alone (``Lot.label``)."""
    from comms.postgrid import is_city_line, split_one_line
    from core import request_cache

    street = (lot.street_address or "").strip()
    lines = [x.strip() for x in street.splitlines() if x.strip()]
    if len(lines) == 1 and (whole := split_one_line(lines[0])):
        # A whole address kept on one line (register import): street, then town.
        return "\n".join(whole)
    if len(lines) != 1 or is_city_line(lines[0]):
        return street
    town = request_cache.remember("community.home_town_line", _home_town_line).strip()
    return f"{lines[0]}\n{town}" if town else street


def _home_town_line() -> str:
    """The setting itself; read once per page (core.request_cache: lists of
    letters ask for it once per home)."""
    from community.models import CommunityProfile

    return (
        CommunityProfile.objects.filter(pk=1).values_list("home_town_line", flat=True).first() or ""
    )


def clean_home_town_line(value: str | None) -> str:
    """The homes' "Town, ST 12345" line, spaces tidied; "" for blank. Raises
    CommunityError when it does not read as the last line of a US address."""
    from comms.postgrid import is_city_line

    value = " ".join((value or "").split())
    if value and (len(value) > 80 or not is_city_line(value)):
        raise CommunityError(
            'Type the town, state and ZIP as on an envelope, e.g. "Anytown, PA 17000" '
            "(two capital letters for the state, a five-digit ZIP), or leave it empty."
        )
    return value


def former_owner_address(person: Person, lot: Lot) -> str:
    """Where post to a former owner of ``lot`` goes: their own mailing
    address (structured, or one typed before D44), else ""; never the home
    they sold, even when an old typed address names it (the 0.58 rule).
    Internal: the caller checks its permission."""
    from community.transfer_flow import is_sold_home

    address, source = postal_address(person, lot)
    if source not in ("structured", "old") or not address.strip():
        return ""
    if is_sold_home(address, lot):
        return ""
    return address.strip()


def _left_home(person: Person, lot: Lot) -> bool:
    """A former owner of ``lot``: on its deed before, not today."""
    with system_access("postal address: former owner"):
        rows = Ownership.objects.filter(person=person, lot=lot)
        return rows.exists() and not rows.active().exists()


def own_profile(person_id: int):
    """The person's contact profile, or None: read once per page, for reading only."""
    from community.models import ContactProfile
    from core import request_cache

    def read():
        with system_access("own contact profile"):
            return ContactProfile.objects.filter(person_id=person_id).first()

    return request_cache.remember(f"own_profile:{person_id}", read)


def needs_address_check(person_id: int) -> bool:
    """An address typed before D44 that the person has not re-entered."""
    profile = own_profile(person_id)
    if profile is not None and profile.mail_to_home is not None:
        return False
    return bool(old_address(person_id, profile))


def notice_choice_due(user) -> bool:
    """Should this login be asked how to get official notices? Only current
    owners on the deed (official notices go to them: meeting, budget and
    collection notices), never tenants, view-only contacts or former owners,
    and only until they answer."""
    from community.models import ContactProfile
    from community.rules import rule

    if not getattr(user, "is_authenticated", False):
        return False
    roles = roles_for(user)
    if not roles.person_id or not roles.owned_lot_ids:
        return False
    if rule("notices.electronic_consent_required") is False:
        return False
    from core import request_cache

    def read() -> bool:
        with system_access("notice choice due"):
            if not Ownership.objects.active().filter(person_id=roles.person_id).exists():
                return False
            # An answer made before becoming an owner is asked again (D183,
            # ``delivery_reset_at``; a mail answer stays in force meanwhile).
            answered = ContactProfile.objects.filter(
                person_id=roles.person_id,
                consent_changed_at__isnull=False,
                delivery_reset_at__isnull=True,
            ).exists()
        return not answered

    # Asked by the banner and the dashboard: once per page and person (0.56.0).
    return request_cache.remember(f"notice_choice_due:{roles.person_id}", read)


ASK_DELIVERY = "ask_delivery_choice"


def delivery_reset_due(user) -> bool:
    """A current owner whose choice was reset on becoming an owner (D183)
    and who has not answered since: asked once at their next sign-in."""
    from community.models import ContactProfile

    if not getattr(user, "is_authenticated", False):
        return False
    with system_access("delivery reset due"):
        return ContactProfile.objects.filter(
            person__user=user,
            delivery_reset_at__isnull=False,
        ).exists() and notice_choice_due(user)


def notice_choice_counts() -> dict[str, int]:
    """Homes by how they get official notices, for the board's Invitations
    and sign-ups page (the view checks ``invite.send``): "email" (an owner on
    the deed chose email), "paper" (every owner answered, none chose email)
    and "unanswered" (no email yet and someone has not answered; these homes
    get paper until then). Counts only, no names."""
    from community.models import ContactProfile

    with system_access("notice choice counts"):
        owners: dict[int, set[int]] = {}
        for lot_id, person_id in Ownership.objects.active().values_list("lot_id", "person_id"):
            owners.setdefault(lot_id, set()).add(person_id)
        profiles = {
            p["person_id"]: p
            for p in ContactProfile.objects.values(
                "person_id", "electronic_notice_consent", "consent_changed_at"
            )
        }
    out = {"email": 0, "paper": 0, "unanswered": 0}
    for people in owners.values():
        rows = [profiles.get(pid) for pid in people]
        if any(r and r["electronic_notice_consent"] for r in rows):
            out["email"] += 1
        elif all(r and r["consent_changed_at"] for r in rows):
            out["paper"] += 1
        else:
            out["unanswered"] += 1
    return out


def notice_emails(person: Person) -> list[str]:
    """Extra email addresses this person asked to receive notices at."""
    with system_access("notice emails"):
        return list(
            ContactMethod.objects.filter(
                person=person, kind=ContactMethodKind.EMAIL, notices=True
            ).values_list("value", flat=True)
        )


def has_board_seat(person: Person) -> bool:
    with system_access("has board seat"):
        return BoardSeat.objects.filter(person=person).active().exists()


def positions_held(person: Person) -> list[str]:
    """The board seat, offices and roles a person holds today, in words: a sale of
    their home ends none of them by itself (#706)."""
    with system_access("positions held"):
        seated = BoardSeat.objects.filter(person=person).active().exists()
        out = ["a board seat"] if seated else []
        out += [
            h.get_office_display() for h in OfficeHolding.objects.filter(person=person).active()
        ]
        out += [r.get_role_display() for r in RoleAssignment.objects.filter(person=person).active()]
    return out


def lots_by_ids(ids) -> list[Lot]:
    """Lots by id, for another app's service that has already checked the
    caller's scope (e.g. the lots someone may raise a request for)."""
    with system_access("lots by ids"):
        return list(Lot.objects.filter(pk__in=list(ids)).order_by("number"))


def staff_people(action: str) -> list[Person]:
    """People whose login may perform ``action`` (for assignment pickers)."""
    with system_access("staff people"):
        people = list(Person.objects.filter(user__isnull=False, user__is_active=True))
    return [p for p in people if can(p.user, action)]


def board_members_public(*, actor, on=None) -> list[dict]:
    """Board and committees page: each current board member's name and
    offices for everyone who sees the community pages; since 0.89.0 (owner
    2026-12-09) also their photo and contact details, each only as the owner
    directory would show them to this viewer (``_board_directory_details``).
    Never seat history; a board seat grants no extra disclosure; former
    members are not listed."""
    from community.models import BoardSeat, Office, OfficeHolding

    require(actor, "board_committees.view")
    with system_access("board and committees page"):
        seated = dict(
            BoardSeat.objects.active(on)
            .order_by("person__display_name")
            .values_list("person_id", "person__display_name")
        )
        offices: dict[int, list[str]] = {}
        for person_id, office in OfficeHolding.objects.active(on).values_list(
            "person_id", "office"
        ):
            offices.setdefault(person_id, []).append(office)
    details = _board_directory_details(actor, list(seated))
    order = {value: i for i, value in enumerate(Office.values)}
    labels = dict(Office.choices)
    rows = []
    for person_id, name in seated.items():
        held = sorted((o for o in offices.get(person_id, []) if o in labels), key=order.get)
        rank = order[held[0]] if held else len(order)
        shown = details.get(person_id, {})
        rows.append(
            {
                "name": name,
                "offices": [labels[o] for o in held],
                "rank": rank,
                "initials": _initials(name),
                "photo_url": shown.get("photo_url", ""),
                "email": shown.get("email", ""),
                "phone": shown.get("phone", ""),
                "addresses": shown.get("addresses", []),
            }
        )
    # Officers first, in the usual order; then the other directors by name.
    rows.sort(key=lambda r: (r["rank"], r["name"]))
    return rows


def _board_directory_details(viewer, person_ids: list[int]) -> dict[int, dict]:
    """What the owner directory shows this viewer about these people, and
    nothing more (0.89.0, owner 2026-12-09): contact details only while the
    directory is on, the viewer may open it (``directory.view``) and the
    person is a current owner listed in it, each field only where they chose
    to share it; the photo only where ``profile_photo.can_view`` allows it.
    A person's board seat changes none of this."""
    from django.urls import reverse

    from community import profile_photo
    from community.models import ContactProfile
    from core import features

    if not person_ids:
        return {}
    viewer_person = roles_for(viewer).person_id
    directory_on = features.enabled("directory") and can(viewer, "directory.view")
    out: dict[int, dict] = {}
    with system_access("board page: directory-shared fields only"):
        profiles = {
            p.person_id: p
            for p in ContactProfile.objects.filter(person_id__in=person_ids).select_related(
                "person"
            )
        }
        listed: dict[int, list[str]] = {}
        if directory_on:
            # 0.108: listed unless they hid their details (no profile = listed).
            listed_ids = [
                pid for pid in person_ids if pid not in profiles or profiles[pid].in_directory
            ]
            for o in (
                Ownership.objects.active().filter(person_id__in=listed_ids).select_related("lot")
            ):
                listed.setdefault(o.person_id, []).append(o.lot)
    for person_id in person_ids:
        p = profiles.get(person_id)
        if p is None:
            continue
        row: dict = {}
        if person_id in listed:
            lots = sorted(listed[person_id], key=lambda lot: lot.sort_key)
            row["addresses"] = [lot.label for lot in lots]
            row["email"] = p.person.email if p.directory_show_email else ""
            row["phone"] = p.phone if p.directory_show_phone else ""
        # The photo: the person themselves, or a directory viewer while they
        # show it there; the same test that serves the picture.
        if (
            p.photo
            and (person_id == viewer_person or (person_id in listed and p.directory_show_photo))
            and profile_photo.can_view(viewer, person_id)
        ):
            row["photo_url"] = reverse("profile_photo", args=[person_id])
        out[person_id] = row
    return out


def notice_emails_for_users(users) -> list[str]:
    """Consented extra notice emails of the people behind these logins."""
    with system_access("notice emails for users"):
        return list(
            ContactMethod.objects.filter(
                person__user__in=list(users), kind=ContactMethodKind.EMAIL, notices=True
            ).values_list("value", flat=True)
        )


def _refuse_read_only(actor) -> None:
    """Former owners keep a read-only login: they change nothing."""
    if actor is SYSTEM:
        return
    from core.policy import FORMER_OWNER, roles_for

    groups = roles_for(actor).groups
    if FORMER_OWNER in groups and not (groups - {FORMER_OWNER}):
        raise PermissionDenied("read_only")


def _person_of(user) -> int | None:
    with system_access("person of user"):
        return Person.objects.filter(user=user).values_list("pk", flat=True).first()


# --- Board seats ----------------------------------------------------------------


def record_board_seat(
    *,
    person: Person,
    seat_type: str = SeatType.OWNER_ELECTED,
    term_start: datetime.date,
    term_end: datetime.date | None = None,
    citation: str = "",
    actor,
    request: HttpRequest | None = None,
    _second_approval: bool = False,
    _elected: bool = False,
) -> BoardSeat:
    _authorize(actor, "seat.manage")
    if seat_type not in SeatType.values:
        raise CommunityError("Unknown seat type.")
    if term_end is not None and term_end < term_start:
        raise CommunityError("A term cannot end before it starts.")
    _refuse_self_grant(actor, person, "a board seat")
    if not _elected:  # an owners' election is its own authority
        _require_fresh(actor, request, SEAT_RULE)
    if seat_needs_second_approval(actor, elected=_elected) and not _second_approval:
        raise CommunityError(
            "A new board seat needs a second board member's approval: propose it instead."
        )
    from core import sole_board

    try:
        with transaction.atomic(), system_access("record_board_seat"):
            sole_board.serialize()  # Aikido #16
            before = sole_board.board_people_now()
            if _elected or _second_approval:
                _close_term_before(person, term_start, actor=actor, request=request)
            seat = BoardSeat.objects.create(
                person=person,
                seat_type=seat_type,
                term_start=term_start,
                term_end=term_end,
                citation=citation.strip(),
                recorded_by=_user(actor),
            )
            _audit(
                "seat.recorded",
                actor=actor,
                request=request,
                target=seat,
                metadata={
                    "person_id": person.pk,
                    "seat_type": seat_type,
                    "term_start": _iso(term_start),
                    "term_end": _iso(term_end),
                },
            )
            # D177: a second board member seated ends the sole-board rule.
            sole_board.seat_recorded(before, actor=actor, request=request)
    except IntegrityError as exc:
        raise CommunityError(
            "That person already holds a seat during that period. End that seat first, "
            "on the person's page, or choose a start day after it."
        ) from exc
    # D121: a newly seated board member is sent the standing acknowledgements
    # (code of conduct, confidentiality...) once the seat starts; the daily
    # sweep catches future-dated seats and logins made later.
    from documents.services import send_standing_acknowledgements

    transaction.on_commit(lambda: send_standing_acknowledgements(seat))
    transaction.on_commit(lambda: _ask_new_director(seat.person))
    if actor is not SYSTEM:
        # Review A3: one member recording a seat could create a second board
        # login for themselves; the whole board now hears about every seat.
        _board_notice("board_seat_recorded")
    return seat


def term_before(person: Person, term_start: datetime.date) -> BoardSeat | None:
    """The open seat a new term from ``term_start`` follows: the person is on the board
    already, with no end recorded (re-elected, or appointed again; #655)."""
    with system_access("the seat a new term follows"):
        return (
            BoardSeat.objects.active(term_start)
            .filter(person=person, ended_on__isnull=True, term_start__lt=term_start)
            .first()
        )


def seat_follows(nomination) -> str:
    """For whoever approves a proposed seat: that it ends the member's present term."""
    if term_before(nomination.person, nomination.term_start) is None:
        return ""
    day = nomination.term_start
    return (
        f". Already on the board: approving it ends the present term on {day:%B} {day.day}, "
        f"{day.year} and starts the new one that day"
    )


def _close_term_before(person: Person, term_start: datetime.date, *, actor, request) -> None:
    """End the seat the new term follows on the day it starts, so the member keeps their
    access and offices without a gap. Only with the owners' vote or a second board
    member's approval behind the new term."""
    seat = term_before(person, term_start)
    if seat is None:
        return
    seat = BoardSeat.objects.select_for_update().get(pk=seat.pk)
    if seat.ended_on is not None:  # a resignation saved meanwhile is never written over
        raise CommunityError("That person's present seat was just ended. Look again, then decide.")
    seat.ended_on, seat.end_reason = term_start, SeatEndReason.TERM_EXPIRED
    seat.save(update_fields=["ended_on", "end_reason"])
    _audit(
        "seat.ended",
        actor=actor,
        request=request,
        target=seat,
        metadata={
            "person_id": person.pk,
            "ended_on": _iso(term_start),
            "reason": SeatEndReason.TERM_EXPIRED.value,
            "new_term": True,  # not a removal (core.sole_board)
        },
    )


def _ask_new_director(person) -> None:
    from governance import agenda

    agenda.ask_new_director(person)


def end_board_seat(
    seat: BoardSeat,
    *,
    reason: str,
    ended_on: datetime.date | None = None,
    actor,
    request: HttpRequest | None = None,
) -> BoardSeat:
    """End a seat. Offices that require a seat end on the same day (D1).

    Board members may always end their own seat (resignation).
    """
    _refuse_real_login(seat.person_id)
    with system_access("end_board_seat: own seat?"):
        own = actor is not SYSTEM and seat.person.user_id == getattr(actor, "pk", None)
    if not own:
        _authorize(actor, "seat.manage")
    if reason not in SeatEndReason.values:
        raise CommunityError("Choose why the seat ended.")
    ended_on = ended_on or today()
    with transaction.atomic(), system_access("end_board_seat"):
        seat = BoardSeat.objects.select_for_update().get(pk=seat.pk)
        # One that ends on a later day already set may still end sooner.
        if seat.ended_on is not None and seat.ended_on <= today():
            raise CommunityError("This seat has already ended.")
        if seat.ended_on is not None and ended_on > seat.ended_on:
            raise CommunityError("This seat already ends before that day.")
        if ended_on < seat.term_start:
            raise CommunityError("A seat cannot end before its term starts.")
        seat.ended_on = ended_on
        seat.end_reason = reason
        seat.save(update_fields=["ended_on", "end_reason"])
        _audit(
            "seat.ended",
            actor=actor,
            request=request,
            target=seat,
            metadata={"person_id": seat.person_id, "ended_on": _iso(ended_on), "reason": reason},
        )
        if settings.OFFICERS_REQUIRE_BOARD_SEAT:
            holdings = (
                OfficeHolding.objects.select_for_update()
                .filter(person_id=seat.person_id)
                .active(ended_on)
            )
            for holding in holdings:
                _end_office(holding, end_date=ended_on, actor=actor, request=request)
            # One that would begin after the seat's new end never begins (#590, #683),
            # unless another seat covers its first day.
            later = (
                OfficeHolding.objects.select_for_update()
                .filter(person_id=seat.person_id, start_date__gt=ended_on)
                .filter(Q(end_date__isnull=True) | Q(end_date__gt=F("start_date")))
            )
            seats = BoardSeat.objects.filter(person_id=seat.person_id)
            for holding in later:
                if not seats.active(holding.start_date).exists():
                    _end_office(holding, end_date=holding.start_date, actor=actor, request=request)
    return seat


# --- Offices ---------------------------------------------------------------------


def record_office(
    *,
    person: Person,
    office: str,
    start_date: datetime.date,
    actor,
    request: HttpRequest | None = None,
) -> OfficeHolding:
    _authorize(actor, "office.manage")
    if office not in Office.values:
        raise CommunityError("Unknown office.")
    _refuse_self_grant(actor, person, "an office", request)
    _require_fresh(actor, request)
    with system_access("record_office: seat check"):
        seated = BoardSeat.objects.filter(person=person).active(start_date).exists()
    if settings.OFFICERS_REQUIRE_BOARD_SEAT and not seated:
        raise CommunityError("Officers must hold an active board seat on the start date.")
    try:
        with transaction.atomic(), system_access("record_office"):
            holding = OfficeHolding.objects.create(
                person=person, office=office, start_date=start_date, recorded_by=_user(actor)
            )
            _audit(
                "office.recorded",
                actor=actor,
                request=request,
                target=holding,
                metadata={"person_id": person.pk, "office": office, "start_date": _iso(start_date)},
            )
    except IntegrityError as exc:
        raise CommunityError(
            "Someone already holds that office then; end their term first."
        ) from exc
    return holding


def end_office(
    holding: OfficeHolding,
    *,
    end_date: datetime.date | None = None,
    actor,
    request: HttpRequest | None = None,
) -> OfficeHolding:
    _authorize(actor, "office.manage")
    return _end_office(holding, end_date=end_date, actor=actor, request=request)


def _end_office(holding, *, end_date, actor, request) -> OfficeHolding:
    _refuse_real_login(holding.person_id)
    end_date = end_date or today()
    with transaction.atomic(), system_access("end_office"):
        holding = OfficeHolding.objects.select_for_update().get(pk=holding.pk)
        if holding.end_date is not None and holding.end_date <= end_date:
            raise CommunityError("This office holding has already ended.")
        if end_date < holding.start_date:
            raise CommunityError("An office holding cannot end before it starts.")
        holding.end_date = end_date
        holding.save(update_fields=["end_date"])
        _audit(
            "office.ended",
            actor=actor,
            request=request,
            target=holding,
            metadata={
                "person_id": holding.person_id,
                "office": holding.office,
                "end_date": _iso(end_date),
            },
        )
    return holding


# --- Roles (ARC reviewer, auditor; sysadmin via two-person approval) ----------


def grant_role(
    *,
    person: Person,
    role: str,
    start_date: datetime.date | None = None,
    appointed_by: str = "",
    citation: str = "",
    actor,
    request: HttpRequest | None = None,
) -> RoleAssignment:
    if role == Role.SYSADMIN:
        raise CommunityError("Sysadmin needs a nomination and a second board member's approval.")
    if role not in Role.values:
        raise CommunityError("Unknown role.")
    _authorize(actor, f"role.{role}.manage")
    # Owner 2026-12-08 (0.88.0): "the declarant isn't a factor anymore": an
    # ARC member is recorded as appointed by the board without asking (the
    # stored choice stays on earlier records).
    if role == Role.ARC_REVIEWER and not appointed_by:
        appointed_by = AppointedBy.BOARD
    if role == Role.ARC_REVIEWER and appointed_by not in AppointedBy.values:
        raise CommunityError("Unknown appointing body.")
    _refuse_self_grant(actor, person, "a role")
    _require_fresh(actor, request)
    if actor is not SYSTEM:
        _board_notice("role_granted")
    return _record_role(
        person=person,
        role=role,
        start_date=start_date or today(),
        appointed_by=appointed_by,
        citation=citation,
        actor=actor,
        request=request,
    )


def _record_role(*, person, role, start_date, appointed_by, citation, actor, request):
    """Write path shared with the two-person sysadmin approval (step 7)."""
    try:
        with transaction.atomic(), system_access("record_role"):
            assignment = RoleAssignment.objects.create(
                person=person,
                role=role,
                start_date=start_date,
                appointed_by=appointed_by,
                citation=citation.strip(),
                granted_by=_user(actor),
            )
            _audit(
                "role.granted",
                actor=actor,
                request=request,
                target=assignment,
                metadata={
                    "person_id": person.pk,
                    "role": role,
                    "start_date": _iso(start_date),
                    "appointed_by": appointed_by or None,
                },
            )
    except IntegrityError as exc:
        raise CommunityError("That person already holds this role then.") from exc
    return assignment


def end_role(
    assignment: RoleAssignment,
    *,
    end_date: datetime.date | None = None,
    actor,
    request: HttpRequest | None = None,
) -> RoleAssignment:
    """End a role. Revoking sysadmin needs only one board member (D4)."""
    _refuse_real_login(assignment.person_id)
    action = (
        "role.sysadmin.revoke"
        if assignment.role == Role.SYSADMIN
        else f"role.{assignment.role}.manage"
    )
    _authorize(actor, action)
    end_date = end_date or today()
    with transaction.atomic(), system_access("end_role"):
        assignment = RoleAssignment.objects.select_for_update().get(pk=assignment.pk)
        if assignment.end_date is not None and assignment.end_date <= end_date:
            raise CommunityError("This role has already ended.")
        if end_date < assignment.start_date:
            raise CommunityError("A role cannot end before it starts.")
        assignment.end_date = end_date
        assignment.save(update_fields=["end_date"])
        _audit(
            "role.ended",
            actor=actor,
            request=request,
            target=assignment,
            metadata={
                "person_id": assignment.person_id,
                "role": assignment.role,
                "end_date": _iso(end_date),
            },
        )
        if assignment.role == Role.SYSADMIN:
            _board_notice("sysadmin_revoked")
    return assignment


# --- Logins --------------------------------------------------------------------


def link_login(person: Person, user, *, actor, request: HttpRequest | None = None) -> Person:
    """Attach a login to a Person (called when an invitation is accepted)."""
    if actor is not SYSTEM:
        _authorize(actor, "person.manage")
    from core.demo_mode import refuse_real_target

    refuse_real_target(user_id=user.pk, error=CommunityError)
    with transaction.atomic(), system_access("link_login"):
        person = Person.objects.select_for_update().get(pk=person.pk)
        if person.user_id is not None:
            raise CommunityError("This person already has a login.")
        if Person.objects.filter(user=user).exists():
            raise CommunityError("That login already belongs to someone else.")
        person.user = user
        person.save(update_fields=["user"])
        _audit(
            "person.login_linked",
            actor=actor,
            request=request,
            target=person,
            metadata={"person_id": person.pk, "user_id": user.pk},
        )
    return person


def set_email_from_signup(person: Person, email: str, *, request: HttpRequest | None = None):
    """A printed invitation letter (roll-out, 0.55): the owner confirmed an
    address of their own with an emailed code while signing up, so it becomes
    the email on their record. Only for a person with no login yet; called by
    ``accounts.services.accept_invitation`` inside its transaction. Audited
    with ids only (never the address)."""
    with transaction.atomic(), system_access("email from sign-up"):
        person = Person.objects.select_for_update().get(pk=person.pk)
        if person.user_id is not None:
            raise CommunityError("This person already has a login.")
        had_email = bool(person.email)
        person.email = email
        person.save(update_fields=["email"])
        _audit(
            "person.email_set_at_signup",
            actor=None,
            request=request,
            target=person,
            metadata={"person_id": person.pk, "replaced": had_email},
        )
    return person


# --- The email on record, set by the board (D54 addendum, owner 2026-12-07) ---


SIGNED_UP_EMAIL = (
    "This owner has signed up; their email is theirs to change, on My profile under "
    "Contact details."
)
EMAIL_TAKEN = "That email belongs to someone else in the portal."


def email_in_use(email: str, *, person_id: int | None = None) -> bool:
    """Whether ``email`` (any case) belongs to someone in the portal other
    than ``person_id``: another person's email on record, an email among
    another person's contact methods, or a login's address."""
    from accounts.services import email_on_a_login
    from community.models import ContactMethod, ContactMethodKind

    email = (email or "").strip().lower()
    if not email:
        return False
    with system_access("email already in the portal"):
        people = Person.objects.filter(email__iexact=email)
        methods = ContactMethod.objects.filter(kind=ContactMethodKind.EMAIL, value__iexact=email)
        if person_id is not None:
            people = people.exclude(pk=person_id)
            methods = methods.exclude(person_id=person_id)
        if people.exists() or methods.exists():
            return True
    return email_on_a_login(email)


def clean_email(email: str) -> str:
    """A valid address (trimmed, lower case) or CommunityError."""
    from django.core.validators import validate_email

    email = (email or "").strip().lower()
    try:
        validate_email(email)
        if len(email) > 254:
            raise ValidationError("too long")
    except ValidationError as exc:
        raise CommunityError("Enter a valid email address.") from exc
    return email


def set_email_by_board(
    person: Person, email: str, *, actor, request: HttpRequest | None = None
) -> dict:
    """The person page's "Email on record" (owner 2026-12-07): the board
    sets or changes the email of someone who has not signed up, so they can
    be invited. Board only (``person.manage``). Once someone has a login the
    email is theirs to change; ``set_signin_email_by_board`` is for a lost mailbox.
    Never one's own record or a household member's (D65: My profile is for
    one's own; another board member does a household member's). Refuses an
    email someone else in the portal has. Any open emailed invitation stops
    working (its link went to the old address). Like every staff change to
    someone else's contact details (0.59.0) it needs a fresh passkey or app
    check in this request (``_refuse_staff_change_without_fresh``, refused
    and audited ``contact.staff_change_refused`` otherwise; coordinator,
    2026-12-07: the email decides where an invitation goes, at least as
    sensitive as a mailing address). Audit ``person.email_set_by_board``: ids, flags and a count,
    never the address. Returns {"changed", "invitations_cancelled"}."""
    from accounts.services import revoke_for_new_address
    from core import conflicts

    _authorize(actor, "person.manage")
    _refuse_real_login(person.pk)
    if actor is not SYSTEM and (
        conflicts.own_matter(actor, person) or conflicts.shares_a_home(actor, person)
    ):
        conflicts.audit_refusal(actor, person, area="person", action="email_set", request=request)
        if _person_of(actor) == person.pk:
            raise CommunityError("Change your own email on My profile.")
        raise CommunityError(
            "This person shares a home with you: another board member records their email."
        )
    email = clean_email(email)
    if person.user_id is not None:
        raise CommunityError(SIGNED_UP_EMAIL)
    _refuse_staff_change_without_fresh(actor, person.pk, request)
    from core.locks import lock

    with transaction.atomic(), system_access("board sets the email on record"):
        # The lock a delivery request's approval takes (community.delivery_requests): it
        # never turns on email for an address changed between its check and its write.
        lock(Person, person.pk)
        person = Person.objects.select_for_update().get(pk=person.pk)
        if person.merged_into_id:
            raise CommunityError("This record is merged into another; change the kept record.")
        if person.user_id is not None:
            raise CommunityError(SIGNED_UP_EMAIL)
        if (person.email or "").strip().lower() == email:
            return {"changed": False, "invitations_cancelled": 0, "email_choice_reset": False}
        if email_in_use(email, person_id=person.pk):
            raise CommunityError(
                "That email belongs to someone else in the portal. If it is the same person, "
                "merge the two records instead."
            )
        conflicts.record_own_step(
            actor, person, area="person", action="email_set", request=request, household=True
        )
        old_email = (person.email or "").strip().lower()
        had_email = bool(old_email)
        person.email = email
        person.save(update_fields=["email"])
        cancelled = revoke_for_new_address(person, actor=actor, request=request)
        choice_reset = _reset_email_choice_on_new_address(person)
        _audit(
            "person.email_set_by_board",
            actor=actor,
            request=request,
            target=person,
            metadata={
                "person_id": person.pk,
                "replaced": had_email,
                "invitations_cancelled": cancelled,
                "email_choice_reset": choice_reset,
            },
        )
        if old_email:
            # A first address on record: no code can have gone to an earlier one.
            _revoke_codes_sent_to(person, actor, request)
            # Release review BUG-001: the earlier address hears of every
            # change, whatever the choice, so nobody is moved quietly.
            _tell_old_address_email_changed(old_email, choice_reset=choice_reset)
    return {"changed": True, "invitations_cancelled": cancelled, "email_choice_reset": choice_reset}


STAFF_OWN_EMAIL = (
    "Board members, officers and staff change their own sign-in email, on My profile under "
    "Contact details."
)


def signin_email_refusal(actor, person: Person) -> str:
    """Why the board may not change this person's sign-in email, "" if it may
    (D-SIGNIN-EMAIL): never one's own or a household member's (D65), never a
    login with a board seat, office or staff role now or in the last 30 days,
    never one that is switched off."""
    from accounts.phone_signin import elevated
    from core import conflicts

    if conflicts.own_matter(actor, person):
        return "Change your own email on My profile."
    if conflicts.shares_a_home(actor, person):
        return "This person shares a home with you: another board member changes their email."
    if person.user_id is None:
        return "This person has no login."
    with system_access("sign-in email: the person's login"):
        user = person.user
    if not user.is_active:
        return "This login is switched off."
    if elevated(user):
        return STAFF_OWN_EMAIL
    return ""


def set_signin_email_by_board(
    person: Person, email: str, *, actor, request: HttpRequest | None = None
) -> dict:
    """D-SIGNIN-EMAIL: an owner who lost their mailbox can't get the code that
    changes it themselves, so a board member does (``person.manage``, a fresh
    passkey or app check). It lets nobody in by itself: signing in still takes
    the person's own passkey, app or phone code, and
    ``accounts.signin_email.changed_by_board_lately`` keeps recovery by email
    and a reset by the same board member off for a week. The person, at every
    address and the earlier one, and the whole board are told. Returns
    {"changed"}."""
    from accounts import signin_email
    from core import conflicts

    _authorize(actor, "person.manage")
    _refuse_real_login(person.pk)
    why = signin_email_refusal(actor, person)
    if why:
        if conflicts.own_matter(actor, person) or conflicts.shares_a_home(actor, person):
            conflicts.audit_refusal(
                actor, person, area="person", action="signin_email", request=request
            )
        raise CommunityError(why)
    email = clean_email(email)
    _refuse_staff_change_without_fresh(actor, person.pk, request)
    _refuse_after_own_reset(actor, person, request)
    with system_access("sign-in email: the person's login"):
        current = person.user.email
    if current == email:
        return {"changed": False}
    try:
        with transaction.atomic(), system_access("board changes a sign-in email"):
            earlier = signin_email.write_by_board(
                person.user_id, email, actor=actor, request=request, person_id=person.pk
            )
            _revoke_codes_sent_to(person, actor, request)
            _staff_change_notice(
                person,
                ContactMethodKind.EMAIL,
                "signin",
                also=earlier,
                actor=actor,
                request=request,
            )
            _tell_board_signin_email(person, actor)
    except signin_email.SigninEmailError as exc:
        raise CommunityError(str(exc)) from exc
    return {"changed": True}


def _tell_board_signin_email(person: Person, actor) -> None:
    from django.urls import reverse

    from comms.notify import send_now

    link = settings.PORTAL_BASE_URL + reverse("person_detail", args=[person.pk])
    send_now(
        board_emails(),
        subject="An owner's sign-in email was changed",
        body=(
            f"{_person_name(actor)} changed the email address {person.display_name} signs in "
            "with. They were told at every address on file.\n\n"
            "If you didn't expect this, ask them about it, by phone or in person.\n\n"
            f"{link}\n\n-- \n{settings.SITE_NAME}"
        ),
        board=True,
        urgent=True,
        area="People and roles",
    )


def person_id_of(user) -> int | None:
    """The person this login belongs to. For other apps."""
    return _person_of(user)


def refuse_read_only(actor) -> None:
    """A former owner's login changes nothing (PermissionDenied). For other apps."""
    _refuse_read_only(actor)


def record_signin_email(user, email: str) -> set[str]:
    """D-SIGNIN-EMAIL: the address a login signs in with changed, so the email
    on the person's record is the same one again. Called by
    ``accounts.signin_email`` inside its transaction, which audits it, tells the
    person and refuses everyone else. Refuses an address someone else in the
    portal has. The same address among their other emails goes, so nothing is
    sent twice. Returns the email that was on record."""
    from core.locks import lock

    email = clean_email(email)
    with system_access("sign-in email: the login's own person"):
        person_id = Person.objects.filter(user=user).values_list("pk", flat=True).first()
        if email_in_use(email, person_id=person_id):
            raise CommunityError(EMAIL_TAKEN)
        if person_id is None:
            return set()
        lock(Person, person_id)
        person = Person.objects.select_for_update().get(pk=person_id)
        earlier = {(person.email or "").strip().lower()} - {""}
        person.email = email
        person.save(update_fields=["email"])
        for row in ContactMethod.objects.filter(
            person=person, kind=ContactMethodKind.EMAIL, value__iexact=email
        ):
            row.delete()  # through the model, so the change history keeps a copy
    return earlier


def _reset_email_choice_on_new_address(person: Person) -> bool:
    """D-NOLOGIN release review (MEDIUM, all three reviewers): for an owner
    without a login, the email on record is where their statements, letters
    and notices go once they chose email, so one board member changing it
    would redirect them with no second person. A new address therefore
    resets an email choice to "never answered" (paper, as D183 does on
    becoming an owner); moving them to email at the new address is a new
    request the board records (``community.delivery_requests``), which
    follows the approval rule ``community.delivery_request``. Inside the
    caller's transaction. Returns whether a choice was reset."""
    from community.models import ContactProfile

    # Aikido PR 224 round 2: read the login now (under the person's row lock),
    # never from a copy loaded earlier: someone who just signed up chooses
    # for themselves.
    with system_access("email choice: login now and the choice"):
        user_id = (
            Person.objects.select_for_update()
            .filter(pk=person.pk)
            .values_list("user_id", flat=True)
            .first()
        )
        if user_id is not None:
            return False
        profile = ContactProfile.objects.select_for_update().filter(person=person).first()
    if profile is None or delivery_choice(profile) != EMAIL:
        return False
    profile.electronic_notice_consent = False
    profile.consent_changed_at = None
    profile.save(update_fields=["electronic_notice_consent", "consent_changed_at", "updated_at"])
    # Aikido PR 224 round 2 (low): the reset is in the audit trail too.
    _audit(
        "profile.delivery_reset",
        actor=None,
        request=None,
        target=profile,
        metadata={"person_id": person.pk, "had": EMAIL},
    )
    return True


def _tell_old_address_email_changed(old_email: str, *, choice_reset: bool) -> None:
    """Tell the previous address, after commit, that the association changed
    the email it has on record (and, when the owner had chosen email, that
    mail is used until they ask again); never the new address."""
    from comms import mailhold
    from comms.notify import send_now

    first = "The association changed the email it has on record for you."
    if choice_reset:
        first += (
            " Until you ask for email again, your notices, statements and letters will come "
            "by mail."
        )
    with mailhold.security_notice():
        send_now(
            [old_email],
            subject="The email the association has on record for you was changed",
            body="\n".join(
                [
                    first,
                    "",
                    "If you did not ask for this change, please contact the association.",
                    "",
                    f"-- \n{settings.SITE_NAME}",
                ]
            ),
        )


def fill_email_from_register(person_id: int, email: str) -> bool:
    """The register import fills in a missing email (D54 addendum, owner
    2026-12-07). Called only by ``community.register_import.write`` inside
    its transaction, after its own permission and own-home checks; every
    condition is checked again under the row lock: still no email, no
    login, not merged, and nobody else has the address. Returns whether it
    was written (the import audits the count, ``register.emails_filled``;
    the record's change history keeps the before and after)."""
    with system_access("register import: fill in an email"):
        person = Person.objects.select_for_update().filter(pk=person_id).first()
        if person is None or person.user_id is not None or person.merged_into_id:
            return False
        if (person.email or "").strip():
            return False
        if email_in_use(email, person_id=person.pk):
            return False
        person.email = email.strip().lower()
        person.save(update_fields=["email"])
        # Release review EXP-001: an email choice left from an earlier
        # address never carries over to an address the import fills in.
        _reset_email_choice_on_new_address(person)
    return True


# --- Sysadmin: two board members to grant, one to revoke (D4) ------------------


def _board_notice(kind: str) -> None:
    from community.tasks import notify_board

    transaction.on_commit(lambda: notify_board.defer(kind=kind))


SYSADMIN_RULE = "community.sysadmin_grant"  # approval rules (D181, core.approval_rules)
SEAT_RULE = "community.board_seat"


def _require_fresh(actor, request, rule: str = "") -> None:
    """Granting sysadmin or any role, seat or office (nominations and their
    approval included) needs a fresh passkey or authenticator check
    (D168), asked here so every route asks (the direct approve pages, the
    Decisions waiting page, the person pages). Sysadmin and seat steps
    follow their approval rule (D181)."""
    if actor is SYSTEM:
        return
    from core import approval_rules, fresh_mfa

    if rule and not approval_rules.fresh_on(rule):
        return
    fresh_mfa.require(
        request,
        error=CommunityError,
        seconds=approval_rules.fresh_seconds(rule) if rule else None,
    )


def nominate_sysadmin(*, person: Person, actor, request: HttpRequest | None = None):
    from community.models import SysadminNomination

    _authorize(actor, "role.sysadmin.nominate")
    _require_fresh(actor, request, SYSADMIN_RULE)
    _refuse_real_login(person.pk)
    if person.user_id is not None and person.user_id == getattr(actor, "pk", None):
        raise CommunityError("You cannot nominate yourself.")
    now = timezone.now()
    with transaction.atomic(), system_access("nominate_sysadmin"):
        if RoleAssignment.objects.filter(person=person, role=Role.SYSADMIN).active().exists():
            raise CommunityError("This person is already a sysadmin.")
        open_ = SysadminNomination.objects.filter(person=person, outcome="", expires_at__gt=now)
        if open_.exists():
            raise CommunityError("There is already an open nomination for this person.")
        nomination = SysadminNomination.objects.create(
            person=person,
            nominated_by=actor,
            expires_at=now + datetime.timedelta(days=settings.SYSADMIN_NOMINATION_TTL_DAYS),
        )
        _audit(
            "role.sysadmin_nominated",
            actor=actor,
            request=request,
            target=nomination,
            metadata={"person_id": person.pk},
        )
        _board_notice("sysadmin_nominated")
    return nomination


def approve_sysadmin(nomination, *, actor, request: HttpRequest | None = None):
    from community.models import NominationOutcome, SysadminNomination

    _authorize(actor, "role.sysadmin.approve")
    _refuse_real_login(nomination.person_id)
    with transaction.atomic(), system_access("approve_sysadmin"):
        nomination = SysadminNomination.objects.select_for_update().get(pk=nomination.pk)
        if not nomination.is_open:
            raise CommunityError("This nomination is no longer open.")
        from core import approval_rules

        alone = ""
        if nomination.nominated_by_id == actor.pk:
            # Its approval rule (D181): by default a different board member;
            # alone in initial setup mode (D112) or as the sole board member.
            alone = approval_rules.alone(
                SYSADMIN_RULE, actor, request, started_at=nomination.nominated_at
            )
            if not alone:
                raise CommunityError(
                    approval_rules.refusal(
                        SYSADMIN_RULE, "A different board member must approve your nomination."
                    )
                )
        _refuse_own_proposal(nomination.nominated_by_id)
        if nomination.person.user_id == actor.pk:
            raise CommunityError("You cannot approve your own nomination.")
        _require_fresh(actor, request, SYSADMIN_RULE)
        assignment = _record_role(
            person=nomination.person,
            role=Role.SYSADMIN,
            start_date=today(),
            appointed_by="",
            citation="",
            actor=actor,
            request=request,
        )
        nomination.outcome = NominationOutcome.APPROVED
        nomination.decided_by = actor
        nomination.decided_at = timezone.now()
        nomination.assignment = assignment
        nomination.save(update_fields=["outcome", "decided_by", "decided_at", "assignment"])
        if alone:
            approval_rules.record_alone(
                SYSADMIN_RULE, actor, request, "role.sysadmin_approve", nomination, basis=alone
            )
        _audit(
            "role.sysadmin_approved",
            actor=actor,
            request=request,
            target=nomination,
            metadata={"person_id": nomination.person_id},
        )
        _board_notice("sysadmin_granted")
    return nomination


def decline_sysadmin(nomination, *, actor, request: HttpRequest | None = None):
    """Decline (any board member) or withdraw (the nominator)."""
    from community.models import NominationOutcome, SysadminNomination

    _authorize(actor, "role.sysadmin.nominate")
    # A demo persona never closes a real person's nomination (Aikido #25).
    _refuse_real_login(nomination.person_id)
    with transaction.atomic(), system_access("decline_sysadmin"):
        nomination = SysadminNomination.objects.select_for_update().get(pk=nomination.pk)
        if not nomination.is_open:
            raise CommunityError("This nomination is no longer open.")
        nomination.outcome = NominationOutcome.DECLINED
        nomination.decided_by = actor
        nomination.decided_at = timezone.now()
        nomination.save(update_fields=["outcome", "decided_by", "decided_at"])
        _audit(
            "role.sysadmin_declined",
            actor=actor,
            request=request,
            target=nomination,
            metadata={"person_id": nomination.person_id},
        )
    return nomination


def board_user_ids() -> list[int]:
    """Signed-up users with a current board seat (no names or addresses)."""
    with system_access("board members' user ids"):
        return list(
            BoardSeat.objects.active()
            .filter(person__user__is_active=True)
            .values_list("person__user_id", flat=True)
            .distinct()
        )


def board_emails(since: datetime.datetime | None = None) -> list[str]:
    """The board members' logins; with ``since``, only those already seated then."""
    with system_access("board notification recipients"):
        seats = BoardSeat.objects.active().filter(person__user__is_active=True)
        if since is not None:
            then = BoardSeat.objects.active(timezone.localdate(since))
            seats = seats.filter(
                person_id__in=then.filter(created_at__lte=since).values("person_id")
            )
        return list(seats.values_list("person__user__email", flat=True).distinct())


# --- Community definition -------------------------------------------------------


# Rules whose change needs a fresh passkey or authenticator check (D168).
FRESH_CHECK_RULES = frozenset({"requests.household_staff_see_private"})


def set_rule(
    *,
    key: str,
    value: str,
    citation: str = "",
    notes: str = "",
    actor,
    request: HttpRequest | None = None,
    effective_month=None,
    expected=None,
    _agreed: bool = False,
    _reason: str | None = None,
):
    """Record a rule's value and citation. The monthly {term} amount
    (``dues.monthly_cents``) is also scheduled (D149): from
    ``effective_month`` (the 1st of a month, this month or later; this month
    when not given), read by ``ledger.services.dues_amount_for``."""
    from community.models import GoverningRule
    from community.rules import LOWERED_LIMITS, REGISTRY, citation_problem, validate_value

    _authorize(actor, "community.manage_rules")
    if key not in REGISTRY:
        raise CommunityError("Unknown rule.")
    if key in FRESH_CHECK_RULES:
        # D184 follow-up: who sees a household's private requests is a
        # privacy setting: a fresh passkey or app check (as its approval rule
        # "requests.household_private" says, D181), and the board told.
        _require_fresh(actor, request, "requests.household_private")
    over_limit = ""
    try:
        value = validate_value(key, value)
    except ValueError as exc:
        # A value saved before its limit was lowered stays while its citation changes.
        kept = key in LOWERED_LIMITS and value
        if not (kept and GoverningRule.objects.filter(key=key, value=value).exists()):
            raise CommunityError(str(exc)) from exc
        over_limit = str(exc)
    problem = citation_problem(key, value, citation)
    none_to_load = key == "golive.no_opening_balances" and value.lower() in ("true", "yes", "1")
    if not problem and none_to_load:
        from payments.opening_hold import refuse_none

        problem = refuse_none(actor)
    if problem:
        raise CommunityError(problem)
    with transaction.atomic():
        # The row's lock first (Aikido #34): the guard below judges the value
        # as it stands under the lock, and ``expected`` (the workbook's
        # preview) refuses a change someone made since.
        locked = GoverningRule.objects.select_for_update().filter(key=key).first()
        if none_to_load:  # not while a file is being sent (``opening_import.send``)
            from core.locks import lock

            lock("ledger.opening_import", 1)
            if problem := refuse_none(actor):
                raise CommunityError(problem)
        now = [locked.value, locked.citation] if locked is not None else ["", ""]
        if expected is not None and now != list(expected):
            raise CommunityError("Changed by someone since the preview: upload the workbook again.")
        if over_limit and value != now[0]:  # changed since the look above (#796)
            raise CommunityError(over_limit)
        if not _agreed:
            # Control thresholds and the confirm window (owner 2026-12-02, D168
            # addendum, core.rule_guard): tightening is one board member's at
            # once; loosening goes the way of lowering the security level and
            # returns the waiting proposal instead of the rule.
            from core import rule_guard

            try:
                waiting = rule_guard.check(
                    key=key,
                    value=value,
                    citation=citation,
                    notes=notes,
                    actor=actor,
                    request=request,
                )
            except rule_guard.RuleGuardError as exc:
                raise CommunityError(str(exc)) from exc
            if waiting is not None:
                return waiting
        row, _ = GoverningRule.objects.select_for_update().get_or_create(key=key)
        row.value, row.citation, row.notes = value, citation.strip()[:200], notes.strip()
        row.updated_by = _user(actor)
        row._change_reason = _reason  # kept in the change history
        row.save()
        if key == "dues.monthly_cents":
            # Blank or 0 records "no amount" from that month (posting stops).
            from django.utils import timezone

            from ledger.dues import DuesError
            from ledger.services import dues_schedule_from_rule

            try:
                dues_schedule_from_rule(
                    amount_cents=max(int(value or 0), 0),
                    citation=row.citation,
                    effective_month=effective_month or timezone.localdate().replace(day=1),
                    actor=actor,
                    request=request,
                )
            except DuesError as exc:
                raise CommunityError(str(exc)) from exc
        _audit(
            "community.rule_changed",
            actor=actor,
            request=request,
            target=row,
            metadata={"key": key, "has_citation": bool(row.citation)},
        )
        if (
            key == "golive.first_charge_on"
            and value
            and _auto_post_with_first_charge(citation=row.citation, actor=actor, request=request)
        ):
            # The first charge posts itself, unless the board chose otherwise
            # (D-GOLIVE-FIXES): nobody has to remember a second setting.
            row.auto_post_note = AUTO_POST_ON
        if key == "golive.first_charge_on" and not value and now[0]:
            row.auto_post_note = _auto_post_without_first_charge(actor=actor, request=request)
        if key == "dues.prorate_first_month" and actor is not SYSTEM:
            _board_notice("prorate_changed")  # D175 addendum: the board is told
        if key == "requests.household_staff_see_private" and actor is not SYSTEM:
            _board_notice("household_private_changed")  # D184 follow-up
        if none_to_load and actor is not SYSTEM and now[0] != value:
            from payments.opening_hold import tell_none_recorded

            tell_none_recorded()  # #744
    return row


# Said when the first charge date turned automatic posting on (D-GOLIVE-FIXES).
AUTO_POST_ON = (
    "Automatic monthly posting is on too, so the charge goes onto every home on the 1st "
    "(on the date you saved, if the 1st of that month has already passed). "
    "If you would rather post by hand, change Post the monthly charge automatically."
)
# Said when the date is cleared again before anybody was charged.
AUTO_POST_OFF = (
    "Automatic monthly posting, which came on with that date, is off again, so nobody is "
    "charged. It comes back on when you save a new date."
)
AUTO_POST_STAYS = (
    "Automatic monthly posting is still on, so the charge goes onto every home on the next "
    "1st. To stop it, change Post the monthly charge automatically to No."
)
AUTO_POST_WAITS = (
    "Automatic monthly posting is still on, but nobody is charged until you record a first "
    "charge date again or post a month by hand."
)


# In the change history of automatic posting: the date switched it on, nobody chose it.
WITH_FIRST_CHARGE = "With the first charge date"


def _auto_post_with_first_charge(*, citation: str, actor, request) -> bool:
    """Turn on automatic monthly posting with the first charge date, under the same
    resolution. A yes or no the board has recorded stays. True when it was turned on."""
    from community.models import GoverningRule

    # Under the row's lock, so a "no" saved at the same moment is never replaced.
    row, _new = GoverningRule.objects.select_for_update().get_or_create(key="dues.auto_post")
    if row.value != "":
        return False
    set_rule(
        key="dues.auto_post",
        value="true",
        citation=citation,
        actor=actor,
        request=request,
        _reason=WITH_FIRST_CHARGE,
    )
    return True


def _auto_post_without_first_charge(*, actor, request) -> str:
    """The first charge date was cleared: only the date held the posting back, so the
    yes that came with it goes back to not decided, before any charge. A yes the board
    recorded itself stays (before or since, under the same resolution or another), and
    the words to show say so ("" when automatic posting is off)."""
    from community.models import GoverningRule
    from ledger import go_live
    from ledger.services import charges_began

    row = GoverningRule.objects.select_for_update().filter(key="dues.auto_post").first()
    if row is None or row.value != "true":
        return ""
    last = row.history.first()
    came_with_it = last is not None and last.history_change_reason == WITH_FIRST_CHARGE
    if not came_with_it or charges_began() is not None:
        waits = go_live.posting_waits(timezone.localdate().replace(day=1))
        return AUTO_POST_WAITS if waits else AUTO_POST_STAYS
    set_rule(key="dues.auto_post", value="", actor=actor, request=request)
    return AUTO_POST_OFF


EMAIL_LIMIT_KEYS = ("email.daily_limit", "email.monthly_limit")


def set_email_limits(*, values: dict, actor, request: HttpRequest | None = None) -> None:
    """The email usage counter's limits (0.87.0, comms/usage.py): a board
    member or a sysadmin (``email.usage_limits``, not an elevated action),
    recorded like any rule and audited (community.rule_changed)."""
    from community.models import GoverningRule
    from community.rules import validate_value

    _authorize(actor, "email.usage_limits")
    if set(values) - set(EMAIL_LIMIT_KEYS):
        raise CommunityError("Unknown rule.")
    with transaction.atomic():
        for key, raw in values.items():
            try:
                value = validate_value(key, raw)
            except ValueError as exc:
                raise CommunityError(str(exc)) from exc
            row, _ = GoverningRule.objects.select_for_update().get_or_create(key=key)
            if row.value == value:
                continue
            row.value = value
            row.updated_by = _user(actor)
            row.save()
            _audit(
                "community.rule_changed",
                actor=actor,
                request=request,
                target=row,
                metadata={"key": key, "has_citation": bool(row.citation)},
            )


def update_profile(
    *,
    legal_name: str,
    fiscal_year_start_month: int,
    welcome_message: str | None = None,
    arc_form_return_to: str | None = None,
    arc_form_conditions: str | None = None,
    signin_help_contact: str | None = None,
    time_zone: str | None = None,
    short_name: str | None = None,
    home_town_line: str | None = None,
    actor,
    request: HttpRequest | None = None,
):
    from community import site_time
    from community.models import CommunityProfile

    _authorize(actor, "community.manage_rules")
    if not 1 <= int(fiscal_year_start_month) <= 12:
        raise CommunityError("The fiscal year must start in month 1-12.")
    time_zone = (time_zone or "").strip()
    if time_zone and not site_time.is_valid(time_zone):
        raise CommunityError("Choose a time zone from the list, e.g. America/Chicago.")
    if short_name is not None:
        short_name = " ".join(short_name.split())
        if len(short_name) > 24:
            raise CommunityError("The short name can be at most 24 characters.")
        if any(c in short_name for c in "<>&\"'"):
            raise CommunityError("The short name is plain text: no < > & or quote marks.")
    if home_town_line is not None:
        home_town_line = clean_home_town_line(home_town_line)
    with transaction.atomic():
        profile = CommunityProfile.get()
        old_zone = site_time.name()
        if short_name is not None and short_name != profile.short_name:
            _audit(
                "community.short_name_changed",
                actor=actor,
                request=request,
                target=profile,
                metadata={"from": profile.short_name, "to": short_name},
            )
            profile.short_name = short_name
        if home_town_line is not None and home_town_line != profile.home_town_line:
            # No address text in the audit log (D7); the profile history keeps it.
            _audit(
                "community.home_town_line_changed",
                actor=actor,
                request=request,
                target=profile,
                metadata={"set": bool(home_town_line)},
            )
            profile.home_town_line = home_town_line
        profile.legal_name = legal_name.strip()[:200] or profile.legal_name
        start_month = int(fiscal_year_start_month)
        if start_month != profile.fiscal_year_start_month:
            from ledger.services import refuse_new_fiscal_year_start

            refuse_new_fiscal_year_start(error=CommunityError)
            _audit(
                "community.fiscal_year_start_changed",
                actor=actor,
                request=request,
                target=profile,
                metadata={"from": profile.fiscal_year_start_month, "to": start_month},
            )
        profile.fiscal_year_start_month = start_month
        if welcome_message is not None:
            profile.welcome_message = welcome_message.strip()[:2000]
        if arc_form_return_to is not None:
            profile.arc_form_return_to = " ".join(arc_form_return_to.split())[:300]
        if arc_form_conditions is not None:
            profile.arc_form_conditions = arc_form_conditions.strip()[:3000]
        if signin_help_contact is not None:
            profile.signin_help_contact = " ".join(signin_help_contact.split())[:200]
        if time_zone and time_zone != old_zone:
            profile.time_zone = time_zone
            _audit(
                "community.time_zone_changed",
                actor=actor,
                request=request,
                target=profile,
                metadata={"from": old_zone, "to": time_zone},
            )
        profile.save()
        site_time.reset()
        _audit(
            "community.profile_changed", actor=actor, request=request, target=profile, metadata={}
        )
    return profile


def save_common_area(
    *,
    name: str,
    kind: str,
    notes: str = "",
    active: bool = True,
    area=None,
    actor,
    request: HttpRequest | None = None,
):
    from community.models import CommonArea, CommonAreaKind

    _authorize(actor, "community.manage_rules")
    if kind not in CommonAreaKind.values or not name.strip():
        raise CommunityError("Give the area a name and a type.")
    # As saved, whatever the form put on ``area``: one already put away can be edited.
    saved = CommonArea.objects.filter(pk=area.pk, active=True) if area is not None else None
    if saved is not None and not active and saved.exists():
        _refuse_booked(area)
    with transaction.atomic():
        area = area or CommonArea()
        area.name, area.kind, area.notes, area.active = name.strip()[:120], kind, notes, active
        area.save()
        _audit(
            "community.common_area_saved",
            actor=actor,
            request=request,
            target=area,
            metadata={"kind": kind, "active": active},
        )
    return area


def _refuse_booked(area) -> None:
    """An area with upcoming bookings stays in use until they are canceled."""
    from community.models import OPEN_RESERVATION_STATES, Reservation

    with system_access("common area bookings check"):
        upcoming = Reservation.objects.filter(
            area=area, state__in=OPEN_RESERVATION_STATES, ends_at__gt=timezone.now()
        ).count()
    if upcoming:
        raise CommunityError(
            f"{area.name} has {upcoming} upcoming booking{'s' if upcoming != 1 else ''} "
            "waiting or confirmed. Cancel or decline them on Reservations first; the area "
            "is kept until then."
        )


def set_common_area_in_use(*, area, in_use: bool, actor, request: HttpRequest | None = None):
    """Take a common area out of use (the setup wizard's "Remove") or put it
    back. Areas are never deleted (NeverDeleteMixin): their bookings and
    history stay. Refused while the area has upcoming bookings that are
    waiting or confirmed: those are cancelled first, on Reservations."""
    _authorize(actor, "community.manage_rules")
    if not in_use:
        _refuse_booked(area)
    if area.active == in_use:
        return area
    return save_common_area(
        name=area.name,
        kind=area.kind,
        notes=area.notes,
        active=in_use,
        area=area,
        actor=actor,
        request=request,
    )


# --- Owner's own profile and the directory ----------------------------------------


def update_my_profile(
    *,
    user,
    phone: str | None = None,
    mailing_address: str | None = None,
    electronic_notice_consent: bool | None = None,
    in_directory: bool | None = False,
    directory_show_email: bool = False,
    directory_show_phone: bool = False,
    directory_show_photo: bool | None = None,
    resident_in_directory: bool | None = None,
    weekly_digest: bool | None = None,
    board_email_mode: str | None = None,
    statement_every_month: bool | None = None,
    request: HttpRequest | None = None,
):
    """Anyone with a linked Person edits only their own profile: the
    directory and routine-update choices. ``None`` leaves a field as it is;
    ``in_directory=None`` leaves the whole directory listing as it is (My
    profile's Email updates card, 0.88.0), otherwise the "also show" choices
    not given are off.

    Since D44 My profile sets phones with ``add_contact_method``, the postal
    address with ``set_mailing_address`` and the notices choice with
    ``record_notice_choice`` (the one delivery choice for notices,
    statements and letters, 0.86.0); ``phone``, ``mailing_address`` and
    ``electronic_notice_consent`` remain for older callers."""
    _refuse_read_only(user)
    if phone is not None or mailing_address is not None or electronic_notice_consent is not None:
        _refuse_if_locked(user, "contact details")
    from community.models import ContactProfile
    from community.notices import CONSENT_VERSION

    if board_email_mode is not None and board_email_mode not in ("now", "daily", "weekly"):
        raise CommunityError("Choose immediately, a daily digest or a weekly digest.")
    if board_email_mode is not None and not has_board_work(user):
        raise CommunityError("Board email choices are for board members and staff.")
    if (
        weekly_digest is not None
        or board_email_mode is not None
        or statement_every_month is not None
    ):
        # The weekly digest decides what reaches the owner's inbox: locked
        # after an account recovery too (D87; the delivery choice is locked
        # in record_notice_choice). So is a paper statement every period,
        # which can carry the paper fee (D-PAPERFEE).
        with system_access("email choices before the lock check"):
            current = (
                ContactProfile.objects.filter(person__user=user)
                .values("weekly_digest", "board_email_mode", "statement_every_month")
                .first()
            ) or {"weekly_digest": False, "board_email_mode": "now", "statement_every_month": False}
        if (weekly_digest is not None and weekly_digest != current["weekly_digest"]) or (
            board_email_mode is not None and board_email_mode != current["board_email_mode"]
        ):
            _refuse_if_locked(user, "email choices")
        if (
            statement_every_month is not None
            and statement_every_month != current["statement_every_month"]
        ):
            _refuse_if_locked(user, "statement choices")

    with transaction.atomic(), system_access("update_my_profile"):
        person = Person.objects.filter(user=user).first()
        if person is None:
            raise CommunityError("Your login is not linked to a person yet.")
        profile, _ = ContactProfile.objects.select_for_update().get_or_create(person=person)
        consent_changed = (
            electronic_notice_consent is not None
            and profile.electronic_notice_consent != electronic_notice_consent
        )
        if phone is not None:
            profile.phone = phone.strip()[:40]
        if mailing_address is not None:
            profile.mailing_address = mailing_address.strip()[:1000]
        if consent_changed:
            profile.electronic_notice_consent = electronic_notice_consent
            profile.consent_changed_at = timezone.now()
            profile.notice_consent_version = CONSENT_VERSION
        if in_directory is not None:
            profile.in_directory = in_directory
            profile.directory_show_email = in_directory and directory_show_email
            profile.directory_show_phone = in_directory and directory_show_phone
            # 0.88.0 review (B8): a caller that does not offer the photo
            # choice (None) keeps the person's earlier choice.
            show_photo = (
                profile.directory_show_photo
                if directory_show_photo is None
                else directory_show_photo
            )
            profile.directory_show_photo = in_directory and show_photo
        if resident_in_directory is not None:
            # A resident not on the deed (owner 2026-12-14): shown on their
            # home's card only when they choose it, with what they chose.
            profile.resident_in_directory = resident_in_directory
            profile.directory_show_email = resident_in_directory and directory_show_email
            profile.directory_show_phone = resident_in_directory and directory_show_phone
            show_photo = (
                profile.directory_show_photo
                if directory_show_photo is None
                else directory_show_photo
            )
            profile.directory_show_photo = resident_in_directory and show_photo
        if weekly_digest is not None:
            profile.weekly_digest = weekly_digest
        if board_email_mode is not None:
            profile.board_email_mode = board_email_mode
        if statement_every_month is not None:
            profile.statement_every_month = statement_every_month
        profile.save()
        _audit(
            "profile.updated",
            actor=user,
            request=request,
            target=profile,
            metadata={
                "notice_consent": profile.electronic_notice_consent,
                "consent_changed": consent_changed,
                "in_directory": profile.in_directory,
                "resident_in_directory": profile.resident_in_directory,
                "board_email_mode": profile.board_email_mode,
                "statement_every_month": profile.statement_every_month,
            },
        )
    return profile


def has_board_work(user) -> bool:
    """Board or staff: the people the "Board emails" choice (D133) is for."""
    from core import policy

    return bool(
        policy.roles_for(user).groups
        & {policy.BOARD, policy.MANAGER, policy.AUDITOR, policy.ARC_REVIEWER, policy.SYSADMIN}
    )


def sms_settings(user) -> tuple[str, bool]:
    """(verified mobile number, opted in) of this login's own profile."""
    from community.models import ContactProfile

    with system_access("own sms settings"):
        profile = ContactProfile.objects.filter(person__user=user).first()
    if profile is None or not profile.sms_verified_at:
        return "", False
    return profile.sms_number, profile.sms_opt_in


def set_sms_number(*, user, number: str, urgent: bool = False) -> bool:
    """Save a number the owner just proved (comms.sms checks the code).
    ``urgent``: they asked for urgent texts in the same step. Returns whether
    this turned urgent notices on."""
    _refuse_read_only(user)
    _refuse_if_locked(user, "text alerts")
    from community.models import ContactProfile

    with transaction.atomic(), system_access("set sms number"):
        person = Person.objects.filter(user=user).first()
        if person is None:
            raise CommunityError("Your login is not linked to a person yet.")
        profile, _ = ContactProfile.objects.select_for_update().get_or_create(person=person)
        was_on = profile.sms_opt_in
        if urgent or not (profile.sms_number and profile.sms_verified_at):
            # A first number: the box they checked is for urgent notices alone.
            # A changed number keeps the switches as they were (D-TEXT-CHOICES).
            profile.sms_opt_in = True
        profile.sms_number = number
        profile.sms_verified_at = timezone.now()
        profile.save()
        return profile.sms_opt_in and not was_on


def stop_sms(*, user=None, number: str = "", before=None) -> int:
    """Turn urgent texts off: for one login (their choice), or for every
    profile with ``number`` (the carrier reported a STOP reply), confirmed
    no later than ``before`` when given."""
    from community import checklist
    from community.models import ContactProfile

    with transaction.atomic(), system_access("stop sms"):
        if user is not None:
            profiles = ContactProfile.objects.filter(person__user=user)
        elif number:
            profiles = ContactProfile.objects.filter(sms_number=number)
            if before is not None:
                profiles = profiles.exclude(sms_verified_at__gt=before)
        else:
            return 0
        changed = 0
        for profile in profiles.select_for_update():
            profile.sms_number = ""
            profile.sms_verified_at = None
            profile.sms_opt_in = False
            profile.sms_dues = False
            profile.sms_payments = False
            profile.save()
            changed += 1
            if profile.person.user_id:  # they decided: never asked to review texts again
                checklist.texts_reviewed(profile.person.user)
    return changed


# Each kind of text a person can switch on or off, and its field (D-TEXT-CHOICES).
TEXT_CHOICES = {"urgent": "sms_opt_in", "dues": "sms_dues", "payments": "sms_payments"}
# The words beside the switches (templates/comms/partials/text_choices.html);
# change it when they change, so the audit says which ones a person agreed to.
TEXT_CHOICES_VERSION = "2026-12"


def text_kinds(user) -> tuple[str, ...]:
    """The kinds of text this login may choose: reminders and payment
    messages only for those who can pay (owner 2026-12-24)."""
    from core import policy

    if not policy.can(user, "sms.opt_in"):
        return ()
    if policy.can(user, "sms.payment_texts"):
        return tuple(TEXT_CHOICES)
    return ("urgent",)


def _text_people(kind: str):
    """Who may get this kind of text today, as a filter on ``person_id``: the
    people ``text_kinds`` offers it to. Read again at every send, so texts stop
    when someone's link to the home, or their role, ends, or their login is
    switched off."""
    on = today()
    contacts = AccountContact.objects.active(on).filter(open_account_q(on=on))
    active = Q(person__user__is_active=True)  # never a login that is switched off
    if kind != "urgent":
        contacts = contacts.filter(kind=ContactKind.AUTHORIZED)
    people = Q(person__in=Ownership.objects.active(on).values("person_id")) | Q(
        person__in=contacts.values("person_id")
    )
    if kind == "urgent":
        people |= Q(person__in=BoardSeat.objects.active(on).values("person_id"))
        people |= Q(
            person__in=RoleAssignment.objects.active(on)
            .filter(role=Role.MANAGER)
            .values("person_id")
        )
    return active & people


def text_choices(user) -> dict | None:
    """This login's own switches ({"urgent": bool, ...}), or None while no
    cell number is confirmed. One left on from before for a kind it may not
    get now is off."""
    from community.models import ContactProfile

    with system_access("own text choices"):
        profile = ContactProfile.objects.filter(person__user=user).first()
    if profile is None or not profile.sms_number or not profile.sms_verified_at:
        return None
    offered = text_kinds(user)
    return {kind: kind in offered and getattr(profile, f) for kind, f in TEXT_CHOICES.items()}


def set_text_choices(*, user, choices: dict[str, bool], request=None) -> dict[str, bool]:
    """Save which texts the signed-in person wants. Only for a number they
    already proved; the number stays on file with every switch off. A kind they
    may not choose is always off."""
    from community import checklist
    from community.models import ContactProfile
    from core import policy

    _refuse_read_only(user)
    policy.require(user, "sms.opt_in")
    _refuse_if_locked(user, "text alerts")
    with transaction.atomic(), system_access("set text choices"):
        profile = ContactProfile.objects.select_for_update().filter(person__user=user).first()
        if profile is None or not profile.sms_number or not profile.sms_verified_at:
            raise CommunityError("Confirm your cell number first, then choose your texts.")
        before = {k: getattr(profile, f) for k, f in TEXT_CHOICES.items()}
        offered = text_kinds(user)
        after = {k: k in offered and bool(choices.get(k)) for k in TEXT_CHOICES}
        if after != before:
            for kind, field in TEXT_CHOICES.items():
                setattr(profile, field, after[kind])
            profile.save()
            _audit(
                "sms.choices_changed",
                actor=user,
                request=request,
                target=profile,
                metadata={**after, "version": TEXT_CHOICES_VERSION},
            )
        checklist.texts_reviewed(user)
    return after


def text_numbers(kind: str, user_ids) -> dict[int, str]:
    """{login id: number} of those among ``user_ids`` who switched this kind
    of text on, may still get it, have a proved number and an active login."""
    from community.models import ContactProfile

    with system_access("text recipients"):
        return dict(
            ContactProfile.objects.filter(
                _text_people(kind),
                **{TEXT_CHOICES[kind]: True},
                sms_verified_at__isnull=False,
                person__user_id__in=list(user_ids),
                person__user__is_active=True,
            )
            .exclude(sms_number="")
            .values_list("person__user_id", "sms_number")
        )


def _confirmed_numbers():
    """Profiles with a proved number of people who may still be texted, the number on file
    whatever their switches say (D-SMS-HELPER)."""
    from community.models import ContactProfile

    return ContactProfile.objects.filter(
        _text_people("urgent"), sms_verified_at__isnull=False
    ).exclude(sms_number="")


def logins_at_number(number: str) -> list:
    """The logins that proved ``number``, the latest first."""
    if not number:
        return []
    with system_access("who texted"):
        rows = _confirmed_numbers().filter(sms_number=number).order_by("-sms_verified_at")
        return [p.person.user for p in rows.select_related("person__user")]


def confirmed_number(user_id: int) -> str:
    with system_access("text a reply"):
        rows = _confirmed_numbers().filter(person__user_id=user_id)
        return rows.values_list("sms_number", flat=True).first() or ""


def text_choice_counts() -> dict[str, int]:
    """How many people have each kind of text on and may get it (counts only)."""
    from community.models import ContactProfile

    with system_access("text choice counts"):
        rows = ContactProfile.objects.filter(sms_verified_at__isnull=False).exclude(sms_number="")
        return {
            kind: rows.filter(_text_people(kind), **{field: True}).count()
            for kind, field in TEXT_CHOICES.items()
        }


def sms_recipients() -> list[str]:
    """Verified numbers of those who opted in to urgent texts and may get them."""
    from community.models import ContactProfile

    with system_access("urgent text recipients"):
        numbers = ContactProfile.objects.filter(
            _text_people("urgent"), sms_opt_in=True, sms_verified_at__isnull=False
        ).exclude(sms_number="")
        return sorted(set(numbers.values_list("sms_number", flat=True)))


def gets_urgent_texts(person) -> bool:
    """This person may still be texted urgent notices (their link to a home,
    or their role, has not ended)."""
    from community.models import ContactProfile

    with system_access("urgent text recipient"):
        return ContactProfile.objects.filter(_text_people("urgent"), person=person).exists()


def board_roster_public():
    """Who is on the board now: names, office and term end only (no seat
    type since 0.88.0, owner 2026-12-08)."""
    with system_access("directory: board roster"):
        offices = {
            h.person_id: h.get_office_display()
            for h in OfficeHolding.objects.active().select_related("person")
        }
        return [
            {
                "name": seat.person.display_name,
                "office": offices.get(seat.person_id, ""),
                "term_end": seat.term_end,
            }
            for seat in BoardSeat.objects.active()
            .select_related("person")
            .order_by("person__display_name")
        ]


def directory_entries(viewer=None):
    """Current owners, with only the fields they chose to share. Since 0.108
    (owner 2026-12-14) everyone is listed unless they ticked "Hide my
    details"; a viewer who sees every home (``lot.view_all``: the board,
    the manager, the auditor) still sees a hidden owner's name and address,
    marked hidden, and never a field they did not share."""
    from django.urls import reverse

    from community.models import ContactProfile

    sees_hidden = viewer is not None and can(viewer, "lot.view_all")
    with system_access("directory: shared fields only"):
        ownerships = list(
            Ownership.objects.active().select_related("person", "lot").order_by("lot__number")
        )
        profiles = {
            p.person_id: p
            for p in ContactProfile.objects.filter(person_id__in={o.person_id for o in ownerships})
        }
        entries = []
        for o in ownerships:
            p = profiles.get(o.person_id)
            hidden = p is not None and not p.in_directory
            if hidden and not sees_hidden:
                continue
            entries.append(
                {
                    "name": o.person.display_name,
                    "lot": o.lot.number,
                    "address": o.lot.label,
                    "street_address": o.lot.street_address,
                    "hidden": hidden,
                    "email": o.person.email if p and not hidden and p.directory_show_email else "",
                    "phone": p.phone if p and not hidden and p.directory_show_phone else "",
                    # 0.88.0: the photo only when they ticked "Also show my
                    # photo" (served after community.profile_photo.can_view).
                    "photo_url": reverse("profile_photo", args=[o.person_id])
                    if p and not hidden and p.directory_show_photo and p.photo
                    else "",
                    "initials": _initials(o.person.display_name),
                    "resident": False,
                    "_sort": (o.lot.sort_key, 0),
                }
            )
        # Residents not on the deed (owner 2026-12-14): household members and
        # tenants of a home's current account, only when they chose to show.
        owners_by_lot = {(o.lot_id, o.person_id) for o in ownerships}
        contacts = list(
            AccountContact.objects.active()
            .filter(
                open_account_q(),
                kind__in=(ContactKind.AUTHORIZED, ContactKind.TENANT),
                account__lot_id__in={o.lot_id for o in ownerships},
                person__contact__resident_in_directory=True,
            )
            .select_related("person", "person__contact", "account__lot")
        )
        for c in contacts:
            lot, p = c.account.lot, c.person.contact
            if (lot.pk, c.person_id) in owners_by_lot:
                continue
            entries.append(
                {
                    "name": c.person.display_name,
                    "lot": lot.number,
                    "address": lot.label,
                    "street_address": lot.street_address,
                    "hidden": False,
                    "resident": True,
                    "email": c.person.email if p.directory_show_email else "",
                    "phone": p.phone if p.directory_show_phone else "",
                    "photo_url": reverse("profile_photo", args=[c.person_id])
                    if p.directory_show_photo and p.photo
                    else "",
                    "initials": _initials(c.person.display_name),
                    "_sort": (lot.sort_key, 1),
                }
            )
    entries.sort(key=lambda e: e.pop("_sort"))
    return entries


def directory_houses(entries: list[dict]) -> list[dict]:
    """The directory's entries one card per home (owner 2026-12-14): its
    owners first, then the residents who chose to show."""
    houses: dict = {}
    for e in entries:
        house = houses.setdefault(
            e["lot"], {"lot": e["lot"], "address": e["address"], "owners": [], "residents": []}
        )
        house["residents" if e.get("resident") else "owners"].append(e)
    return list(houses.values())


def _initials(name: str) -> str:
    from community.profile_photo import initials

    return initials(name)


def directory_count() -> int:
    """How many current owners share their details in the owner directory:
    a count only, never names (Our community, owner 2026-12-06: names stay
    on the directory with its opt-in)."""
    from community.models import ContactProfile

    with system_access("directory: how many listed"):
        hidden = ContactProfile.objects.filter(in_directory=False).values("person_id")
        return (
            Ownership.objects.active()
            .exclude(person_id__in=hidden)
            .values("person_id")
            .distinct()
            .count()
        )


# --- Owner-requested account changes (board approval) ---------------------------------


def _added_person_email(email: str, no_login: bool) -> str:
    """The email of someone an owner asks to add: required, because they sign
    in with it, unless the owner ticked "They don't use email" (D41)."""
    email = (email or "").strip()
    if email:
        from django.core.validators import validate_email

        try:
            validate_email(email)
        except ValidationError as exc:
            raise CommunityError("Enter a valid email address.") from exc
    elif not no_login:
        raise CommunityError(
            "Enter their email: they sign in with it. If they don't use email, check"
            ' "They don\'t use email".'
        )
    return email


def _check_deed_date(deed_date) -> None:
    if not isinstance(deed_date, datetime.date):
        raise CommunityError("Enter the date on the recorded deed.")
    if deed_date > today():
        raise CommunityError("The deed date cannot be in the future.")


def _deed_before_account(account: Account, deed_date: datetime.date) -> bool:
    """A co-owner whose deed is dated before the account began would move
    the account's start (and possibly money between accounts): the board
    records that from the home's page instead."""
    return deed_date < account.opened_on


def _remaining_owners(account: Account, ownership: Ownership, on: datetime.date):
    """Owners of ``account`` other than ``ownership`` who hold it on ``on``
    and are still owners."""
    return (
        Ownership.objects.filter(account=account, end_date__isnull=True, start_date__lte=on)
        .exclude(pk=ownership.pk)
        .order_by("start_date", "id")
    )


LAST_OWNER_MESSAGE = (
    "The account must keep at least one owner on the deed. A sale to new owners is"
    " recorded by the board as a transfer."
)


def request_account_change(
    account: Account,
    *,
    action: str,
    kind: str = "",
    name: str = "",
    email: str = "",
    no_login: bool = False,
    contact: AccountContact | None = None,
    ownership_type: str = "",
    deed_date: datetime.date | None = None,
    ownership: Ownership | None = None,
    deed=None,
    reason: str = "",
    legal_name: str = "",
    settlement_date: datetime.date | None = None,
    name_looks_different: bool | None = None,
    actor,
    request=None,
):
    """An owner on the deed asks to add or remove a contact on their account,
    or (with the recorded deed attached) an owner on the deed (D41), or to
    change their own name (``rename_owner``: ``name`` is the new name shown,
    ``legal_name`` the new legal name; owner 2026-12-02; only one's own name
    since 0.88.0, from My profile), or tells the board the home is being sold
    (``transfer``, 0.88.0: ``settlement_date`` the expected closing, ``name``
    the buyers when known; the board records it with Transfer to new owner)."""
    from community.models import (
        ADDED_OWNER_TYPES,
        DEED_FILE_LABEL,
        AccountChangeAction,
        AccountChangeRequest,
    )

    require(actor, "account.request_change")
    _refuse_read_only(actor)
    _refuse_if_locked(actor, "account change request")
    if actor is not SYSTEM and account.lot_id not in roles_for(actor).owned_lot_ids:
        raise PermissionDenied("account_change")
    if not account.is_active:
        raise CommunityError("This account is dormant.")
    fields = {"reason": (reason or "").strip()[:2000]}
    if action in (AccountChangeAction.ADD, AccountChangeAction.ADD_OWNER):
        name = " ".join((name or "").split())[:200]
        if not name:
            raise CommunityError("Enter their name.")
        no_login = bool(no_login)
        fields.update(name=name, email=_added_person_email(email, no_login), no_login=no_login)
        if action == AccountChangeAction.ADD:
            if kind not in ContactKind.values:
                raise CommunityError("Choose what they may do.")
            fields["kind"] = kind
        else:
            if ownership_type not in ADDED_OWNER_TYPES:
                raise CommunityError("Choose how they hold the deed: joint owner, trust or entity.")
            _check_deed_date(deed_date)
            if _deed_before_account(account, deed_date):
                raise CommunityError(
                    "The deed is dated before your account began. Send the board a message"
                    " instead: they record it from the home's page."
                )
            fields.update(ownership_type=ownership_type, deed_date=deed_date)
    elif action == AccountChangeAction.REMOVE:
        if (
            contact is None
            or contact.account_id != account.pk
            or (contact.end_date is not None and contact.end_date <= today())
        ):
            raise CommunityError("Choose someone currently on this account.")
        fields.update(contact=contact, kind=contact.kind)
    elif action == AccountChangeAction.REMOVE_OWNER:
        if (
            ownership is None
            or ownership.account_id != account.pk
            or ownership.end_date is not None
        ):
            raise CommunityError("Choose a current owner on this account.")
        _check_deed_date(deed_date)
        if deed_date < ownership.start_date:
            raise CommunityError("The deed is dated before they became an owner.")
        fields.update(ownership=ownership, deed_date=deed_date)
    elif action == AccountChangeAction.RENAME_OWNER:
        from community import name_changes

        # An owner until the closing day, also once the sale is recorded (#510).
        if ownership is None or ownership.account_id != account.pk or not ownership.is_active():
            raise CommunityError("Choose a current owner on this account.")
        if actor is not SYSTEM and ownership.person_id != roles_for(actor).person_id:
            # Owner 2026-12-08 (0.88.0): each person asks for their own name only.
            raise CommunityError("You can ask to change only your own name.")
        display, legal, why = name_changes.clean(name, legal_name, reason)
        if display == ownership.person.display_name and legal == ownership.person.legal_name:
            raise CommunityError("That is already the name on record.")
        fields.update(
            ownership=ownership,
            name=display,
            legal_name=legal,
            reason=why,
            # Owner 2026-12-08: the board sees "Name looks like a different person".
            name_looks_different=name_changes.looks_like_another_person(
                ownership.person, display, legal
            )
            or bool(name_looks_different),
        )
    elif action == AccountChangeAction.TRANSFER:
        if settlement_date is None:
            raise CommunityError("Enter the expected closing date.")
        if not (
            today() - datetime.timedelta(days=90)
            <= settlement_date
            <= today() + datetime.timedelta(days=730)
        ):
            raise CommunityError(
                "Enter a closing date from 90 days ago to two years ahead. A sale that closed "
                "longer ago: send the board a message with the recorded deed."
            )
        buyers = " ".join((name or "").split())[:200]
        if any(c in buyers for c in "<>"):
            raise CommunityError("A name cannot contain < or >.")
        fields.update(settlement_date=settlement_date, name=buyers)
    else:
        raise CommunityError("Choose add or remove.")
    owner_change = action in (AccountChangeAction.ADD_OWNER, AccountChangeAction.REMOVE_OWNER)
    if owner_change and deed is None:
        raise CommunityError("Attach a copy of the recorded deed.")
    if owner_change:
        from documents.validation import convert_ahead

        convert_ahead(deed)  # before the account is locked
    with transaction.atomic(), system_access("request account change"):
        Account.objects.select_for_update().filter(pk=account.pk).exists()
        pending = AccountChangeRequest.objects.filter(account=account, state="pending")
        if pending.count() >= 10:
            raise CommunityError("There are already several changes waiting for the board.")
        if action == AccountChangeAction.REMOVE_OWNER:
            if not _remaining_owners(account, ownership, deed_date).exists():
                raise CommunityError(LAST_OWNER_MESSAGE)
            if pending.filter(action=action, ownership=ownership).exists():
                raise CommunityError("That change is already waiting for the board.")
        if (
            action == AccountChangeAction.RENAME_OWNER
            and pending.filter(action=action, ownership=ownership).exists()
        ):
            raise CommunityError("A change to your name is already waiting for the board.")
        if action == AccountChangeAction.TRANSFER and pending.filter(action=action).exists():
            raise CommunityError("A sale of this home is already waiting for the board.")
        change = AccountChangeRequest.objects.create(
            account=account, action=action, requested_by=actor, **fields
        )
        if owner_change:
            from documents import attachments
            from documents.services import DocumentError

            try:
                attachments.attach(
                    change,
                    deed,
                    actor=_user(actor),
                    label=DEED_FILE_LABEL,
                    allowed=attachments.IMAGES_AND_PDF,
                    request=request,
                )
            except DocumentError as exc:
                raise CommunityError(str(exc)) from exc
        _audit(
            "account.change_requested",
            actor=actor,
            request=request,
            target=account,
            metadata={
                "action": action,
                "kind": fields.get("kind", ""),
                **({"name_looks_different": True} if fields.get("name_looks_different") else {}),
            },
        )
        _board_notice("account_change_requested")
    return change


def _refuse_own_owner_change(change, actor) -> None:
    """No self-grants (D41): the approver is not the person added to, or
    removed from, the deed."""
    from community.models import AccountChangeAction

    if actor is SYSTEM:
        return
    from core import sole_board

    if sole_board.may_act_alone(actor) and change.action in (
        AccountChangeAction.REMOVE_OWNER,
        AccountChangeAction.RENAME_OWNER,
    ):
        # The sole board member (D177; owner 2026-12-16): removing or
        # renaming themselves on a deed, with a fresh check, recorded as
        # approved alone by the own-matter step (``conflicts.record_own_step``).
        # A request that adds them stays refused (D41, review of PR 179: an
        # owner's request could name the member's email on any home).
        return
    if change.action in (AccountChangeAction.REMOVE_OWNER, AccountChangeAction.RENAME_OWNER):
        mine = _person_of(actor)
        if mine is not None and mine == change.ownership.person_id:
            raise CommunityError("Another board member must decide a change to your own ownership.")
    elif change.action in (AccountChangeAction.ADD_OWNER, AccountChangeAction.ADD):
        # Adding an owner or a contact (Aikido #5: D41 for both): never the
        # approver, by email or by name.
        from accounts.models import normalize_email_address

        addresses = {normalize_email_address(actor.email or "")}
        with system_access("self-grant check"):
            person = Person.objects.filter(user=actor).first()
        names = set()
        if person is not None:
            addresses.add(normalize_email_address(person.email or ""))
            names = {name_key(person.display_name), name_key(person.legal_name or "")}
        if (change.email and normalize_email_address(change.email) in addresses - {""}) or (
            change.name and name_key(change.name) in names - {""}
        ):
            raise CommunityError("Another board member must decide a change that adds you.")


ACCOUNT_CHANGE_RULE = "community.account_change"  # its approval rule (D181)


def own_change_refusal(change, actor, request=None, *, page: bool = False) -> str:
    """Why this board member may not decide this account change (they asked
    for it, or it adds or removes them), or "": shown on the page before any
    button (D64). decide_account_change refuses the same cases itself, with
    ``request`` (its fallbacks need this request's fresh check); a page
    (no ``request``) offers the button when a fallback could apply. ``page``: only
    what a sign-in check can't help, so the sole board member (D177) gets the button
    and is asked for the check on pressing it (D-CHECK-ASKED, #556)."""
    from community.models import AccountChangeAction
    from core import approval_rules, sole_board

    asked_later = page and sole_board.applies(actor)

    if (
        actor is not SYSTEM
        and change.requested_by_id == getattr(actor, "pk", None)
        and approval_rules.needs_second(ACCOUNT_CHANGE_RULE)
        and not (
            approval_rules.fallback(ACCOUNT_CHANGE_RULE, actor, request)
            if request is not None
            else approval_rules.starter_could_finish(ACCOUNT_CHANGE_RULE, actor)
        )
    ):
        # Its approval rule (D181): by default a board member other than the
        # requester. A change to one's own home stays refused (D65, below).
        return "You asked for this change, so another board member must decide it."
    try:
        _refuse_own_owner_change(change, actor)
    except CommunityError as exc:
        removes = (AccountChangeAction.REMOVE_OWNER, AccountChangeAction.RENAME_OWNER)
        if not asked_later or change.action not in removes:
            return str(exc)
    from core import conflicts

    if not asked_later and conflicts.own_matter(actor, change):
        # Own matters (D65): a change to one's own home's account.
        return conflicts.note_for(change, actor)
    return ""


def set_lot_address(
    lot: Lot, street_address: str, *, actor, request: HttpRequest | None = None
) -> Lot:
    """Correct a home's street address (D54 addendum, owner 2026-12-07: the
    register import's "Use the file's"). Board only (``ownership.manage``),
    never one's own home (D65). The earlier address stays in the home's
    change history. Audit: the lot id only."""
    _authorize(actor, "ownership.manage")
    _refuse_own_account(actor, lot, "lot_address", request)
    street_address = " ".join((street_address or "").split())[:200]
    if not street_address:
        raise CommunityError("A street address is required.")
    with transaction.atomic(), system_access("set lot address"):
        lot = Lot.objects.select_for_update().get(pk=lot.pk)
        if lot.street_address == street_address:
            return lot
        lot.street_address = street_address
        lot.save(update_fields=["street_address"])
        _audit(
            "lot.address_changed",
            actor=actor,
            request=request,
            target=lot,
            metadata={"lot_id": lot.pk},
        )
    return lot


def set_ownership_type(
    ownership: Ownership, ownership_type: str, *, actor, request: HttpRequest | None = None
) -> Ownership:
    """Correct how an owner holds the deed (e.g. a sole owner becomes a joint
    owner when a co-owner is added). Kept in the ownership's history."""
    _authorize(actor, "ownership.manage")
    _refuse_own_account(actor, ownership, "ownership_type", request)
    if ownership_type not in OwnershipType.values:
        raise CommunityError("Unknown ownership type.")
    with transaction.atomic(), system_access("set ownership type"):
        ownership = Ownership.objects.select_for_update().get(pk=ownership.pk)
        if ownership.ownership_type == ownership_type:
            return ownership
        ownership.ownership_type = ownership_type
        ownership.save(update_fields=["ownership_type"])
        _audit(
            "ownership.type_changed",
            actor=actor,
            request=request,
            target=ownership,
            metadata={
                "lot_id": ownership.lot_id,
                "person_id": ownership.person_id,
                "ownership_type": ownership_type,
            },
        )
    return ownership


def _person_for_change(change, *, actor, request) -> Person:
    """The person an approved request adds: the one already on record with
    this email and name (a spouse who signs in as a household member, say),
    else a new record. Without this a second record held the ownership and
    their login never became an owner (review 2026-12-25, issue 705). Only
    when exactly one such person exists; the requester is told nothing about
    whose address it is."""
    from community.register_import import same_person_name

    email = (change.email or "").strip()
    if email:
        found = [
            p
            for p in Person.objects.filter(
                Q(email__iexact=email) | Q(user__email__iexact=email), merged_into__isnull=True
            ).distinct()
            if same_person_name(change.name, p.display_name)
            or same_person_name(change.name, p.legal_name)
        ]
        if len(found) == 1:
            return found[0]
    return record_person(display_name=change.name, email=change.email, actor=actor, request=request)


def _signs_in_already(person: Person) -> bool:
    """A person already on record who finished setting up their login needs no
    invitation (one would be refused, and the board told to send it)."""
    from accounts.services import setup_again_refusal

    with system_access("account change: does the person sign in"):
        person = Person.objects.select_related("user").get(pk=person.pk)
    user = person.user
    return user is not None and user.is_active and setup_again_refusal(person) is not None


def needs_sign_in_reset(person: Person) -> bool:
    """They have a login, set up before, with nothing left to sign in with: the
    two-person sign-in reset lets them back in, never an invitation."""
    from accounts.auth import has_second_factor

    if not _signs_in_already(person):
        return False
    with system_access("account change: can the person sign in"):
        user = Person.objects.select_related("user").get(pk=person.pk).user
        return not has_second_factor(user)


def _approve_owner_change(change, account: Account, *, actor, request):
    """Make an approved deed change through the ownership services. Returns
    the person added, if any."""
    from community.models import AccountChangeAction

    if not account.is_active:
        raise CommunityError("This account is dormant.")
    if change.action == AccountChangeAction.ADD_OWNER:
        if _deed_before_account(account, change.deed_date):
            raise CommunityError(
                "The deed is dated before this account began: record this owner from the"
                " home's page (Owners), where an earlier date is handled."
            )
        person = _person_for_change(change, actor=actor, request=request)
        # Someone who becomes an owner is not kept as this home's contact
        # (as a transfer does): their access now comes from the ownership.
        for contact in AccountContact.objects.filter(
            account=account, person=person, end_date__isnull=True
        ):
            end_account_contact(contact, actor=actor, request=request)
        added = record_ownership(
            person=person,
            lot=account.lot,
            start_date=change.deed_date,
            ownership_type=change.ownership_type,
            actor=actor,
            request=request,
        )
        if added.account_id != account.pk:
            raise CommunityError("This owner would not join the current account.")
        for other in Ownership.objects.filter(
            account=account, end_date__isnull=True, ownership_type=OwnershipType.SOLE
        ).exclude(pk=added.pk):
            set_ownership_type(other, OwnershipType.JOINT, actor=actor, request=request)
        return person
    ownership = Ownership.objects.get(pk=change.ownership_id)
    if ownership.end_date is not None:
        raise CommunityError("This ownership has already ended.")
    if not _remaining_owners(account, ownership, change.deed_date).exists():
        raise CommunityError(LAST_OWNER_MESSAGE)
    end_ownership(ownership, end_date=change.deed_date, actor=actor, request=request)
    left = list(Ownership.objects.filter(account=account, end_date__isnull=True))
    if len(left) == 1 and left[0].ownership_type == OwnershipType.JOINT:
        set_ownership_type(left[0], OwnershipType.SOLE, actor=actor, request=request)
    return None


def decide_account_change(change, *, approve: bool, note: str = "", actor, request=None):
    """A board member other than the requester (and, for a deed change, not
    the person added or removed) approves or declines. The change is made
    through the normal services as that board member. An added person with
    an email is then invited to sign in; if the invitation cannot be made,
    the approval stands and ``invitation_sent`` is False (D41)."""
    from community.models import AccountChangeAction, AccountChangeRequest

    require(actor, "account.approve_change")
    from core import approval_rules, conflicts, fresh_resume, sole_board

    asked = "Another board member must decide a change you asked for."
    decided = "This request has already been decided."
    with system_access("decide account change"):
        if not AccountChangeRequest.objects.filter(pk=change.pk, state="pending").exists():
            raise CommunityError(decided)  # before any check that couldn't help (#556)
    # Own matters (D65): a change to the account of the actor's own home, or
    # one they asked for or that removes them, is another board member's.
    refusal = own_change_refusal(change, actor, request)
    if refusal:
        conflicts.audit_refusal(
            actor,
            change,
            area="account_change",
            action="approve" if approve else "decline",
            request=request,
        )
        if change.requested_by_id == getattr(actor, "pk", None) and refusal.startswith("You asked"):
            refusal = asked
        if sole_board.applies(actor) and not own_change_refusal(change, actor, page=True):
            # Only the sign-in check is missing: ask for it, then finish.
            offered = fresh_resume.offer(sole_board.fresh_needed_words(), request=request)
            refusal = refusal if offered in refusal else f"{refusal} {offered}"
        raise CommunityError(refusal)
    # Its approval rule's fallbacks (setup mode D112, the sole board member
    # D177; owner 2026-12-16): the requester decides it alone, recorded.
    alone = ""
    if actor is not SYSTEM and change.requested_by_id == actor.pk:
        alone = approval_rules.finish_alone(
            ACCOUNT_CHANGE_RULE,
            actor,
            request,
            words=asked,
            error=CommunityError,
        )
    person = None
    with transaction.atomic(), system_access("decide account change"):
        hold_home(Account.objects.values_list("lot_id", flat=True).get(pk=change.account_id))
        change = AccountChangeRequest.objects.select_for_update().get(pk=change.pk)
        if change.state != "pending":
            raise CommunityError(decided)
        if alone:
            approval_rules.record_alone(
                ACCOUNT_CHANGE_RULE, actor, request, "account_change.decide", change, basis=alone
            )
        conflicts.record_own_step(
            actor,
            change,
            area="account_change",
            action="approve" if approve else "decline",
            request=request,
        )
        if approve and change.action == AccountChangeAction.TRANSFER:
            # 0.88.0: a sale is recorded with Transfer to new owner (its rules,
            # the buyers' new account, the notices), which closes the request.
            raise CommunityError(TRANSFER_APPROVE_MESSAGE)
        if approve:
            account = Account.objects.select_related("lot").get(pk=change.account_id)
            if change.is_owner_change:
                _refuse_own_owner_change(change, actor)
                person = _approve_owner_change(change, account, actor=actor, request=request)
            elif change.action == AccountChangeAction.RENAME_OWNER:
                from community import name_changes
                from community.models import NameChangeHow

                ownership = Ownership.objects.select_related("person").get(pk=change.ownership_id)
                if not ownership.is_active():
                    raise CommunityError("This ownership has already ended.")
                name_changes.apply(
                    ownership.person,
                    display_name=change.name,
                    legal_name=change.legal_name,
                    reason=change.reason,
                    how=NameChangeHow.REQUEST,
                    actor=actor,
                    change_request=change,
                    request=request,
                )
            elif change.action == AccountChangeAction.ADD:
                _refuse_own_owner_change(change, actor)
                person = _person_for_change(change, actor=actor, request=request)
                add_account_contact(
                    account, person=person, kind=change.kind, actor=actor, request=request
                )
            else:
                contact = AccountContact.objects.get(pk=change.contact_id)
                end_account_contact(contact, actor=actor, request=request)
        AccountChangeRequest.objects.filter(pk=change.pk).update(
            state="approved" if approve else "declined",
            decided_by=None if actor is SYSTEM else actor,
            decided_at=timezone.now(),
            decision_note=(note or "").strip()[:2000],
            person=person,
        )
        _audit(
            "account.change_decided",
            actor=actor,
            request=request,
            target=change.account,
            metadata={"action": change.action, "decision": "approved" if approve else "declined"},
        )
    if approve and person is not None and change.will_invite and not _signs_in_already(person):
        # After the approval is saved: a failed invitation never undoes it.
        from accounts.services import InvitationError, create_invitation

        try:
            create_invitation(person=person, actor=actor, request=request)
        except (InvitationError, PermissionDenied):
            sent = False
        else:
            sent = True
        with system_access("record invitation outcome"):
            AccountChangeRequest.objects.filter(pk=change.pk).update(invitation_sent=sent)
    change.refresh_from_db()
    _tell_change_requester(change)
    return change


TRANSFER_APPROVE_MESSAGE = (
    "Record the sale with Transfer to new owner on the home's page: the request closes when "
    "the transfer is recorded. Decline it if the sale is not going ahead."
)
TRANSFER_RECORDED_NOTE = "The board recorded the transfer to the new owners."


def close_transfer_requests(lot, *, actor, account_id=None, request=None) -> int:
    """Called inside ``transfer_lot``'s transaction: the owners' waiting
    "Sale to a new owner" requests for this home close as approved, by the
    board member who recorded the transfer (0.88.0). ``account_id``: only that account's."""
    from community.models import AccountChangeAction, AccountChangeRequest

    with system_access("close the owners' transfer requests"):
        waiting = AccountChangeRequest.objects.filter(
            account__lot=lot, action=AccountChangeAction.TRANSFER, state="pending"
        )
        if account_id is not None:
            waiting = waiting.filter(account_id=account_id)
        ids = list(waiting.values_list("pk", flat=True))
        if not ids:
            return 0
        AccountChangeRequest.objects.filter(pk__in=ids).update(
            state="approved",
            decided_by=None if actor is SYSTEM else actor,
            decided_at=timezone.now(),
            decision_note=TRANSFER_RECORDED_NOTE,
        )
    for pk in ids:
        _audit(
            "account.change_decided",
            actor=actor,
            request=request,
            target=lot,
            metadata={
                "action": AccountChangeAction.TRANSFER,
                "decision": "approved",
                "change_id": pk,
                "how": "transfer_recorded",
            },
        )
    return len(ids)


HOME_SOLD_NOTE = "The home changed hands, so the account this was asked for is closed."


def close_sold_account_requests() -> int:
    """Daily: the same for a sale dated ahead or entered step by step, once the sellers'
    account has closed and somebody else has the home (SIR-001). Returns how many."""
    from community.models import AccountChangeRequest

    with system_access("account requests of sold homes"):
        accounts = list(
            Account.objects.filter(
                pk__in=AccountChangeRequest.objects.filter(state="pending").values("account_id"),
                closed_on__lte=today(),
            ).select_related("lot")
        )
        sold = [
            a
            for a in accounts
            if Ownership.objects.filter(lot_id=a.lot_id)
            .active(today())
            .exclude(account_id=a.pk)
            .exists()
        ]
    count = 0
    for account in sold:
        with transaction.atomic():
            hold_home(account.lot_id)
            # Their own "Sale to a new owner" was done, not declined.
            count += close_transfer_requests(account.lot, actor=SYSTEM, account_id=account.pk)
            count += _close_sellers_requests(account.pk, actor=SYSTEM)
    return count


def hold_home(lot_id: int) -> None:
    """The home's row, taken before a request about its account: a sale takes them in that
    order, so two board members never wait for each other (SIR-505)."""
    with system_access("one change of a home's owners at a time"):
        Lot.objects.select_for_update(of=("self",)).filter(pk=lot_id).first()


def _close_sellers_requests(account_id: int, *, actor, request=None) -> int:
    """Called inside ``transfer_lot``'s transaction, for a sale: the sellers' waiting requests
    to add, remove or rename someone close as declined. Their account is closed, so the board
    could only have declined each by hand (#706)."""
    from community.models import AccountChangeRequest

    with system_access("close the sellers' account requests"):
        waiting = list(
            AccountChangeRequest.objects.select_for_update()
            .filter(account_id=account_id, state="pending")
            .order_by("pk")
        )
    for change in waiting:
        with system_access("close the sellers' account requests"):
            AccountChangeRequest.objects.filter(pk=change.pk).update(
                state="declined",
                decided_by=None if actor is SYSTEM else actor,
                decided_at=timezone.now(),
                decision_note=HOME_SOLD_NOTE,
            )
        change.refresh_from_db()
        _audit(
            "account.change_decided",
            actor=actor,
            request=request,
            target=change.account,
            metadata={
                "action": change.action,
                "decision": "declined",
                "change_id": change.pk,
                "how": "transfer_recorded",
            },
        )
        transaction.on_commit(lambda change=change: _tell_change_requester(change))
    return len(waiting)


def _tell_change_requester(change) -> None:
    """0.88.0 (owner 2026-12-08, end-to-end hand-offs): the owner who asked
    learns the board's decision by email (it showed only on My home), with
    the board's note; sent after the decision commits."""
    from django.urls import reverse

    from accounts.models import User
    from comms.notify import send_now
    from core.site_name import short_name

    with system_access("account change: who asked"):
        asker = User.objects.filter(pk=change.requested_by_id, is_active=True).first()
        home = Lot.objects.get(pk=Account.objects.get(pk=change.account_id).lot_id).label
    if asker is None or not asker.email:
        return
    outcome = "approved" if change.state == "approved" else "declined"
    what = change.get_action_display().lower()
    lines = [f"The board {outcome} your request ({what}) for {home}."]
    if change.decision_note:
        lines.append(f"The board's note: {change.decision_note}")
    lines.append(f"My home:\n{settings.PORTAL_BASE_URL}{reverse('my_lot')}")
    send_now(
        [asker.email],
        subject=f"[{short_name()}] Your account change was {outcome}"[:200],
        body="\n\n".join([*lines, f"-- \n{settings.SITE_NAME}"]),
    )


def withdraw_account_change(change, *, actor, request=None):
    from community.models import AccountChangeRequest

    if actor is not SYSTEM and change.requested_by_id != actor.pk:
        raise PermissionDenied("account_change")
    with system_access("withdraw account change"):
        updated = AccountChangeRequest.objects.filter(pk=change.pk, state="pending").update(
            state="withdrawn"
        )
    if not updated:
        raise CommunityError("Only a waiting request can be withdrawn.")
    _audit(
        "account.change_withdrawn",
        actor=actor,
        request=request,
        target=change.account,
        metadata={"action": change.action},
    )


# --- Board roster ------------------------------------------------------------------------


def roster_rows(*, actor, include_dormant: bool = False) -> list[dict]:
    """One row per account: number, lot, address, owners, other people,
    contact details on record, balance. Dormant (previous) accounts only when
    asked. For the board, manager and auditor."""
    require(actor, "roster.view")
    from community.models import ContactProfile
    from ledger.services import account_balances

    # Read as the actor (roster.view holders read every home, lot.view_all):
    # a role that loses lot.view_all reads its own rows only, never more.
    accounts = (
        Account.objects.for_user(actor).select_related("lot").order_by("lot__number", "-opened_on")
    )
    if not include_dormant:
        accounts = accounts.active()
    accounts = accounts.filter(opened_on__lte=today())  # no buyer's before a planned sale's day
    accounts = sorted(accounts, key=lambda a: a.lot.sort_key)  # address order (D40)
    ownerships = list(
        Ownership.objects.for_user(actor)
        .filter(account__in=accounts)
        .select_related("person", "account")
    )
    contacts = list(
        AccountContact.objects.for_user(actor).filter(account__in=accounts).select_related("person")
    )
    phones = dict(ContactProfile.objects.for_user(actor).values_list("person_id", "phone"))
    owed = account_balances()
    by_account: dict[int, dict] = {a.pk: {"owners": [], "contacts": []} for a in accounts}
    # On an open account, who is on it today: a planned sale ends its people on that day,
    # not before (stand-in SIR-4002).
    for o in ownerships:
        if o.account_id in by_account and (o.is_active() if o.account.is_active else True):
            by_account[o.account_id]["owners"].append(o.person)
    for c in contacts:
        if c.is_active():
            by_account[c.account_id]["contacts"].append(c)
    rows = []
    for a in accounts:
        owners = by_account[a.pk]["owners"]
        rows.append(
            {
                "account": a,
                "lot": a.lot,
                "owners": owners,
                "contacts": by_account[a.pk]["contacts"],
                "emails": [p.email for p in owners if p.email],
                "phones": [phones[p.pk] for p in owners if phones.get(p.pk)],
                "balance_cents": owed.get(a.pk, 0) if a.is_active else None,
            }
        )
    return rows


# --- Board seats with a second approval (decision D21) ------------------------------------


def seat_needs_second_approval(actor, *, elected: bool = False) -> bool:
    """On in production. Exempt: trusted internal code, and the one-time
    start-up, before a second board seat has ever been recorded (nobody to
    approve). Seats that later end, by resignation or by another board
    member ending them, never reopen it (D66): once the board has had two
    seats, a new seat always needs a second board member. The one other
    exemption is an owners' election certified while fewer than two seats
    are active: the owners' vote is the second approval."""
    if actor is SYSTEM or not settings.BOARD_SEAT_SECOND_APPROVAL:
        return False
    with system_access("count board seats"):
        if BoardSeat.objects.count() < 2:
            return False
        if elected and BoardSeat.objects.active().count() < 2:
            return False
    return True


def propose_board_seat(
    *,
    person: Person,
    seat_type: str = SeatType.OWNER_ELECTED,
    term_start: datetime.date,
    term_end: datetime.date | None = None,
    citation: str = "",
    actor,
    request: HttpRequest | None = None,
    elected: bool = False,
):
    """Record the seat now if no second approval is needed, otherwise create a
    nomination for another board member. Returns ("recorded", seat) or
    ("proposed", nomination). ``elected``: from a certified owners' election
    (``governance.elections``)."""
    from community.models import BoardSeatNomination

    _authorize(actor, "seat.manage")
    if not elected:  # an owners' election is its own authority
        _require_fresh(actor, request, SEAT_RULE)
    own = elected and actor is not SYSTEM and person.user_id == _user(actor).pk
    if not own and not seat_needs_second_approval(actor, elected=elected):
        return "recorded", record_board_seat(
            _elected=elected,
            person=person,
            seat_type=seat_type,
            term_start=term_start,
            term_end=term_end,
            citation=citation,
            actor=actor,
            request=request,
        )
    if seat_type not in SeatType.values:
        raise CommunityError("Unknown seat type.")
    if term_end is not None and term_end < term_start:
        raise CommunityError("A term cannot end before it starts.")
    if not elected:  # an elected certifier's own seat: another member approves it below
        _refuse_self_grant(actor, person, "a board seat")
    elif actor is not SYSTEM:
        _refuse_real_login(person.pk)
    with transaction.atomic(), system_access("propose board seat"):
        if BoardSeatNomination.objects.filter(person=person, outcome="").exists():
            raise CommunityError("There is already a proposed seat for this person.")
        nomination = BoardSeatNomination.objects.create(
            person=person,
            seat_type=seat_type,
            term_start=term_start,
            term_end=term_end,
            citation=citation.strip()[:200],
            nominated_by=_user(actor),
        )
        _audit(
            "seat.proposed",
            actor=actor,
            request=request,
            target=nomination,
            metadata={"person_id": person.pk, "seat_type": seat_type},
        )
        _board_notice("board_seat_proposed")
    return "proposed", nomination


def decide_seat_nomination(nomination, *, approve: bool, actor, request=None):
    """A board member other than the proposer (and not the nominee) approves,
    which records the seat as them, or declines. The proposer may withdraw."""
    from community.models import BoardSeatNomination

    _authorize(actor, "seat.manage")
    _refuse_real_login(nomination.person_id)
    with transaction.atomic(), system_access("decide seat nomination"):
        nomination = BoardSeatNomination.objects.select_for_update().get(pk=nomination.pk)
        if nomination.outcome:
            raise CommunityError("This proposal has already been decided.")
        if approve:
            if nomination.nominated_by_id == _user(actor).pk:
                # Its approval rule (D181): by default a different board
                # member; alone in initial setup mode (D112) or as the sole
                # board member.
                from core import approval_rules

                alone = approval_rules.alone(
                    SEAT_RULE, actor, request, started_at=nomination.nominated_at
                )
                if not alone:
                    raise CommunityError(
                        approval_rules.refusal(
                            SEAT_RULE, "A different board member must approve your proposal."
                        )
                    )
                approval_rules.record_alone(
                    SEAT_RULE, actor, request, "seat.approve", nomination, basis=alone
                )
            _refuse_own_proposal(nomination.nominated_by_id)
            _require_fresh(actor, request, SEAT_RULE)
            seat = record_board_seat(
                person=nomination.person,
                seat_type=nomination.seat_type,
                term_start=nomination.term_start,
                term_end=nomination.term_end,
                citation=nomination.citation,
                actor=actor,
                request=request,
                _second_approval=True,
            )
        else:
            seat = None
        BoardSeatNomination.objects.filter(pk=nomination.pk).update(
            outcome="approved" if approve else "declined",
            decided_by=_user(actor),
            decided_at=timezone.now(),
            seat=seat,
        )
        _audit(
            "seat.proposal_decided",
            actor=actor,
            request=request,
            target=nomination,
            metadata={
                "person_id": nomination.person_id,
                "decision": "approved" if approve else "declined",
            },
        )
    nomination.refresh_from_db()
    return nomination


def _working_notice_emails(person: Person, address: str, blocked) -> list[str]:
    """Where official notices go for someone who chose email (``address``:
    ``email_on_file``): that address and the extra ones they gave, without
    any known not to accept mail (``comms.bounces.Blocked``). None left: the
    notice goes on paper."""
    if not address:
        return []
    return [
        e for e in dict.fromkeys([address, *notice_emails(person)]) if not blocked(person.pk, e)
    ]


def owner_notice_recipients() -> tuple[list[str], list[Person]]:
    """Official notices: (emails of current owners who consented to electronic
    notice, plus their consented extra addresses; owners who need paper)."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("notice recipients"):
        owners = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().values("person_id")
            ).select_related("user")
        )
        consent = set(
            ContactProfile.objects.filter(electronic_notice_consent=True).values_list(
                "person_id", flat=True
            )
        )
    emails, paper = [], []
    blocked = Blocked()
    for person in owners:
        address = email_on_file(person)  # BUG-004: a switched-off login gets paper
        to = _working_notice_emails(person, address, blocked) if person.pk in consent else []
        if to:
            emails.extend(to)
        else:
            paper.append(person)
    return sorted(set(emails)), paper


@dataclass(frozen=True)
class LetterWay:
    """How one owner gets a letter written to them (D-LETTER-WAYS)."""

    name: str
    address: str  # their postal address, as letter lines
    emails: list[str]  # where it is emailed; empty: it goes by mail
    why: str  # their choice in words, or why mail


def letter_owners() -> list[tuple[int, int, str, str]]:
    """(person id, home id, name, street) of every owner on a deed today, by
    name. Internal: the caller checks ``letters.write``."""
    with system_access("board letter: the owners it can be to"):
        rows = {
            (own.person_id, own.lot_id): (own.person.display_name, own.lot.label)
            for own in Ownership.objects.active().select_related("person", "lot")
        }
    out = [(person_id, lot_id, *words) for (person_id, lot_id), words in rows.items()]
    return sorted(out, key=lambda r: (r[2].casefold(), r[3]))


def kept_person_id(person_id: int) -> int:
    """The record kept when ``person_id`` was merged into another (D-MERGE), else itself."""
    with system_access("the record kept after a merge"):
        kept = Person.objects.filter(pk=person_id).values_list("merged_into_id", flat=True).first()
    return kept or person_id


def letter_way(person_id: int, lot_id: int) -> LetterWay | None:
    """The way an owner chose, by the rule of ``owner_notice_plan``: email with
    their consent and an address that accepts mail, else paper. None when they
    are not on the home's deed today. Internal: the caller checks its action."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("board letter: the owner's own choice"):
        own = (
            Ownership.objects.active()
            .filter(person_id=kept_person_id(person_id), lot_id=lot_id)
            .select_related("person__user", "lot")
            .first()
        )
        if own is None:
            return None
        person = own.person
        profile = ContactProfile.objects.filter(person=person).first()
    name = person.display_name
    address = email_on_file(person)  # BUG-004: a switched-off login gets paper
    emails: list[str] = []
    if delivery_choice(profile) == EMAIL:
        emails = _working_notice_emails(person, address, Blocked())
        if emails:
            why = f"{name} chose email."
        elif address:
            why = f"{name} chose email, but their address does not accept mail."
        elif person.user_id and not person.user.is_active:
            why = f"{name} chose email, but their login is switched off."
        else:
            why = f"{name} chose email, but has no email address on file."
    elif delivery_choice(profile) == POST:
        why = f"{name} chose mail."
    else:
        why = f"{name} has not chosen email, so letters go by mail."
    return LetterWay(name, postal_address(person, own.lot)[0], emails, why)


def owner_notice_plan() -> list[dict]:
    """Official notices, person by person (owner 2026-12-07, one delivery
    rule for every owner communication): each current owner on the deed,
    their homes, and how they get notices: ``"email"`` with their addresses
    when they agreed to electronic notice and have one (reason
    ``"consent"``), otherwise ``"paper"`` (reason ``"no_consent"``, or when
    they agreed ``"no_email"`` with no address and ``"bounced"`` when none of
    theirs accepts mail). The same rule as ``owner_notice_recipients``."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("notice recipients"):
        owners = list(
            Person.objects.filter(
                pk__in=Ownership.objects.active().values("person_id")
            ).select_related("user")
        )
        consent = set(
            ContactProfile.objects.filter(electronic_notice_consent=True).values_list(
                "person_id", flat=True
            )
        )
        lots: dict[int, set[int]] = {}
        for person_id, lot_id in Ownership.objects.active().values_list("person_id", "lot_id"):
            lots.setdefault(person_id, set()).add(lot_id)
    out = []
    blocked = Blocked()
    for person in sorted(owners, key=lambda p: p.pk):
        address = email_on_file(person)  # BUG-004: a switched-off login gets paper
        agreed = person.pk in consent
        emails = _working_notice_emails(person, address, blocked) if agreed else []
        if emails:
            channel, reason = "email", "consent"
        elif agreed:
            channel, reason = "paper", "bounced" if address else "no_email"
        else:
            channel, reason = "paper", "no_consent"
        out.append(
            {
                "person_id": person.pk,
                "lot_ids": sorted(lots.get(person.pk, ())),
                "emails": emails,
                "channel": channel,
                "reason": reason,
            }
        )
    return out


def notice_addresses(person_id: int) -> list[str]:
    """A current owner's addresses for official notices now, if they agreed
    to electronic notice (else [])."""
    for row in owner_notice_plan():
        if row["person_id"] == person_id:
            return row["emails"]
    return []


def _address_key(address: str) -> tuple[str, ...]:
    """Two postal addresses are the same letter when they match line by line
    ignoring case, spacing and punctuation at the ends."""
    return tuple(
        " ".join(line.split()).strip(" ,.").casefold()
        for line in address.splitlines()
        if line.strip()
    )


def _names(names: list[str]) -> str:
    if len(names) <= 2:
        return " & ".join(names)
    return ", ".join(names[:-1]) + " & " + names[-1]


def paper_mail_groups(*, everyone: bool = False, lot_id: int | None = None) -> list[dict]:
    """Who gets a paper letter (D55): one letter per home and postal address.

    Current owners on the deed only (tenants, contacts and former owners
    never). Unless ``everyone``, an owner who agreed to official notices by
    email and has an email address that accepts mail is left out, exactly as the notice emails
    decide (governance.services.send_notice, owner_notice_recipients);
    everyone else, including owners who withdrew their consent or never
    answered, gets paper. Owners of one home who share a postal address are
    named on one letter; a different address gets its own letter.
    ``lot_id`` limits it to one home. Internal: the caller checks
    ``mail.print``. Returns dicts with lot, people (ids), names, address."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("paper mail recipients"):
        ownerships = Ownership.objects.active().select_related("person", "person__user", "lot")
        if lot_id is not None:
            ownerships = ownerships.filter(lot_id=lot_id)
        ownerships = list(ownerships.order_by("lot_id", "start_date", "pk"))
        consent = set(
            ContactProfile.objects.filter(electronic_notice_consent=True).values_list(
                "person_id", flat=True
            )
        )
        # Each letter's address read for everyone at once (0.88.0): no query
        # per person (postal_address's ``profile``, ``old`` and ``left``).
        people = {o.person_id for o in ownerships}
        profiles = {p.person_id: p for p in ContactProfile.objects.filter(person_id__in=people)}
        olds: dict[int, str] = {}
        for pid, value in (
            ContactMethod.objects.filter(person_id__in=people, kind=ContactMethodKind.ADDRESS)
            .order_by("id")
            .values_list("person_id", "value")
        ):
            olds.setdefault(pid, value)
    groups: dict[tuple, dict] = {}
    seen: set[tuple[int, int]] = set()
    blocked = None if everyone else Blocked()
    for own in ownerships:
        person, lot = own.person, own.lot
        if (lot.pk, person.pk) in seen:
            continue
        seen.add((lot.pk, person.pk))
        email = email_on_file(person)  # BUG-004: a switched-off login gets paper
        if (
            blocked is not None
            and person.pk in consent
            and email
            and (
                not blocked(person.pk, email)  # their extra addresses are read only if needed
                or _working_notice_emails(person, email, blocked)
            )
        ):
            continue
        address, _source = postal_address(
            person, lot, profile=profiles.get(person.pk), old=olds.get(person.pk, ""), left=False
        )
        key = (lot.pk, _address_key(address))
        group = groups.setdefault(
            key, {"lot": lot, "people": [], "names": [], "address": address.strip()}
        )
        group["people"].append(person.pk)
        group["names"].append(person.display_name)
    out = list(groups.values())
    out.sort(key=lambda g: (g["lot"].sort_key, g["names"]))
    for g in out:
        g["owner_names"] = _names(g["names"])
    return out


def _on_deed_at(rows, at: datetime.datetime) -> set[tuple[int, int]]:
    """(person, lot) of ``rows`` on the deed at ``at``, from what was recorded
    by then: a sale entered later, whatever its date, changes nothing."""
    day = timezone.localdate(at)
    was = {(r.person_id, r.lot_id, r.pk): r for r in rows}
    for r in Ownership.history.filter(
        id__in=[pk for _p, _l, pk in was], history_date__lte=at
    ).order_by("history_date", "history_id"):
        was[(r.person_id, r.lot_id, r.id)] = r
    return {
        (person_id, lot_id)
        for (person_id, lot_id, _pk), r in was.items()
        if r.start_date <= day and (r.end_date is None or r.end_date > day)
    }


def paper_mail_letters(groups: list[dict], *, at: datetime.datetime | None = None) -> list[dict]:
    """The letters of a saved mailing, from its ``[{"lot", "people"}]``:
    names and the postal address as they are now (the first person's
    address), plus the home and its current account number. Someone who has
    left the deed since is left out while another of them is still on it
    (``at``: as the records stood then, for letters already mailed). One still to
    be mailed has no address when it would go to a home all its people left
    (``left_home``, D-RIGHT-HOME). Internal.
    0.89.0: each letter's address inputs (``postal_address``'s ``profile``,
    ``old`` and ``left``) are read for every letter at once, so the Paper
    mail page of a mailing costs no query per home."""
    from community.models import Account, ContactProfile
    from community.right_home import left_home_at

    lot_ids = {int(g["lot"]) for g in groups}
    person_ids = {int(p) for g in groups for p in g["people"]}
    with system_access("paper mail letters"):
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=lot_ids)}
        people = {p.pk: p for p in Person.objects.filter(pk__in=person_ids)}
        numbers = dict(
            Account.objects.active().filter(lot_id__in=lot_ids).values_list("lot_id", "number")
        )
        # A statement batch saves the account open when it was prepared
        # (Aikido #53): its number, not today's, goes on that letter.
        saved = {int(g["account"]) for g in groups if g.get("account")}
        saved_numbers = (
            dict(Account.objects.filter(pk__in=saved).values_list("pk", "number")) if saved else {}
        )
        profiles = {p.person_id: p for p in ContactProfile.objects.filter(person_id__in=person_ids)}
        olds: dict[int, str] = {}
        for pid, value in (
            ContactMethod.objects.filter(person_id__in=person_ids, kind=ContactMethodKind.ADDRESS)
            .order_by("id")
            .values_list("person_id", "value")
        ):
            olds.setdefault(pid, value)
        rows = Ownership.objects.filter(person_id__in=person_ids)
        streets = {
            (person_id, lot_id): street
            for person_id, lot_id, street in rows.values_list(
                "person_id", "lot_id", "lot__street_address"
            )
        }
        on_deed = set(streets)
        on_deed_now = set(rows.active().values_list("person_id", "lot_id"))
        on_deed_then = _on_deed_at(rows, at) if at else on_deed_now
    out = []
    for index, g in enumerate(groups):
        lot = lots.get(int(g["lot"]))
        members = [people[int(p)] for p in g["people"] if int(p) in people]
        if lot is None or not members:
            continue
        if g.get("address"):
            address = str(g["address"])  # a forwarding address kept with the letter
        else:
            if any((p.pk, lot.pk) in on_deed_then for p in members):
                members = [
                    p
                    for p in members
                    if (p.pk, lot.pk) in on_deed_then or (p.pk, lot.pk) not in on_deed
                ]
            first = members[0]
            pair = (first.pk, lot.pk)
            address, _source = postal_address(
                first,
                lot,
                profile=profiles.get(first.pk),
                old=olds.get(first.pk, ""),
                left=pair in on_deed and pair not in on_deed_now,
                past=at is not None,
            )
        left_home = ""
        if at is None:  # still to be mailed: never to a home they sold (D-RIGHT-HOME)
            left_home = left_home_at(
                address,
                [p.pk for p in members],
                rows=[(*pair, street, pair in on_deed_now) for pair, street in streets.items()],
            )
            address = "" if left_home else address
        names = [p.display_name for p in members]
        out.append(
            {
                "index": index,
                "lot": lot,
                "left_home": left_home,
                "names": names,
                "owner_names": _names(names),
                "address": address.strip(),
                "kept": bool(g.get("address")),
                "account": int(g["account"]) if g.get("account") else None,
                "account_number": str(
                    (saved_numbers.get(int(g["account"])) if g.get("account") else None)
                    or numbers.get(lot.pk)
                    or ""
                ),
            }
        )
    return out


def mailing_enclosure(spec: dict, *, pay_code: bool = False, **alone):
    """(paragraphs, margin) of a document printed after each letter of a
    Paper mail mailing (``comms.papermail.ENCLOSURE``), from its ids, or
    None. Internal: Paper mail checks ``mail.print`` first. Kinds: the
    previous owners' settlement statement (Transfer to new owner, owner
    2026-12-02). ``alone`` (``to``, ``side``, ``paper_fee``, ``certified``): a statement that is
    the letter itself, addressed (``comms.papermail.statement_alone``).
    ``pay_code``: the copy that is mailed, so one home's statement carries its
    own pay code; never a former owner's (D-PAY-CODE)."""
    if not isinstance(spec, dict):
        return None
    if spec.get("kind") == "transfer_settlement":
        from community import transfer_flow

        return transfer_flow.enclosure_paragraphs(spec)
    if spec.get("kind") == "former_owner_statement":
        from ledger import former_owners

        return former_owners.enclosure_paragraphs(spec, **alone)
    if spec.get("kind") == "home_statement":
        # One home's statement sent from its account page (owner 2026-12-02).
        from ledger import statement_send

        return statement_send.enclosure_paragraphs(spec, pay_code=pay_code, **alone)
    return None


EMAIL, POST = "email", "post"


def delivery_choice(profile) -> str:
    """The person's one delivery choice (0.86.0, owner 2026-12-08: "One
    setting for communications, if they select email, they get email for
    everything"): ``"email"`` when they agreed to electronic delivery,
    ``"post"`` when they answered and chose mail, ``""`` when they never
    answered. It covers official notices, statements and every other owner
    communication alike; the statement_emails and statement_paper choices
    were folded into it (community migration 0046). Kept on
    ``ContactProfile.electronic_notice_consent`` with ``consent_changed_at``,
    so the email-consent rules of D44 are unchanged: nothing legally
    required goes by email without that consent."""
    if profile is None:
        return ""
    if profile.electronic_notice_consent:
        return EMAIL
    return POST if profile.consent_changed_at else ""


def statement_by_post(person, profile, blocked=None) -> bool:
    """Whether an owner on the deed gets the periodic statement on paper:
    exactly when they get no statement email (``statement_by_email``). One
    channel per person, never both (0.86.0)."""
    return not statement_by_email(person, profile, blocked)


def email_on_file(person) -> str:
    """Where email for ``person`` goes, login or not (D-NOLOGIN, owner
    2026-12-17: "owners need to exist in the portal, whether they choose to
    create a login is their choice"): their sign-in email while they have a
    login (none while it is switched off), else, with no login, the email on
    record for them (the person page's "Email on record", the register
    import). "" when there is none.
    The caller loads ``person.user`` (select_related) where it loops."""
    user = person.user if person.user_id else None
    if user is not None:
        # A login switched off (suspended or removed) gets nothing by email,
        # as before: that is a security step, not a delivery choice.
        return (user.email or "").strip().lower() if user.is_active else ""
    return (person.email or "").strip().lower()


def statement_by_email(person, profile, blocked=None) -> bool:
    """Whether someone gets the periodic statement email: the delivery
    choice email (D44 consent) and an email on file (``email_on_file``),
    login or not (D-NOLOGIN, owner 2026-12-17: send as little as possible by
    post; a login is the owner's choice). Owner 2026-12-08 (0.88.0): "If the
    HO hasn't opted into email, then we should mail everything, including
    statements": an owner who chose mail or never answered gets the
    statement on paper; 0.86.0's "keep emailing until the association mails
    statements" and D42's "email until they answer" are gone. While that
    email does not accept mail (``comms.bounces.Blocked``, passed as
    ``blocked`` where the caller loops) it comes on paper (D-REACH)."""
    from comms.bounces import Blocked

    email = email_on_file(person)
    if delivery_choice(profile) != EMAIL or not email:
        return False
    return not (Blocked() if blocked is None else blocked)(person.pk, email)


def statement_emailed_lots(lot_ids) -> set[int]:
    """Of ``lot_ids``, the homes where at least one current owner on the deed
    gets the statement email (the rule "one owner by email is enough",
    owner 2026-12-07). Internal: the caller checks ``mail.print``."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("paper statement recipients"):
        ownerships = list(
            Ownership.objects.active()
            .filter(lot_id__in=list(lot_ids))
            .select_related("person", "person__user")
        )
        profiles = {
            p.person_id: p
            for p in ContactProfile.objects.filter(person_id__in={o.person_id for o in ownerships})
        }
    blocked = Blocked()
    return {
        own.lot_id
        for own in ownerships
        if statement_by_email(own.person, profiles.get(own.person_id), blocked)
    }


def paper_statement_lots() -> tuple[set[int], set[int], set[int]]:
    """(homes where a current owner on the deed gets a paper statement,
    homes where one gets the statement email, paper homes where one asked
    for a statement every period), in two queries: My items
    asks on every board page, and since 0.88.0 every owner without the email
    choice gets paper, so building each letter's address there grew with the
    community. Internal: the caller checks ``mail.print``."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("paper statement recipients"):
        ownerships = list(Ownership.objects.active().select_related("person", "person__user"))
        profiles = {
            p.person_id: p
            for p in ContactProfile.objects.filter(person_id__in={o.person_id for o in ownerships})
        }
    paper, emailed, asked = set(), set(), set()
    blocked = Blocked()
    for o in ownerships:
        profile = profiles.get(o.person_id)
        if statement_by_post(o.person, profile, blocked):
            paper.add(o.lot_id)
            # D-PAPERFEE: this owner asked for a statement every period.
            if profile is not None and profile.statement_every_month:
                asked.add(o.lot_id)
        if statement_by_email(o.person, profile, blocked):
            emailed.add(o.lot_id)
    return paper, emailed, asked


def paper_statement_groups(lot_ids=None) -> list[dict]:
    """Who gets a paper statement now: one letter per home and postal
    address, like paper_mail_groups, for the owners on the deed that
    ``statement_by_post`` picks (their delivery choice; tenants, contacts and
    former owners never).
    ``lot_ids`` limits it to those homes. Internal: the caller checks
    ``mail.print``. Returns dicts with lot, people (ids), names, address."""
    from comms.bounces import Blocked
    from community.models import ContactProfile

    with system_access("paper statement recipients"):
        ownerships = Ownership.objects.active().select_related("person", "person__user", "lot")
        if lot_ids is not None:
            ownerships = ownerships.filter(lot_id__in=list(lot_ids))
        ownerships = list(ownerships.order_by("lot_id", "start_date", "pk"))
        people = {o.person_id for o in ownerships}
        profiles = {p.person_id: p for p in ContactProfile.objects.filter(person_id__in=people)}
        # The address each typed before D44 (the first, as old_address reads it).
        olds: dict[int, str] = {}
        for pid, value in (
            ContactMethod.objects.filter(person_id__in=people, kind=ContactMethodKind.ADDRESS)
            .order_by("id")
            .values_list("person_id", "value")
        ):
            olds.setdefault(pid, value)
    groups: dict[tuple, dict] = {}
    seen: set[tuple[int, int]] = set()
    blocked = Blocked()
    for own in ownerships:
        person, lot = own.person, own.lot
        if (lot.pk, person.pk) in seen:
            continue
        seen.add((lot.pk, person.pk))
        if not statement_by_post(person, profiles.get(person.pk), blocked):
            continue
        # Read for everyone above; a current owner of ``lot`` has not left it.
        address, _source = postal_address(
            person, lot, profile=profiles.get(person.pk), old=olds.get(person.pk, ""), left=False
        )
        key = (lot.pk, _address_key(address))
        group = groups.setdefault(
            key, {"lot": lot, "people": [], "names": [], "address": address.strip()}
        )
        group["people"].append(person.pk)
        group["names"].append(person.display_name)
    out = list(groups.values())
    out.sort(key=lambda g: (g["lot"].sort_key, g["names"]))
    for g in out:
        g["owner_names"] = _names(g["names"])
    return out


# --- Letters and resale certificate settings (Milestone 4) ----------------------------

LETTER_FIELDS = ("letterhead", "remit_to", "letter_contact", "letter_signature")
RESALE_TEXT_FIELDS = (
    "resale_restraints",
    "resale_capital_expenditures",
    "resale_insurance_company",
    "resale_leaseholds",
    # D-NEEDS (owner 2026-12-12): other fees, reserve designations, judgments and
    # code notices are answered on each certificate now (ledger.ResaleRequest); the
    # old columns stay only as the first certificate's prefill.
)
RESALE_MONEY_FIELDS = ("resale_reserves_cents", "resale_insurance_cents")


def update_letter_settings(*, actor, request=None, **values):
    """Letterhead, remittance, contact and signature; resale certificate facts."""
    from community.models import CommunityProfile

    _authorize(actor, "letters.manage")
    with transaction.atomic():
        profile = CommunityProfile.get()
        for field in LETTER_FIELDS + RESALE_TEXT_FIELDS:
            if field in values:
                limit = CommunityProfile._meta.get_field(field).max_length or 3000
                setattr(profile, field, (values[field] or "").strip()[:limit])
        for field in RESALE_MONEY_FIELDS:
            if field in values:
                value = values[field]
                if value is not None and int(value) < 0:
                    raise CommunityError("Amounts cannot be negative.")
                setattr(profile, field, value)
        profile.save()
        _audit(
            "community.letters_changed", actor=actor, request=request, target=profile, metadata={}
        )
    return profile


# --- Account recovery notices (D58) ------------------------------------------------------


def recovery_contacts(user) -> tuple[list[str], str]:
    """Every email address on file for this login's person (the sign-in
    address, the register's address and every extra email, whatever its
    notices choice) and the verified text number if they opted in to texts.
    Security notices go to all of them, so one taken-over mailbox cannot hide
    a recovery from the person."""
    from community.models import ContactProfile

    emails = {user.email} if user.email else set()
    number = ""
    with system_access("account recovery contacts"):
        person = Person.objects.filter(user=user).first()
        if person is not None:
            if person.email:
                emails.add(person.email.strip().lower())
            emails.update(
                v.strip().lower()
                for v in ContactMethod.objects.filter(
                    person=person, kind=ContactMethodKind.EMAIL
                ).values_list("value", flat=True)
            )
            profile = ContactProfile.objects.filter(person=person).first()
            if profile and profile.wants_texts:
                number = profile.sms_number
    return sorted(e for e in emails if e), number


def person_and_homes(user) -> tuple[str, list[str]]:
    """(display name, home addresses) for a board notice about this login."""
    from core.policy import roles_for

    with system_access("person and homes"):
        person = Person.objects.filter(user=user).first()
        roles = roles_for(user)
        ids = set(roles.account_lot_ids) | {lot for lot, *_ in roles.former_periods}
        lots = list(Lot.objects.filter(pk__in=ids).order_by("number")) if ids else []
    return (person.display_name if person else "A login"), [lot.label for lot in lots]


def _owners_on(lot: Lot, day: datetime.date, at: datetime.datetime | None) -> list[Ownership]:
    """The owners of record on ``day``; on a sale day, those at the moment
    ``at`` (split where ``owner_era_q`` splits it: once the sale is recorded)."""
    from core.policy import sale_day_split

    rows = Ownership.objects.filter(lot=lot).select_related("person")
    if at is not None and home_deeds(lot.pk).changed_at(at) is not None:
        # Before the sale was changed, others were on record than the dates now say.
        ids = [d.pk for d in home_deeds(lot.pk).on_record(at)]
        # Once each: a household recorded again has two rows for whoever stayed.
        then = {o.person_id: o for o in rows.filter(pk__in=ids).order_by("start_date", "pk")}
        return list(then.values())
    split = sale_day_split(lot.pk, day) if at is not None else None
    if split is not None and at < split:
        # Still the sellers': in force the day before, or ended by this sale.
        rows = rows.filter(start_date__lt=day).filter(
            Q(end_date__isnull=True) | Q(end_date__gte=day)
        )
    else:
        between = rows.filter(start_date=day, end_date=day) if split is not None else rows.none()
        rows = rows.active(day)
        if between:
            # Sold twice that day: whoever had it until the second sale was recorded.
            bought = [o.created_at for o in rows if o.start_date == day]
            if not bought or at < min(bought):
                rows = between
    return list(rows.order_by("start_date", "pk"))


def letter_owner_ids(lot: Lot, at: datetime.datetime) -> list[int]:
    """The people ``lot_letter_recipient(lot, at=at)`` names."""
    with system_access("letter recipient"):
        return list(dict.fromkeys(o.person_id for o in _owners_on(lot, timezone.localdate(at), at)))


@dataclass(frozen=True)
class _Deed:
    pk: int
    person_id: int  # whoever a merged record is now
    start: datetime.date
    end: datetime.date | None
    recorded: datetime.datetime
    account_id: int | None = None


@dataclass(frozen=True)
class HomeDeeds:
    """Every ownership of a home, and what the portal knew of each at a moment: a sale
    recorded later, also one with an earlier deed date, was not known yet."""

    deeds: tuple[_Deed, ...]
    ends: tuple[tuple[datetime.datetime, int, datetime.date | None], ...]  # oldest first
    # (account, from, until): who was on record before the sale was changed.
    spans: tuple[tuple[int, datetime.datetime, datetime.datetime], ...] = ()

    def changed_at(self, at: datetime.datetime) -> tuple | None:
        """The ``Lot.record_spans`` entry the moment ``at`` falls in, if any."""
        return next((s for s in self.spans if s[1] <= at < s[2]), None)

    def on_record(self, at: datetime.datetime) -> list[_Deed]:
        """The ownerships in force at the moment ``at``, as the portal knew them then."""
        day = timezone.localdate(at)
        # Each one's last day as it stood then: an end recorded since, also one
        # dated earlier, was not known yet.
        ends = {pk: end for made, pk, end in self.ends if made <= at}
        known = [d for d in self.deeds if d.recorded <= at]
        if (span := self.changed_at(at)) is not None:
            # The sale's day was another then; a co-owner who had left was gone all the same.
            return [
                d
                for d in known
                if d.account_id == span[0]
                and ((then := ends.get(d.pk, d.end)) is None or then > day)
            ]
        # A record entered after the moment (a first import): the dates alone tell.
        return [
            d
            for d in (known or self.deeds)
            if d.start <= day and ((then := ends.get(d.pk, d.end)) is None or then >= day)
        ]

    def another_owners(self, person_id, at: datetime.datetime) -> bool:
        """What was sent at ``at`` went to earlier owners, who had sold by the dates but were
        still the ones on record, and not to this person, who was not recorded yet."""
        day = timezone.localdate(at)
        people = {d.person_id for d in self.on_record(at)}
        return (
            bool(people)
            and person_id not in people
            and not any(
                d.person_id in people and d.start <= day and (d.end is None or d.end > day)
                for d in self.deeds
            )
        )

    def still_on_record(self, person_id, start, end, at: datetime.datetime) -> bool:
        """At ``at`` nobody had recorded yet that this ownership had ended by that day."""
        day = timezone.localdate(at)
        ends = {pk: known for made, pk, known in self.ends if made <= at}
        return any(
            (d.person_id, d.start, d.end) == (person_id, start, end)
            and d.recorded <= at
            and ((then := ends.get(d.pk, d.end)) is None or then > day)
            for d in self.deeds
        )


def home_deeds(lot_id: int) -> HomeDeeds:
    from core import request_cache

    def read():
        from core.policy import read_spans

        with system_access("the home's deeds, as recorded"):
            rows = list(
                Ownership.objects.filter(lot_id=lot_id).values_list(
                    "pk",
                    "person_id",
                    "person__merged_into_id",
                    "start_date",
                    "end_date",
                    "created_at",
                    "account_id",
                    "lot__record_spans",
                )
            )
            return HomeDeeds(
                tuple(
                    _Deed(pk, merged or person, start, end, made, account)
                    for pk, person, merged, start, end, made, account, _spans in rows
                ),
                tuple(
                    Ownership.history.filter(lot_id=lot_id)
                    .order_by("history_date", "history_id")
                    .values_list("history_date", "id", "end_date")
                ),
                tuple(read_spans(rows[0][-1])) if rows else (),
            )

    return request_cache.remember(f"home_deeds.{lot_id}", read)


def former_period_at(roles, lot_id: int, at: datetime.datetime):
    """(start, end) of the former ownership of this person that ``at`` belongs to, or None:
    the one rule for what a former owner still reads of a notice, its steps, files, messages
    and letters. By the dates, a sale day split where the transfer was recorded, but

    * never what went to an owner before them who was still the one on record (their own
      purchase was recorded later), and
    * also the days after the deed's date until anybody recorded the sale: the portal still
      dealt with them as the owner."""
    periods = [(start, end) for lot, start, end in roles.former_periods if lot == lot_id]
    if not periods:
        return None
    from core.scoping import on_record_then

    theirs = on_record_then(roles, lot_id, at)
    if theirs is not None:  # the home's sale was changed since
        return max(periods) if theirs else None
    day, who, deeds = timezone.localdate(at), roles.filer_person_id, home_deeds(lot_id)
    if deeds.another_owners(who, at):
        return None
    moments = {period[:3]: period[3:] for period in roles.former_moments}
    late = None
    for start, end in periods:
        began, ended = moments.get((lot_id, start, end), (None, None))
        if day < start or (day == start and began is not None and at < began):
            continue  # their own seller's, that morning
        if day < end or (day == end and ended is not None and at < ended):
            return start, end
        if deeds.still_on_record(who, start, end, at):
            late = (start, end)
    return late


def owners_all_left(lot_id: int, at: datetime.datetime) -> datetime.date | None:
    """The day the last of the owners on record at the moment ``at`` left the
    deed, or None while one of them still owns the home (a co-owner who stays,
    an owner re-recorded by a transfer, or one whose record was merged into
    another) and when nobody is known to have owned it then. "On record" is
    what the portal knew at that moment: a sale recorded later, also one with
    an earlier deed date, does not make the buyers its owners (0.189.2 review)."""
    from community.models import today as _today

    now, home = _today(), home_deeds(lot_id)
    people = {d.person_id for d in home.on_record(at)}
    theirs = [d for d in home.deeds if d.person_id in people]
    # A start still ahead (they buy the home back next month) owns nothing yet.
    if any(d.start <= now and (d.end is None or d.end > now) for d in theirs):
        return None
    left = [d.end for d in theirs if d.end is not None and d.end <= now]
    if (span := home.changed_at(at)) is not None and theirs:
        # The day their sale was changed, or a later one on which they sold after all.
        left.append(timezone.localdate(span[2]))
    return max(left, default=None)


def lot_letter_recipient(
    lot: Lot, on: datetime.date | None = None, *, at: datetime.datetime | None = None
) -> tuple[str, str, list[str]]:
    """(names, salutation, address lines) for a letter about a home to its
    owners (the house style's address block, 0.58.0): everyone on the deed,
    the first owner's postal address (D44), else the home's address.

    ``on``: the owners of record on that day (a letter regenerated later,
    such as a violation notice, SEC-001), never later owners; ``at`` is the
    moment, which on a sale day tells the seller from the buyer. When those
    owners have since left the deed, the home's address is printed rather
    than anyone's current mailing address (data from after their ownership)."""
    from community.models import today as _today
    from core import pdf

    day = on or (timezone.localdate(at) if at is not None else _today())
    with system_access("letter recipient"):
        owners = _owners_on(lot, day, at)
    people = [o.person for o in owners]
    names = " & ".join(pdf.readable_name(p.display_name) for p in people) or "The Owner"
    salutation = pdf.readable_name(people[0].display_name, "Owner") if people else "Owner"
    ended = any(o.end_date is not None and o.end_date <= _today() for o in owners)
    if people and not ended:
        address = postal_address(people[0], lot)[0]
    else:
        address = home_mailing_address(lot)
    return names, salutation, [x.strip() for x in address.splitlines() if x.strip()]


def login_at(address: str):
    """The one active login mail to this address reaches: it signs in with the
    address, or asked to get notices there. None when nobody does, or when two
    logins share the address."""
    from accounts.models import User

    address = (address or "").strip()
    if not address:
        return None
    with system_access("email colors: the reader's own choice"):
        people = ContactMethod.objects.filter(
            value__iexact=address,
            kind=ContactMethodKind.EMAIL,
            notices=True,
            person__user__is_active=True,
        ).values("person__user")
        found = list(
            User.objects.filter(Q(email__iexact=address) | Q(pk__in=people), is_active=True)[:2]
        )
    return found[0] if len(found) == 1 else None


def address_has_login(address: str) -> bool:
    """Whether mail to this address reaches someone with an active login: their
    sign-in email, or another address they asked to get notices at."""
    from accounts.models import User

    address = (address or "").strip()
    if not address:
        return False
    with system_access("email footer: the reader's account"):
        return (
            User.objects.filter(email__iexact=address, is_active=True).exists()
            or ContactMethod.objects.filter(
                value__iexact=address,
                kind=ContactMethodKind.EMAIL,
                notices=True,
                person__user__is_active=True,
            ).exists()
        )

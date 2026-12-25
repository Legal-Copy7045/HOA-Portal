"""The Treasurer's monthly disbursement register (G-11, owner 2026-12-12).

Oak Creek's Declaration (§ 8.6) has every expense approved with the
Treasurer's signed memorandum; the draft Bylaws (§ 5.6(a)) allow a monthly
disbursement register the Treasurer signs instead. The register of a month
lists every payment recorded on a vendor invoice that month (reimbursements
are paid through invoices too): date, vendor, invoice, category, fund,
method, reference and amount, with the total. Reversals show as negative
amounts. An expense claim credited to a homeowner account (D-CLAIM-CREDIT) is
listed as credited, no cash, and the total says how much of it that is. A top-up of a
prepaid service, and its refund, are listed too: they have no invoice (D-SERVICE-TOPUPS).

The person who holds the Treasurer office (Board offices) signs it; while
nobody holds that office, another officer may sign as acting Treasurer
(recorded so). Nobody signs a register that pays themselves (D65): another
officer signs it, as acting Treasurer. A signature is append-only and covers
exactly the payments it was given (``digest``); a payment recorded or
reversed in the month afterwards shows the register as changed since it was
signed, and it is signed again. Audited (``finance.register_signed``).
"""

from __future__ import annotations

import datetime
import hashlib
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from audit.services import record_event
from core.policy import require

VIEW = "finance.view"
SIGN = "register.sign"


class RegisterError(ValueError):
    pass


def month_bounds(month: str) -> tuple[datetime.date, datetime.date]:
    try:
        year, mon = (int(x) for x in month.split("-"))
        start = datetime.date(year, mon, 1)
    except (ValueError, TypeError) as exc:
        raise RegisterError("Choose a month (YYYY-MM).") from exc
    end = (start.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return start, end - datetime.timedelta(days=1)


def payments(month: str) -> list:
    from core.scoping import system_access
    from operations.models import InvoicePayment

    start, end = month_bounds(month)
    with system_access("finance: disbursement register"):
        return list(
            InvoicePayment.objects.filter(paid_on__gte=start, paid_on__lte=end)
            .select_related("invoice__vendor", "invoice__category")
            .order_by("paid_on", "id")
        )


@dataclass(frozen=True)
class TopUp:
    """Money the bank paid to, or got back from, a service topped up in advance: no
    invoice, but an expense like the rest (D-SERVICE-TOPUPS)."""

    row: object
    paid_on: datetime.date
    amount_cents: int  # negative: money back

    @property
    def service(self) -> str:
        from operations.service_topups import SERVICES

        return str(SERVICES.get(self.row.rule.service, self.row.rule.service))


def top_ups(month: str) -> list[TopUp]:
    from operations.service_topups import booked

    return [
        TopUp(r, r.entry.posted_on, -r.cents if r.refund else r.cents)
        for r in booked(*month_bounds(month))
    ]


def digest_of(rows, extra=()) -> str:
    text = "|".join(f"{p.pk}:{p.amount_cents}:{p.paid_on.isoformat()}" for p in rows)
    # Added only where there are any: an earlier signature stays valid.
    text += "".join(f"|T{t.row.pk}:{t.amount_cents}:{t.paid_on.isoformat()}" for t in extra)
    return hashlib.sha256(text.encode()).hexdigest()


def register(month: str, *, actor) -> dict:
    """The month's register and its signatures."""
    require(actor, VIEW)
    from operations.models import DisbursementRegisterSignature

    rows, extra = payments(month), top_ups(month)
    digest = digest_of(rows, extra)
    signatures = list(
        DisbursementRegisterSignature.objects.filter(month=month).select_related("signed_by")
    )
    current = next((s for s in signatures if s.digest == digest), None)
    return {
        "month": month,
        "start": month_bounds(month)[0],
        "payments": rows,
        "top_ups": extra,
        "count": len(rows) + len(extra),
        "total_cents": sum(p.amount_cents for p in [*rows, *extra]),
        # Claims credited to a homeowner account: no money left the bank.
        "credited_cents": sum(p.amount_cents for p in rows if p.method == "credit"),
        "has_credits": any(p.method == "credit" for p in rows),
        "digest": digest,
        "signatures": signatures,
        "signed": current,
        "changed_since": bool(signatures) and current is None,
    }


def _person(user):
    from community.models import Person
    from core.scoping import system_access

    with system_access("finance: register signer"):
        return Person.objects.filter(user=user).first()


def capacity_of(user, *, treasurer_paid: bool = False, waited: bool = False) -> str | None:
    """ "treasurer", "acting" (another officer while no Treasurer holds
    office, when the register pays the Treasurer, or once it has waited the
    board's fallback days, SEC-003) or None (may not sign)."""
    from community.models import Office, OfficeHolding
    from core.scoping import system_access

    person = _person(user)
    with system_access("finance: register signer"):
        held = (
            set(
                OfficeHolding.objects.active()
                .filter(person=person)
                .values_list("office", flat=True)
            )
            if person
            else set()
        )
        treasurer_held = OfficeHolding.objects.active().filter(office=Office.TREASURER).exists()
    if Office.TREASURER in held:
        return "treasurer"
    if held and (not treasurer_held or treasurer_paid or waited):
        return "acting"
    return None


def _pays_signer(rows, user) -> bool:
    """Whether a payment in the register goes to the signer: their own
    reimbursement (D65), or a claim credited to, or taken back from, a home's
    account they are an owner on, also one it was moved to (D-CLAIM-CREDIT)."""
    from django.db.models import Q

    from core import conflicts
    from core.scoping import system_access
    from ledger.models import LedgerEntry
    from operations.claim_credit import _with_copies
    from operations.models_payouts import ClaimCredit, ReimbursementInvoice

    person = _person(user)
    if person is None:
        return False
    invoice_ids = [p.invoice_id for p in rows]
    with system_access("finance: register signer"):
        if ReimbursementInvoice.objects.filter(
            invoice_id__in=invoice_ids, claim__claimant=person
        ).exists():
            return True
        paid = [p.pk for p in rows if p.method == "credit"]
        credits = ClaimCredit.objects.filter(
            Q(payment__in=paid) | Q(undone__payment__in=paid)
        ).select_related("choice__account__lot")
        accounts = {row.choice.account for row in credits}
        # And the accounts the credit was moved to since.
        moved = _with_copies({row.entry_id: row for row in credits})
        for entry in LedgerEntry.objects.filter(pk__in=moved).select_related("account__lot"):
            accounts.add(entry.account)
    return any(conflicts.is_own(user, a) or conflicts.is_own(user, a.lot) for a in accounts)


def _pays_treasurer(rows) -> bool:
    from community.models import Office, OfficeHolding
    from core.scoping import system_access

    with system_access("finance: register signer"):
        holding = OfficeHolding.objects.active().filter(office=Office.TREASURER).first()
        user = holding.person.user if holding and holding.person.user_id else None
    return user is not None and _pays_signer(rows, user)


def _fallback_days() -> int:
    from core import board_matrix

    return board_matrix.fallback_days()


def waited(month: str, today=None) -> bool:
    """SEC-003 (0.104.0): the register as it stands has waited more than the
    board's fallback days (``board.permission_fallback_days``, Board
    permissions) since it needed signing, so another officer may sign as
    acting Treasurer: two people can always sign. It needed signing from the
    later of the month's end and the newest payment recorded in it (0.104.0
    review BUG-004: a late payment gives the Treasurer the full wait again)."""
    from core.scoping import system_access
    from operations.models import InvoicePayment

    start, end = month_bounds(month)
    with system_access("finance: disbursement register"):
        newest = (
            InvoicePayment.objects.filter(paid_on__gte=start, paid_on__lte=end)
            .order_by("-created_at")
            .values_list("created_at", flat=True)
            .first()
        )
    dates = [t.row.at for t in top_ups(month)] + ([newest] if newest is not None else [])
    since = max([end, *(timezone.localdate(at) for at in dates)])
    today = today or timezone.localdate()
    return today > since + datetime.timedelta(days=_fallback_days())


def may_sign(user, month: str, payments) -> bool:
    """Whether ``sign`` would take this person's signature: the Sign button."""
    capacity = capacity_of(user, treasurer_paid=_pays_treasurer(payments), waited=waited(month))
    return capacity is not None and not _pays_signer(payments, user)


def sign(month: str, *, actor, note: str = "", shown: str | None = None, request=None):
    """``shown``: the digest of the payments the page listed; the signature covers
    exactly those, so a payment recorded or reversed since refuses it."""
    require(actor, SIGN)
    from operations.models import DisbursementRegisterSignature

    reg = register(month, actor=actor)
    if not reg["count"]:
        raise RegisterError("No payments were recorded this month: there is nothing to sign.")
    if reg["start"] > timezone.localdate():
        raise RegisterError("The month has not started yet.")
    if shown is not None and shown != reg["digest"]:
        raise RegisterError(
            "The month's payments changed while this page was open. Check the list below, "
            "then sign it."
        )
    if reg["signed"] is not None:
        raise RegisterError("This register is already signed as it stands.")
    capacity = capacity_of(
        actor, treasurer_paid=_pays_treasurer(reg["payments"]), waited=waited(month)
    )
    if capacity is None:
        raise RegisterError(
            "Only the Treasurer signs the register (or another officer while nobody holds "
            "the Treasurer office, or once the month's register has waited "
            f"{_fallback_days()} days). Record offices on Board offices."
        )
    # D65, in every capacity (0.103.0 review BUG-002): an acting Treasurer
    # whose own reimbursement is in the month does not sign it either.
    if _pays_signer(reg["payments"], actor):
        raise RegisterError(
            "The register includes a payment to you: another officer who was not paid "
            "this month signs it as acting Treasurer."
        )
    try:
        with transaction.atomic():
            signature = DisbursementRegisterSignature.objects.create(
                month=month,
                payments=reg["count"],
                total_cents=reg["total_cents"],
                digest=reg["digest"],
                signed_by=actor,
                capacity=capacity,
                note=(note or "").strip()[:300],
            )
            # Together, or neither: a signature without its audit line could not be repaired.
            record_event(
                "finance.register_signed",
                actor=actor,
                request=request,
                target=signature,
                metadata={
                    "month": month,
                    "payments": signature.payments,
                    "total_cents": signature.total_cents,
                    "capacity": capacity,
                },
            )
    except IntegrityError as exc:
        raise RegisterError("This register is already signed as it stands.") from exc
    return signature

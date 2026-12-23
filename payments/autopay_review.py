"""Board review of large automatic payments (decision D47).

An automatic charge (monthly or once a year, surcharge included) above rule
``payments.autopay_review_cents`` is not sent to Stripe. ``hold`` records an
append-only ``AutopayReview`` for the account and period (once), the board
sees "Approve automatic payment of $X for <address>" on My items and the
Online payments page, and the payer sees that it is waiting.

* **Approve** (``payments.manage``: board only, never the manager): the next
  autopay run charges it, through the same attempt rows and idempotency keys
  as on the due day, so it is charged once.
* **Decline** (with a reason): nothing is charged and the payers are emailed
  with a link to My account. For the annual schedule, monthly charges do not
  start by themselves.
* **Expiry**: not decided within 14 days, nothing is charged and the payers
  are told.

Nobody decides a payment for a home they pay for (an owner on the deed, an
authorized or view-only contact of the account, or the person who set it
up), even a board member. Decisions are append-only
(``AutopayReviewDecision``, one per review) and audited with ids, amounts
and codes only.
"""

from __future__ import annotations

import datetime

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from core import conflicts, policy
from core.money import format_cents
from core.scoping import internal, system_access
from core.site_name import short_name
from payments.models import (
    AutopayAttempt,
    AutopayEvent,
    AutopayEventKind,
    AutopayReview,
    AutopayReviewDecision,
    AutopaySchedule,
    ReviewOutcome,
    twelve_months_start,
)

REVIEW_DAYS = 14
APPROVED_CHARGE_DAYS = 30  # an approval not charged within this long is left alone
WAITING = "waiting"
APPROVED, DECLINED, EXPIRED, CLOSED = (
    ReviewOutcome.APPROVED.value,
    ReviewOutcome.DECLINED.value,
    ReviewOutcome.EXPIRED.value,
    ReviewOutcome.CLOSED.value,
)


class ReviewError(ValueError):
    pass


def _today_text(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def what_text(review: AutopayReview) -> str:
    """ "the March 2027 assessment" or "the 12 months' assessments from
    January 2027"."""
    from community.terms import term_text

    if review.schedule == AutopaySchedule.ANNUAL:
        start = twelve_months_start(review)
        return term_text(f"the 12 months' {{terms}} from {start:%B %Y}")
    year, month = (int(x) for x in review.period.split("-"))
    text = term_text(f"the {datetime.date(year, month, 1):%B %Y} {{term}}")
    from payments import autopay

    if autopay.state(review.account_id).pays_installments and autopay.includes_installments(
        review.lot_id, review.account_id, review.period
    ):
        # 0.92.0 review BUG-003: the amount also pays installments.
        text += " and special assessment installments"
    return text


@internal("autopay review status")
def status(review: AutopayReview | None) -> str:
    if review is None:
        return ""
    decision = AutopayReviewDecision.objects.filter(review=review).first()
    if decision is None:
        return WAITING
    if decision.outcome == APPROVED and review.pk in stopped_by_sale(review.account_id):
        return CLOSED
    return decision.outcome


SALE_REASON = "A sale of the home is on record."


def _sale_key(review_id) -> str:
    return f"sale-review-{review_id}"


@internal("autopay review stopped")
def stopped_by_sale(account_id) -> set[int]:
    """Yearly payments ``close_for_sale`` stopped: not made any more, even
    when the sale falls through (SIR-1703, SIR-1755). One waiting for the board
    was closed with ``SALE_REASON``; for one approved, the board's alert is the
    record of it."""
    from payments.models import PaymentAlert

    ids = AutopayReview.objects.filter(
        account_id=account_id, schedule=AutopaySchedule.ANNUAL, decision__outcome=APPROVED
    ).values_list("pk", flat=True)
    stopped = set(
        AutopayReview.objects.filter(
            account_id=account_id, decision__outcome=CLOSED, decision__reason=SALE_REASON
        ).values_list("pk", flat=True)
    )
    keys = {_sale_key(pk): pk for pk in ids}
    if not keys:
        return stopped
    told = PaymentAlert.objects.filter(key__in=keys).values_list("key", flat=True)
    return stopped | {keys[key] for key in told}


@internal("autopay review stopped years")
def stopped_years(account_id) -> set[str]:
    """The years whose yearly payment a sale stopped, or the payer's change of
    schedule closed while it waited for the board: paid month by month. A year is
    put to the board once, so it is not promised for the new month (SIR-6253)."""
    closed = AutopayReview.objects.filter(
        account_id=account_id, schedule=AutopaySchedule.ANNUAL, decision__outcome=CLOSED
    )
    stopped = AutopayReview.objects.filter(pk__in=stopped_by_sale(account_id))
    return {
        period for rows in (closed, stopped) for period in rows.values_list("period", flat=True)
    }


@internal("autopay review hold")
def hold(
    account,
    *,
    schedule: str,
    period: str,
    covers_from: str,
    covers_through: str = "",
    method: str,
    base: int,
    surcharge: int,
    limit: int,
) -> AutopayReview:
    """The review of this account's charge for ``period``: the existing one,
    or a new one waiting for the board (audited)."""
    existing = AutopayReview.objects.filter(account=account, period=period).first()
    if existing is not None:
        return existing
    try:
        with transaction.atomic():
            review = AutopayReview.objects.create(
                lot_id=account.lot_id,
                account=account,
                schedule=schedule,
                period=period,
                covers_from=covers_from if schedule == AutopaySchedule.ANNUAL else "",
                covers_through=covers_through if schedule == AutopaySchedule.ANNUAL else "",
                method=method,
                base_cents=base,
                surcharge_cents=surcharge,
                total_cents=base + surcharge,
                limit_cents=limit,
                expires_at=timezone.now() + datetime.timedelta(days=REVIEW_DAYS),
            )
    except IntegrityError:
        return AutopayReview.objects.get(account=account, period=period)
    record_event(
        "payments.autopay_review_requested",
        actor=None,
        target=account,
        metadata={
            "lot_id": account.lot_id,
            "account_id": account.pk,
            "review_id": review.pk,
            "schedule": schedule,
            "period": period,
            "amount_cents": review.total_cents,
        },
    )
    return review


@internal("autopay review standing")
def standing(account, period: str) -> AutopayReview | None:
    """The review of this charge, unless a schedule change closed it."""
    return (
        AutopayReview.objects.filter(account=account, period=period)
        .exclude(decision__outcome=CLOSED)
        .first()
    )


@internal("autopay review waiting")
def waiting_for(account_id) -> AutopayReview | None:
    """The account's charge waiting for the board, if any."""
    return (
        AutopayReview.objects.filter(account_id=account_id, decision__isnull=True)
        .order_by("-created_at", "-id")
        .first()
    )


@internal("autopay review approved")
def approved_uncharged(now=None) -> list[AutopayReview]:
    """Approved reviews whose charge has not been made yet."""
    now = now or timezone.now()
    out = []
    for review in AutopayReview.objects.filter(
        decision__outcome=APPROVED,
        decision__created_at__gte=now - datetime.timedelta(days=APPROVED_CHARGE_DAYS),
    ).select_related("account__lot"):
        if not AutopayAttempt.objects.filter(
            account_id=review.account_id, period=review.period, try_number=1
        ).exists() and review.pk not in stopped_by_sale(review.account_id):
            out.append(review)
    return out


def may_be_charged(review: AutopayReview) -> bool:
    """Waiting for the board, or approved and still in time to be charged."""
    return status(review) == WAITING or review.pk in {r.pk for r in approved_uncharged()}


@internal("autopay review payers")
def pays_for(user, review: AutopayReview) -> bool:
    """Whether this login pays for (or watches the money of) the home: an
    owner on the deed, a contact of the account, or the person who set the
    automatic payments up. Such a person never decides the review."""
    from community.models import AccountContact, Ownership, Person
    from payments.autopay import state

    person_ids = list(Person.objects.filter(user=user).values_list("pk", flat=True))
    if Ownership.objects.active().filter(lot_id=review.lot_id, person_id__in=person_ids).exists():
        return True
    if (
        AccountContact.objects.active()
        .filter(account_id=review.account_id, person_id__in=person_ids)
        .exists()
    ):
        return True
    st = state(review.account_id)
    return bool(st.method and st.method.user_id == getattr(user, "pk", None))


def _get(user, pk) -> AutopayReview:
    from django.http import Http404

    review = AutopayReview.objects.for_user(user).filter(pk=pk).select_related("lot").first()
    if review is None:
        raise Http404
    return review


def _decide(review: AutopayReview, outcome: str, *, user=None, reason: str = ""):
    try:
        with transaction.atomic():
            return AutopayReviewDecision.objects.create(
                review=review, outcome=outcome, decided_by=user, reason=reason[:300]
            )
    except IntegrityError as exc:
        raise ReviewError("This payment was already decided.") from exc


def _audit(action: str, review: AutopayReview, *, user=None, request=None, code: str = ""):
    metadata = {
        "lot_id": review.lot_id,
        "account_id": review.account_id,
        "review_id": review.pk,
        "amount_cents": review.total_cents,
    }
    if code:
        metadata["code"] = code
    record_event(action, actor=user, request=request, target=review, metadata=metadata)


def _check_decider(user, review: AutopayReview) -> None:
    policy.require(user, "payments.manage")
    # Own matters (D65): an owner or contact of the home (conflicts) or the
    # person whose card pays it (pays_for) never decides; audited.
    if pays_for(user, review) or conflicts.own_matter(user, review):
        conflicts.audit_refusal(user, review, area="autopay_review", action="decide")
        raise PermissionDenied("You pay for this home, so another board member decides.")
    if status(review) != WAITING:
        raise ReviewError("This payment was already decided.")
    if timezone.now() >= review.expires_at:
        raise ReviewError("This review has expired. Nothing will be charged.")


def approve(user, pk, *, request=None) -> AutopayReviewDecision:
    """A board member approves: the next autopay run charges it, once."""
    review = _get(user, pk)
    _check_decider(user, review)
    with system_access("autopay review decide"):
        decision = _decide(review, APPROVED, user=user)
    _audit("payments.autopay_review_approved", review, user=user, request=request)
    return decision


def decline(user, pk, *, reason: str, request=None) -> AutopayReviewDecision:
    """A board member declines (with a reason): nothing is charged and the
    payers are emailed."""
    reason = " ".join((reason or "").split())[:300]
    review = _get(user, pk)
    _check_decider(user, review)
    if not reason:
        raise ReviewError("Say why, for the owners (they are emailed).")
    with system_access("autopay review decide"), transaction.atomic():
        decision = _decide(review, DECLINED, user=user, reason=reason)
        _email(review, declined_reason=reason)
    _audit("payments.autopay_review_declined", review, user=user, request=request)
    return decision


@internal("autopay review expiry")
def expire_due(now=None) -> int:
    """Reviews nobody decided within 14 days: nothing is charged and the
    payers are told."""
    now = now or timezone.now()
    count = 0
    for review in AutopayReview.objects.filter(
        decision__isnull=True, expires_at__lte=now
    ).select_related("lot"):
        try:
            with transaction.atomic():
                _decide(review, EXPIRED, reason="Not decided within 14 days.")
                _email(review)
        except ReviewError:
            continue
        _audit("payments.autopay_review_expired", review, code="not_decided")
        count += 1
    return count


@internal("autopay review close")
def close_waiting(account, *, code: str) -> int:
    """The payer changed the schedule (or the month): a yearly payment
    waiting under the old one is closed, nothing charged. A month's charge
    waiting for review stays: months are charged monthly under either
    schedule unless a yearly payment holds them."""
    count = 0
    for review in AutopayReview.objects.filter(
        account=account, decision__isnull=True, schedule=AutopaySchedule.ANNUAL
    ):
        try:
            _decide(review, CLOSED, reason="The payer changed the schedule.")
        except ReviewError:
            continue
        _audit("payments.autopay_review_expired", review, code=code)
        count += 1
    return count


@internal("autopay review sale")
def close_for_sale(account) -> None:
    """A sale of the home is on record: no yearly payment is made any more. One
    waiting for the board is closed; one approved and not made yet stays
    approved, with an alert for the board. The payers are told once."""
    from payments import autopay
    from payments.checkout import _alert
    from payments.models import AlertKind

    st = autopay.state(account.pk)

    def expected(review) -> bool:
        """Whether its payer still counts on it, as ``charge_approved`` has it
        (SIR-1705, SIR-1756)."""
        return (
            st.status != autopay.OFF
            and st.schedule == AutopaySchedule.ANNUAL
            and autopay._still_owns(st, review)
        )

    for review in AutopayReview.objects.filter(
        account=account, decision__isnull=True, schedule=AutopaySchedule.ANNUAL
    ):
        try:
            with transaction.atomic():
                _decide(review, CLOSED, reason=SALE_REASON)
                if expected(review):
                    _email(review, sale=True)
        except ReviewError:
            continue
        _audit("payments.autopay_review_expired", review, code="sale_recorded")
    for review in approved_uncharged():
        if review.account_id != account.pk or review.schedule != AutopaySchedule.ANNUAL:
            continue
        if not expected(review):
            continue
        reached = autopay.payer_emails(review.account_id, still_pays=True)
        with transaction.atomic():
            told = _alert(
                AlertKind.AUTOPAY,
                _sale_key(review.pk),
                lot_id=review.lot_id,
                amount=review.total_cents,
                detail=f"The approved yearly automatic payment for {review.lot.label} is not "
                "made: a sale of the home is on record. "
                + (
                    "The payer was told."
                    if reached
                    else "Nobody was told: the person who set it up no longer pays for the home."
                ),
            )
            if told is not None:
                _email(review, sale=True)


@internal("the review's own payer")
def _payer(review: AutopayReview):
    """Whose payment method an approval would have charged: the one on now,
    or, once a sale or a stop has ended it, the one there when the review
    was made."""
    from payments.autopay import state

    method = state(review.account_id).method
    if method:
        return method.user
    event = (
        AutopayEvent.objects.filter(
            account_id=review.account_id,
            kind__in=(AutopayEventKind.ENROLLED, AutopayEventKind.REPLACED),
            created_at__lte=review.created_at,
        )
        .select_related("user")
        .order_by("-created_at", "-id")
        .first()
    )
    return event.user if event else None


def _email(review: AutopayReview, *, declined_reason: str = "", sale: bool = False) -> None:
    from comms.notify import send_now
    from payments import autopay, autopay_pause

    lot = review.lot
    amount = format_cents(review.total_cents)
    if declined_reason:
        subject = f"[{short_name()}] Your automatic payment was not approved"
        lines = [
            f"The board did not approve the automatic payment of {amount} for {lot.label} "
            f"({what_text(review)}). Nothing was charged.",
            "",
            f"The board's reason: {declined_reason}",
        ]
    elif sale:
        subject = f"[{short_name()}] Your yearly payment will not be charged"
        lines = [
            f"A sale of {lot.label} is on record, so the yearly automatic payment of {amount} "
            f"({what_text(review)}) will not be charged. Nothing was charged.",
            "",
        ]
        if not review.account.is_active:
            lines.append("If anything is still owed up to the sale, please ask the board.")
        elif (
            autopay.state(review.account_id).status == autopay.ON and not autopay_pause.paused_now()
        ):
            lines.append(
                "Until the sale, each month that comes due is paid automatically instead. Please "
                "check My account for any month that is already past due."
            )
        else:
            lines.append("Please pay each month that comes due from My account until the sale.")
    else:
        subject = f"[{short_name()}] Your automatic payment was not charged"
        lines = [
            f"The automatic payment of {amount} for {lot.label} ({what_text(review)}) "
            f"waited for the board's review and was not decided within {REVIEW_DAYS} days, "
            "so nothing was charged.",
        ]
    if review.schedule == AutopaySchedule.ANNUAL and not sale:
        lines += [
            "",
            "Automatic payments stay set up once a year; monthly payments do not start by "
            "themselves. You can change the schedule on the automatic payments page.",
        ]
    lines += [
        "",
        "My account:" if sale else "Please pay from My account instead:",
        settings.PORTAL_BASE_URL + reverse("my_account"),
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    # Only people who still may pay for the home, or could until its sale: someone
    # removed from the account may have set it up (0.161 review EXP-001, 0.162 BUG-002).
    payer = _payer(review)
    autopay.text_payers(
        review.account_id,
        payer,
        key=f"review:{review.pk}",
        about="autopay_year_off" if sale else "autopay_not_made",
        still_pays=True,
    )
    send_now(
        autopay.payer_emails(review.account_id, payer, still_pays=True),
        subject=subject,
        body="\n".join(lines),
    )


def _item_text(review: AutopayReview) -> str:
    return f"Approve automatic payment of {format_cents(review.total_cents)} for {review.lot.label}"


@internal("autopay review board")
def board_items(user) -> list:
    """My items for the board: automatic payments waiting for review, except
    for a home the board member pays for (another member decides those)."""
    from core.my_items import Item

    now = timezone.now()
    out = []
    for review in AutopayReview.objects.filter(
        decision__isnull=True, expires_at__gt=now
    ).select_related("lot"):
        if pays_for(user, review) or conflicts.own_matter(user, review):
            continue
        out.append(
            Item(
                "Finance overview",
                _item_text(review),
                f"{what_text(review).capitalize()}: above the "
                f"{format_cents(review.limit_cents)} review limit. Approve or decline by "
                f"{_today_text(timezone.localdate(review.expires_at))}.",
                reverse("online_payments") + "#autopay-reviews",
                "warning",
                timezone.localdate(review.expires_at),
                nav="online_payments",
            )
        )
    return out


@internal("autopay review list")
def board_list(user, limit: int = 20) -> dict:
    """For the Online payments page: waiting reviews (with whether this
    board member may decide) and recent decisions."""
    now = timezone.now()
    waiting = []
    for review in AutopayReview.objects.filter(
        decision__isnull=True, expires_at__gt=now
    ).select_related("lot"):
        waiting.append(
            {
                "review": review,
                "title": _item_text(review),
                "what": what_text(review),
                "own": pays_for(user, review) or conflicts.own_matter(user, review),
            }
        )
    decided = list(
        AutopayReviewDecision.objects.select_related("review__lot", "decided_by").order_by(
            "-created_at", "-id"
        )[:limit]
    )
    return {"waiting": waiting, "decided": decided}

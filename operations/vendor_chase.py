"""The portal asks vendors for a new insurance certificate or a W-9 (D-VENDOR-CHASE,
owner 2026-12-24). Off until the board turns it on (``operations.standing``).

Each working morning (``run``): a vendor whose general liability certificate runs
out within the days the Renewals rule sets, or that has been paid and has no W-9,
gets its secure form by email (an update round, as when a person asks). Without an
answer it is reminded twice, then a person takes over: My items says so.

Never asked: a vendor whose approved kind of work needs no such document
(``vendor_onboarding.not_asked``), one that isn't approved or in use, one without an
email address, one already being asked, and one a person called off, set aside or
snoozed. A certificate long expired is a person's to look at too.
"""

from __future__ import annotations

import datetime

from django.db.models import Count, Max, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from core.policy import SYSTEM
from core.scoping import system_access
from operations import standing
from operations import vendor_onboarding as vo
from operations.models import Vendor
from operations.onboarding_models import (
    OPEN_ROUND_STATES,
    OnboardingRound,
    RoundMode,
    RoundStatus,
)
from operations.standing_specs import REMINDERS

JOB = "vendor_reminders"
CERTIFICATE, W9 = "coi_gl", "w9"
EMAILS = 3  # the first one and two reminders
EXPIRED_DAYS = 60  # expired longer ago: a person looks first whether it is still used
QUIET_DAYS = 30  # after any round, before another one
CALLED_OFF_DAYS = 180
NAMES = {CERTIFICATE: "insurance certificate", W9: "W-9"}


def not_ready() -> str:
    from operations import vendor_crypto

    if not vo._feature_on():
        return "Vendor onboarding is switched off (Features), and its form is what is sent."
    if not vendor_crypto.configured():
        return "The key that protects vendors' documents isn't set up."
    return ""


def check_limits(limits: dict) -> None:
    """The next email goes while the link in the last one still opens the form."""
    from community.rules import rule

    days = rule("vendor.onboarding_link_days")
    if limits["every_days"] > days:
        raise standing.StandingError(
            f"The link in each email works for {days} days (Rules). Enter {days} days or fewer."
        )


def _every(st: standing.State) -> int:
    """Days between emails: never more than the link in the last one works, also
    when the board shortened that since."""
    return min(st.limits["every_days"], vo.link_days())


def on() -> standing.State | None:
    return standing.shown(REMINDERS)


def _can_send() -> bool:
    from comms import mailhold

    return not not_ready() and not mailhold.active()


# --- Whom to ask --------------------------------------------------------------------------


def _due_certificates(today: datetime.date) -> set[int]:
    """Vendors whose certificate runs out soon, or did lately, and nobody set aside."""
    from documents import renewals

    return {
        r.obj.pk
        for r in renewals.due(today)
        if r.kind == renewals.VENDOR and r.days_left >= -EXPIRED_DAYS
    }


def _needs(vendor: Vendor, item: str) -> bool:
    """Its kind of work asks for the document."""
    return item in vo.required_documents(vendor) and item not in vo.not_asked(vendor)


def _wanted(today: datetime.date) -> dict[int, list[str]]:
    """{vendor id: the documents it should send}, whatever was asked before."""
    due, unfiled = _due_certificates(today), {v.pk for v in vo.vendors_missing_w9(today)}
    out = {}
    for vendor in Vendor.objects.filter(pk__in=due | unfiled, active=True).exclude(email=""):
        items = [
            item
            for item, ids in ((W9, unfiled), (CERTIFICATE, due))
            if vendor.pk in ids and _needs(vendor, item)
        ]
        if items and vo.is_active(vendor):
            out[vendor.pk] = items
    return out


def _askable(wanted: dict[int, list[str]]) -> dict[int, list[str]]:
    """Of ``wanted``, what the portal may ask for now: no request open, none lately,
    and none a person called off."""
    now = timezone.now()
    days = datetime.timedelta
    skip: set[int] = set()
    off: set[tuple[int, str]] = set()
    for rnd in OnboardingRound.objects.filter(vendor_id__in=wanted):
        # From the day it ended; from the day it was made when the portal closed its own.
        since = rnd.created_at if rnd.closed_by_portal else rnd.status_changed_at
        if rnd.status in OPEN_ROUND_STATES or since > now - days(QUIET_DAYS):
            skip.add(rnd.vendor_id)
        elif (
            rnd.status in (RoundStatus.CANCELLED, RoundStatus.DECLINED)
            and not rnd.closed_by_portal
            and since > now - days(CALLED_OFF_DAYS)
        ):
            items = rnd.items if rnd.mode == RoundMode.UPDATE else NAMES
            off |= {(rnd.vendor_id, i) for i in items}
    out = {}
    for pk, items in wanted.items():
        left = [i for i in items if (pk, i) not in off]
        if left and pk not in skip:
            out[pk] = left
    return out


# --- The daily round ----------------------------------------------------------------------


SENT = Count("links", filter=Q(links__sent_at__isnull=False))


def _open_rounds():
    """The portal's own requests the vendor hasn't answered: ``tries`` to email it, the
    ``emails`` that went out, and when the ``last`` try was."""
    return (
        OnboardingRound.objects.filter(
            created_by__isnull=True, mode=RoundMode.UPDATE, status=RoundStatus.DRAFT
        )
        .select_related("vendor")
        .annotate(tries=Count("links"), emails=SENT, last=Max("links__created_at"))
    )


def _rested(rnd, every_days: int) -> bool:
    """The last email went out long enough ago (whole days, community time)."""
    last = timezone.localdate(rnd.last or rnd.created_at)
    return (timezone.localdate() - last).days >= every_days


def run(today: datetime.date | None = None) -> dict:
    """Send what is due; how many vendors were asked, reminded and let go."""
    st = standing.in_force(REMINDERS)
    done = {"asked": 0, "reminded": 0, "closed": 0}
    if st is None or not _can_send():
        return done
    today = today or timezone.localdate()
    every = _every(st)
    with system_access("vendor reminders"):
        wanted = _wanted(today)
        for rnd in _open_rounds():
            if not standing.still(st.approval.pk):  # turned off meanwhile
                return done
            missing = [i for i in rnd.items if i in wanted.get(rnd.vendor_id, ())]
            try:
                if not missing:
                    vo.cancel_round(rnd, actor=SYSTEM)  # it came another way, or isn't needed
                    done["closed"] += 1
                    continue
                if missing != rnd.items:
                    vo.narrow_round(rnd, missing)
                if rnd.tries < EMAILS and _rested(rnd, every):  # after that, a person's
                    vo.resend_link(rnd, actor=SYSTEM)
                    done["reminded"] += 1
            except vo.OnboardingError:
                continue  # the vendor just answered
        for pk, items in _askable(wanted).items():
            if not standing.still(st.approval.pk):
                return done
            try:
                vo.request_update(pk, items=items, actor=SYSTEM)
                done["asked"] += 1
            except vo.OnboardingError:
                continue
    return done


# --- What people see ----------------------------------------------------------------------


def _gave_up(rnd, every_days: int) -> bool:
    return rnd.tries >= EMAILS and _rested(rnd, every_days)


def items_words(items) -> str:
    return " and ".join(NAMES.get(i, "documents") for i in items)


def unanswered(st: standing.State | None = None) -> list:
    """The portal's requests nobody answered after two reminders."""
    st = st or on()
    if st is None:
        return []
    every = _every(st)
    return [r for r in _open_rounds().order_by("vendor__name") if _gave_up(r, every)]


def handled_vendors(
    today: datetime.date | None = None, *, with_unanswered: bool = False
) -> set[int]:
    """Vendors whose expiring certificate the portal is asking for, or will this
    morning, so nobody else is asked to. ``with_unanswered``: also those it gave up on,
    for My items, which says so in its own line (``my_items``)."""
    st = on()
    if st is None or not_ready():
        return set()
    every = _every(st)
    sending = _can_send()  # while mail is on hold nobody is asked: people are reminded
    asking = {
        r.vendor_id
        for r in _open_rounds()
        if CERTIFICATE in r.items and (with_unanswered if _gave_up(r, every) else sending)
    }
    sent_in = OnboardingRound.objects.filter(  # waits for the board already
        created_by__isnull=True, status=RoundStatus.SUBMITTED, mode=RoundMode.UPDATE
    )
    asking |= {r.vendor_id for r in sent_in if CERTIFICATE in r.items}
    if sending:
        coming = _askable(_wanted(today or timezone.localdate()))
        asking |= {pk for pk, items in coming.items() if CERTIFICATE in items}
    return asking


def my_items(user) -> list:
    from core.my_items import Item
    from core.policy import can

    if not can(user, "vendor.onboarding_invite"):
        return []
    return [
        Item(
            "Vendors",
            f"{r.vendor.name} hasn't sent its {items_words(r.items)}",
            (
                f"The portal emailed it {r.emails} time{'' if r.emails == 1 else 's'}. Call them, "
                "or cancel the request"
                if r.emails
                else "The portal's emails to it could not be sent. Check its address, or call them"
            ),
            reverse("vendor_onboarding_review", args=[r.pk]),
            "warning",
        )
        for r in unanswered()
    ]


def recent() -> list[tuple]:
    """What it did lately, for the page of automations."""
    rounds = (
        OnboardingRound.objects.filter(created_by__isnull=True, mode=RoundMode.UPDATE)
        .select_related("vendor")
        .annotate(
            emails=SENT,
            last=Coalesce(
                Max("links__sent_at", filter=Q(links__created_by__isnull=True)), "created_at"
            ),
        )
        .order_by("-last", "-id")[:6]
    )
    return [
        (
            r.last,  # a reminder counts too
            f"Asked {r.vendor.name} for its {items_words(r.items)}"
            f" ({r.emails} email{'' if r.emails == 1 else 's'}, {r.get_status_display().lower()})",
            reverse("vendor_onboarding_review", args=[r.pk]),
        )
        for r in rounds
    ]


def panel() -> dict:
    """For the vendors page: whether it is on, and whom the portal waits for."""
    st = on()
    rounds = list(_open_rounds().order_by("vendor__name")) if st else []
    for r in rounds:
        r.asks = items_words(r.items)
    return {"on": st, "open": rounds}

"""The owner setup wizard (D-OWNER-SETUP, owner 2026-12-19: "a lightweight full
screen wizard for HOs to set up their account").

Right after an owner on the deed finishes setting up their sign-in, four
short full-screen steps, each skippable:

1. **Your home**: the homes on record, and the other owners: invite them by
   email (``accounts.home_signup``), or ask the board to add a missing one.
2. **How should we reach you?**: official notices, statements and letters by
   email or by mail (the D44 choice, ``community.services.record_notice_choice``);
   urgent texts only while the board has texts on AND a text provider connected.
3. **Paying**: automatic monthly payments (the autopay cost cards); when
   someone in the household already pays automatically, "you're covered"
   (autopay is one per account), never a second set-up.
4. **Your helper** (only once the helpers are in, and the assistant is on).

Then "You're all set". The board's Owner setup table on Roll-out shows which
steps each owner has done, never what they chose; a week after an owner
stops partway, one reminder email goes (``remind_stalled``).

This module decides what the steps show and records progress; the choices
themselves go through the services that own them.
"""

from __future__ import annotations

import datetime
import importlib.util
import logging

from django.db import transaction
from django.utils import timezone

from community.models import OwnerSetupProgress, Person
from core import policy
from core.scoping import system_access

logger = logging.getLogger(__name__)

HOME, REACH, PAY, HELPER, DONE = "home", "reach", "pay", "helper", "done"
FIELDS = {HOME: "home_at", REACH: "reach_at", PAY: "pay_at", HELPER: "helper_at"}
TITLES = {
    HOME: "Your home",
    REACH: "How should we reach you?",
    PAY: "Paying your {term}",
    HELPER: "Pick your helper",
}
REMIND_AFTER_DAYS = 7


def may_use(user) -> bool:
    return bool(getattr(user, "is_authenticated", False)) and policy.can(user, "owner_setup.use")


def helpers_ready(request=None) -> bool:
    """The helper step shows once the helpers (D-HELPERS) are in and the
    assistant is on for the community."""
    if importlib.util.find_spec("community.helpers") is None:
        return False
    try:
        from community import assistant
        from core import features

        return features.enabled(assistant.FEATURE, request)
    except Exception:  # never fail a step on a switch
        return False


def steps(request=None) -> list[str]:
    out = [HOME, REACH, PAY]
    if helpers_ready(request):
        out.append(HELPER)
    return out


def person_of(user):
    with system_access("owner setup: person"):
        return Person.objects.filter(user=user).first()


def progress(user, *, create: bool = False):
    person = person_of(user)
    if person is None:
        return None
    with system_access("owner setup: progress"):
        row = OwnerSetupProgress.objects.filter(person=person).first()
        if row is None and create:
            row, _ = OwnerSetupProgress.objects.get_or_create(person=person)
    return row


def _times(user) -> tuple:
    """(finished, last step) of this login's person, each a time or None (one
    query a page)."""
    from core import request_cache

    def read():
        with system_access("owner setup: progress"):
            return (
                OwnerSetupProgress.objects.filter(person__user=user)
                .values_list("finished_at", "last_step_at")
                .first()
            ) or (None, None)

    return request_cache.remember(f"owner_setup.times:{user.pk}", read)


def finished_at(user):
    """When this login's person finished the owner setup steps, or None."""
    return _times(user)[0]


def last_step_at(user):
    """When this login's person last passed or skipped an owner setup step, or None."""
    return _times(user)[1]


def due(user) -> bool:
    """Send this login to the wizard after sign-in setup: an owner on the
    deed who has not finished (or skipped through) it."""
    if not may_use(user):
        return False
    row = progress(user)
    return row is None or row.finished_at is None


def mark(user, step: str, *, request=None) -> None:
    """Record that ``step`` was passed (done or skipped): a time only."""
    row = progress(user, create=True)
    if row is None:
        return
    now = timezone.now()
    with transaction.atomic(), system_access("owner setup: step"):
        locked = OwnerSetupProgress.objects.select_for_update().get(pk=row.pk)
        fields = ["last_step_at"]
        locked.last_step_at = now
        field = FIELDS.get(step)
        if field and getattr(locked, field) is None:
            setattr(locked, field, now)
            fields.append(field)
        if step == DONE and locked.finished_at is None:
            locked.finished_at = now
            fields.append("finished_at")
        locked.save(update_fields=fields)
    from audit.services import record_event

    record_event(
        "owner_setup.step",
        actor=user,
        request=request,
        metadata={"person_id": locked.person_id, "step": step},
    )
    from analytics.recorder import note_setup

    note_setup(request, step, passed=True)


def next_step(step: str, request=None) -> str:
    order = steps(request)
    if step not in order:
        return order[0]
    i = order.index(step)
    return order[i + 1] if i + 1 < len(order) else DONE


def prev_step(step: str, request=None) -> str:
    order = steps(request)
    if step not in order or order.index(step) == 0:
        return ""
    return order[order.index(step) - 1]


# --- Step data ---------------------------------------------------------------------------


def homes(user) -> list:
    from community.models import Ownership

    person = person_of(user)
    if person is None:
        return []
    with system_access("owner setup: homes"):
        return [
            o.lot
            for o in Ownership.objects.active()
            .filter(person=person)
            .select_related("lot")
            .order_by("start_date", "pk")
        ]


def texts_offered(request, *, practice: bool = False) -> bool:
    """Urgent texts show only while the board has them on AND a provider is
    connected (owner 2026-12-19). A practice run shows what a new owner would
    see, whatever the board member's own permissions (catch-up #331)."""
    from comms import sms

    try:
        if not (sms.available(request) and sms.can_send()):
            return False
        return practice or policy.can(request.user, "sms.opt_in")
    except Exception:  # a missing provider never breaks the step
        return False


def suggested_text_number(user) -> str:
    """The sign-in phone (D164) when there is one, else the person's own
    first phone: prefilled, never sent anywhere until the owner asks."""
    from accounts import phone_signin
    from core import phones

    with system_access("owner setup: phone"):
        row = phone_signin.method_of(user)
    if row is not None and row.number:
        return phones.display(row.number)
    from community import services as community

    number = community.own_first_phone(user)
    return phones.display(number) if number else ""


def household_autopay(user, lot) -> dict | None:
    """Someone in the household already pays this home automatically: the
    kind of method only ("bank account", "card"), and who (their name), so
    the step says "you're covered" instead of offering a second set-up."""
    from payments import autopay as auto
    from payments.models import AutopayType

    try:
        info = auto.for_payer(user, lot)
    except Exception:  # autopay unavailable: the step shows the plain options
        return None
    # Only autopay that is on covers the home; a paused one is not "covered".
    if not info or info.get("status") != auto.ON:
        return None
    st = auto.state(auto._current_account(lot.pk).pk)
    who = ""
    if st.method is not None and st.method.person_id:
        with system_access("owner setup: who pays"):
            payer = Person.objects.filter(pk=st.method.person_id).first()
        me = person_of(user)
        if payer is not None and (me is None or payer.pk != me.pk):
            who = payer.display_name
    kind = ""
    if st.method is not None:
        kind = "bank account" if st.method.method_type == AutopayType.BANK else "card"
    return {"who": who, "kind": kind, "schedule": info.get("schedule_text", "")}


def autopay_pending(user, lot) -> str:
    """ "waiting" while a bank account is being verified (the step offers no second
    set-up), "paused" after a payment didn't go through (setting up again is what
    starts it), else "" (0.238.0 review, SIR-003)."""
    from payments import autopay as auto

    try:
        info = auto.for_payer(user, lot)
    except Exception:  # autopay unavailable: the step shows the plain options
        return ""
    if not info or info["status"] == auto.ON:
        return ""
    if info["waiting"]:
        return "waiting"
    return "" if info["status"] == auto.OFF else "paused"


def pay_cards(lot) -> list[dict]:
    """The autopay cost cards (owner 2026-12-15): Bank, Debit, Credit with
    the monthly amount, the surcharge and the HOA's costs, one Cheapest;
    never the payment supplier's name. The same cards as My account's."""
    from payments import autopay as auto
    from payments import hub

    try:
        return hub._autopay_cards(auto._monthly_cents())
    except Exception:  # no schedule yet: the step shows its link to My account
        return []


# --- The board's table and the reminder ------------------------------------------------


def board_rows() -> list[dict]:
    """Owner setup on Roll-out: each owner who started, which steps are done
    (times only), and whether they finished. Never what anyone chose."""
    with system_access("owner setup: board table"):
        rows = list(OwnerSetupProgress.objects.select_related("person").order_by("-last_step_at"))
    out = []
    for r in rows:
        out.append(
            {
                "person": r.person,
                "started": r.started_at,
                "home": r.home_at,
                "reach": r.reach_at,
                "pay": r.pay_at,
                "helper": r.helper_at,
                "finished": r.finished_at,
                "last": r.last_step_at,
                "reminded": r.reminded_at,
            }
        )
    return out


def reminder_needed(args, user=None) -> bool:
    """Whether this owner still has setup steps left and was not reminded
    (``core.reminders``)."""
    with system_access("owner setup: reminder still needed"):
        return OwnerSetupProgress.objects.filter(
            pk=args[0], finished_at__isnull=True, reminded_at__isnull=True
        ).exists()


def remind_stalled(now=None) -> int:
    """One reminder email to each owner who stopped partway a week ago or
    more and was not reminded yet. Returns how many."""
    from django.conf import settings
    from django.core.mail import send_mail
    from django.urls import reverse

    from comms import mailhold
    from core import reminders
    from core.email import signin_mail

    now = now or timezone.now()
    cutoff = now - datetime.timedelta(days=REMIND_AFTER_DAYS)
    with system_access("owner setup: reminders"):
        rows = list(
            OwnerSetupProgress.objects.filter(
                finished_at__isnull=True, reminded_at__isnull=True, last_step_at__lte=cutoff
            ).select_related("person", "person__user")
        )
    n = failed = 0
    for row in rows:
        user = row.person.user
        # Only someone who may still use the wizard (still an owner on a deed).
        if user is None or not user.is_active or not user.email or not may_use(user):
            continue
        # Finished, or reminded by another run, while the others' emails went.
        if not reminders.still(reminders.ref("owner_setup", row.pk)):
            continue
        link = settings.PORTAL_BASE_URL + reverse("owner_setup")
        try:
            # Account mail while sign-ups are open: the pre-launch message hold lets it
            # through like the invitation that brought them (D-GOLIVE-SIGNUP).
            with signin_mail(mailhold.active() and mailhold.signups_open()):
                send_mail(
                    subject=f"Finish setting up your {settings.SITE_NAME} account",
                    message=(
                        "You started setting up your account but didn't quite finish. It takes "
                        "a couple of minutes: how we reach you, and paying automatically if you "
                        f"like.\n\nPick up where you left off: {link}\n\n"
                        "This is the only reminder we'll send."
                    ),
                    from_email=None,
                    recipient_list=[user.email],
                )
        except Exception as exc:
            logger.warning("owner_setup.remind_failed", extra={"exc_type": type(exc).__name__})
            failed += 1
            continue
        with system_access("owner setup: reminded"):
            OwnerSetupProgress.objects.filter(pk=row.pk).update(reminded_at=now)
        n += 1
    if n:
        from audit.services import record_event

        record_event("owner_setup.reminded", metadata={"count": n})
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} setup reminder(s) failed")
    return n

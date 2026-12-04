"""About this approval: the wording printed on every ARC approval, and the
owner's acknowledgment of it (D-ARC-ACK, owner 2026-12-04).

* **The wording** (``ApprovalNoticeVersion``): board-editable (``arc.configure``)
  on ARC approval wording, with a citation; every save is a new append-only
  row (audit ``arc.approval_notice_saved``, ids only), the newest is used.
  ``{association}`` is the association's legal name. Until the board saves
  its own, the owner-approved default below is used (written as the first
  version the first time an approval needs it).
* **Each approval keeps its wording** (``DecisionNotice``): an approval
  (approved, approved with conditions, approved pending a township permit,
  the full approval after the permit, an appeal or deemed approval) records
  the version and the filled text with the decision. The letter, the email
  and the request page always show that stored text, so a later edit never
  changes what an earlier letter said.
* **Acknowledgment** (``ApprovalAcknowledgement``): on the request page, a
  signed-in owner of that home (``arc.services.owns_lot``) checks "I have read
  and understand this" and presses Acknowledge. One owner's acknowledgment
  covers the home. Append-only (who, when, decision, wording); audit
  ``arc.approval_acknowledged`` with ids only. It blocks nothing else (owner
  2026-12-04 asked only for the acknowledgment).
* **Reminders** (``ApprovalReminder``): the daily job (paused on the test box)
  emails the letter again every ``arc.approval_reminder_days`` (3) while
  nobody acknowledged it, to the owners who owned the home at the decision
  and still do (a new owner is never nagged). Stops on acknowledgment, when
  the request is withdrawn or completed, when a later decision replaced the
  approval, when the home is sold, or when a board member stops them.
* **The board** sees "Approval not acknowledged: <home>" on My items after
  ``arc.approval_unacknowledged_days`` (30), or at once for a home whose
  owners have no email, with Stop reminders (``ApprovalReminderStop``, audit
  ``arc.approval_reminders_stopped``). A home whose owners have no email gets
  one paper letter through Paper mail (My items asks the board to send the
  decision letter by mail once; never repeated).
"""

from __future__ import annotations

import datetime
import logging
import re

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.scoping import system_access

logger = logging.getLogger(__name__)

# The owner-approved wording (owner 2026-12-04). ``{association}`` is the
# association's legal name from the community profile.
DEFAULT_TEXT = (
    "The {association}, through its Architectural Review Committee or Board, has approved "
    "this project as described in the plans you submitted. This approval means only that "
    "the project meets the Association's architectural standards under the Declaration.\n\n"
    "This approval is not a building permit. It does not replace or waive any township, "
    "county or state law, ordinance, code or permit requirement. As the homeowner, you are "
    "responsible for obtaining every required permit and inspection, and for making sure the "
    "work complies with all of those requirements and with the plans approved here.\n\n"
    "The Association does not review plans for engineering, safety or code compliance and "
    "accepts no responsibility for them. If any part of the work does not comply with an "
    "applicable law, ordinance, code or permit, or with this approval, you may be required "
    "to correct or remove it at your own expense, even though the Association approved it."
)
HEADING = "About this approval"
CHECKBOX = "I have read and understand this"
MAX_LENGTH = 4000
PLACEHOLDERS = {"association": "The association's legal name"}
_TOKEN = re.compile(r"\{([a-z_]+)\}")

APPROVALS = frozenset({"approved", "approved_with_conditions", "approved_pending_permit"})
# The states where reminders no longer make sense: closed.
CLOSED_STATES = frozenset({"withdrawn", "completed"})
EMAIL, PAPER = "email", "paper"
ABOUT = "arc_ack"  # core.email.mail_about tag of a reminder


class NoticeError(ValueError):
    """A refusal with a message safe to show."""


# --- The wording -----------------------------------------------------------------------


def current_version():
    """The newest wording; the default is saved as the first version the
    first time it is needed (no person: ``saved_by`` empty)."""
    from arc.models import ApprovalNoticeVersion

    row = ApprovalNoticeVersion.objects.order_by("-saved_at", "-id").first()
    if row is None:
        row = ApprovalNoticeVersion.objects.create(text=DEFAULT_TEXT)
    return row


def current_text() -> str:
    """What the page shows in the editor (the board's newest, else the default)."""
    from arc.models import ApprovalNoticeVersion

    row = ApprovalNoticeVersion.objects.order_by("-saved_at", "-id").first()
    return row.text if row else DEFAULT_TEXT


def current_citation() -> str:
    from arc.models import ApprovalNoticeVersion

    row = ApprovalNoticeVersion.objects.order_by("-saved_at", "-id").first()
    return row.citation if row else ""


def history(limit: int = 20) -> list:
    from arc.models import ApprovalNoticeVersion

    return list(
        ApprovalNoticeVersion.objects.select_related("saved_by").order_by("-saved_at", "-id")[
            :limit
        ]
    )


def fill(text: str) -> str:
    """``{association}`` -> the association's legal name (plain substitution)."""
    from community.models import CommunityProfile

    values = {"association": CommunityProfile.get().legal_name or "Association"}
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def save(*, text: str, citation: str, actor, request=None):
    """A new version of the wording (board, ``arc.configure``). Later
    approvals use it; earlier ones keep theirs."""
    from arc.models import ApprovalNoticeVersion
    from audit.services import record_event
    from core.policy import require

    require(actor, "arc.configure")
    text = (text or "").replace("\r\n", "\n").strip()
    citation = " ".join((citation or "").split())
    if not text:
        raise NoticeError("Write the wording before saving it.")
    if len(text) > MAX_LENGTH:
        raise NoticeError(f"Keep the wording under {MAX_LENGTH:,} characters.")
    if not citation:
        raise NoticeError("Cite where this comes from (e.g. a board resolution or Declaration §9).")
    if len(citation) > 200:
        raise NoticeError("Keep the citation under 200 characters.")
    unknown = sorted({m.group(1) for m in _TOKEN.finditer(text)} - set(PLACEHOLDERS))
    if unknown:
        raise NoticeError(
            "These placeholders aren't known: " + ", ".join("{" + u + "}" for u in unknown) + "."
        )
    row = ApprovalNoticeVersion.objects.create(text=text, citation=citation, saved_by=actor)
    record_event(
        "arc.approval_notice_saved",
        actor=actor,
        request=request,
        target=row,
        metadata={"version_id": row.pk},
    )
    return row


def record_for(decision):
    """With an approval decision (same transaction): the wording it is sent
    with. None for other outcomes."""
    from arc.models import DecisionNotice

    if decision.outcome not in APPROVALS:
        return None
    version = current_version()
    return DecisionNotice.objects.create(
        decision=decision, version=version, text=fill(version.text)
    )


def notice_for(decision):
    from arc.models import DecisionNotice

    if getattr(decision, "pk", None) is None:
        return None
    return DecisionNotice.objects.filter(decision_id=decision.pk).first()


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]


# --- Which approval, who, and whether it is acknowledged ---------------------------------


def latest_decision(req):
    from arc.models import Decision

    return Decision.objects.filter(request_id=req.pk).order_by("-decided_at", "-id").first()


def current_approval(req):
    """The request's latest decision when it is an approval sent with the
    wording (else None: a denial, a later decision, or a decision made before
    the wording existed)."""
    decision = latest_decision(req)
    if decision is None or decision.outcome not in APPROVALS:
        return None
    return decision if notice_for(decision) else None


def acknowledgement_for(decision):
    """The acknowledgment that covers ``decision``: its own, or one of an
    earlier approval of the same request sent with exactly the same wording
    (the full approval after a permit needs no second acknowledgment)."""
    from arc.models import ApprovalAcknowledgement, DecisionNotice

    own = ApprovalAcknowledgement.objects.filter(decision_id=decision.pk).first()
    if own is not None:
        return own
    notice = notice_for(decision)
    if notice is None:
        return None
    same = DecisionNotice.objects.filter(
        decision__request_id=decision.request_id, text=notice.text, decision__pk__lt=decision.pk
    ).values_list("decision_id", flat=True)
    return (
        ApprovalAcknowledgement.objects.filter(decision_id__in=list(same))
        .order_by("created_at", "id")
        .first()
    )


def _owners_on(lot_id: int, on: datetime.date) -> list[int]:
    from community.models import Ownership

    with system_access("ARC approval: owners"):
        return list(
            dict.fromkeys(
                Ownership.objects.active(on)
                .filter(lot_id=lot_id)
                .order_by("start_date", "pk")
                .values_list("person_id", flat=True)
            )
        )


def owners_still(req, decision) -> list[int]:
    """The people who owned the home when the approval was decided and
    still own it today (a new owner is never reminded)."""
    then = _owners_on(req.lot_id, timezone.localdate(decision.decided_at))
    now = set(_owners_on(req.lot_id, timezone.localdate()))
    return [p for p in then if p in now]


def sold(req, decision) -> bool:
    return not owners_still(req, decision)


def stopped(decision):
    from arc.models import ApprovalReminderStop

    return ApprovalReminderStop.objects.filter(decision_id=decision.pk).first()


def waiting(req):
    """The approval waiting for an acknowledgment (reminders and My items),
    or None: acknowledged, closed, replaced, or the home sold."""
    if req.state in CLOSED_STATES:
        return None
    decision = current_approval(req)
    if decision is None or acknowledgement_for(decision) is not None:
        return None
    if sold(req, decision):
        return None
    return decision


def addresses(person_ids) -> list[str]:
    """Each owner's email addresses (login, else on file, and notice
    copies), once each."""
    from arc.notify import _addresses
    from community.models import Person

    out: list[str] = []
    with system_access("ARC approval: addresses"):
        people = Person.objects.filter(pk__in=list(person_ids)).select_related("user")
        for person in people:
            for a in _addresses(person):
                if a.lower() not in {x.lower() for x in out}:
                    out.append(a)
    return out


def has_email(req, decision) -> bool:
    return bool(addresses(owners_still(req, decision)))


# --- Acknowledging ---------------------------------------------------------------------


def may_acknowledge(user, req) -> bool:
    from arc.services import owns_lot
    from core.policy import can

    return can(user, "arc.submit") and owns_lot(user, req)


def acknowledge(req, *, read: bool, actor, request=None):
    """A signed-in owner of the home acknowledges the current approval's
    wording. The caller fetched ``req`` through the owner's scoped queryset
    (out of scope: 404)."""
    from django.core.exceptions import PermissionDenied

    from arc.models import ApprovalAcknowledgement
    from audit.services import record_event
    from community.models import Ownership

    if not may_acknowledge(actor, req):
        # Only an owner of this home: never the board for them, a tenant or
        # a former owner.
        raise PermissionDenied
    decision = current_approval(req)
    if decision is None:
        raise NoticeError("There is no approval to acknowledge.")
    if acknowledgement_for(decision) is not None:
        raise NoticeError("This approval is already acknowledged.")
    if not read:
        raise NoticeError(f"Check “{CHECKBOX}” first.")
    with system_access("ARC approval: the owner acknowledging"):
        ownership = (
            Ownership.objects.active()
            .filter(lot_id=req.lot_id, person__user=actor)
            .select_related("person")
            .first()
        )
    if ownership is None:
        raise PermissionDenied
    try:
        with transaction.atomic():
            ack = ApprovalAcknowledgement.objects.create(
                decision=decision,
                notice=notice_for(decision),
                lot_id=req.lot_id,
                person=ownership.person,
                user=actor,
            )
            record_event(
                "arc.approval_acknowledged",
                actor=actor,
                request=request,
                target=req,
                metadata={
                    "decision_id": decision.pk,
                    "version_id": ack.notice.version_id,
                    "lot_id": req.lot_id,
                },
            )
    except IntegrityError:
        raise NoticeError("This approval is already acknowledged.") from None
    return ack


# --- Reminders -------------------------------------------------------------------------


def reminders(decision) -> list:
    from arc.models import ApprovalReminder

    return list(ApprovalReminder.objects.filter(decision_id=decision.pk).order_by("number"))


def _last_sent(decision) -> datetime.datetime:
    sent = [r.sent_at for r in reminders(decision) if r.channel == EMAIL]
    return max([decision.decided_at, *sent])


def reminder_due(req, decision, today: datetime.date | None = None) -> bool:
    from community.rules import rule

    if stopped(decision):
        return False
    today = today or timezone.localdate()
    days = rule("arc.approval_reminder_days") or 3
    return timezone.localdate(_last_sent(decision)) + datetime.timedelta(days=days) <= today


def board_item_due(req, decision, today: datetime.date | None = None) -> bool:
    """Whether the board is asked about it now: after the set number of
    days, or at once when the owners have no email."""
    from community.rules import rule

    if stopped(decision):
        return False
    if not has_email(req, decision):
        return True
    today = today or timezone.localdate()
    days = rule("arc.approval_unacknowledged_days") or 30
    return timezone.localdate(decision.decided_at) + datetime.timedelta(days=days) <= today


def letter_pdf(req, decision) -> bytes:
    from arc.services import decision_letter

    with system_access("ARC approval: the letter"):
        return decision_letter(req, decision)


def letter_filename(req, decision) -> str:
    return f"arc-decision-{req.pk}-{decision.pk}.pdf"


def _reminder_email(req, decision, notice) -> tuple[str, str]:
    from django.conf import settings
    from django.urls import reverse

    from core.site_name import short_name
    from core.text import single_line

    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "…"
    day = timezone.localtime(decision.decided_at)
    home = req.lot.street_address if req.lot.street_address else ""
    at = f" at {home}" if home else ""
    link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk]) + "#approval-notice"
    subject = f"[{short_name()}] Reminder: please acknowledge the approval of “{short_title}”"
    body = (
        f"Your architectural request “{title}”{at} was approved on {day:%B} {day.day}, "
        f"{day.year}. Nobody from your home has acknowledged the approval yet.\n\n"
        "What to do: sign in, read “About this approval” on the request's page, check "
        f"“{CHECKBOX}” and press Acknowledge:\n{link}\n\n"
        f"{HEADING}\n\n{notice.text}\n\n"
        "The decision letter is attached (PDF). This reminder is sent every few days until "
        f"someone from your home acknowledges it.\n\n-- \n{settings.SITE_NAME}"
    )
    return subject[:200], body


def send_reminder(req, decision) -> int:
    """Email the reminder (the letter attached) to the owners then and now.
    Returns how many messages went."""
    from django.core.mail import EmailMessage, get_connection

    from arc.models import ApprovalReminder
    from core.email import NOTICE, mail_about, mail_kind

    targets = addresses(owners_still(req, decision))
    if not targets:
        return 0
    notice = notice_for(decision)
    subject, body = _reminder_email(req, decision, notice)
    data = letter_pdf(req, decision)
    number = len(reminders(decision)) + 1
    try:
        reminder = ApprovalReminder.objects.create(
            decision=decision, number=number, channel=EMAIL, recipients=len(targets)
        )
    except IntegrityError:
        return 0  # another run sent this one
    connection = get_connection(fail_silently=False)
    sent = 0
    for address in targets:
        message = EmailMessage(subject, body, None, [address], connection=connection)
        message.attach(letter_filename(req, decision), data, "application/pdf")
        try:
            with mail_kind(NOTICE), mail_about(ABOUT, decision.pk):
                sent += message.send()
        except Exception:  # one bad address never stops the rest
            logger.warning("arc.approval_reminder_email_failed", extra={"decision_id": decision.pk})
    from audit.services import record_event

    record_event(
        "arc.approval_reminded",
        target=req,
        metadata={"decision_id": decision.pk, "number": reminder.number, "emailed": sent},
    )
    return sent


def requests_waiting(lot_ids=None) -> list:
    """Every request with an approval waiting for an acknowledgment (system
    view: the job and My items filter by who may see it)."""
    from django.db.models import Exists, OuterRef

    from arc.models import ApprovalAcknowledgement, ArcRequest, DecisionNotice

    with system_access("ARC approvals waiting"):
        ids = set(
            DecisionNotice.objects.filter(decision__outcome__in=APPROVALS)
            .exclude(decision__request__state__in=CLOSED_STATES)
            .exclude(
                Exists(ApprovalAcknowledgement.objects.filter(decision_id=OuterRef("decision_id")))
            )
            .values_list("decision__request_id", flat=True)
        )
        if not ids:
            return []
        reqs = ArcRequest.objects.filter(pk__in=ids).select_related("lot").order_by("pk")
        if lot_ids is not None:
            reqs = reqs.filter(lot_id__in=list(lot_ids))
        reqs = list(reqs)
    out = []
    for req in reqs:
        with system_access("ARC approvals waiting"):
            decision = waiting(req)
        if decision is not None:
            out.append((req, decision))
    return out


def run_reminders(today: datetime.date | None = None) -> dict:
    """Daily: email the reminders that are due. One request's failure never
    stops the rest."""
    today = today or timezone.localdate()
    reminded = emailed = 0
    for req, decision in requests_waiting():
        try:
            with system_access("ARC approval reminders"):
                if not reminder_due(req, decision, today):
                    continue
                n = send_reminder(req, decision)
        except Exception:
            logger.exception("arc.approval_reminder_failed", extra={"request_id": req.pk})
            continue
        if n:
            reminded += 1
            emailed += n
    return {"reminded": reminded, "emailed": emailed}


def stop_reminders(req, *, actor, request=None):
    """A board member stops the reminders (``arc.configure``; never on
    their own home or a neighboring one). Audited."""
    from arc.models import ApprovalReminderStop
    from arc.services import _refuse_recused
    from audit.services import record_event
    from core.policy import require

    require(actor, "arc.configure")
    _refuse_recused(actor, req, "stop_approval_reminders", request, NoticeError)
    decision = waiting(req)
    if decision is None:
        raise NoticeError("Nothing is waiting: the approval is acknowledged or closed.")
    if stopped(decision):
        raise NoticeError("The reminders are already stopped.")
    if not board_item_due(req, decision):
        raise NoticeError("The reminders can be stopped once the board is asked about them.")
    try:
        with transaction.atomic():
            row = ApprovalReminderStop.objects.create(decision=decision, stopped_by=actor)
            record_event(
                "arc.approval_reminders_stopped",
                actor=actor,
                request=request,
                target=req,
                metadata={"decision_id": decision.pk},
            )
    except IntegrityError:
        raise NoticeError("The reminders are already stopped.") from None
    return row


def paper_letter_sent(decision) -> bool:
    """Whether the decision letter went by Paper mail (Send by mail)."""
    from comms.models import Mailing

    with system_access("ARC approval: paper letter"):
        return Mailing.objects.filter(
            shared_values__document__kind="arc_decision",
            shared_values__document__key=str(decision.pk),
        ).exists()


# --- What the pages show ---------------------------------------------------------------


def page_context(user, req) -> dict:
    """The request page's "About this approval" card."""
    from arc.services import is_recused
    from core.policy import can

    decision = current_approval(req)
    if decision is None:
        return {"approval_notice": None}
    notice = notice_for(decision)
    ack = acknowledgement_for(decision)
    staff = can(user, "arc.view_all") and not is_recused(user, req)
    out = {
        "approval_notice": notice,
        "approval_decision": decision,
        "approval_ack": ack,
        "approval_ack_name": _name(ack) if ack else "",
        "approval_paragraphs": paragraphs(notice.text),
        "approval_checkbox": CHECKBOX,
        "can_acknowledge": ack is None
        and req.state not in CLOSED_STATES
        and may_acknowledge(user, req),
        "approval_staff": staff,
    }
    if staff and ack is None:
        stop = stopped(decision)
        out.update(
            {
                "approval_reminders": len([r for r in reminders(decision) if r.channel == EMAIL]),
                "approval_stopped": stop,
                "approval_stopped_name": _user_name(stop.stopped_by_id) if stop else "",
                "approval_waiting": waiting(req) is not None,
                "approval_sold": sold(req, decision),
                "can_stop_reminders": (
                    stop is None
                    and can(user, "arc.configure")
                    and waiting(req) is not None
                    and board_item_due(req, decision)
                ),
                "approval_no_email": not has_email(req, decision),
            }
        )
    return out


def _name(ack) -> str:
    from community.models import Person

    with system_access("ARC approval: who acknowledged"):
        person = Person.objects.filter(pk=ack.person_id).first()
    return person.display_name if person else "An owner"


def _user_name(user_id) -> str:
    from community.models import Person

    with system_access("ARC approval: who stopped"):
        person = Person.objects.filter(user_id=user_id).first()
    return person.display_name if person else "A board member"


def decision_notices(req) -> dict:
    """Decision id -> the wording it was sent with (the Decisions list)."""
    from arc.models import DecisionNotice

    return {
        n.decision_id: paragraphs(n.text)
        for n in DecisionNotice.objects.filter(decision__request_id=req.pk)
    }


def my_items(user) -> list:
    """My items (core/my_items.py): the owner side's "Acknowledge the
    approval", and the board's "Approval not acknowledged" and the one paper
    letter for a home whose owners have no email."""
    from django.urls import reverse

    from arc.services import is_recused, owns_lot
    from core.dates import short_date
    from core.my_items import Item
    from core.policy import can, roles_for

    out = []
    board = can(user, "arc.configure")
    mail = can(user, "mail.print")
    owner = can(user, "arc.submit")
    if not (owner or board or mail):
        return out
    waiting_now = requests_waiting()  # one query when nothing waits
    if owner and waiting_now:
        owned = set(roles_for(user).owned_lot_ids)
        for req, _decision in waiting_now:
            if req.lot_id not in owned or not owns_lot(user, req):
                continue
            out.append(
                Item(
                    "My home",
                    f"Acknowledge the approval of request #{req.pk}",
                    f"{req.title}: read \u201cAbout this approval\u201d and acknowledge it",
                    reverse("arc_detail", args=[req.pk]) + "#approval-notice",
                    "warning",
                    nav="arc_list?mine=1",
                    icon="check-circle",
                )
            )
    if not (board or mail):
        return out
    for req, decision in waiting_now:
        if is_recused(user, req):
            continue
        with system_access("ARC approvals: board items"):
            no_email = not has_email(req, decision)
            is_stopped = stopped(decision) is not None
            due = board_item_due(req, decision)
            paper_done = paper_letter_sent(decision) if no_email and mail else True
        url = reverse("arc_detail", args=[req.pk])
        if mail and no_email and not paper_done and not is_stopped:
            out.append(
                Item(
                    "Paper mail",
                    f"Mail the approval letter: {req.lot.label}",
                    f"Request #{req.pk} · {req.title}: no owner of the home has an email. Send "
                    "the decision letter by mail once (Decisions, Send by mail).",
                    url + "#approval-notice",
                    "warning",
                    timezone.localdate(decision.decided_at),
                )
            )
        if board and due:
            out.append(
                Item(
                    "Architectural review",
                    f"Approval not acknowledged: {req.lot.label}",
                    f"Request #{req.pk} · {req.title}: approved "
                    f"{short_date(timezone.localdate(decision.decided_at))}; no owner has "
                    "acknowledged it. Reminders go on until you stop them.",
                    url + "#approval-notice",
                    "warning",
                    action_label="Stop reminders",
                    action_url=url + "#approval-notice",
                )
            )
    return out

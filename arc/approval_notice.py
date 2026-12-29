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
  and still do (a new owner is never nagged). Stops after ``MAX_REMINDERS``
  emails (the page says so, and the owner can still acknowledge), on
  acknowledgment, when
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
# Owner 2026-12-12: the page's button and the emails' link button.
ACK_BUTTON = "Acknowledge Approval"


def _ack_link(req) -> str:
    from django.conf import settings
    from django.urls import reverse

    return settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk]) + "#approval-notice"


MAX_LENGTH = 4000
PLACEHOLDERS = {"association": "The association's legal name"}
_TOKEN = re.compile(r"\{([a-z_]+)\}")

APPROVALS = frozenset({"approved", "approved_with_conditions", "approved_pending_permit"})
# The states where reminders no longer make sense: closed.
CLOSED_STATES = frozenset({"withdrawn", "completed"})
EMAIL = "email"  # the only reminder channel: paper goes once through Paper mail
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
    if "**" in text:
        # The letter would print it differently (review N1): plain text only.
        raise NoticeError("Write plain text: ** is not allowed.")
    before = current_text()
    row = ApprovalNoticeVersion.objects.create(text=text, citation=citation, saved_by=actor)
    record_event(
        "arc.approval_notice_saved",
        actor=actor,
        request=request,
        target=row,
        metadata={"version_id": row.pk},
    )
    _tell_board(before, row, actor)
    return row


def _tell_board(before: str, row, actor) -> None:
    """Owner 2026-12-04 (review L4): one board member changes the wording,
    and the whole board is emailed the old and the new wording."""
    from django.urls import reverse

    from core.delayed import tell_board

    who = _user_name(actor.pk)
    body = (
        f"{who} changed the \u201c{HEADING}\u201d wording printed on every ARC approval "
        f"(citation: {row.citation}). Approvals from now on use the new wording; earlier "
        "approvals keep theirs.\n\n"
        f"Before:\n\n{before}\n\nNow:\n\n{row.text}"
    )
    tell_board("ARC approval wording changed", body, reverse("arc_approval_wording"))


def record_for(decision):
    """With an approval decision (same transaction): the wording it is sent
    with. None for other outcomes."""
    from arc.models import DecisionNotice

    if decision.outcome not in APPROVALS:
        return None
    version = current_version()
    return DecisionNotice.objects.create(
        decision=decision, version=version, text=fill(version.text), ack_box=True
    )


def notice_for(decision):
    from arc.models import DecisionNotice

    if getattr(decision, "pk", None) is None:
        return None
    return DecisionNotice.objects.filter(decision_id=decision.pk).first()


def paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]


# --- Which approval, who, and whether it is acknowledged ---------------------------------

# Reminders pause while the owner appeals the approval (review L2).
PAUSED_STATES = frozenset({"appeal"})
WEEKLY = 7  # owner 2026-12-04 (review M4): every few days for the first weeks, then weekly
MAX_REMINDERS = 12  # about seven weeks at every 3 days, then they end (#655)
STOP_ENDED = "Take off the board's list"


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


def _same_wording_decisions(decision) -> list[int]:
    """This decision and the earlier approvals of the same request sent with
    exactly the same wording."""
    from arc.models import DecisionNotice

    notice = notice_for(decision)
    if notice is None:
        return [decision.pk]
    return list(
        DecisionNotice.objects.filter(
            decision__request_id=decision.request_id,
            text=notice.text,
            decision__pk__lte=decision.pk,
        ).values_list("decision_id", flat=True)
    ) or [decision.pk]


def acknowledgement_for(decision):
    """The acknowledgment that covers ``decision``: its own, or one of an
    earlier approval of the same request sent with exactly the same wording
    (the full approval after a permit needs no second acknowledgment)."""
    from arc.models import ApprovalAcknowledgement

    return (
        ApprovalAcknowledgement.objects.unscoped("acknowledgement for: ARC acknowledgements")
        .filter(decision_id__in=_same_wording_decisions(decision))
        .order_by("created_at", "id")
        .first()
    )


def stopped(decision):
    """The board's stop that covers ``decision``: its own, or one on an
    earlier approval of the same request with the same wording (review L1)."""
    from arc.models import ApprovalReminderStop

    return (
        ApprovalReminderStop.objects.filter(decision_id__in=_same_wording_decisions(decision))
        .order_by("created_at", "id")
        .first()
    )


def _active_on(rows, on: datetime.date) -> list[int]:
    """Person ids of the ownership rows active on ``on`` (Ownership.active's
    rule: started on or before, not ended on or before), oldest first."""
    out = []
    for r in rows:
        active = r["start_date"] <= on and (r["end_date"] is None or r["end_date"] > on)
        if active and r["person_id"] not in out:
            out.append(r["person_id"])
    return out


def _ownerships(lot_ids) -> dict[int, list[dict]]:
    from community.models import Ownership

    with system_access("ARC approval: owners"):
        rows = list(
            Ownership.objects.filter(lot_id__in=list(lot_ids))
            .order_by("start_date", "pk")
            .values("lot_id", "person_id", "start_date", "end_date")
        )
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["lot_id"], []).append(r)
    return out


def _still(rows, req, decision, today=None) -> list[int]:
    today = today or timezone.localdate()
    then = _active_on(rows, timezone.localdate(decision.decided_at))
    now = set(_active_on(rows, today))
    return [p for p in then if p in now and _their_time(p, rows, req, today)]


def _their_time(person_id, rows, req, today) -> bool:
    """Whether the request was made in this person's own time in the home, so
    they may open it: somebody who bought the home while it was in review
    can't (``ArcRequest.scope_for_owner``), and is never told of it."""
    if person_id == req.applicant_id:
        return True
    made = timezone.localdate(req.created_at)
    if any(
        r["person_id"] == person_id
        and r["start_date"] < made
        and (r["end_date"] is None or r["end_date"] > today)
        for r in rows
    ):
        return True
    # A deed recorded since, or a sale on the day itself: the scoping's rule.
    from arc.models import ArcRequest
    from community.models import Person
    from core.policy import community_roles_of

    with system_access("ARC approval: owners when the request was made"):
        roles = community_roles_of(Person.objects.get(pk=person_id))
        return ArcRequest.scope_for_owner(ArcRequest.objects.filter(pk=req.pk), roles).exists()


def owners_still(req, decision) -> list[int]:
    """The people who owned the home when the request was made and when it was
    decided, and still own it today (a new owner is never told or reminded)."""
    return _still(_ownerships([req.lot_id]).get(req.lot_id, []), req, decision)


def sold(req, decision) -> bool:
    return not owners_still(req, decision)


def email_targets(person_ids, *, consent_needed: bool = True) -> dict[int, list[str]]:
    """Person id -> the addresses an official notice may be emailed to
    (D44, owner 2026-12-04 review H1): the email on file (login or not,
    D-NOLOGIN) of an owner who agreed to notices by email, plus their consented notice copies;
    never an address with a hard bounce (or complaint) since it was last
    cleared (review M3). Everyone else gets paper. A few queries for any
    number of people. ``consent_needed`` False: also people who did not choose
    email (an applicant, about their own request)."""
    from comms import bounces
    from comms.models import BLOCKING_BOUNCES, EmailBounce, EmailBounceClear
    from community.models import ContactMethod, ContactMethodKind, ContactProfile, Person

    ids = [i for i in dict.fromkeys(person_ids) if i]
    if not ids:
        return {}
    with system_access("ARC approval: who chose email"):
        consent = set(
            ContactProfile.objects.filter(
                person_id__in=ids, electronic_notice_consent=True
            ).values_list("person_id", flat=True)
        )
        if not consent_needed:
            consent = set(ids)
        if not consent:
            return {}
        # D-NOLOGIN (owner 2026-12-17): the email on file, login or not.
        from community.services import email_on_file

        people = [
            (p.pk, address)
            for p in Person.objects.filter(pk__in=consent).select_related("user")
            if (address := email_on_file(p))
        ]
        copies: dict[int, list[str]] = {}
        for pid, value in ContactMethod.objects.filter(
            person_id__in=[p for p, _ in people], kind=ContactMethodKind.EMAIL, notices=True
        ).values_list("person_id", "value"):
            copies.setdefault(pid, []).append(value)
        wanted: dict[int, list[str]] = {}
        for pid, login in people:
            out: list[str] = []
            for a in [login, *copies.get(pid, [])]:
                if a and a.lower() not in [x.lower() for x in out]:
                    out.append(a)
            wanted[pid] = out
        hashes = {bounces.address_hash(a) for addrs in wanted.values() for a in addrs}
        bounced: dict[str, datetime.datetime] = {}
        for h, at in EmailBounce.objects.filter(
            address_hash__in=hashes, kind__in=BLOCKING_BOUNCES
        ).values_list("address_hash", "received_at"):
            bounced[h] = max(at, bounced.get(h, at))
        cleared: dict[tuple, datetime.datetime] = {}
        if bounced:
            for pid, h, at in EmailBounceClear.objects.filter(
                address_hash__in=list(bounced)
            ).values_list("person_id", "address_hash", "cleared_at"):
                cleared[(pid, h)] = max(at, cleared.get((pid, h), at))
    result: dict[int, list[str]] = {}
    for pid, addrs in wanted.items():
        good = []
        for a in addrs:
            h = bounces.address_hash(a)
            last = bounced.get(h)
            if last is not None and not (cleared.get((pid, h)) and cleared[(pid, h)] > last):
                continue
            good.append(a)
        if good:
            result[pid] = good
    return result


class Waiting:
    """One approval waiting for its home's acknowledgment, with everything
    the job, My items and the page need, read in a fixed number of queries
    for any number of approvals (review M2)."""

    def __init__(self, req, decision, notice, owners, targets, stop, paper_sent, sent):
        self.req = req
        self.decision = decision
        self.notice = notice
        self.owners = owners  # owners then and still now
        self.targets = targets  # person id -> addresses (D44, no bounces)
        self.stop = stop
        self.paper_sent = paper_sent
        self.sent = sent  # [(number, sent_at)] of the email reminders

    @property
    def has_email(self) -> bool:
        return bool(self.targets)

    @property
    def needs_paper(self) -> bool:
        """Some owner gets paper (chose post, no login, or the address
        bounced): the letter goes once by Paper mail."""
        return any(p not in self.targets for p in self.owners)

    @property
    def paused(self) -> bool:
        return self.req.state in PAUSED_STATES

    @property
    def ended(self) -> bool:
        """Every reminder went out: no more are emailed."""
        return len(self.sent) >= MAX_REMINDERS

    def age(self, today=None) -> int:
        return ((today or timezone.localdate()) - timezone.localdate(self.decision.decided_at)).days

    def last_sent(self) -> datetime.datetime:
        return max([self.decision.decided_at, *[at for _n, at in self.sent]])

    def reminder_due(self, today=None) -> bool:
        from community.rules import rule

        if self.stop is not None or self.paused or self.ended or not self.targets:
            return False
        today = today or timezone.localdate()
        every = rule("arc.approval_reminder_days") or 3
        if self.age(today) >= (rule("arc.approval_unacknowledged_days") or 30):
            every = max(every, WEEKLY)
        return timezone.localdate(self.last_sent()) + datetime.timedelta(days=every) <= today

    def board_item_due(self, today=None) -> bool:
        """The board is asked after the set number of days, once the reminders
        have ended, or at once when no owner gets email; not while stopped or
        under appeal."""
        from community.rules import rule

        if self.stop is not None or self.paused:
            return False
        if self.ended or not self.targets:
            return True
        return self.age(today) >= (rule("arc.approval_unacknowledged_days") or 30)

    def addresses(self) -> list[str]:
        out: list[str] = []
        for pid in self.owners:
            for a in self.targets.get(pid, []):
                if a.lower() not in [x.lower() for x in out]:
                    out.append(a)
        return out


def collect(*, request_ids=None, lot_ids=None, today=None) -> list[Waiting]:
    """The approvals waiting for an acknowledgment (system view: callers
    filter by who may see each). Not closed, not covered by an
    acknowledgment, the latest decision of the request, the home not sold.
    One query when nothing waits."""
    from django.db.models import Exists, OuterRef

    from arc.models import (
        ApprovalAcknowledgement,
        ApprovalReminder,
        ApprovalReminderStop,
        ArcRequest,
        Decision,
        DecisionNotice,
    )
    from comms.models import Mailing

    with system_access("ARC approvals waiting"):
        notices = DecisionNotice.objects.filter(decision__outcome__in=APPROVALS).exclude(
            decision__request__state__in=CLOSED_STATES
        )
        notices = notices.exclude(
            Exists(
                ApprovalAcknowledgement.objects.unscoped("collect: ARC acknowledgements").filter(
                    decision_id=OuterRef("decision_id")
                )
            )
        )
        if request_ids is not None:
            notices = notices.filter(decision__request_id__in=list(request_ids))
        if lot_ids is not None:
            notices = notices.filter(decision__request__lot_id__in=list(lot_ids))
        rows = list(notices.select_related("decision"))
        if not rows:
            return []
        rids = {n.decision.request_id for n in rows}
        latest: dict[int, int] = {}
        for rid, did in (
            Decision.objects.filter(request_id__in=rids)
            .order_by("request_id", "-decided_at", "-id")
            .values_list("request_id", "id")
        ):
            latest.setdefault(rid, did)
        rows = [n for n in rows if latest.get(n.decision.request_id) == n.decision_id]
        if not rows:
            return []
        rids = {n.decision.request_id for n in rows}
        # Same-wording carry-over (acknowledgments and stops, review L1).
        acked = set(
            ApprovalAcknowledgement.objects.unscoped("collect: ARC acknowledgements")
            .filter(decision__request_id__in=rids)
            .values_list("decision__request_id", "notice__text")
        )
        stops: dict[tuple, object] = {}
        for stop in (
            ApprovalReminderStop.objects.filter(decision__request_id__in=rids)
            .select_related("decision__approval_notice")
            .order_by("created_at", "id")
        ):
            notice = getattr(stop.decision, "approval_notice", None)
            key = (stop.decision.request_id, notice.text if notice else None)
            stops.setdefault(key, stop)
        reqs = {r.pk: r for r in ArcRequest.objects.filter(pk__in=rids).select_related("lot")}
        owners_by_lot = _ownerships({r.lot_id for r in reqs.values()})
        keys = [str(n.decision_id) for n in rows]
        paper = set(
            Mailing.objects.filter(
                shared_values__document__kind="arc_decision",
                shared_values__document__key__in=keys,
            ).values_list("shared_values__document__key", flat=True)
        )
        sent: dict[int, list] = {}
        for did, number, at in ApprovalReminder.objects.filter(
            decision_id__in=[n.decision_id for n in rows], channel=EMAIL
        ).values_list("decision_id", "number", "sent_at"):
            sent.setdefault(did, []).append((number, at))
    staged = []
    everyone: set[int] = set()
    for n in sorted(rows, key=lambda n: n.decision.request_id):
        req = reqs[n.decision.request_id]
        if (req.pk, n.text) in acked:
            continue
        owners = _still(owners_by_lot.get(req.lot_id, []), req, n.decision, today)
        if not owners:
            continue  # sold: nobody who owned it then still does
        staged.append((req, n, owners))
        everyone.update(owners)
    targets = email_targets(everyone)
    out = []
    for req, n, owners in staged:
        out.append(
            Waiting(
                req,
                n.decision,
                n,
                owners,
                {p: targets[p] for p in owners if p in targets},
                stops.get((req.pk, n.text)),
                str(n.decision_id) in paper,
                sent.get(n.decision_id, []),
            )
        )
    return out


def waiting_for(req, today=None) -> Waiting | None:
    found = collect(request_ids=[req.pk], today=today)
    return found[0] if found else None


def waiting(req):
    """The approval waiting for an acknowledgment, or None: acknowledged,
    closed, replaced, or the home sold."""
    w = waiting_for(req)
    return w.decision if w else None


def requests_waiting(lot_ids=None) -> list:
    """(request, decision) pairs waiting for an acknowledgment."""
    return [(w.req, w.decision) for w in collect(lot_ids=lot_ids)]


def has_email(req, decision) -> bool:
    return bool(email_targets(owners_still(req, decision)))


# --- Acknowledging ---------------------------------------------------------------------


def may_acknowledge(user, req) -> bool:
    from arc.services import owns_lot
    from core.policy import can

    return can(user, "arc.submit") and owns_lot(user, req)


def _int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def acknowledge(req, *, read: bool, actor, decision_id=None, notice_id=None, request=None):
    """A signed-in owner of the home acknowledges the approval wording they
    were shown: ``decision_id`` and ``notice_id`` come from the page and must
    still be the current approval and its wording (review M1). The caller
    fetched ``req`` through the owner's scoped queryset (out of scope: 404)."""
    from django.core.exceptions import PermissionDenied

    from arc.models import ApprovalAcknowledgement
    from audit.services import record_event
    from community.models import Ownership

    if not may_acknowledge(actor, req):
        # Only an owner of this home: never the board for them, a tenant or
        # a former owner.
        raise PermissionDenied
    if req.state in CLOSED_STATES:
        raise NoticeError("This request is closed: there is nothing to acknowledge.")
    decision = current_approval(req)
    if decision is None:
        raise NoticeError("There is no approval to acknowledge.")
    notice = notice_for(decision)
    if _int(decision_id) != decision.pk or _int(notice_id) != notice.pk:
        raise NoticeError("The approval has changed since the page was opened: read it again.")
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
            ack = ApprovalAcknowledgement.objects.unscoped(
                "acknowledge: ARC acknowledgements"
            ).create(
                decision=decision,
                notice=notice,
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
                    "version_id": notice.version_id,
                    "lot_id": req.lot_id,
                },
            )
    except IntegrityError:
        raise NoticeError("This approval is already acknowledged.") from None
    return ack


# --- The letter ------------------------------------------------------------------------


def letter_pdf(req, decision, *, private_address: bool = False) -> bytes:
    """The decision letter; the applicant's own copy shows their own mailing
    address (``private_address``, review L5), the other owners' the home's."""
    from arc.services import decision_letter

    with system_access("ARC approval: the letter"):
        return decision_letter(req, decision, private_address=private_address)


def covered_earlier(decision) -> bool:
    """An earlier approval of the same request, sent with the same wording, was
    acknowledged, so this one asks for nothing. This approval's own
    acknowledgment never counts: its letter prints the same before and after."""
    ack = acknowledgement_for(decision)
    return ack is not None and ack.decision_id != decision.pk


LETTER_ACK_TITLE = "Before you start: acknowledge this approval"


def _no_account_note(req) -> str:
    """Only a signed-in owner acknowledges or appeals: how a home without an
    account gets in."""
    from core import pdf

    if pdf.home_audience(req.lot) != pdf.PE_NO_ACCOUNT:
        return ""
    invite, contact = pdf.invite_address(), pdf.board_contact()
    if invite:
        return f"No account yet? Activate it first with your invitation letter's code at {invite}."
    if contact:
        return f"No account yet? Ask for your invitation first: {contact}."
    return "No account yet? Ask the board for your invitation first."


def letter_box(req):
    """The box under the decision on an approval's letter: the code opens the
    request's acknowledgment behind the normal sign-in (the address holds only
    the request's number, never a secret)."""
    from core import pdf
    from core.qr import matrix

    return pdf.ActionBox(
        title=LETTER_ACK_TITLE,
        how=f"{pdf.ACTION_SCAN} sign in at",
        address=pdf.portal_address(),
        then=f"and press {ACK_BUTTON} on request #{req.pk}.",
        note=_no_account_note(req),
        modules=matrix(_ack_link(req)),
    )


def appeal_box(req, decision):
    """The box under the decision on a denial's letter (D-APPEAL-CLEAR): by
    when and how to appeal, once. The code opens the appeal form behind the
    normal sign-in. With no deadline set it names none."""
    from arc.appeals import appeal_link
    from arc.services import long_date
    from core import pdf
    from core.qr import matrix

    by = f"by {long_date(decision.appeal_by)}" if decision.appeal_by else "to the board"
    once = "You can appeal once: the board's decision on your appeal is final."
    return pdf.ActionBox(
        title=f"If you disagree: appeal {by}",
        how=f"{pdf.ACTION_SCAN} sign in at",
        address=pdf.portal_address(),
        then=f"and, on request #{req.pk}, say why you disagree and press Appeal to the board.",
        note=f"{once} {_no_account_note(req)}".strip(),
        modules=matrix(appeal_link(req)),
    )


def letter_filename(req, decision) -> str:
    return f"arc-decision-{req.pk}-{decision.pk}.pdf"


class Letters:
    """The rendered letters for one email run: at most two renders (the
    applicant's copy and everyone else's). A render error is logged and the
    sysadmins are alerted once; the email then goes link-only (review L7)."""

    def __init__(self, req, decision):
        self.req, self.decision = req, decision
        self._copies: dict[bool, bytes | None] = {}
        self.failed = False

    def for_person(self, person_id) -> bytes | None:
        private = person_id == self.req.applicant_id
        if private not in self._copies:
            try:
                from core import pdf

                # Emailed copies: plain, no envelope window (D180).
                with pdf.plain_layout():
                    self._copies[private] = letter_pdf(
                        self.req, self.decision, private_address=private
                    )
            except Exception as exc:
                self._copies[private] = None
                if not self.failed:
                    self.failed = True
                    _alert_sysadmins(self.decision, exc)
        return self._copies[private]


def _alert_sysadmins(decision, exc) -> None:
    from core.health import sysadmin_emails
    from core.task_mail import _send

    logger.warning(
        "arc.decision_letter_failed",
        extra={"decision_id": decision.pk, "exc_type": type(exc).__name__},
    )
    _send(
        sysadmin_emails(),
        "ARC decision letter could not be made",
        f"The decision letter of ARC decision #{decision.pk} could not be made "
        f"({type(exc).__name__}). The owners were emailed without the attachment and can "
        "read the letter on the request's page. Check the server's log.",
    )


# --- Reminders -------------------------------------------------------------------------


def reminders(decision) -> list:
    from arc.models import ApprovalReminder

    return list(ApprovalReminder.objects.filter(decision_id=decision.pk).order_by("number"))


def reminder_due(req, decision, today: datetime.date | None = None) -> bool:
    w = waiting_for(req, today)
    return bool(w and w.decision.pk == decision.pk and w.reminder_due(today))


def board_item_due(req, decision, today: datetime.date | None = None) -> bool:
    w = waiting_for(req, today)
    return bool(w and w.decision.pk == decision.pk and w.board_item_due(today))


def _reminder_email(
    req, decision, notice, *, attached: bool, last: bool = False
) -> tuple[str, str]:
    from django.conf import settings

    from core.site_name import short_name
    from core.text import single_line

    title = single_line(req.title)
    short_title = title if len(title) <= 60 else title[:59].rstrip() + "…"
    day = timezone.localtime(decision.decided_at)
    home = req.lot.street_address if req.lot.street_address else ""
    at = f" at {home}" if home else ""
    link = _ack_link(req)
    subject = f"[{short_name()}] Reminder: please acknowledge the approval of “{short_title}”"
    letter = (
        "The decision letter is attached (PDF)."
        if attached
        else "The decision letter is on the request's page."
    )
    if req.state == "approved_pending_permit":
        start = (
            "Do not start the work yet: also upload the township permit on the request's page and "
            "press Submit all Permits. A committee member then checks it."
        )
    elif decision.outcome == "approved_pending_permit":
        start = (
            "Do not start the work yet: the full approval comes once a committee member has "
            "checked the township permit."
        )
    else:
        start = "Once you acknowledge, you may start the work as the approval allows."
    after = (
        "This is our last reminder. You can still acknowledge it on the request's page at any time."
        if last
        else "We will remind you again until someone from your home acknowledges it."
    )
    body = (
        f"Your architectural request “{title}”{at} was approved on {day:%B} {day.day}, "
        f"{day.year}. Nobody from your home has acknowledged the approval yet.\n\n"
        f"What to do: acknowledge the approval. {start} "
        "Sign in, read “About this approval” on the request's page, "
        f"check “{CHECKBOX}” and press {ACK_BUTTON}:\n{link}\n\n"
        f"{HEADING}\n\n{notice.text}\n\n"
        f"{letter} {after}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject[:200], body


def send_reminder(w: Waiting) -> int:
    """Email the reminder (the letter attached) to the owners then and now
    who chose email. The reminder is recorded only once a message went
    (review L6), with the number actually sent."""
    from django.core.mail import EmailMessage, get_connection

    from arc.models import ApprovalReminder
    from audit.services import record_event
    from comms.email_backup import MESSAGE_FAULTS
    from core.email import NOTICE, mail_about, mail_kind, smtp_refused_for_good

    req, decision = w.req, w.decision
    letters = Letters(req, decision)
    connection = get_connection(fail_silently=False)
    sent = refused = 0
    done: set[str] = set()
    for pid in w.owners:
        for address in w.targets.get(pid, []):
            if address.lower() in done:
                continue
            done.add(address.lower())
            data = letters.for_person(pid)
            subject, body = _reminder_email(
                req,
                decision,
                w.notice,
                attached=data is not None,
                last=len(w.sent) + 1 >= MAX_REMINDERS,
            )
            message = EmailMessage(subject, body, None, [address], connection=connection)
            # Owner 2026-12-12: the button reads Acknowledge Approval.
            message.portal_buttons = {_ack_link(req): ACK_BUTTON}
            if data is not None:
                message.attach(letter_filename(req, decision), data, "application/pdf")
            try:
                with mail_kind(NOTICE), mail_about(ABOUT, decision.pk):
                    sent += message.send()
            except Exception as exc:  # one bad address never stops the rest
                # An address refused for good is refused again: no use in another try today.
                for_good = getattr(exc, "code", "") in MESSAGE_FAULTS or smtp_refused_for_good(exc)
                refused += not for_good
                logger.warning(
                    "arc.approval_reminder_email_failed", extra={"decision_id": decision.pk}
                )
    if refused and not sent:  # nothing went: the day's run is tried again (D-FAILED-WORK)
        raise RuntimeError(f"{refused} approval reminder email(s) refused")
    if not sent:
        return 0  # nobody to write to
    try:
        reminder = ApprovalReminder.objects.create(
            decision=decision, number=len(w.sent) + 1, channel=EMAIL, recipients=sent
        )
    except IntegrityError:
        return sent
    record_event(
        "arc.approval_reminded",
        target=req,
        metadata={"decision_id": decision.pk, "number": reminder.number, "emailed": sent},
    )
    return sent


def reminder_needed(args, user=None) -> bool:
    """Whether this approval still waits for its acknowledgment (``core.reminders``): not
    acknowledged, replaced, closed, sold, under appeal or stopped."""
    from arc.models import Decision

    with system_access("ARC approval reminder still needed"):
        decision = Decision.objects.select_related("request").filter(pk=args[0]).first()
    w = waiting_for(decision.request) if decision else None
    return bool(w and w.decision.pk == decision.pk and w.stop is None and not w.paused)


def _waits_in_the_hold(decision_id: int) -> bool:
    """Whether the pre-launch message hold keeps an email about this approval: one copy waits,
    never one a day, which released together would go over the most allowed (#760)."""
    from comms import mailhold
    from comms.models import HeldMessage

    if not mailhold.active():
        return False
    return HeldMessage.objects.filter(
        held_at__gte=mailhold.state().since,
        outcome__isnull=True,
        payload__kept=True,
        payload__source=f"{ABOUT}:{decision_id}",
    ).exists()


def run_reminders(today: datetime.date | None = None) -> dict:
    """Daily: email the reminders that are due. One request's failure never
    stops the rest."""
    from core import reminders

    today = today or timezone.localdate()
    reminded = emailed = failed = 0
    for w in collect(today=today):
        try:
            if not w.reminder_due(today):
                continue
            # Acknowledged, stopped or appealed since the list was read (core.reminders).
            if not reminders.still(reminders.ref("arc_ack", w.decision.pk)):
                continue
            if _waits_in_the_hold(w.decision.pk):
                continue
            with system_access("ARC approval reminders"):
                n = send_reminder(w)
        except Exception:
            logger.exception("arc.approval_reminder_failed", extra={"request_id": w.req.pk})
            failed += 1
            continue
        if n:
            reminded += 1
            emailed += n
    if failed:  # run again for these only (D-FAILED-WORK)
        raise RuntimeError(f"{failed} approval reminder(s) failed")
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
    w = waiting_for(req)
    if w is None:
        raise NoticeError("Nothing is waiting: the approval is acknowledged or closed.")
    if w.stop is not None:
        raise NoticeError("The reminders are already stopped.")
    if not w.board_item_due():
        raise NoticeError("The reminders can be stopped once the board is asked about them.")
    try:
        with transaction.atomic():
            row = ApprovalReminderStop.objects.create(decision=w.decision, stopped_by=actor)
            record_event(
                "arc.approval_reminders_stopped",
                actor=actor,
                request=request,
                target=req,
                metadata={"decision_id": w.decision.pk},
            )
    except IntegrityError:
        raise NoticeError("The reminders are already stopped.") from None
    return row


def paper_letter_sent(decision) -> bool:
    """Whether the decision letter went by Paper mail (Send by paper mail)."""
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
    if ack is None and (staff or out["can_acknowledge"]):
        w = waiting_for(req)
        # The owner reads it too: the emails are over, acknowledging is not.
        out["approval_ended"] = bool(w and w.ended and w.stop is None and not w.paused)
    if staff and ack is None:
        stop = w.stop if w else stopped(decision)
        out.update(
            {
                "approval_reminders": len(w.sent) if w else 0,
                "approval_max_reminders": MAX_REMINDERS,
                "approval_stopped": stop,
                "approval_stopped_name": _user_name(stop.stopped_by_id) if stop else "",
                "approval_waiting": w is not None,
                "approval_paused": bool(w and w.paused),
                "approval_sold": w is None and req.state not in CLOSED_STATES,
                "can_stop_reminders": bool(
                    w and stop is None and can(user, "arc.configure") and w.board_item_due()
                ),
                "approval_no_email": bool(w and not w.has_email),
                "approval_needs_paper": bool(w and w.needs_paper and not w.paper_sent),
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

    with system_access("ARC approval: who"):
        person = Person.objects.filter(user_id=user_id).first()
    return person.display_name if person else "A board member"


def decision_notices(req) -> dict:
    """Decision id -> the wording it was sent with (the Decisions list)."""
    from arc.models import DecisionNotice

    return {
        n.decision_id: paragraphs(n.text)
        for n in DecisionNotice.objects.filter(decision__request_id=req.pk)
    }


DENIAL_ITEM_DAYS = 60  # how long "Mail the decision letter" stays for a denial


def denials_to_mail() -> list[tuple]:
    """(request, decision) for each denial nobody has been told of: the
    applicant has no email address on record, so nothing was emailed, and the
    decision letter has not been sent with Send by paper mail (review
    2026-12-28, C5). Only while the request is still denied (not appealed,
    withdrawn or decided again) and for ``DENIAL_ITEM_DAYS`` days. One query
    when there is none."""
    from arc import notify
    from arc.models import ArcState, Decision
    from comms.models import Mailing

    since = timezone.now() - datetime.timedelta(days=DENIAL_ITEM_DAYS)
    with system_access("ARC denials to mail"):
        rows = list(
            Decision.objects.filter(
                outcome=ArcState.DENIED, decided_at__gte=since, request__state=ArcState.DENIED
            )
            .select_related("request__lot", "request__applicant__user")
            .order_by("request_id", "-decided_at", "-id")
        )
        if not rows:
            return []
        latest: dict[int, object] = {}
        for d in rows:
            latest.setdefault(d.request_id, d)
        rows = [d for d in latest.values() if not notify._addresses(d.request.applicant)]
        if not rows:
            return []
        mailed = set(
            Mailing.objects.filter(
                shared_values__document__kind="arc_decision",
                shared_values__document__key__in=[str(d.pk) for d in rows],
            ).values_list("shared_values__document__key", flat=True)
        )
    return [(d.request, d) for d in rows if str(d.pk) not in mailed]


def _denials_to_mail(user) -> list:
    """My items for the board and those who send Paper mail: "Mail the
    decision letter: <home>", once per denial, never to someone recused."""
    from django.urls import reverse

    from arc.services import is_recused
    from core.dates import short_date
    from core.my_items import Item

    out = []
    for req, decision in denials_to_mail():
        if is_recused(user, req):
            continue
        day = timezone.localdate(decision.decided_at)
        out.append(
            Item(
                "Paper mail",
                f"Mail the decision letter: {req.lot.label}",
                f"Request #{req.pk} · {req.title}: denied {short_date(day)}. The applicant has "
                "no email address on record, so nothing was emailed and the time to appeal is "
                "running. Send the decision letter by mail once (Decisions, Send by paper "
                "mail), or hand it over.",
                reverse("arc_detail", args=[req.pk]),
                "warning",
                day,
            )
        )
    return out


def my_items(user) -> list:
    """My items (core/my_items.py): the owner side's "Acknowledge the
    approval", the board's "Approval not acknowledged" and, for those who
    print mail, the one paper letter for owners who get paper. A fixed
    number of queries however many approvals wait (review M2); the recusal
    check runs only for an item that would be shown."""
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
    found = collect()  # one query when nothing waits
    if owner and found:
        from arc.models import ArcRequest

        roles = roles_for(user)
        owned = set(roles.owned_lot_ids)
        mine = [w.req.pk for w in found if w.req.lot_id in owned]
        if mine:  # never one from before they bought the home: they can't open it
            rows = ArcRequest.objects.unscoped("ARC approvals: my own").filter(pk__in=mine)
            mine = set(ArcRequest.scope_for_owner(rows, roles).values_list("pk", flat=True))
        for w in found:
            if w.req.pk not in mine or not owns_lot(user, w.req):
                continue
            out.append(
                Item(
                    "My home",
                    f"Acknowledge the approval of request #{w.req.pk}",
                    f"{w.req.title}: read “About this approval” and acknowledge it",
                    reverse("arc_detail", args=[w.req.pk]) + "#approval-notice",
                    "warning",
                    nav="arc_list?mine=1",
                    icon="check-circle",
                )
            )
    if not (board or mail):
        return out
    out += _denials_to_mail(user)
    for w in found:
        paper = mail and w.needs_paper and not w.paper_sent
        due = board and w.board_item_due()
        if not (paper or due) or is_recused(user, w.req):
            continue
        req, url = w.req, reverse("arc_detail", args=[w.req.pk])
        if paper:
            out.append(
                Item(
                    "Paper mail",
                    f"Mail the approval letter: {req.lot.label}",
                    f"Request #{req.pk} · {req.title}: an owner of the home gets official "
                    "notices on paper. Send the decision letter by mail once (Decisions, Send "
                    "by mail).",
                    url + "#approval-notice",
                    "warning",
                    timezone.localdate(w.decision.decided_at),
                )
            )
        if due:
            out.append(
                Item(
                    "Architectural review",
                    f"Approval not acknowledged: {req.lot.label}",
                    f"Request #{req.pk} · {req.title}: approved "
                    f"{short_date(timezone.localdate(w.decision.decided_at))}; no owner has "
                    "acknowledged it. "
                    + (
                        "The email reminders have ended; the owner can still acknowledge it."
                        if w.ended
                        else f"Email reminders end after {MAX_REMINDERS}, or when you stop them."
                        if w.has_email
                        else "No owner gets official notices by email, so none are emailed."
                    ),
                    url + "#approval-notice",
                    "warning",
                    action_label=STOP_ENDED if w.ended else "Stop reminders",
                    action_url=url + "#approval-notice",
                )
            )
    return out

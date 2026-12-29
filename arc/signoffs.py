"""ARC neighbor acknowledgements (Milestone 3 phase 7; reworked in Milestone 4).

(The code says "signoff"; everything people see says "acknowledgement".)

* Neighbors come from an adjacency list the board records once from the
  development plan. They are on every request from the start and locked:
  the homeowner cannot remove them, the board can. The homeowner (or the
  board) can add other lots or addresses.
* "Request neighbor acknowledgements" moves the draft to awaiting
  acknowledgements and emails each neighbor a review link. When the last
  one is in (or the board removes the last one waiting), the request goes
  to the board automatically. Neighbors may comment and may object.
* A neighbor who owns a lot here and has a login signs in the portal. Anyone
  else gets a single-use, expiring link by email (only its hash is stored)
  that shows that one request's summary and plans, and nothing else.
* A printable form prefilled from the request can be signed on paper,
  scanned and uploaded; Gemini proposes what each signature says, and a
  person always confirms it (D-ARC-LOOK).
* Acknowledgements inform the reviewers. They never decide the request:
  that stays with the committee, with recusal.
"""

from __future__ import annotations

import datetime
import hashlib
import logging

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, models, transaction
from django.urls import reverse
from django.utils import timezone

from arc.models import (
    NEIGHBOR_VISIBLE_STATES,
    ArcRequest,
    ArcState,
    LotNeighbor,
    ScanReading,
    SignoffChannel,
    SignoffLapse,
    SignoffProposal,
    SignoffReminder,
    SignoffRequest,
    SignoffResponse,
    SignoffState,
)
from audit.services import record_event
from comms.notify import send_update
from community.models import Lot, Ownership
from community.rules import rule
from core import capacity, policy, reminders
from core.policy import SYSTEM, can, require
from core.scoping import own_records, system_access
from core.site_name import short_name
from core.text import single_line

logger = logging.getLogger(__name__)

OPEN_FOR_SIGNOFF = {
    ArcState.DRAFT,
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.APPEAL,
}
MAX_EXTRA = 20
# A neighbor may still answer after the deadline passed (0.48.0): the answer
# is recorded and shown to the committee as late.
ANSWERABLE = (SignoffState.PENDING, SignoffState.NO_RESPONSE)
# 0.62.0 (BUG-001): after a signed paper form (only "told", never "no
# objection") an owner of that home may still answer in the portal; their
# answer is a new record and becomes the current position.
PORTAL_ANSWERABLE = (*ANSWERABLE, SignoffState.ACKNOWLEDGED)


class SignoffError(ValueError):
    pass


class ProjectChanged(SignoffError):
    """Answered on a page from before the project changed."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- The adjacency list ---------------------------------------------------------------


def neighbors_of(lot: Lot) -> list[Lot]:
    """Left, right, then other affected lots, as the board recorded them."""
    with system_access("neighbors of lot"):
        rows = list(
            LotNeighbor.objects.unscoped("neighbors of: neighbors")
            .filter(lot=lot)
            .select_related("neighbor")
            .order_by("side")
        )
    order = {"left": 0, "right": 1, "other": 2}
    rows.sort(key=lambda r: (order.get(r.side, 3), r.neighbor.number))
    return [r.neighbor for r in rows]


def neighbor_sides(lot: Lot) -> dict:
    """{"left": Lot|None, "right": Lot|None, "other": [Lot, ...]} for one lot."""
    with system_access("neighbor sides"):
        rows = list(
            LotNeighbor.objects.unscoped("neighbor sides: neighbors")
            .filter(lot=lot)
            .select_related("neighbor")
        )
    out = {"left": None, "right": None, "other": []}
    for r in rows:
        if r.side in ("left", "right"):
            out[r.side] = r.neighbor
        else:
            out["other"].append(r.neighbor)
    out["other"].sort(key=lambda n: n.number)
    return out


def set_neighbors(
    lot: Lot,
    *,
    left: Lot | None = None,
    right: Lot | None = None,
    others=(),
    actor,
    request=None,
) -> dict:
    """Replace one lot's left and right neighbors and other affected lots."""
    require(actor, "arc.configure")
    wanted = []
    seen = set()
    for side, neighbor in [("left", left), ("right", right)] + [("other", o) for o in others]:
        if neighbor is None or neighbor.pk == lot.pk or neighbor.pk in seen:
            continue
        seen.add(neighbor.pk)
        wanted.append((side, neighbor))
    with transaction.atomic(), system_access("set neighbors"):
        LotNeighbor.objects.unscoped("set neighbors: neighbors").filter(lot=lot).delete()
        for side, neighbor in wanted:
            LotNeighbor.objects.unscoped("set neighbors: neighbors").create(
                lot=lot, neighbor=neighbor, side=side
            )
    record_event(
        "arc.neighbors_set",
        actor=actor,
        request=request,
        target=lot,
        metadata={"lot_id": lot.pk, "count": len(wanted)},
    )
    return neighbor_sides(lot)


def owner_names(lot_ids) -> dict[int, str]:
    """Current owners' names per lot, for sign-off lists and the printed form
    (a neighbor's name and address, as on the association's paper form)."""
    with system_access("neighbor names"):
        rows = (
            Ownership.objects.active()
            .filter(lot_id__in=list(lot_ids))
            .select_related("person")
            .order_by("start_date", "pk")
        )
        out: dict[int, list[str]] = {}
        for o in rows:
            out.setdefault(o.lot_id, []).append(o.person.display_name)
    return {k: " & ".join(v) for k, v in out.items()}


# --- Who may arrange sign-offs -------------------------------------------------------


def _is_applicant(actor, req: ArcRequest) -> bool:
    if actor is SYSTEM:
        return False
    roles = policy.roles_for(actor)
    return req.applicant_id == roles.person_id and req.lot_id in roles.owned_lot_ids


def can_arrange(actor, req: ArcRequest) -> bool:
    """The applicant, or ARC intake staff who are not recused."""
    if actor is SYSTEM:
        return True
    if _is_applicant(actor, req) and can(actor, "arc.submit"):
        return True
    from arc.services import is_recused

    return can(actor, "arc.intake") and not is_recused(actor, req)


def is_board_side(actor, req: ArcRequest) -> bool:
    """The board (not recused) may lock and remove neighbors."""
    if actor is SYSTEM:
        return True
    from arc.services import is_recused

    return can(actor, "arc.configure") and not is_recused(actor, req)


DECIDED = "This request was decided or closed, so its neighbors are not reminded any more."


def _require_arrange(actor, req: ArcRequest) -> None:
    if not can_arrange(actor, req):
        raise PermissionDenied("signoff")
    if req.state not in OPEN_FOR_SIGNOFF:
        raise SignoffError("Acknowledgments can be arranged only while the request is open.")


def add_signed_form(req: ArcRequest, upload, *, actor, request=None):
    """Keep a scanned form the neighbors signed, while the request is open: nothing is
    added to a request already decided (#712)."""
    from arc.signoff_views import SIGNED_FORM
    from documents import attachments

    _require_arrange(actor, req)
    return attachments.attach(req, upload, actor=actor, label=SIGNED_FORM, request=request)


def prepare_signoffs(req: ArcRequest, *, actor, request=None) -> int:
    """Add the neighboring lots (from the adjacency list) not already asked."""
    _require_arrange(actor, req)
    created = 0
    with system_access("prepare signoffs"):
        for lot in neighbors_of(req.lot):
            try:
                with transaction.atomic():
                    SignoffRequest.objects.create(
                        arc_request=req,
                        lot=lot,
                        locked=True,
                        # The board's plan list, whoever opened the request.
                        committee_added=True,
                        created_by=_user(actor),
                    )
                created += 1
            except IntegrityError:
                continue
    if created:
        record_event(
            "arc.signoffs_prepared",
            actor=_user(actor),
            request=request,
            target=req,
            metadata={"count": created},
        )
    return created


def _applicant_added_count(req: ArcRequest) -> int:
    """Homes the applicant put on the list themselves, still asked."""
    return (
        SignoffRequest.objects.filter(
            arc_request=req, lot__isnull=False, committee_added=False, locked=False
        )
        .exclude(state=SignoffState.WITHDRAWN)
        .count()
    )


def add_signoff_lot(
    req: ArcRequest, lot: Lot, *, actor, request=None, as_affected: bool = False
) -> SignoffRequest:
    """``as_affected``: asked because of the Affected homes card (BUG-004).

    Owner 2026-12-08 (review 0.85.0 M2): "only homes the committee or board
    adds takes off a reviewer". A home the applicant adds is asked like any
    other but recuses nobody (``committee_added`` stays off), and the
    applicant may add at most ``MAX_EXTRA`` homes. A home the committee or
    the board adds recuses its people; adding one the applicant already put
    on the list makes it theirs (it then recuses, and only staff remove it).
    """
    _require_arrange(actor, req)
    if lot.pk == req.lot_id:
        raise SignoffError("That is the applicant's own home.")
    by_applicant = actor is not SYSTEM and _is_applicant(actor, req)
    if actor is not SYSTEM and not by_applicant:
        from core import conflicts

        if conflicts.party_to_lots(actor, {lot.pk}, conflicts.matter_date(req)):
            # A home the committee or the board puts on the list recuses its
            # people (owner 2026-12-08, D87 addendum): staff adding one they
            # are part of would recuse themselves. Refused and audited as an
            # own-matter refusal, like the Affected homes card (BUG-002).
            conflicts.audit_refusal(actor, req, area="ARC", action="signoff_add", request=request)
            raise SignoffError(
                "You are part of that home, so adding it would recuse you from this request. "
                "Nothing was changed: ask another committee member or the board."
            )
    board = is_board_side(actor, req)
    taken_over = False
    try:
        with transaction.atomic(), system_access("add signoff lot"):
            # One at a time per request, so the applicant's cap holds.
            hold_answers(req)  # first, as where an answer is recorded
            ArcRequest.objects.select_for_update().get(pk=req.pk)
            existing = SignoffRequest.objects.filter(arc_request=req, lot=lot).first()
            if existing and existing.state != SignoffState.WITHDRAWN:
                if by_applicant or existing.committee_added:
                    raise SignoffError("That home is already on the list.")
                # The committee or the board adds a home the applicant had
                # put on the list: from now on it is theirs and recuses.
                SignoffRequest.objects.filter(pk=existing.pk).update(
                    committee_added=True,
                    locked=existing.locked or board,
                    asked_as_affected=existing.asked_as_affected or as_affected,
                )
                existing.refresh_from_db()
                signoff = existing
                taken_over = True
            else:
                if by_applicant and _applicant_added_count(req) >= MAX_EXTRA:
                    raise SignoffError(
                        f"You can add up to {MAX_EXTRA} homes yourself, and this request "
                        "already has that many. Nothing was changed: remove one you added, "
                        "or ask the committee to add more."
                    )
                if existing:
                    # Asked again after being removed: back on the list.
                    SignoffRequest.objects.filter(pk=existing.pk).update(
                        state=SignoffState.PENDING,
                        created_at=timezone.now(),  # a letter from before did not ask it
                        sent_at=None,
                        last_emailed_at=None,
                        ask_round=models.F("ask_round") + 1,
                        locked=board,
                        asked_as_affected=as_affected,
                        committee_added=not by_applicant,
                    )
                    existing.refresh_from_db()
                    signoff = existing
                else:
                    signoff = SignoffRequest.objects.create(
                        arc_request=req,
                        lot=lot,
                        locked=board,
                        asked_as_affected=as_affected,
                        committee_added=not by_applicant,
                        created_by=_user(actor),
                    )
    except IntegrityError as exc:
        raise SignoffError("That home is already on the list.") from exc
    metadata = {"kind": "lot", "by": "applicant" if by_applicant else "committee"}
    if taken_over:
        metadata["taken_over"] = True
    record_event(
        "arc.signoff_added",
        actor=_user(actor),
        request=request,
        target=req,
        metadata=metadata,
    )
    return signoff


def ask_affected_homes(req: ArcRequest, lots, *, newly_added=(), actor, request=None) -> int:
    """Owner 2026-12-02: a home recorded as affected is also asked to
    acknowledge the project, like the plan neighbors. Only community homes
    with someone on the deed, and never a home already on the list (one the
    board removed comes back only when it is newly added again). Before the
    owner requests acknowledgements (draft) it is just put on the list;
    after that it is asked at once (email, or the printed form for owners
    without a login). The request stays where it is: acknowledgements never
    decide a request, and the committee sees the answer when it comes."""
    _require_arrange(actor, req)
    newly = {lot.pk for lot in newly_added}
    lot_ids = [lot.pk for lot in lots if lot.pk != req.lot_id]
    with system_access("affected homes to acknowledge"):
        listed = dict(
            SignoffRequest.objects.filter(arc_request=req, lot_id__in=lot_ids).values_list(
                "lot_id", "state"
            )
        )
        owned = set(
            Ownership.objects.active().filter(lot_id__in=lot_ids).values_list("lot_id", flat=True)
        )
    added = []
    for lot in lots:
        if lot.pk not in lot_ids or lot.pk not in owned:
            continue
        state = listed.get(lot.pk)
        if state is not None and not (state == SignoffState.WITHDRAWN and lot.pk in newly):
            continue  # already on the list (or removed by the board): no duplicate
        try:
            added.append(
                add_signoff_lot(req, lot, actor=actor, request=request, as_affected=True).pk
            )
        except SignoffError:
            continue  # added at the same moment by someone else
    if added and req.state != ArcState.DRAFT:
        send_signoffs(req, actor=actor, request=request, only=added)
    return len(added)


def _withdraw_waiting(signoffs_qs) -> int:
    """Mark still-waiting sign-offs as no longer asked (never deleted; an
    answered one keeps its state and its responses)."""
    with system_access("withdraw signoff"):
        return signoffs_qs.filter(state=SignoffState.PENDING).update(
            state=SignoffState.WITHDRAWN,
            token_hash="",  # nosec B106 - clearing a used link's hash, not a password
        )


def withdraw_signoff(signoff: SignoffRequest, *, actor, request=None) -> None:
    req = signoff.arc_request
    _require_arrange(actor, req)
    if signoff.locked and not is_board_side(actor, req):
        raise SignoffError("Only the board can remove this neighbor.")
    if signoff.committee_added and _is_applicant(actor, req):
        # Owner 2026-12-08: a home the committee or the board put on the list
        # recuses its people; the applicant cannot take that back.
        raise SignoffError(
            "The committee or the board put this home on the list, so only they can remove it."
        )
    _withdraw_waiting(SignoffRequest.objects.filter(pk=signoff.pk))
    record_event("arc.signoff_withdrawn", actor=_user(actor), request=request, target=req)
    submit_if_acknowledged(req)


def withdraw_removed_affected(req: ArcRequest, lot_ids, *, actor, request=None) -> int:
    """BUG-004: homes taken off the Affected homes card are no longer asked:
    a still-waiting acknowledgement that was asked because of the card is
    withdrawn (as when the board removes a neighbor), so it is not reminded
    and the neighbor no longer sees the plans. Answered ones stay on record,
    and the plan neighbors are never touched. The caller (``set_affected_lots``)
    checked the actor may change the affected homes."""
    lot_ids = list(lot_ids)
    if not lot_ids:
        return 0
    with system_access("plan neighbors"):
        plan = set(
            LotNeighbor.objects.unscoped("withdraw removed affected: neighbors")
            .filter(lot_id=req.lot_id)
            .values_list("neighbor_id", flat=True)
        )
    wanted = [n for n in lot_ids if n not in plan]
    count = _withdraw_waiting(
        SignoffRequest.objects.filter(arc_request=req, lot_id__in=wanted, asked_as_affected=True)
    )
    if count:
        record_event(
            "arc.signoff_withdrawn",
            actor=_user(actor),
            request=request,
            target=req,
            metadata={"reason": "affected_home_removed"},
        )
    return count


def hold_answers(req) -> None:
    """One at a time per request, until the transaction ends: of two answers recorded in the
    same moment the later one sees the earlier, so the last one sends the request on. First
    in a transaction that records one and then sends it on."""
    from core import locks

    locks.lock(ArcRequest, req.pk)


def submit_if_acknowledged(req: ArcRequest) -> bool:
    """Once nothing is waiting, a request awaiting acknowledgements goes to
    the board, and the applicant is told."""
    from arc.services import ARC, _waiting_acknowledgements
    from core.workflow import WorkflowError

    with transaction.atomic():
        hold_answers(req)
        req.refresh_from_db()
        if req.state != ArcState.NEIGHBORS or _waiting_acknowledgements(req):
            return False
        try:
            ARC.apply(req, "acknowledged", actor=SYSTEM)
        except WorkflowError:
            return False  # sent on already
    with system_access("applicant email"):
        user = getattr(req.applicant, "user", None)
    if user is not None and user.is_active and user.email:
        link = settings.PORTAL_BASE_URL + reverse("arc_detail", args=[req.pk])
        with system_access("lapsed acknowledgements"):
            silent = SignoffLapse.objects.filter(THIS_ROUND, signoff__arc_request=req).count()
        if silent:
            # 0.48.0: the deadline passed without some answers.
            subject = f"[{short_name()}] Your request has gone to the committee"
            text = (
                "Your architectural request has gone to the committee for review. The deadline "
                f"for your neighbors' acknowledgments has passed, and {silent} "
                f"neighbor{'' if silent == 1 else 's'} did not answer. "
                f"{'That neighbor is' if silent == 1 else 'Those neighbors are'} recorded as "
                "'no response' (neither for nor against)."
            )
        else:
            subject = f"[{short_name()}] Your neighbors' acknowledgments are in"
            text = (
                "Good news: every neighbor has acknowledged your architectural request, and it "
                "has gone to the committee for review."
            )
        objecting = open_objections([req.pk]).get(req.pk, 0)
        if objecting:
            # The applicant reads the objection on the request, as before; the
            # email no longer calls it good news.
            text = text.removeprefix("Good news: ")
            text = (
                f"{text[0].upper()}{text[1:]} {objecting} "
                f"neighbor{' objects' if objecting == 1 else 's object'}: see "
                "Neighbor acknowledgments on the request. Neighbors' views inform the "
                "committee; they do not decide the request."
            )
        send_update(
            {user.email},
            subject=subject,
            body=f"{text}\n\n{link}\n\n-- \n{settings.SITE_NAME}",
            link=link,
            about=("arc_request", req.pk),
        )
    return True


# --- Sending --------------------------------------------------------------------------


def _owners_of(lot_id: int):
    with system_access("signoff owners"):
        return list(Ownership.objects.active().filter(lot_id=lot_id).select_related("person__user"))


def _can_open(user, signoff) -> bool:
    """Whether the review page opens for this login: the same rule as the page's own. Somebody
    who bought the home after it was first asked never sees what the seller was asked, so no
    email sends them to a page that isn't found (#558)."""
    if not signoff.sent_at:
        return True  # asked for the first time now
    own = own_records(SignoffRequest.objects.for_user(user), user)
    return own.filter(pk=signoff.pk).exists()


REVIEW_BUTTON = "Review the plans and respond"


def reminder_needed(args, user=None) -> bool:
    """Whether a neighbor's answer is still wanted (``core.reminders``): not given yet, and
    the request still open. Once it is approved, denied or withdrawn nobody is asked or
    reminded, also when their email waited for a weekly summary (owner 2026-12-27)."""
    pk, *asked = args  # the message hold knows only the acknowledgment, not its round
    with system_access("neighbor reminder still needed"):
        rows = SignoffRequest.objects.filter(pk=pk)
        if asked:  # asked afresh since: that round has emails of its own
            rows = rows.filter(ask_round=asked[0])
        return rows.filter(
            state=SignoffState.PENDING,
            arc_request__state__in=NEIGHBOR_VISIBLE_STATES,
        ).exists()


def neighbor_request_email(
    req: ArcRequest,
    signoff: SignoffRequest,
    *,
    name: str,
    where: str,
    link: str,
    reminder=False,
    due=None,
) -> tuple[str, str]:
    """The email asking a neighbor to acknowledge a project (owner 2026-12-09,
    0.88.0): the same for plan neighbors, affected homes and homes added by
    hand. Warm and plain: who is asking and why them, what is expected (read
    the plans, say whether they have concerns; their view informs the
    committee, which decides), the deadline, the online answer first (a
    button), and that a paper form is available. Only the project's address
    and the link: never the plans or anyone's details."""
    from core.email_html import association_name

    association = association_name()
    due = due or respond_by(signoff)
    contact = contact_line()
    subject = (
        f"[{short_name()}] Reminder: your neighbor's planned home change at {where}"
        if reminder
        else f"[{short_name()}] Please review your neighbor's planned home change at {where}"
    )
    because = asked_because(signoff)
    lines = [
        f"Hello {name}," if name else "Hello,",
        "",
        f"Your neighbor at {where} is planning a change to the outside of their home and has "
        f"asked {association}'s Architectural Review Committee (ARC) to approve it. Before the "
        "committee reviews a project, it asks the neighbors who might notice it to take a look. "
        + because,
        "",
        "What we're asking you to do:",
        "- Read the project description and look at the plans and photos.",
        "- Tell the committee whether you have any concerns, or that you have none. You can "
        "add a comment either way.",
        "",
        "Your view helps the committee. The committee makes the decision; neighbors don't "
        "approve or reject the project.",
        "",
    ]
    if due:
        lines.append(f"Please respond by {due:%B} {due.day}, {due:%Y}.")
        if (rule("arc.signoff_on_no_response") or "proceed") == "proceed":
            lines.append(
                "If we haven't heard from you by then, the request goes on to the committee and "
                "you are recorded as 'no response' (neither for nor against)."
            )
        lines.append("")
    lines += [
        "The quickest way is online: sign in, read the details and answer in a few minutes.",
        link,
        "",
        "Prefer paper? A printed acknowledgment form is available"
        + (f" from {contact}" if contact else " from the association")
        + ". Sign it to show you have been told about the project, and return it.",
        "",
        "If you weren't expecting this email, you can let us know or simply ignore it.",
        "",
        "Thank you for helping your neighbor and the committee.",
        "",
        f"-- \n{settings.SITE_NAME}",
    ]
    return subject, "\n".join(lines)


REMINDER_COOLDOWN = datetime.timedelta(days=3)

# Reminders and lapses of the round the neighbor is in now (asked again after the project
# changed, the earlier round's stay on record).
THIS_ROUND = models.Q(ask_round=models.F("signoff__ask_round"))


def next_reminder_at(rows, now=None):
    """When "Send a reminder" can next email someone: None when it can now
    (a waiting neighbor never emailed, or one emailed longer ago than
    :data:`REMINDER_COOLDOWN`), else the moment the first one's wait ends.
    ``rows``: the request's sign-offs (``summary()["rows"]``)."""
    now = now or timezone.now()
    waits = []
    for s in rows:
        if s.state != SignoffState.PENDING:
            continue
        last = s.last_emailed_at or s.sent_at
        if not last or last <= now - REMINDER_COOLDOWN:
            return None
        waits.append(last + REMINDER_COOLDOWN)
    return min(waits) if waits else None


def send_signoffs(req: ArcRequest, *, actor, request=None, only=None) -> dict:
    """Email every waiting neighbor who has a portal login a link to their
    review page. The page needs sign-in: there is no anonymous access to any
    part of the portal (owner's rule, D24). Neighbors without a login (and any
    outside address asked before that option was removed, D-ARC-OUTSIDE)
    use the printed form. Emails carry only the link and the project's
    address, never the plans or anyone's details.

    A home whose owners have no login is still asked (on the printed form):
    it is marked asked, so its deadline, paper reminders and, once an owner
    signs in, their My items and "Asked of me" list work as for everyone else
    (owner 2026-12-02). ``only``: just these sign-off ids (a home added later)."""
    _require_arrange(actor, req)
    base = settings.PORTAL_BASE_URL
    # "recent": neighbors skipped because they were emailed in the last three days,
    # so the page can say so instead of "Reminders sent" (owner 2026-12-04).
    sent = {"portal": 0, "no_contact": 0, "recent": 0}
    messages: list[tuple] = []
    # A neighbor is emailed at most once in REMINDER_COOLDOWN, however often
    # the button is pressed (SEC-006; owner 2026-12-14: three days, so
    # repeat sends cannot be used to pester a neighbor).
    recent = timezone.now() - REMINDER_COOLDOWN
    with transaction.atomic(), system_access("send signoffs"):
        # As it is now: approved or withdrawn since the page was opened, nobody is asked. A
        # draft's neighbors can't open it yet, so none is recorded as asked.
        state = ArcRequest.objects.filter(pk=req.pk).values_list("state", flat=True).first()
        if state == ArcState.DRAFT:
            raise SignoffError("Send the request to the neighbors first, on its page.")
        if state not in NEIGHBOR_VISIBLE_STATES:
            raise SignoffError(DECIDED)
        pending = SignoffRequest.objects.select_for_update(of=("self",)).filter(
            arc_request=req, state=SignoffState.PENDING
        )
        if only is not None:
            pending = pending.filter(pk__in=list(only))
        for signoff in pending.select_related("lot"):
            people = {}
            if signoff.lot_id:
                for o in _owners_of(signoff.lot_id):
                    user = o.person.user
                    if user is None or not (user.is_active and user.email):
                        continue
                    if _can_open(user, signoff):
                        people.setdefault(user.email, o.person.display_name)
            if not people:
                sent["no_contact"] += 1
                if signoff.lot_id and not signoff.sent_at:
                    SignoffRequest.objects.filter(pk=signoff.pk).update(sent_at=timezone.now())
                continue
            last = signoff.last_emailed_at or signoff.sent_at
            if last and last > recent:
                sent["recent"] += 1
                continue
            first_ask = signoff.sent_at is None
            now = timezone.now()
            # A reminder never gives more time: the deadline counts from the first ask.
            signoff.sent_at = signoff.sent_at or now
            SignoffRequest.objects.filter(pk=signoff.pk).update(
                sent_at=signoff.sent_at, last_emailed_at=now
            )
            link = base + reverse("signoff_detail", args=[signoff.pk])
            for email, name in people.items():
                messages.append((email, link, name, signoff, first_ask))
                sent["portal"] += 1
    where = single_line(req.lot.street_address)
    for email, link, name, signoff, first_ask in messages:
        subject, body = neighbor_request_email(
            req, signoff, name=name, where=where, link=link, reminder=not first_ask
        )
        # 0.109.0 (D-SENDS): tagged with the acknowledgement, so the ARC
        # request shows who sent it, when, and whether it was delivered.
        send_update(
            {email},
            subject=subject,
            body=body,
            link=link,
            buttons={link: REVIEW_BUTTON},
            about=("arc_signoff", signoff.pk),
            reminder=reminders.ref("arc_neighbor", signoff.pk, signoff.ask_round),
        )
    record_event(
        "arc.signoffs_sent",
        actor=_user(actor),
        request=request,
        target=req,
        metadata=sent,
    )
    return sent


# --- Answering ------------------------------------------------------------------------


def signoff_for_token(token: str) -> SignoffRequest | None:
    """The waiting sign-off this single-use link is for, if still valid."""
    if not token or len(token) > 100:
        return None
    with system_access("signoff by token"):
        signoff = (
            SignoffRequest.objects.select_related("arc_request__lot", "lot")
            .filter(token_hash=_hash(token), state__in=ANSWERABLE)
            .first()
        )
    if signoff is None or not signoff.token_expires_at or signoff.token_expires_at < timezone.now():
        return None
    if signoff.arc_request.state not in NEIGHBOR_VISIBLE_STATES:
        return None  # withdrawn or decided: the plans are no longer shown (SEC-005)
    return signoff


def may_answer_in_portal(user, signoff: SignoffRequest) -> bool:
    if signoff.state not in PORTAL_ANSWERABLE or not signoff.lot_id or not signoff.sent_at:
        return False
    from core.preview import current_for

    if current_for(user) is not None:
        return False  # View as a person is read-only: nothing is answered as them
    if signoff.arc_request.state not in NEIGHBOR_VISIBLE_STATES:
        return False
    if not can(user, "arc.submit"):  # owners on the deed answer for their lot
        return False
    return signoff.lot_id in policy.roles_for(user).owned_lot_ids


PAPER_ONLY_ACKNOWLEDGES = (
    "A signed paper form records only that the neighbor has been told about the "
    "alteration. A neighbor who objects says so in the owners' portal or to the board."
)


def respond(
    signoff: SignoffRequest,
    *,
    position: str,
    signer_name: str,
    comment: str = "",
    channel: str,
    actor=None,
    signed_on=None,
    evidence_attachment_id=None,
    request=None,
    hold: bool = False,
    seen_round: int | None = None,
) -> SignoffResponse:
    """Record an answer. Portal: an owner of that lot. Link: whoever holds the
    single-use link (the caller checked it). Paper/AI: staff entering it.

    A signed paper form records only that the neighbor was told (owner
    2026-12-02): the printed form has no objection boxes, and a neighbor who
    objects does so in the owners' portal (or the link) or to the board.
    So a paper or scanned answer records the neutral ``ACKNOWLEDGED`` (never
    "no objection", BUG-001), and an owner of that home may still answer in
    the portal afterwards: a new record that becomes the current position.
    ``hold``: the caller still has to save what else the form shows, then
    calls ``pass_on`` itself. ``seen_round``: the ask round of the page they answered
    on; a page left open while the project changed is refused."""
    paper = channel in (SignoffChannel.PAPER, SignoffChannel.AI)
    if paper and position != SignoffState.ACKNOWLEDGED:
        raise SignoffError(PAPER_ONLY_ACKNOWLEDGES)
    if not paper and position not in (SignoffState.APPROVED, SignoffState.OBJECTED):
        raise SignoffError("Choose no objection, or object.")
    signer_name = single_line(signer_name)[:200]
    if not signer_name:
        raise SignoffError("Type your name to acknowledge.")
    if (
        position == SignoffState.OBJECTED
        and channel in (SignoffChannel.PORTAL, SignoffChannel.LINK)
        and not (comment or "").strip()
    ):
        raise SignoffError("Please say what you object to.")
    if channel == SignoffChannel.PORTAL:
        if actor is None or not may_answer_in_portal(actor, signoff):
            raise PermissionDenied("signoff")
    elif channel in (SignoffChannel.PAPER, SignoffChannel.AI):
        from arc.services import is_recused

        if actor in (None, SYSTEM) or not can(actor, "arc.intake"):  # always a person
            raise PermissionDenied("signoff")
        if is_recused(actor, signoff.arc_request):
            raise PermissionDenied("recused")
    elif channel != SignoffChannel.LINK:
        raise SignoffError("Unknown channel.")
    with transaction.atomic(), system_access("record signoff"):
        locked = SignoffRequest.objects.select_for_update().get(pk=signoff.pk)
        if locked.state == SignoffState.WITHDRAWN:
            raise SignoffError("This acknowledgment is no longer being asked for.")
        if channel == SignoffChannel.PORTAL and locked.state not in PORTAL_ANSWERABLE:
            raise SignoffError("This has already been acknowledged.")
        if channel == SignoffChannel.LINK and locked.state not in ANSWERABLE:
            raise SignoffError("This has already been acknowledged.")
        if seen_round is not None and seen_round != locked.ask_round:
            raise ProjectChanged(
                "The project was changed after you opened this page. Please look at it again, "
                "then choose your answer."
            )
        late = locked.state == SignoffState.NO_RESPONSE
        if locked.arc_request.state not in OPEN_FOR_SIGNOFF:
            raise SignoffError("The request is no longer open for acknowledgments.")
        signed_as = signing_capacity(locked, channel=channel, actor=actor)
        response = SignoffResponse.objects.create(
            **signed_as.fields(),
            signoff=locked,
            position=position,
            signer_name=signer_name,
            comment=(comment or "").strip()[:2000],
            signed_on=signed_on or timezone.localdate(),
            channel=channel,
            recorded_by=None if actor in (None, SYSTEM) else actor,
            evidence_attachment_id=evidence_attachment_id,
            ask_round=locked.ask_round,
        )
        # The link is single-use: it stops working once answered. A paper
        # form entered after an answer in the portal (another owner of the
        # home signing) is kept on record, but the portal answer, which says
        # whether they object, stays the current position (BUG-001).
        keep = paper and locked.state in (SignoffState.APPROVED, SignoffState.OBJECTED)
        SignoffRequest.objects.filter(pk=locked.pk).update(
            state=locked.state if keep else position,
            token_hash="",  # nosec B106 - clearing a used link's hash, not a password
        )
    record_event(
        "arc.signoff_answered",
        actor=None if actor in (None, SYSTEM) else actor,
        request=request,
        target=signoff.arc_request,
        metadata={"position": position, "channel": channel, "late": late},
    )
    signoff.refresh_from_db()
    response.was_late = late
    if not hold:
        pass_on(signoff, response, objects=position == SignoffState.OBJECTED)
    return response


def pass_on(
    signoff: SignoffRequest, response: SignoffResponse, *, objects: bool, more: bool = False
) -> None:
    """After an answer is recorded: the committee is told of a late one, and
    of any objection that comes once the request is with it (a home that signed
    on paper can still object online); the request goes on once nobody is
    waiting. ``objects``: the answer objects, or the paper form had an
    objection on it. ``more``: other answers of the same form follow, so the
    request waits for the last of them."""
    if response.was_late or objects:
        _tell_committee(signoff, objects=objects, late=response.was_late)
    if not more:
        submit_if_acknowledged(signoff.arc_request)


def neighbor_address(signoff: SignoffRequest) -> str:
    """The street line of the neighboring home the acknowledgement was asked
    of (the lot it was sent for, never a home the signer has on file), or of
    the address typed for someone outside the community on a request made
    before that option was removed (D-ARC-OUTSIDE: old rows still show
    and count)."""
    if signoff.lot_id:
        with system_access("neighbor address"):
            return signoff.lot.label
    return capacity.street_line(signoff.address)


def signing_capacity(signoff: SignoffRequest, *, channel: str, actor=None) -> capacity.Capacity:
    """What a neighbor answers as (D142), fixed when the answer is recorded.
    In the portal the signer is an owner of that very lot (``respond``
    checked it); on paper or by an old link it is the home it was asked of."""
    address = neighbor_address(signoff)
    if channel == SignoffChannel.PORTAL and signoff.lot_id:
        with system_access("neighbor capacity"):
            found = capacity.for_home(capacity.person_of(actor), signoff.lot)
        return found or capacity.owner_of(address)
    if channel == SignoffChannel.LINK:
        return capacity.neighbor_at(address, "emailed review link")
    return capacity.neighbor_at(address)


def answering_as(user, signoff: SignoffRequest) -> str:
    """The line shown before a neighbor sends their answer in the portal."""
    return signing_capacity(signoff, channel=SignoffChannel.PORTAL, actor=user).line


ASKED_BECAUSE = {
    "left": "You were asked because you live next door (left side).",
    "right": "You were asked because you live next door (right side).",
    "other": "You were asked because the project may affect your home.",
}


def asked_because(signoff: SignoffRequest) -> str:
    """Why this neighbor was asked, in a sentence they understand."""
    if signoff.lot_id:
        with system_access("neighbor side"):
            side = (
                LotNeighbor.objects.unscoped("asked because: neighbors")
                .filter(lot_id=signoff.arc_request.lot_id, neighbor_id=signoff.lot_id)
                .values_list("side", flat=True)
                .first()
            )
        if side in ASKED_BECAUSE:
            return ASKED_BECAUSE[side]
    return "You were asked because your neighbor would like your view on the project."


def signed_before_asked(signoff: SignoffRequest, signed_on):
    """The day the neighbor was last asked, when they were asked before and their form was
    signed before that day (#773); "" when they are to be asked again and nobody has yet
    (SIR-506); else None. The form still counts: whoever records it is told, and can ask the
    neighbor again."""
    if signed_on is None or signoff.ask_round < 2:
        return None
    if not signoff.sent_at:
        return ""
    asked = timezone.localdate(signoff.sent_at)
    return f"{asked:%B} {asked.day}, {asked.year}" if signed_on < asked else None


# Asked again after a change, or after the home was put back on the list: no reason given.
OLD_FORM = (
    "The form from {who} is dated before {day}, when this home was asked again. It may show the "
    "project as it was before: check with them if that matters."
)
NOT_ASKED_YET = (
    "This home was to be asked again, and that request has not been sent yet. The form from {who} "
    "may show the project as it was before: check with them if that matters."
)


def old_form_words(answers) -> list[str]:
    """A warning for each recorded paper answer signed before the neighbors were last asked."""
    out = []
    with system_access("signoff: forms signed before the last ask"):
        for answer in answers:
            asked = signed_before_asked(answer.signoff, answer.signed_on)
            if asked is not None:
                words = OLD_FORM if asked else NOT_ASKED_YET
                out.append(words.format(who=answer.signer_name, day=asked))
    return out


def respond_by(signoff: SignoffRequest):
    """The date neighbors are asked to answer by, when the board set one."""
    days = rule("arc.signoff_respond_days")
    if not days or not signoff.sent_at:
        return None
    return timezone.localtime(signoff.sent_at).date() + datetime.timedelta(days=days)


def contact_line() -> str:
    """Who to contact with questions, as the board recorded it (never hard-coded)."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    return single_line(profile.letter_contact or profile.arc_form_return_to or "")


# The stages in which an objection can still inform the decision: reviewers
# are pointed to it there (the request's notice, the queue, My items).
OBJECTION_STATES = (
    ArcState.NEIGHBORS,
    ArcState.SUBMITTED,
    ArcState.IN_REVIEW,
    ArcState.APPROVED_PENDING_PERMIT,
    ArcState.PERMIT_REVIEW,
    ArcState.APPEAL,
)


def _objection_marks(req_ids) -> dict[int, set[int]]:
    """{neighbor: the answers recorded from a signed paper form that had an
    objection marked or written on it}. They stay "acknowledged on paper" (a
    paper form never records an objection), flagged for the committee. Call
    inside system_access."""
    from arc.paper import objection_marked_ids

    # 0.71.0: a paper form emailed to the Inbox, checked by a reviewer who saw
    # an objection written on it.
    marks = objection_marked_ids(*req_ids)
    # BUG-001: a scanned form read with an older "I object" box marked stays
    # flagged for the committee after it was confirmed.
    scans = list(
        SignoffProposal.objects.filter(
            signoff__arc_request__in=req_ids,
            state="confirmed",
            position=PROPOSAL_OBJECTION_MARKED,
        ).values_list("signoff_id", "reading__attachment_id", "signer_name")
    )
    if scans:
        by_scan: dict = {}
        for pk, signoff_id, attachment_id, signer in SignoffResponse.objects.filter(
            signoff__in={signoff_id for signoff_id, _, _ in scans},
            evidence_attachment_id__in={attachment_id for _, attachment_id, _ in scans},
        ).values_list("pk", "signoff_id", "evidence_attachment_id", "signer_name"):
            by_scan.setdefault((signoff_id, attachment_id), {})[pk] = signer
        for signoff_id, attachment_id, signer in scans:
            # Two owners of one home can sign the same form: the mark is the
            # signer's own. A name corrected while checking matches neither,
            # so every answer from that form keeps the mark.
            found = by_scan.get((signoff_id, attachment_id), {})
            own = {pk for pk, name in found.items() if name.strip() == signer.strip()}
            marks.setdefault(signoff_id, set()).update(own or found)
    return marks


def _objecting_answer(signoff: SignoffRequest, answers, marked: set[int]):
    """The answer by which this neighbor objects now, or None: their objection
    online, or a signed paper form with an objection on it. A paper objection
    ends when an owner of the home answers online after it, or when the
    neighbors were asked afresh about a changed project. ``answers``: theirs,
    oldest first."""
    if signoff.state == SignoffState.OBJECTED:
        return next((a for a in reversed(answers) if a.position == SignoffState.OBJECTED), None)
    if signoff.state not in (SignoffState.ACKNOWLEDGED, SignoffState.APPROVED):
        return None
    for a in reversed(answers):
        if a.channel in (SignoffChannel.PORTAL, SignoffChannel.LINK):
            return None
        if a.ask_round is not None:
            if a.ask_round != signoff.ask_round:
                return None  # about the project before it changed
        elif signoff.sent_at and a.created_at < signoff.sent_at:
            return None  # from before the neighbors were asked again
        elif (
            not signoff.sent_at
            and signoff.ask_round > 1
            and a is not answers[-1]
            and (
                a.evidence_attachment_id is None
                or a.evidence_attachment_id != answers[-1].evidence_attachment_id
            )
        ):
            # Answered on paper before the changed project was sent out: only
            # the newest form is known to be about it.
            return None
        if a.pk in marked:
            return a
    return None


def open_objections(req_ids) -> dict[int, int]:
    """{request id: neighbors who object now}, for many requests at once.
    Only a count: the caller shows it to people who can open the request."""
    req_ids = list(req_ids)
    out: dict[int, int] = {}
    if not req_ids:
        return out
    with system_access("open neighbor objections"):
        rows = list(
            SignoffRequest.objects.filter(
                arc_request__in=req_ids,
                state__in=(
                    SignoffState.OBJECTED,
                    SignoffState.ACKNOWLEDGED,
                    SignoffState.APPROVED,
                ),
            ).prefetch_related("responses")
        )
        answered = {r.arc_request_id for r in rows if r.state != SignoffState.OBJECTED}
        marks = _objection_marks(answered) if answered else {}
        for r in rows:
            if _objecting_answer(r, list(r.responses.all()), marks.get(r.pk, set())) is not None:
                out[r.arc_request_id] = out.get(r.arc_request_id, 0) + 1
    return out


def objection_words(count: int) -> str:
    """ "1 neighbor objection", "2 neighbor objections"."""
    return f"{count} neighbor objection{'' if count == 1 else 's'}"


def summary(req: ArcRequest) -> dict:
    with system_access("signoff summary"):
        rows = list(
            SignoffRequest.objects.filter(arc_request=req)
            .exclude(state=SignoffState.WITHDRAWN)
            .select_related("lot")
            .prefetch_related("responses")
        )
    counts = dict.fromkeys(
        (
            SignoffState.PENDING,
            SignoffState.APPROVED,
            SignoffState.OBJECTED,
            SignoffState.ACKNOWLEDGED,
            SignoffState.NO_RESPONSE,
        ),
        0,
    )
    names = owner_names([r.lot_id for r in rows if r.lot_id])
    with system_access("signoff summary: lapses"):
        lapses = {
            x.signoff_id: x
            for x in SignoffLapse.objects.filter(THIS_ROUND, signoff__arc_request=req)
        }
        objection_marks = _objection_marks([req.pk])
        reminders = {}
        for sid in SignoffReminder.objects.filter(THIS_ROUND, signoff__arc_request=req).values_list(
            "signoff_id", flat=True
        ):
            reminders[sid] = reminders.get(sid, 0) + 1
    late = 0
    for r in rows:
        r.owner_names = names.get(r.lot_id, "")
        answers = list(r.responses.all())
        r.last_response = answers[-1] if answers else None
        # D142: every answer keeps its own signer and the address signed
        # for (several owners of one home each show their own name).
        r.earlier_answers = answers[:-1]
        # The answer the row stands on: while the neighbor objects, their
        # objecting answer, also when a clean paper form was signed after it.
        objecting = _objecting_answer(r, answers, objection_marks.get(r.pk, set()))
        r.objects = objecting is not None
        r.paper_objection = r.objects and r.state != SignoffState.OBJECTED
        r.shown_answer = objecting or r.last_response
        r.other_answers = [a for a in answers if a is not r.shown_answer]
        # 0.48.0: "no response after N reminders", and a late answer marked.
        r.lapse_record = lapses.get(r.pk)
        r.reminder_count = reminders.get(r.pk, 0)
        r.objection_marked = r.pk in objection_marks
        r.late_answer = bool(
            r.last_response
            and r.lapse_record
            and r.last_response.created_at > r.lapse_record.recorded_at
        )
        late += r.late_answer
        counts[r.state] = counts.get(r.state, 0) + 1
    # Objections come first; the others keep their order.
    rows.sort(key=lambda r: not r.objects)
    objections = [r for r in rows if r.objects]
    # Each neighbor is counted once on the card: under the objections, else
    # by what is recorded.
    others = [r.state for r in rows if not r.objects]
    return {
        "rows": rows,
        "counts": counts,
        "objections": objections,
        "paper_objections": sum(1 for r in objections if r.paper_objection),
        "acknowledged_plain": others.count(SignoffState.ACKNOWLEDGED),
        "approved_plain": others.count(SignoffState.APPROVED),
        "deadline": deadline(req),
        "late": late,
    }


def answer_line(response: SignoffResponse) -> str:
    """One recorded acknowledgement for the printed form and the decision
    letter: "Acknowledged, no objection: Alex Doe, Owner of 12 Example Lane,
    on May 3, 2026 (in the portal)"."""
    when = response.signed_on or timezone.localtime(response.created_at).date()
    return (
        f"{response.get_position_display()}: {single_line(response.signer_name)}, "
        f"{response.signing_as_display}, on {when:%B} {when.day}, {when.year} "
        f"({response.get_channel_display().lower()})"
    )


def recorded_answers(req: ArcRequest) -> list[SignoffResponse]:
    """Every neighbor answer on the request, oldest first (decision letter): never one about
    an earlier version of the project, when they were asked again about the changed one (#684)."""
    with system_access("signoff answers"):
        return list(
            SignoffResponse.objects.filter(signoff__arc_request=req)
            .filter(
                THIS_ROUND
                | models.Q(ask_round__isnull=True, signoff__sent_at__isnull=True)
                | models.Q(ask_round__isnull=True, created_at__gte=models.F("signoff__sent_at"))
            )
            .exclude(signoff__state=SignoffState.WITHDRAWN)
            .order_by("created_at", "id")
        )


# --- The printable form ---------------------------------------------------------------


DEFAULT_CONDITIONS = (
    "In order for this review and approval to be considered, you agree that any costs "
    "involved in implementing the requested alteration are yours to bear and in no way give "
    "you any exclusive use of the Common Area; and that should the alteration require any "
    "additional maintenance or upkeep, those future costs will be at your expense."
)
DEFAULT_TYPES = ["Landscape", "Building exterior", "Satellite dish", "Other"]
LOCATIONS = [("front", "Front"), ("side", "Side"), ("rear", "Rear"), ("other", "Other")]


def hidden_from_neighbors(req: ArcRequest) -> set[int]:
    """Files a neighbor never sees: those the applicant took off, and the
    township permits (Aikido #15, owner 2026-12-16: neighbors see the plans
    only, never permit papers)."""
    from arc.services import PERMIT_LABEL, removed_file_ids
    from documents.attachments import attachments_for

    permits = attachments_for(req).filter(label__startswith=PERMIT_LABEL)
    return set(removed_file_ids(req)) | set(permits.values_list("pk", flat=True))


def neighbor_files(req: ArcRequest):
    """The plans and photos a neighbor sees: on their page, and printed
    behind the paper form (``arc.form_files``)."""
    from arc.signoff_views import SIGNED_FORM_LABELS
    from documents.attachments import attachments_for

    return (
        attachments_for(req)
        .exclude(label__in=SIGNED_FORM_LABELS)
        .exclude(pk__in=hidden_from_neighbors(req))
    )


FILES_NOT_ENCLOSED = (
    "The plans and photos uploaded with this request are not printed with this copy. To see "
    "them, sign in to the owners' portal and open the request, or ask the association."
)


def _pages(n: int) -> str:
    return "1 page" if n == 1 else f"{n} pages"


def _form_files_words(files) -> dict:
    """The attachments as item 9 of the form lists them."""
    printed = []
    for n, f in enumerate(files.printed, start=1):
        pages = _pages(f.pages)
        if f.total > f.pages:
            pages = f"first {f.pages} of {f.total} pages; see the rest in the portal"
        printed.append(f"Attachment {n}: {f.name} ({pages})")
    return {"printed": printed, "left_out": [f"{name}: {why}" for name, why in files.left_out]}


def signoff_form_pdf(
    req: ArcRequest, *, actor=None, with_files: bool = False, request=None
) -> bytes:
    """The association's alteration request form, prefilled from the request:
    owner and address, dates, contact, type, location, scope, materials, the
    left and right neighbors (and any others) with signature lines, the
    attachments, the conditions, and the owner's signature. Laid out
    by ``arc.form_pdf`` (owner 2026-12-02); a neighbor signs to acknowledge,
    never to object on paper. ``with_files``: the plans and photos a neighbor
    sees online are printed after it (``arc.form_files``); without them (the
    copy that is mailed: five sheets fit an envelope) it says where they are."""
    from arc import form_files, form_pdf, paper
    from arc.models import ArcProjectType
    from community.models import CommunityProfile, ContactProfile

    profile = CommunityProfile.get()
    with system_access("alteration form"):
        applicant = req.applicant
        contact = ContactProfile.objects.filter(person=applicant).first()
        email = applicant.user.email if applicant.user_id else applicant.email
        rows = list(
            SignoffRequest.objects.filter(arc_request=req)
            .exclude(state=SignoffState.WITHDRAWN)
            .select_related("lot")
            .prefetch_related("responses")
        )
        sides = {}
        for n in LotNeighbor.objects.unscoped("signoff form pdf: neighbors").filter(lot=req.lot):
            sides[n.neighbor_id] = n.side
    names = owner_names([r.lot_id for r in rows if r.lot_id])
    order = {"left": 0, "right": 1}
    rows.sort(key=lambda r: (order.get(sides.get(r.lot_id), 2), r.pk))
    types = [t.name for t in ArcProjectType.objects.filter(active=True)] or DEFAULT_TYPES
    chosen = [n.lower() for n in req.type_names]
    neighbors = []
    for row in rows:
        if row.lot_id:
            who = names.get(row.lot_id, "")
            side = sides.get(row.lot_id)
            heading = (
                (f"{side.title()} neighbor: " if side in ("left", "right") else "Also affected: ")
                + (f"{who}, " if who else "")
                + row.lot.legal_label
            )
        else:
            heading = "Also asked: " + row.label
        neighbors.append(
            {
                "heading": heading,
                # D142: answers already recorded, each with who signed and the
                # home they signed for, as stored when they signed.
                "recorded": [form_pdf.recorded_line(a) for a in row.responses.all()],
                "reference": f"Reference: SO-{row.pk}",
            }
        )
    if not rows:
        neighbors = [
            {"heading": f"{side} neighbor: name and address", "recorded": [], "reference": ""}
            for side in ("Left", "Right")
        ]
    reference = paper.reference_for_request(req, actor)
    data = {
        "legal_name": profile.legal_name,
        "reference": f"ARC-{req.pk}",
        "return_to": profile.arc_form_return_to or "Please return the completed form to the board.",
        "owner": applicant.display_name,
        "start": form_pdf.long_date(req.planned_start),
        "address": req.lot.legal_label,
        "finish": form_pdf.long_date(req.planned_completion),
        "phone": contact.phone if contact else "",
        "email": email or "",
        "types": [(t, t.lower() in chosen) for t in types],
        "other_type": ", ".join(
            n for n in req.type_names if n.lower() not in [t.lower() for t in types]
        ),
        "locations": [(label, v in req.location_codes) for v, label in LOCATIONS],
        "location_detail": req.location_detail or "",
        "scope": f"{req.title}. {req.description}"[:1800],
        "materials": (req.materials or "")[:1200],
        "neighbors": neighbors,
        "conditions": profile.arc_form_conditions or DEFAULT_CONDITIONS,
    }

    def draw(words: dict, *, attachments: bool = False) -> bytes:
        # 0.71.0: the reference, its QR code and how to email the signed
        # form to the association's inbox (arc.paper).
        block = paper.form_paper_block(reference, attachments=attachments)
        return form_pdf.draw_form({**data, "files": words, "paper": block})

    if not with_files:
        left = {"not_with_this_copy": FILES_NOT_ENCLOSED}
        return draw(left if neighbor_files(req).exists() else {})
    files = form_files.gather(req)
    while files.printed:
        form = draw(_form_files_words(files), attachments=True)
        whole = form_files.behind(form, files, reference=reference.text)
        now = form_files.still(req, files)
        if now is not files:  # a file was removed or blocked meanwhile: again without it
            files = now
            continue
        if whole is not None:
            form_files.record(req, files, actor=actor, request=request)
            return whole
        files = form_files.not_joined(files)
    return draw(_form_files_words(files))


def application_form_pdf(ref, *, owner_name: str = "", neighbor_names: bool = True) -> bytes:
    """A blank paper application for one home (0.71.0): the same form with
    the home's address (and the owner's name when one was chosen) filled in,
    everything else to write by hand, and the reference ``ARC-A<n>-<code>``
    so the filled-in scan emailed to the inbox is matched to it.
    ``neighbor_names=False`` (an ARC reviewer's form, review 0.85.0 finding
    5): the neighbors' homes by address only, no owner names from the
    register."""
    from arc import form_pdf, paper
    from arc.models import ArcProjectType
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    with system_access("blank application form"):
        lot = ref.lot
        sides = {
            n.neighbor_id: n.side
            for n in LotNeighbor.objects.unscoped("application form pdf: neighbors").filter(lot=lot)
        }
    names = owner_names(list(sides)) if neighbor_names else {}
    neighbors = []
    with system_access("blank application neighbors"):
        lots = {x.pk: x for x in Lot.objects.filter(pk__in=list(sides))}
    order = {"left": 0, "right": 1}
    for lot_id, side in sorted(sides.items(), key=lambda kv: (order.get(kv[1], 2), kv[0])):
        if lot_id not in lots:
            continue
        who = names.get(lot_id, "")
        neighbors.append(
            {
                "heading": (
                    f"{side.title()} neighbor: " if side in ("left", "right") else "Also affected: "
                )
                + (f"{who}, " if who else "")
                + lots[lot_id].legal_label,
                "recorded": [],
                "reference": "",
            }
        )
    if not neighbors:
        neighbors = [
            {"heading": f"{side} neighbor: name and address", "recorded": [], "reference": ""}
            for side in ("Left", "Right")
        ]
    types = [t.name for t in ArcProjectType.objects.filter(active=True)] or DEFAULT_TYPES
    return form_pdf.draw_form(
        {
            "legal_name": profile.legal_name,
            "reference": ref.text,
            "intro": (
                f"Reference {ref.text}. Fill in every item, sign, and return it; the "
                "committee checks it before anything is filed in your name."
            ),
            "return_to": profile.arc_form_return_to
            or "Please return the completed form to the board.",
            "owner": single_line(owner_name),
            "start": "",
            "address": lot.legal_label,
            "finish": "",
            "phone": "",
            "email": "",
            "types": [(t, False) for t in types],
            "other_type": "",
            "locations": [(label, False) for _v, label in LOCATIONS],
            "location_detail": "",
            "scope": "",
            "materials": "",
            "neighbors": neighbors,
            "conditions": profile.arc_form_conditions or DEFAULT_CONDITIONS,
            "paper": paper.form_paper_block(ref, application=True),
        }
    )


# --- Reading a scanned, signed form ---------------------------------------------------


def request_reading(req: ArcRequest, attachment_id: int, *, actor, request=None) -> ScanReading:
    """Queue an automatic reading of an uploaded signed form."""
    if not can(actor, "arc.intake"):
        raise PermissionDenied("signoff")
    from arc.services import is_recused
    from documents.attachments import attachments_for

    if is_recused(actor, req):
        raise PermissionDenied("signoff")
    from core import ai as _ai

    if _ai.papers_stopped():
        raise SignoffError(f"{_ai.NOT_CONFIRMED} Until then, enter the answers by hand.")
    if not _ai.api_key():
        raise SignoffError(
            "Automatic reading is not set up (no Gemini key). Enter the answers by hand."
        )
    from arc.services import removed_file_ids

    # 0.88.0 review (B2): never a file removed from the draft.
    if attachment_id in removed_file_ids(req) or (
        not attachments_for(req).filter(pk=attachment_id).exists()
    ):
        raise SignoffError("Choose one of this request's files.")
    if not _is_signed_form(req, attachment_id):
        # Gemini reads only signed sign-off forms (core/ai.py), never a plan,
        # photo or permit (Aikido #20).
        raise SignoffError("Only an uploaded signed acknowledgment form is read automatically.")
    reading = ScanReading.objects.create(
        arc_request=req, attachment_id=attachment_id, requested_by=actor
    )
    record_event("arc.scan_reading_requested", actor=actor, request=request, target=req)
    from arc.tasks import read_signed_form

    transaction.on_commit(lambda: read_signed_form.defer(reading_id=reading.pk))
    return reading


# A proposal's position when the scan shows an objection marked on an older form.
PROPOSAL_OBJECTION_MARKED = SignoffState.OBJECTED


def _is_signed_form(req: ArcRequest, attachment_id: int) -> bool:
    from arc.signoff_views import SIGNED_FORM_LABELS
    from documents.attachments import attachments_for

    return attachments_for(req).filter(pk=attachment_id, label__in=SIGNED_FORM_LABELS).exists()


def _is_removed(req: ArcRequest, attachment_id: int) -> bool:
    from arc.services import removed_file_ids

    return attachment_id in removed_file_ids(req)


def run_reading(reading: ScanReading) -> int:
    """Read the form with Gemini and store its proposals (worker task)."""
    from core import ai
    from documents.attachments import attachments_for, current_scan, scan_allows_download

    req = ArcRequest.objects.unscoped("scan reading").get(pk=reading.arc_request_id)
    attachment = attachments_for(req).filter(pk=reading.attachment_id).first()
    if attachment is not None and not _is_signed_form(req, attachment.pk):
        attachment = None  # checked again in the worker (Aikido #20)
    if attachment is not None and _is_removed(req, attachment.pk):
        attachment = None  # taken off the request since the reading was asked for
    if attachment is None or not scan_allows_download(current_scan(attachment)):
        ScanReading.objects.filter(pk=reading.pk).update(state="failed", error="File not available")
        return 0
    with system_access("scan reading"):
        rows = list(
            SignoffRequest.objects.filter(arc_request=req)
            .exclude(state=SignoffState.WITHDRAWN)
            .select_related("lot")
        )
    expected = [{"reference": f"SO-{r.pk}", "who": r.label} for r in rows]
    try:
        with attachment.file.open("rb") as fh:
            data = fh.read()
        found = ai.read_signed_form(data, attachment.content_type, expected)
    except ai.AIError as exc:
        ScanReading.objects.filter(pk=reading.pk).update(state="failed", error=str(exc)[:200])
        return 0
    by_ref = {f"SO-{r.pk}": r for r in rows}
    created = 0
    for item in found:
        signoff = by_ref.get(str(item.get("reference", "")).strip().upper())
        # The form is signed to acknowledge, never to object (owner 2026-12-02).
        # An older printed form may still carry a ticked "I object": that
        # proposal is flagged for whoever checks it, and confirming it still
        # records only the acknowledgement.
        objection = item.get("objection_marked") is True
        position = PROPOSAL_OBJECTION_MARKED if objection else SignoffState.ACKNOWLEDGED
        SignoffProposal.objects.create(
            reading=reading,
            signoff=signoff,
            signer_name=single_line(str(item.get("signer_name", "")))[:200],
            position=position,
            signed_on=_date(item.get("signed_on")),
            confidence=max(0, min(int(item.get("confidence") or 0), 100)),
        )
        created += 1
    ScanReading.objects.filter(pk=reading.pk).update(state="done")
    record_event(
        "arc.scan_reading_done",
        actor=None,
        target=req,
        metadata={"proposals": created},
    )
    return created


def _date(value):
    try:
        return datetime.date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def confirm_proposal(
    proposal: SignoffProposal,
    *,
    actor,
    signer_name=None,
    retarget: SignoffRequest | None = None,
    request=None,
) -> SignoffResponse:
    """A person accepts what the
    reader proposed, optionally correcting it. Recorded as a paper sign-off
    with the scanned form as evidence: the neutral acknowledgement only,
    whatever the scan shows (a paper form never records an objection, and
    never "no objection" either, BUG-001). A proposal flagged with an older
    form's "I object" keeps its flag, which the committee sees on the list."""
    from arc.services import is_recused

    if actor is SYSTEM or not can(actor, "arc.intake"):
        raise PermissionDenied("signoff")
    if is_recused(actor, proposal.reading.arc_request):
        raise PermissionDenied("recused")
    if proposal.state != "pending":
        raise SignoffError("This has already been dealt with.")
    if retarget is not None and retarget.arc_request_id != proposal.reading.arc_request_id:
        raise SignoffError("That neighbor is not on this request.")
    signoff = retarget or proposal.signoff
    if signoff is None:
        raise SignoffError("Choose which neighbor this signature belongs to.")
    reading = proposal.reading
    if _is_removed(reading.arc_request, reading.attachment_id):
        raise SignoffError("The form this was read from was removed from the request.")
    objects = proposal.position == PROPOSAL_OBJECTION_MARKED
    with transaction.atomic():
        hold_answers(reading.arc_request)
        # One answer per signature: a second click at the same moment waits here.
        locked = SignoffProposal.objects.select_for_update().get(pk=proposal.pk)
        if locked.state != "pending":
            raise SignoffError("This has already been dealt with.")
        response = respond(
            signoff,
            position=SignoffState.ACKNOWLEDGED,
            signer_name=signer_name or proposal.signer_name,
            channel=SignoffChannel.PAPER,
            actor=actor,
            signed_on=proposal.signed_on,
            evidence_attachment_id=reading.attachment_id,
            request=request,
            hold=True,
        )
        SignoffProposal.objects.filter(pk=proposal.pk).update(
            signoff=signoff,
            state="confirmed",
            decided_by=actor,
            # As corrected: the objection mark is matched to its signer by name.
            signer_name=response.signer_name,
        )
        proposal.signoff = signoff
        # Only now, so the emails know of an objection on the form; saved with the
        # answer, so the request never stays with the neighbors.
        pass_on(signoff, response, objects=objects)
    if objects:
        record_event(
            "arc.signoff_objection_marked",
            actor=_user(actor),
            request=request,
            target=reading.arc_request,
            metadata={"signoff_id": signoff.pk},
        )
    return response


def reject_proposal(proposal: SignoffProposal, *, actor) -> None:
    require(actor, "arc.intake")
    from arc.services import is_recused

    if is_recused(actor, proposal.reading.arc_request):
        raise PermissionDenied("recused")
    SignoffProposal.objects.filter(pk=proposal.pk, state="pending").update(
        state="rejected", decided_by=actor
    )


def _user(actor):
    return None if actor is SYSTEM else actor


# --- Reminders and the deadline (0.48.0) --------------------------------------------------


def deadline(req: ArcRequest):
    """The day the neighbors were asked to answer by (the latest of the
    waiting ones), or None without a respond-by rule or anyone asked."""
    days = []
    with system_access("acknowledgement deadline"):
        rows = list(
            SignoffRequest.objects.filter(
                arc_request=req, state=SignoffState.PENDING, sent_at__isnull=False
            )
        )
    for s in rows:
        d = respond_by(s)
        if d is not None:
            days.append(d)
    return max(days) if days else None


def _reminder_offsets() -> list[tuple[int, int]]:
    """[(reminder number, days before the deadline)] as the board set them."""
    out = []
    for number, key in (
        (1, "arc.signoff_first_reminder_days"),
        (2, "arc.signoff_last_reminder_days"),
    ):
        days = rule(key)
        if days:
            out.append((number, int(days)))
    return out


def _emails_for(signoff) -> set[str]:
    emails = set()
    if signoff.lot_id:
        for o in _owners_of(signoff.lot_id):
            user = o.person.user
            if user is None or not (user.is_active and user.email):
                continue
            if _can_open(user, signoff):
                emails.add(user.email)
    return emails


def _remind(signoff, number: int, by) -> str:
    needed = reminders.ref("arc_neighbor", signoff.pk, signoff.ask_round)
    if not reminders.still(needed):
        return ""  # answered, or the request decided, since the list was read
    emails = _emails_for(signoff)
    channel = "email" if emails else "paper"
    try:
        with transaction.atomic():
            SignoffReminder.objects.create(
                signoff=signoff, ask_round=signoff.ask_round, number=number, channel=channel
            )
    except IntegrityError:
        return ""
    if emails:
        req = signoff.arc_request
        link = settings.PORTAL_BASE_URL + reverse("signoff_detail", args=[signoff.pk])
        where = single_line(req.lot.street_address)
        names = {}
        for o in _owners_of(signoff.lot_id) if signoff.lot_id else ():
            if o.person.user_id and o.person.user.email:
                names.setdefault(o.person.user.email, o.person.display_name)
        for email in emails:
            # 0.88.0: the same warm, clear email as the first ask.
            subject, body = neighbor_request_email(
                req,
                signoff,
                name=names.get(email, ""),
                where=where,
                link=link,
                reminder=True,
                due=by,
            )
            send_update(
                {email},
                subject=subject,
                body=body,
                link=link,
                buttons={link: REVIEW_BUTTON},
                about=("arc_signoff", signoff.pk),
                reminder=needed,
            )
    record_event(
        "arc.signoff_reminded",
        target=signoff.arc_request,
        metadata={"signoff_id": signoff.pk, "number": number, "channel": channel},
    )
    return channel


def _lapse_all(req: ArcRequest, by) -> int:
    """Record each neighbor who did not answer as "no response after N
    reminders" and send the request on to the committee."""
    with transaction.atomic(), system_access("acknowledgement lapse"):
        hold_answers(req)
        now = ArcRequest.objects.select_for_update().get(pk=req.pk)
        if now.state != ArcState.NEIGHBORS or deadline(now) != by:
            return 0  # decided, sent on or withdrawn a moment ago, or a home asked since
        waiting = list(
            SignoffRequest.objects.select_for_update(of=("self",)).filter(
                arc_request=req, state=SignoffState.PENDING
            )
        )
        for s in waiting:
            n = SignoffReminder.objects.filter(signoff=s, ask_round=s.ask_round).count()
            SignoffLapse.objects.create(signoff=s, ask_round=s.ask_round, reminders=n, deadline=by)
            SignoffRequest.objects.filter(pk=s.pk).update(state=SignoffState.NO_RESPONSE)
    record_event(
        "arc.signoffs_lapsed",
        target=req,
        metadata={"request_id": req.pk, "no_response": len(waiting)},
    )
    if submit_if_acknowledged(req):
        _tell_neighbors_moved_on(req, waiting)
    return len(waiting)


def _tell_neighbors_moved_on(req: ArcRequest, lapsed: list) -> None:
    where = single_line(req.lot.street_address)
    for s in lapsed:
        emails = _emails_for(s)
        if not emails:
            continue
        link = settings.PORTAL_BASE_URL + reverse("signoff_detail", args=[s.pk])
        for email in emails:
            send_update(
                {email},
                subject=f"[{short_name()}] Your neighbor's project went to the committee",
                body=(
                    f"The project at {where} has gone to the architectural committee without "
                    "your answer, so you are recorded as 'no response' (neither for nor "
                    "against). You can still answer. The committee sees a late answer before "
                    f"it decides.\n{link}\n\n-- \n" + settings.SITE_NAME
                ),
                link=link,
                about=("arc_signoff_closed", s.pk),
            )


def _tell_committee(signoff, *, objects: bool, late: bool) -> None:
    """A late answer, or an objection, once the request is with the committee:
    it is shown on the request, and the request's reviewers are told."""
    req = signoff.arc_request
    if req.state not in (ArcState.SUBMITTED, ArcState.IN_REVIEW, ArcState.APPEAL):
        return
    from arc import notify

    notify.late_acknowledgement(req, objects=objects, late=late)


def run_deadlines(today=None) -> dict:
    """Daily (``arc.tasks.signoff_deadlines``): remind neighbors who have
    not answered as the deadline nears, then at the deadline send the
    request on (rule ``arc.signoff_on_no_response`` = proceed) or let it
    wait (= wait)."""
    today = today or timezone.localdate()
    out = {"email": 0, "paper": 0, "lapsed": 0}
    with system_access("acknowledgement deadlines"):
        reqs = list(ArcRequest.objects.filter(state=ArcState.NEIGHBORS).select_related("lot"))
    offsets = _reminder_offsets()
    proceed = (rule("arc.signoff_on_no_response") or "proceed") == "proceed"
    failed = []
    for req in reqs:
        try:
            _run_deadline(req, today, offsets, proceed, out)
        except Exception as exc:  # one request's failure never stops the others
            logger.exception("arc.signoff_deadline_failed", extra={"request_id": req.pk})
            failed.append(exc)
    if failed:  # the job still shows as failed on System administration
        raise failed[0]
    return out


def _run_deadline(req, today, offsets, proceed, out) -> None:
    with system_access("acknowledgement deadlines"):
        # Decided, sent on or withdrawn since the list was read: nobody is reminded, and
        # nobody is recorded as not having answered.
        if not ArcRequest.objects.filter(pk=req.pk, state=ArcState.NEIGHBORS).exists():
            return
        waiting = list(
            SignoffRequest.objects.filter(
                arc_request=req, state=SignoffState.PENDING, sent_at__isnull=False
            ).select_related("lot", "arc_request__lot")
        )
    for s in waiting:
        by = respond_by(s)
        if by is None:
            continue
        left = (by - today).days
        for number, before in offsets:
            if (
                0 <= left <= before
                and not SignoffReminder.objects.filter(
                    signoff=s, ask_round=s.ask_round, number=number
                ).exists()
            ):
                channel = _remind(s, number, by)
                if channel:
                    out[channel] += 1
                break  # one reminder a day at most
    by = deadline(req)
    if proceed and by is not None and today > by:
        out["lapsed"] += _lapse_all(req, by)


def paper_reminders(req: ArcRequest | None = None):
    """Paper reminders to mail (neighbors without a login), still unanswered."""
    qs = SignoffReminder.objects.filter(
        THIS_ROUND,
        channel="paper",
        signoff__state=SignoffState.PENDING,
        signoff__arc_request__state=ArcState.NEIGHBORS,
    ).select_related("signoff__arc_request")
    if req is not None:
        qs = qs.filter(signoff__arc_request=req)
    return list(qs)

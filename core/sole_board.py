"""The sole board member (D177, owner 2026-12-08).

"If there's only one board member, all activities should be allowed to the
sole board member to perform."

The rule holds while exactly one person holds an active board seat today,
unless that person ended another board member's seat themselves in the last
90 days (nobody removes colleagues to gain sole powers). It is computed live
on every check (``core.request_cache`` remembers it for one page read only).

While it holds, the sole board member, with a FRESH second factor
(``core.fresh_mfa``), completes alone what otherwise needs someone else:

* own-matter refusals (``core.conflicts``, D65): their own home's matters,
  the register import's own-home, own-stage and own-email skips, ownership
  and account changes on their own home;
* second approvals, "a different board member" rules and the always-two
  floors (D111), and the board-member-confirms rules on Keys and connections
  (D93, D135, D148), through ``core.setup_mode.may_act_alone``;
* delayed-with-notice waits that only a board member could refuse
  (``core.delayed``): nobody else can refuse them;
* self-grants of an office (board permissions go through ``core.delayed``).
  A board seat for oneself is still refused.

Each is a ``core.SoloApproval`` with basis ``sole_board`` (append-only),
audited ``sole_board.approved_alone`` (ids, area and action only), and pages
show "approved alone (sole board member)". When a second board member is
seated the rule ends by itself (audited ``sole_board.ended``) and the new
member's My items lists what was done alone until they acknowledge it.

Unchanged: setup mode's real-money refusals, the manager never decides, the
owner account recovery wait (D58), backup restore rules (D98), every owner
vote, strong authentication, audit logging and append-only records.
"""

from __future__ import annotations

import contextlib
import contextvars
import datetime
from urllib.parse import urlencode

from django.urls import reverse
from django.utils import timezone

from core import policy

GUARD_DAYS = 90
BANNER = (
    "You are the only board member: you can complete every board step alone, except "
    "approving or paying your own expense claims; each is recorded and shown to the next board "
    "member."
)
ALONE_WORDS = "approved alone (sole board member)"
BASIS = "sole_board"

_request: contextvars.ContextVar = contextvars.ContextVar("sole_board_request", default=None)
_asked: contextvars.ContextVar = contextvars.ContextVar("sole_board_asked", default=None)


class CurrentRequestMiddleware:
    """Keeps the request being served for the own-matter checks, which are
    called deep in services without one (``core.conflicts.own_matter``)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _request.set(request)
        asked = _asked.set(None)  # nothing carried over from the last request
        try:
            return self.get_response(request)
        finally:
            _asked.reset(asked)
            _request.reset(token)


@contextlib.contextmanager
def serving(request):
    """Use ``request`` as the current request (a service called with one,
    outside the middleware: tests, the worker)."""
    if request is None:
        yield
        return
    token = _request.set(request)
    try:
        yield
    finally:
        _request.reset(token)


def current_request():
    return _request.get()


# --- Whether the rule holds ---------------------------------------------------------------


def _board_people() -> set[int]:
    return set(policy._people_by_group().get(policy.BOARD, set()))


def sole_person_id() -> int | None:
    """The one person with an active board seat today, or None."""
    from core import request_cache

    def read():
        people = _board_people()
        return next(iter(people)) if len(people) == 1 else None

    return request_cache.remember("sole_board.person", read)


def holds() -> bool:
    """Exactly one person holds an active board seat today."""
    return sole_person_id() is not None


def removed_a_colleague(actor) -> bool:
    """``actor`` ended another person's board seat in the last 90 days."""
    from core import request_cache

    return request_cache.remember(f"sole_board.removed.{actor.pk}", lambda: _removed(actor))


def _removed(actor) -> bool:
    """The guard holds until 90 days after the later of when the seat's end
    was recorded and the end date itself (review 0.84.0 M1: an end date set
    months ahead must not let the rule start the day the seat lapses)."""
    from audit.models import AuditEvent

    person_id = policy.roles_for(actor).person_id
    now = timezone.now()
    window = datetime.timedelta(days=GUARD_DAYS)
    rows = AuditEvent.objects.filter(action="seat.ended", actor_id=actor.pk).values_list(
        "occurred_at", "metadata"
    )
    for occurred_at, meta in rows:
        meta = meta or {}
        if person_id in (meta.get("person_id"), meta.get("kept_by")):
            continue  # one's own resignation, or one's own duplicate merged (0.85.0)
        if meta.get("new_term") is True:
            continue  # re-elected: the next term started the same day (#655)
        until = occurred_at
        try:
            ended_on = datetime.date.fromisoformat(str(meta.get("ended_on") or ""))
        except ValueError:
            ended_on = None
        if ended_on is not None:
            end_at = timezone.make_aware(
                datetime.datetime.combine(ended_on, datetime.time.min),
                timezone.get_current_timezone(),
            )
            until = max(until, end_at)
        if now < until + window:
            return True
    return False


def applies(actor) -> bool:
    """``actor`` is the sole board member and the rule holds for them (a
    fresh second factor is still needed to act: :func:`may_act_alone`)."""
    if actor is None or actor is policy.SYSTEM or not getattr(actor, "is_authenticated", False):
        return False
    roles = policy.roles_for(actor)
    if policy.BOARD not in roles.groups or roles.person_id is None:
        return False  # owners and staff pay no query
    if roles.person_id != sole_person_id():
        return False
    return not removed_a_colleague(actor)


def may_act_alone(actor, request=None) -> bool:
    """The sole board member with a fresh second factor (never while
    demo-switched), within the security level's one window (D168)."""
    request = request if request is not None else current_request()
    from core import fresh_mfa

    if request is not None and fresh_mfa.is_fresh(request):
        _asked.set(None)
        return applies(actor)
    # Remembered for the refusal's wording (``core.setup_mode.refusal``);
    # whether the rule applies is read only then (no query on a page read).
    _asked.set(actor)
    return False


def asked_without_check(actor=None) -> bool:
    """The last ``may_act_alone`` in this context was the sole board member
    without a fresh check (or ``actor`` is the sole board member)."""
    if actor is not None:
        return applies(actor)
    return applies(_asked.get())


def fresh_needed_words() -> str:
    from core import fresh_mfa

    return (
        "You are the only board member, so you can complete this alone: confirm it's you with "
        f"your passkey or authenticator app first (the check lasts {fresh_mfa.window_words()}), "
        "then try again."
    )


# --- Records ------------------------------------------------------------------------------


def _lot_number(obj) -> str:
    """The lot number the record concerns ("" when none): never a name."""
    from community.models import Lot
    from core import conflicts
    from core.scoping import system_access

    try:
        lots, _people, _users, _on = conflicts.parties(obj)
    except Exception:  # a record without a lot
        return ""
    if not lots:
        return ""
    with system_access("sole board: lot number"):
        numbers = sorted(Lot.objects.filter(pk__in=lots).values_list("number", flat=True))
    return ",".join(str(n) for n in numbers)[:40]


def serialize() -> None:
    """One advisory lock (inside the caller's transaction) taken by a step
    done alone as the sole board member and by recording a board seat, so
    the two never interleave (Aikido #16). Outside a transaction: nothing."""
    from django.db import connection

    from core.locks import lock

    if connection.in_atomic_block:
        lock("sole_board", 0)


def record(actor, request, action: str, obj, *, area: str = ""):
    """Record that the sole board member completed ``action`` on ``obj``
    alone (append-only, audited; ids, area and action only)."""
    from audit.services import record_event
    from core.models import SoloApproval

    # Review 0.84.0 L5: the board read once per request may be stale if a
    # second seat was recorded meanwhile; read it again, uncached, before the
    # step is recorded (inside the step's transaction) and refuse if the rule
    # no longer holds. Aikido #16: under the lock a new seat takes too, so a
    # seat committed between this read and the step's commit cannot slip in.
    serialize()
    if board_people_now() != {policy.roles_for(actor).person_id}:
        from django.core.exceptions import PermissionDenied

        raise PermissionDenied("The board has more than one member now: ask another board member.")
    target_type, target_id = obj._meta.label_lower[:60], str(obj.pk)[:32]
    area = (area or action.split(".", 1)[0])[:40]
    row = SoloApproval.objects.create(
        action=action[:60],
        target_type=target_type,
        target_id=target_id,
        by=actor,
        basis=BASIS,
        area=area,
        lot_number=_lot_number(obj),
    )
    record_event(
        "sole_board.approved_alone",
        actor=actor,
        request=request,
        metadata={
            "action": action[:60],
            "area": area,
            "target_type": target_type,
            "target_id": target_id,
        },
    )
    return row


def own_matter_override(
    actor, obj, *, area: str = "", action: str = "", record_step: bool = False
) -> bool:
    """Whether the sole board member may advance ``obj``, their own matter,
    now (fresh check on the current request). A pure check unless ``record_step``
    (review 0.84.0 L4, 0.85.0 finding 6): only a step actually advanced
    (``core.conflicts.refuse``, ``Workflow.apply``, a service passing
    ``record=True``) records it, the first time for each matter in the
    request; list filters, check steps and page reads write nothing."""
    request = current_request()
    if not may_act_alone(actor, request):
        return False
    if not record_step or getattr(obj, "pk", None) is None or not hasattr(obj, "_meta"):
        return True
    if getattr(request, "method", "POST") not in ("GET", "HEAD"):
        seen = request.__dict__.setdefault("_sole_board_seen", set())
        key = (obj._meta.label_lower, obj.pk)
        if key not in seen:
            seen.add(key)
            record(actor, request, action or "own_matter", obj, area=area or "own matter")
    return True


# --- Ending: a second board member is seated -----------------------------------------------


def seat_recorded(before: set[int], *, actor=None, request=None) -> None:
    """Called after a board seat is recorded: when the board went from one
    member to more, the rule has ended (audited, once)."""
    from audit.services import record_event

    if len(before) != 1:
        return
    from core import request_cache

    request_cache.forget("sole_board")
    request_cache.forget("policy.people_by_group")
    after = set(policy._read_people_by_group().get(policy.BOARD, set()))
    if len(after) > 1:
        # Inside the seat's transaction: kept or rolled back with it.
        record_event(
            "sole_board.ended",
            actor=None if actor is policy.SYSTEM else actor,
            request=request,
            metadata={"members": len(after)},
        )


def board_people_now() -> set[int]:
    from core.scoping import system_access

    with system_access("sole board: members"):
        return set(policy._read_people_by_group().get(policy.BOARD, set()))


def unacknowledged(user):
    """The records done alone by a sole board member (someone else) that
    ``user``, a board member, has not acknowledged yet, oldest first."""
    from core.models import SoleBoardAcknowledgement, SoloApproval

    if user is None or not getattr(user, "is_authenticated", False):
        return []
    if policy.BOARD not in policy.roles_for(user).groups or holds():
        return []
    from django.db.models import Max, Subquery, Value
    from django.db.models.functions import Coalesce

    # One query: the rows after this member's last acknowledgement.
    last = (
        SoleBoardAcknowledgement.objects.filter(by=user)
        .values("by")
        .annotate(m=Max("through_id"))
        .values("m")
    )
    return list(
        SoloApproval.objects.filter(basis=BASIS)
        .exclude(by=user)
        .filter(pk__gt=Coalesce(Subquery(last[:1]), Value(0)))
        .order_by("at", "id")
    )


def acknowledge(user, *, request=None):
    from audit.services import record_event
    from core.models import SoleBoardAcknowledgement

    policy.require(user, "sole_board.acknowledge")
    rows = unacknowledged(user)
    if not rows:
        return None
    ack = SoleBoardAcknowledgement.objects.create(by=user, through_id=rows[-1].pk)
    record_event(
        "sole_board.acknowledged",
        actor=user,
        request=request,
        metadata={"records": len(rows), "through_id": rows[-1].pk},
    )
    return ack


def history(limit: int = 200) -> list:
    from core.models import SoloApproval

    return list(SoloApproval.objects.filter(basis=BASIS).order_by("-at", "-id")[:limit])


def banner(request) -> dict | None:
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if not applies(user):
        return None
    from core import fresh_mfa

    fresh = fresh_mfa.is_fresh(request)
    # Steps on their own home's matter are shown switched off until the check.
    back = request.get_full_path() if request.method == "GET" else "/"
    match = getattr(request, "resolver_match", None)  # no link back to the check itself
    asking = str(getattr(match, "url_name", "")).startswith("mfa_reauthenticate")
    return {
        "text": BANNER,
        "fresh": fresh,
        "confirm_url": ""
        if fresh or asking or fresh_mfa._switched(request)
        else f"{reverse('sole_board')}?{urlencode({'confirm': back})}",
    }

"""Suggested agenda (0.90.0, D197): when the board drafts a meeting's agenda,
the Agenda step suggests what is waiting on the board, and the board picks
which to add. Nothing is added without that choice.

Suggestions, each with why it is suggested:

* ARC requests near their deadline (the review or appeal deadline within
  ``ARC_DAYS`` of the meeting), not already on the agenda: a new private
  item about the request (its packet section reads the request);
* items waiting for a meeting that are due by then or soon after: a budget
  due at year-end, the governance calendar's topics (records past their
  retention period among them), approval sources;
* records past their retention period with no item yet: a new item;
* owners' topic requests still waiting for the board: accepted onto the
  meeting (the owner is told the date, as on the item's page);
* items tabled at the last board meeting (on it, never voted or noted);
* records waiting on the board (0.91.0, D204): a violation the owner
  answered or with a hearing set, an invoice or disbursement waiting for
  approval, an approval-rule notice, a resale certificate missing what only
  the board can answer, a bad-debt write-off waiting for approval (owner
  report 2026-12-12); a new item from the record (``agenda.propose``),
  private where the record is.

Only board meetings and executive sessions that have not started, only for
people who may send items to a meeting (``agenda.send``: board members),
never a person's own matter (D65). Every addition goes through the agenda's
own services, with their checks and audit events; all or nothing.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from core import conflicts
from core.policy import can, require
from core.scoping import system_access

ARC_DAYS = 21  # an ARC deadline this many days after the meeting or sooner
DUE_DAYS = 45  # a waiting item due within this many days after the meeting
RETENTION_KEY = "records_retention"


@dataclass(frozen=True)
class Suggestion:
    key: str  # "arc:12", "item:34", "topic:5", "tabled:9", "retention:2026"
    group: str
    title: str
    why: str
    private: bool = False


def _day(d) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def available(meeting, user, *, live: bool = False) -> bool:
    """Before the meeting starts; ``live``: while it is under way (the
    chair brings a suggestion forward from the floor, D-FORWARD)."""
    from governance.models import MeetingKind, MeetingStatus

    started = timezone.now() >= meeting.starts_at
    return (
        can(user, "agenda.send")
        and meeting.kind in (MeetingKind.BOARD, MeetingKind.EXECUTIVE)
        and meeting.status == MeetingStatus.SCHEDULED
        and started == live
    )


def _open_item_ids(key_prefixes: tuple[str, ...]) -> set[tuple[str, int]]:
    from governance.models import AgendaItem
    from governance.models_agenda import OPEN_STATES

    rows = (
        AgendaItem.objects.unscoped("suggested agenda: what is on the agenda")
        .filter(state__in=OPEN_STATES, source_id__isnull=False)
        .values_list("source_key", "source_id")
    )
    return {(k, i) for k, i in rows if k.startswith(key_prefixes)}


def _arc(meeting, user) -> list[Suggestion]:
    from arc.models import ArcRequest, ArcState

    day = timezone.localdate(meeting.starts_at)
    limit = day + datetime.timedelta(days=ARC_DAYS)
    on_agenda = _open_item_ids(("arc_",))
    out = []
    rows = ArcRequest.objects.for_user(user).filter(
        state__in=[ArcState.SUBMITTED, ArcState.IN_REVIEW, ArcState.APPEAL]
    )
    for req in rows.order_by("review_due_on", "pk")[:50]:
        appeal = req.state == ArcState.APPEAL
        due = req.appeal_due_on if appeal else req.review_due_on
        key = "arc_appeal" if appeal else "arc_request"
        if due is None or due > limit or (key, req.pk) in on_agenda:
            continue
        if conflicts.is_own(user, req):
            continue
        what = "ARC appeal" if appeal else "ARC request"
        out.append(
            Suggestion(
                f"arc:{req.pk}",
                "ARC requests near their deadline",
                f"{what} #{req.pk}: {req.title}"[:200],
                f"Deadline {_day(due)}",
                private=True,
            )
        )
    return out


def _waiting(meeting, user) -> list[Suggestion]:
    """Waiting items due by soon after the meeting, and every approval
    source's item (a budget due at year-end, the reserve plan...)."""
    from governance import agenda

    day = timezone.localdate(meeting.starts_at)
    limit = day + datetime.timedelta(days=DUE_DAYS)
    out = []
    for item in agenda.waiting_for_a_meeting(user):
        if item.source_key == "topic_request":
            continue  # suggested as the owner's topic
        if item.due_on is not None and item.due_on <= limit:
            why = f"Due {_day(item.due_on)}"
        elif item.source_key and not item.source_key.startswith("govcal:"):
            why = "Waiting for the board's decision"
        else:
            continue
        if agenda.is_own_item(user, item):
            continue
        group = (
            "Budget and year-end"
            if item.kind in ("budget", "reserve_plan")
            else "Waiting on the board"
        )
        out.append(Suggestion(f"item:{item.pk}", group, item.title, why, item.private))
    return out


def _retention(meeting, user) -> list[Suggestion]:
    from documents import retention
    from documents.models import Document

    if meeting.kind != "board" or not can(user, "document.view_board"):
        return []
    if _open_item_ids(("govcal:records_retention", RETENTION_KEY)):
        return []
    ready = retention.preview(timezone.localdate())["ready"]
    visible = set(
        Document.objects.for_user(user)
        .filter(pk__in={d.document.pk for d in ready})
        .values_list("pk", flat=True)
    )
    count = sum(1 for d in ready if d.document.pk in visible)
    if not count:
        return []
    year = timezone.localdate(meeting.starts_at).year
    return [
        Suggestion(
            f"retention:{year}",
            "Records",
            "Records past their retention period",
            f"{count} record version(s) past retention",
        )
    ]


def _topics(meeting, user) -> list[Suggestion]:
    from governance import agenda
    from governance.models import TopicRequest
    from governance.models_agenda import TOPIC_OPEN_STATES

    out = []
    rows = (
        TopicRequest.objects.for_user(user)
        .filter(state__in=TOPIC_OPEN_STATES, agenda_item__isnull=False)
        .select_related("agenda_item")
        .order_by("created_at", "pk")
    )
    for req in rows[:30]:
        item = req.agenda_item
        if item.meeting_id is not None or conflicts.is_own(user, req):
            continue
        if item.state not in agenda.SENDABLE_STATES:
            continue  # out for written consent, or decided
        out.append(
            Suggestion(
                f"topic:{req.pk}",
                "Owners' topic requests",
                item.title if not item.private else f"Private topic #{req.pk}",
                f"Asked for on {_day(timezone.localdate(req.created_at))}",
                item.private,
            )
        )
    return out


def _tabled(meeting, user) -> list[Suggestion]:
    from governance import agenda
    from governance.models import AgendaItem, AgendaState

    previous = agenda.previous_board_meeting(meeting)
    if previous is None:
        return []
    out = []
    for item in AgendaItem.objects.for_user(user).filter(
        meeting=previous, state__in=[AgendaState.PROPOSED, AgendaState.SENT]
    ):
        if agenda.is_own_item(user, item):
            continue
        out.append(
            Suggestion(
                f"tabled:{item.pk}",
                "Tabled at the last meeting",
                item.title,
                f"Not decided at the meeting of {_day(timezone.localdate(previous.starts_at))}",
                item.private,
            )
        )
    return out


RECORD_GROUPS = {
    "violation": "Violations waiting on the board",
    "invoice": "Invoices and disbursements waiting for approval",
    "disbursement": "Invoices and disbursements waiting for approval",
    "approval_notice": "Approval-rule notices",
    "resale": "Resale certificates",
    "writeoff": "Write-offs waiting for approval",
}


def _records(meeting, user) -> list[Suggestion]:
    """Records waiting on the board with no open item yet (D204)."""
    from governance import agenda_sources, record_sources

    out = []
    for key in record_sources.RECORD_KEYS:
        source = agenda_sources.SOURCES[key]
        rows = [o for o in source.waiting() if source.visible(user, o.pk) is not None]
        offers = record_sources.put_offers(user, key, rows)
        for obj in rows:
            offer = offers.get(obj.pk)
            if offer is None or "item" in offer:
                continue  # on the agenda already, or the user's own matter
            out.append(
                Suggestion(
                    f"src:{key}:{obj.pk}",
                    RECORD_GROUPS[key],
                    source.title(obj)[:200],
                    source.status(obj) or "Waiting for the board's decision",
                    private=offer["private"],
                )
            )
    return out


# While the meeting runs, existing items (waiting or tabled) are offered by
# ``agenda.forward_choices``; these make a new item or take an owner's topic.
LIVE_KINDS = ("arc", "retention", "topic", "src")


def suggestions(meeting, user, *, live: bool = False) -> list[Suggestion]:
    if not available(meeting, user, live=live):
        return []
    out: list[Suggestion] = []
    finds = (
        (_arc, _retention, _topics, _records)
        if live
        else (_arc, _waiting, _retention, _topics, _tabled, _records)
    )
    for find in finds:
        out += find(meeting, user)
    if meeting.kind == "executive":
        out = [s for s in out if s.private]
    seen, unique = set(), []
    for s in out:
        if s.key not in seen:
            seen.add(s.key)
            unique.append(s)
    return unique


_KEY = re.compile(r"(?:src:[a-z_]{1,40}|[a-z_]{1,20}):[0-9]{1,9}")


def well_formed(key: str) -> bool:
    """A suggestion key as ``suggestions`` makes them: "kind:id" or
    "src:source:id" (E-7 of the 0.91.0 review)."""
    return bool(_KEY.fullmatch(str(key)))


def add(meeting, keys, *, actor, request=None) -> int:
    """Add the chosen suggestions to the meeting, all or nothing. Only keys
    still suggested now count (anything else is refused)."""
    from governance import agenda
    from governance.agenda import AgendaError
    from governance.models import AgendaItem, TopicRequest

    require(actor, "agenda.send")
    if not available(meeting, actor):
        raise AgendaError("Suggestions are for a board meeting that has not started.")
    keys = [k for k in dict.fromkeys(keys) if k]
    if not keys:
        raise AgendaError("Check at least one suggestion to add.")
    offered = {s.key: s for s in suggestions(meeting, actor)}
    missing = [k for k in keys if k not in offered]
    if missing:
        raise AgendaError("One of the checked suggestions is no longer waiting: reload the page.")
    with transaction.atomic():
        for key in keys:
            kind, _, raw = key.partition(":")
            if kind == "src":
                source_key, _, raw_pk = raw.partition(":")
                from governance import record_sources

                try:
                    record_sources.put_on_agenda(
                        source_key, int(raw_pk), meeting_id=meeting.pk, actor=actor, request=request
                    )
                except AgendaError:
                    raise
                except (LookupError, ValueError) as exc:
                    raise AgendaError(
                        "One of the checked suggestions is no longer waiting: reload the page."
                    ) from exc
                continue
            pk = int(raw)
            if kind == "arc":
                _add_arc(meeting, pk, actor=actor, request=request)
            elif kind == "item":
                agenda.send_many_to_meeting([pk], meeting, actor=actor, request=request)
            elif kind == "tabled":
                item = AgendaItem.objects.for_user(actor).get(pk=pk)
                agenda.remove_from_meeting(item, actor=actor, request=request)
                item.refresh_from_db()
                agenda.send_many_to_meeting([item.pk], meeting, actor=actor, request=request)
            elif kind == "topic":
                req = TopicRequest.objects.for_user(actor).get(pk=pk)
                agenda.accept_topic(
                    req,
                    meeting=meeting,
                    private=req.agenda_item.private,
                    actor=actor,
                    request=request,
                )
            elif kind == "retention":
                agenda.add_item(
                    title="Records past their retention period",
                    description=(
                        "The records past their retention period, for the board's decision "
                        "on each (Records retention)."
                    ),
                    kind="other",
                    meeting=meeting,
                    needs_decision=False,
                    source=(RETENTION_KEY, pk),
                    actor=actor,
                    request=request,
                )
    return len(keys)


def _add_arc(meeting, pk, *, actor, request=None):
    from arc.models import ArcRequest, ArcState
    from governance import agenda

    req = ArcRequest.objects.for_user(actor).filter(pk=pk).first()
    if req is None:
        raise agenda.AgendaError("That ARC request is not available.")
    with system_access("suggested agenda: the request's home"):
        lot = req.lot
    appeal = req.state == ArcState.APPEAL
    what = "ARC appeal" if appeal else "ARC request"
    due = req.appeal_due_on if appeal else req.review_due_on
    return agenda.add_item(
        title=f"{what} #{req.pk}: {req.title}"[:200],
        description=(
            f"The {'appeal' if appeal else 'review'} deadline is {_day(due)}. The board "
            "discusses it at the meeting; the decision is recorded on the ARC request."
        ),
        kind="other",
        meeting=meeting,
        needs_decision=False,
        subject_lot=lot,
        source=("arc_appeal" if appeal else "arc_request", req.pk),
        actor=actor,
        request=request,
    )


def bring_forward(meeting, key, *, actor, request=None):
    """The chair brings one suggestion forward to the meeting under way
    (D-FORWARD): the item is made (or the owner's topic taken) as the
    suggestion would make it, then brought forward like any existing item,
    in one transaction. Only a key still suggested now counts."""
    from governance import agenda, record_sources
    from governance.agenda import AgendaError
    from governance.models import TopicRequest

    require(actor, "agenda.send")
    if not available(meeting, actor, live=True):
        raise AgendaError("Suggestions are brought forward while the meeting is under way.")
    if not well_formed(key) or key not in {s.key for s in suggestions(meeting, actor, live=True)}:
        raise AgendaError("That suggestion is no longer waiting: reload the page.")
    kind, _, raw = key.partition(":")
    with transaction.atomic():
        if kind == "src":
            source_key, _, raw_pk = raw.partition(":")
            try:
                item = record_sources.put_on_agenda(
                    source_key, int(raw_pk), actor=actor, request=request
                )
            except (LookupError, ValueError) as exc:
                raise AgendaError("That suggestion is no longer waiting: reload the page.") from exc
        elif kind == "arc":
            item = _add_arc(None, int(raw), actor=actor, request=request)
        elif kind == "topic":
            item = TopicRequest.objects.for_user(actor).get(pk=int(raw)).agenda_item
        else:  # retention
            item = agenda.add_item(
                title="Records past their retention period",
                description=(
                    "The records past their retention period, for the board's decision "
                    "on each (Records retention)."
                ),
                kind="other",
                needs_decision=False,
                source=(RETENTION_KEY, int(raw)),
                actor=actor,
                request=request,
            )
        item.refresh_from_db()
        return agenda.bring_forward(item, meeting, actor=actor, request=request)

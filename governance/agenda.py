"""The board agenda, "Send for board approval", and publishing a meeting's
agenda and minutes (D124).

* **Inbox.** Items waiting for the board: fed by the approval sources
  (governance/agenda_sources.py, ``sync_sources``), added by a board member
  or the manager (``add_item``, also onto a meeting's agenda during the
  meeting), or asked for by an owner (``request_topic``).
* **Send for board approval** (``send``, board only): decide without a
  meeting by written consent, open for rule ``board.consent_days``, under
  rule ``board.action_without_meeting`` (unanimous unless the Bylaws allow a
  majority, cited); never for a kind in rule ``board.open_meeting_items``.
  Or put it on the next board meeting, where a board member records each
  member's vote (``record_meeting_votes``). A board member whose own home is
  the subject abstains and is left out of the count. A passed public item is
  a numbered ``Resolution`` (append-only); the source is updated through its
  adoption point. A failed or lapsed item comes back to the agenda; a lapsed
  written consent moves to the next board meeting.
* **Private items** (executive session) are the board's alone. Owners see
  one generic line per meeting ("Executive session: confidential matters"),
  never a title, topic, count or position; a private decision gets a
  board-only record number (``EX-<year>-<n>``) so the public resolution
  numbers have no gaps, and only an outcome the board writes for
  publication becomes a public resolution, when it publishes.
* **Publishing** (``publish``, board only): the published content (JSON,
  shown by the owners' meeting archive), a PDF filed in the owners' library
  (the official copy, hashed) and a board-only executive session PDF.

Every service takes an explicit actor and checks ``core.policy``; audit
metadata carries ids, flags and counts only.
"""

from __future__ import annotations

import contextlib
import datetime
import functools
import hashlib
import logging
import re
from collections.abc import Callable

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Max, Q
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community.models import BoardSeat, Person
from community.rules import (
    BOARD_ITEM_KINDS,
    EXECUTIVE_TOPICS,
    MAJORITY,
    REGISTRY,
    UNANIMOUS,
    choice_values,
    rule,
    rule_with_citation,
)
from core import capacity, conflicts, pdf, setup_mode, sole_board
from core.locks import lock
from core.policy import SYSTEM, can, require, roles_for
from core.scoping import system_access
from core.text import single_line
from governance import agenda_sources
from governance.models import (
    AgendaItem,
    AgendaState,
    BoardDecision,
    BoardDecisionResult,
    BoardVote,
    DecisionOutcome,
    DecisionPath,
    Meeting,
    MeetingKind,
    MeetingMinutesNotes,
    MeetingPublication,
    MeetingStatus,
    ResolutionKind,
    TopicRequest,
    TopicRequestState,
    VoteChoice,
)
from governance.models_agenda import OPEN_STATES, TOPIC_OPEN_STATES, TOPIC_TAGS

KIND_LABELS = dict(BOARD_ITEM_KINDS)
# One agenda (R1, R2, owner 2026-12-17): the meeting's own steps are items
# too. Not choices on the Add an item form nor in the open-meeting rule.
PROCEDURAL_KIND = "procedural"  # Call to order, a report, Open forum: no motion
MINUTES_KIND = "minutes"  # Approve the previous meeting's minutes (item 2)
KIND_LABELS[PROCEDURAL_KIND] = "Procedural or report (no motion)"
KIND_LABELS[MINUTES_KIND] = "Approve the previous minutes"
TOPIC_LABELS = dict(EXECUTIVE_TOPICS)
TAG_LABELS = dict(TOPIC_TAGS)
# What owners see for private items: one line per meeting, nothing more.
EXECUTIVE_LINE = "Executive session: confidential matters"
PRIVATE_RESOLUTION_TITLE = "Decision taken in executive session"
# The rule printed on a vote taken at a meeting (owner 2026-12-22, #466): the count is
# of the votes cast, abstentions included.
MEETING_RULE = (
    "Majority of the directors present and voting at a meeting with a quorum (15 Pa.C.S. § 5727)"
)
MAX_OPEN_TOPIC_REQUESTS = 3
OWNERS_FOLDER = "Board meeting agendas and minutes"
BOARD_FOLDER = "Executive session minutes (board)"

REPLY_RULE = "agenda.reply"  # its approval rule (D181, core.approval_rules)


class AgendaError(ValueError):
    pass


# Whether a written-consent signature came with a fresh passkey or
# authenticator check (documents.esign.signing_method, core/fresh_mfa.py).
# Since D168 (owner, 2026-12-01) signing needs only the signed-in session
# (sign-in itself is always strong); the vote records whether the check was
# fresh. A written consent stays a signed vote on the motion (not a PDF
# envelope): its unanimous or majority rule and deadline are the agenda's.
# The PDF of an adopted decision (D-VOTE-RECORD, governance/vote_record.py) is
# a record made from these votes afterwards, never what the members sign.
def _fresh(request) -> bool:
    from documents import esign

    return esign.signing_method(request) is not None


SIGNING_CHECK: Callable[[object], bool] = _fresh


log = logging.getLogger(__name__)


def _items():
    return AgendaItem.objects.unscoped("board agenda service")


def _user(actor):
    return None if actor is SYSTEM else actor


def _person(actor) -> Person | None:
    """The actor's person, read once per page and login (0.56.0; shared with
    governance.elections, the same lookup)."""
    if actor is SYSTEM or actor is None:
        return None
    from core import request_cache

    def read():
        with system_access("agenda: person of actor"):
            return Person.objects.filter(user=actor).first()

    pk = getattr(actor, "pk", None)
    if pk is None:
        return read()
    return request_cache.remember(f"person_of_user:{pk}", read)


def serving_people(on: datetime.date | None = None) -> list[Person]:
    """The board on ``on`` (today)."""
    with system_access("agenda: serving board members"):
        ids = BoardSeat.objects.active(on).values_list("person_id", flat=True)
        return list(Person.objects.filter(pk__in=ids).select_related("user").order_by("pk"))


def _email(person) -> str:
    if person.user_id and person.user.email:
        return person.user.email
    return person.email or ""


def _link(name, *args) -> str:
    return settings.PORTAL_BASE_URL + reverse(name, args=args)


def _set_state(item, state, note=None, **fields):
    values = {"state": state, "state_changed_at": timezone.now(), **fields}
    if note is not None:
        values["outcome_note"] = note[:300]
    _items().filter(pk=item.pk).update(**values)
    for key, value in values.items():
        setattr(item, key, value)
    if item.meeting_id:
        recusal_check(item.meeting_id)


def recusal_check(meeting_id, *, made_private: bool = False) -> None:
    """0.90.0 review C-9: once the change commits, a meeting whose board
    packet is built gets it rebuilt when a member is now recused from one
    of its items without their own copy (governance.packets)."""

    def _check():
        from governance import packets

        packets.rebuild_for_new_recusals(meeting_id, made_private=made_private)

    transaction.on_commit(_check)


def _meetings_showing(item_id: int) -> set[int]:
    from governance import packets

    return packets.meetings_showing(item_id)


# --- Rules ---------------------------------------------------------------------------------


def consent_rule() -> tuple[str, str]:
    """(unanimous | majority, citation). Majority only with a citation: a
    value saved without one is treated as unanimous (D124)."""
    value, citation = rule_with_citation("board.action_without_meeting")
    value = value or UNANIMOUS
    if value == MAJORITY and not (citation or "").strip():
        value = UNANIMOUS
    if value == UNANIMOUS and not citation:
        from community.pa_law import guide

        citation = guide("board.action_without_meeting").fallback_citation
    return value, citation or ""


def open_meeting_kinds() -> set[str]:
    raw = rule("board.open_meeting_items")
    return set(choice_values(REGISTRY["board.open_meeting_items"], raw or ""))


def allowed_topics() -> list[tuple[str, str]]:
    raw = rule("board.executive_session_topics")
    keys = set(choice_values(REGISTRY["board.executive_session_topics"], raw or ""))
    return [(k, label) for k, label in EXECUTIVE_TOPICS if k in keys]


def outcome_choices(item) -> list:
    """[(key, label)] the motion may record on the item's own record (an ARC
    request referred to the board); empty for any other item."""
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item) if source is not None else None
    return list(source.outcomes(obj)) if obj is not None else []


def outcome_asked(item) -> list:
    """The outcomes to choose from when the item is decided without a live meeting's
    chair (a written consent, votes typed in afterward): an ARC request or appeal
    referred to the board, which the board's decision then decides (0.222.0, review G3).
    A violation keeps its own step on its page."""
    return outcome_choices(item) if item.source_key == "arc_referral" else []


def _outcome_for(item, chosen: str, *, meeting=None) -> str:
    """The outcome a decision made outside the live meeting records, checked against
    what the item's record offers now. At a meeting, what the chair already chose live
    stands when none is given."""
    choices = outcome_asked(item)
    if not choices:
        return ""
    chosen = (chosen or "").strip()
    if not chosen and meeting is not None:
        from governance.models import LiveItemWork

        work = LiveItemWork.objects.filter(item=item, meeting=meeting).first()
        chosen = work.record_outcome if work is not None else ""
    if chosen not in {k for k, _label in choices}:
        raise AgendaError(
            "Choose what the board decides on the request (approve, deny, ...): the "
            "request is decided with it when the motion is adopted."
        )
    return chosen


def outcome_label(item, key: str) -> str:
    if not key:
        return ""
    from arc.models import ArcState

    labels = dict(ArcState.choices) | dict(outcome_choices(item))
    return labels.get(key, key.replace("_", " ").capitalize())


def consent_offered(item) -> bool:
    return item.needs_decision and item.kind not in open_meeting_kinds()


def kind_label(kind: str) -> str:
    source = agenda_sources.SOURCES.get(kind)
    return KIND_LABELS.get(kind) or (source.label if source else kind.replace("_", " "))


# --- The inbox -----------------------------------------------------------------------------


def sync_sources(*, actor=SYSTEM) -> int:
    """Add an item for each source record waiting for the board; withdraw
    items whose record no longer waits (decided on its own page) while the
    item is still only proposed. Returns how many were added."""
    from governance import govcal

    # One sync at a time: two board pages opened together both found the same record waiting and
    # both added it, and the second insert failed with a server error (0.110 walk, desktop and
    # phone opening the Board agenda at once). The lock lasts until this transaction commits.
    with transaction.atomic():
        lock(AgendaItem, "sync_sources")
        added = _sync_sources(actor)
    return added + govcal.sync()


def _sync_sources(actor) -> int:
    added = 0
    from core import features

    for source in list(agenda_sources.SOURCES.values()):
        if not source.synced or (source.feature and not features.enabled(source.feature)):
            continue
        pending = {obj.pk: obj for obj in source.pending()}
        open_items = {
            i.source_id: i for i in _items().filter(source_key=source.key, state__in=OPEN_STATES)
        }
        for pk, obj in pending.items():
            if pk in open_items:
                continue
            with transaction.atomic():
                item = AgendaItem.objects.create(
                    kind=source.kind,
                    title=single_line(source.title(obj))[:200],
                    description=source.describe(obj),
                    source_key=source.key,
                    source_id=pk,
                    motion_text=source.motion(obj),
                    source_fingerprint=source.fingerprint(obj)[:64],
                    private=bool(source.topic_for(obj)),
                    private_topic=source.topic_for(obj),
                    private_locked=bool(source.topic_for(obj)),
                    position=_next_position(None),
                )
                record_event(
                    "agenda.item_added",
                    actor=_user(actor),
                    target=item,
                    metadata={
                        "item_id": item.pk,
                        "private": item.private,
                        "source": True,
                        "at_meeting": False,
                    },
                )
            added += 1
        for pk, item in open_items.items():
            if pk not in pending and item.state == AgendaState.PROPOSED and item.meeting_id is None:
                _set_state(
                    item, AgendaState.WITHDRAWN, "No longer waiting (decided on its own page)"
                )
                record_event(
                    "agenda.item_withdrawn",
                    actor=_user(actor),
                    target=item,
                    metadata={"item_id": item.pk},
                )
    return added


def propose(source_key: str, obj, *, actor=SYSTEM, request=None) -> AgendaItem:
    """Put one source record on the agenda now (the hook for the year-end
    process: a new reserve minimum, a sweep to reserve, an owner credit
    proposal, each its own source, item and resolution). Idempotent: the
    open item is returned if there is one."""
    source = agenda_sources.SOURCES[source_key]
    existing = (
        _items().filter(source_key=source_key, source_id=obj.pk, state__in=OPEN_STATES).first()
    )
    if existing is not None:
        return existing
    with transaction.atomic():
        item = AgendaItem.objects.create(
            kind=source.kind,
            title=single_line(source.title(obj))[:200],
            description=source.describe(obj),
            source_key=source.key,
            source_id=obj.pk,
            motion_text=source.motion(obj),
            source_fingerprint=source.fingerprint(obj)[:64],
            private=bool(source.topic_for(obj)),
            private_topic=source.topic_for(obj),
            private_locked=bool(source.topic_for(obj)),
            position=_next_position(None),
            created_by=_user(actor),
        )
        record_event(
            "agenda.item_added",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={
                "item_id": item.pk,
                "private": item.private,
                "source": True,
                "at_meeting": False,
            },
        )
    return item


def inbox(user, *, show: str = "open"):
    """The board agenda for the board and the manager (private items
    included). ``show``: open | done."""
    if not can(user, "agenda.view"):
        return []
    rows = AgendaItem.objects.for_user(user).select_related("meeting", "resolution")
    if show == "done":
        rows = rows.exclude(state__in=OPEN_STATES).order_by("-state_changed_at")[:200]
    else:
        rows = rows.filter(state__in=OPEN_STATES).order_by("meeting__starts_at", "position", "pk")
    return list(rows)


def _next_position(meeting) -> int:
    top = _items().filter(meeting=meeting).aggregate(m=Max("position"))["m"]
    return (top or 0) + 1


def _clean_private(private, topic, reason, *, locked=False) -> tuple[bool, str, str]:
    if not private:
        if locked:
            raise AgendaError("This item is about a named owner or home: it stays private.")
        return False, "", ""
    allowed = dict(allowed_topics())
    if topic not in allowed:
        raise AgendaError(
            "Choose why this item is private (executive session): one of the topics your "
            "governing rules allow."
        )
    reason = single_line(reason or "")[:200]
    if topic == "other" and not reason:
        raise AgendaError("Say briefly why this matter is confidential.")
    return True, topic, reason


def _clean_tags(tags) -> str:
    chosen = {t for t in (tags or []) if t in TAG_LABELS}
    return ",".join(k for k, _label in TOPIC_TAGS if k in chosen)


def _check_meeting_open(meeting) -> None:
    if meeting.status != MeetingStatus.SCHEDULED:
        raise AgendaError("Items can be added only to a meeting that is still scheduled.")


OPEN_MEETING_WORDS = (
    "{what} is decided only at a meeting owners may attend (governing rule): put it on a "
    "board meeting, not an executive session."
)


def meeting_kinds_for(item=None, *, kind: str | None = None) -> list[str]:
    """The meeting kinds an item may go on: a board meeting; a private item
    also an executive session, unless its kind is one the governing rule
    keeps for a meeting owners may attend (``open_meeting_kinds``). A board
    meeting with a board-only executive part is still an open meeting."""
    kind = kind if kind is not None else getattr(item, "kind", "")
    kinds = [MeetingKind.BOARD]
    if item is not None and item.private and kind not in open_meeting_kinds():
        kinds.append(MeetingKind.EXECUTIVE)
    return kinds


def refuse_closed_meeting(kind: str, meeting) -> None:
    """An open-meeting kind never goes on an executive session."""
    executive = meeting is not None and meeting.kind == MeetingKind.EXECUTIVE
    if executive and kind in open_meeting_kinds():
        raise AgendaError(OPEN_MEETING_WORDS.format(what=kind_label(kind)))


PUBLIC_ON_EXECUTIVE_WORDS = "A public item goes on an open board meeting, not an executive session."


def refuse_public_on_executive(private: bool, meeting) -> None:
    """An executive session takes private items only: one check for every
    path that puts an item on a meeting or makes an item on one public
    (add_item, update_item, accept_topic, sending to a meeting)."""
    if meeting is not None and meeting.kind == MeetingKind.EXECUTIVE and not private:
        raise AgendaError(PUBLIC_ON_EXECUTIVE_WORDS)


def add_item(
    *,
    title: str,
    description: str = "",
    kind: str = "other",
    meeting=None,
    needs_decision: bool = False,
    motion_text: str = "",
    private: bool = False,
    private_topic: str = "",
    private_reason: str = "",
    subject_lot=None,
    tags=(),
    document_ids=(),
    source: tuple[str, int] | None = None,
    actor,
    request=None,
) -> AgendaItem:
    """Any board member or the manager adds an item: to the inbox, or to a
    scheduled meeting's agenda (during the meeting too: "added at the
    meeting"). An item about one home is private and stays so. ``source``:
    the record it is about, (key, id), for its packet section (D197: an ARC
    request, records past retention). An ARC request referred to the board
    (``arc_referral``, D195) is also an approval source: the board's adoption
    records the ARC decision. An open item for the same record is returned as
    it is (once per record)."""
    require(actor, "agenda.prepare")
    if source is not None:
        existing = (
            _items()
            .filter(source_key=source[0], source_id=source[1], state__in=OPEN_STATES)
            .first()
        )
        if existing is not None:
            return existing
    title = single_line(title)[:200]
    if not title:
        raise AgendaError("An agenda item needs a title.")
    if kind not in KIND_LABELS:
        raise AgendaError("Choose what type of item it is.")
    if meeting is not None:
        _check_meeting_open(meeting)
        refuse_closed_meeting(kind, meeting)
        refuse_blanks(motion_text)  # its packet and notice print the motion
    locked = subject_lot is not None
    if locked and not private:
        private, private_topic = True, private_topic or "personnel"
    private, private_topic, private_reason = _clean_private(private, private_topic, private_reason)
    refuse_public_on_executive(private, meeting)
    with transaction.atomic():
        item = AgendaItem.objects.create(
            kind=kind,
            title=title,
            description=(description or "").strip()[:5000],
            meeting=meeting,
            position=_next_position(meeting),
            added_at_meeting=bool(meeting and timezone.now() >= meeting.starts_at),
            needs_decision=bool(needs_decision),
            motion_text=(motion_text or "").strip()[:5000],
            private=private,
            private_topic=private_topic,
            private_reason=private_reason,
            private_locked=locked,
            subject_lot=subject_lot,
            tags="" if private else _clean_tags(tags),
            # (source key, id): a record the board's adoption applies to
            # (0.90.0: an ARC request referred to the board meeting).
            source_key=source[0] if source else "",
            source_id=source[1] if source else None,
            created_by=_user(actor),
            state=AgendaState.SENT if (meeting and needs_decision) else AgendaState.PROPOSED,
        )
        _set_documents(item, document_ids, actor)
        record_event(
            "agenda.item_added",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={
                "item_id": item.pk,
                "private": item.private,
                "source": False,
                "at_meeting": item.added_at_meeting,
            },
        )
        if meeting is not None:
            recusal_check(meeting.pk)
    return item


def _set_documents(item, document_ids, actor) -> None:
    from documents.models import Document

    ids = {int(i) for i in document_ids or () if str(i).isdigit()}
    if not ids:
        return
    docs = list(Document.objects.for_user(actor).filter(pk__in=ids))
    if len(docs) != len(ids):
        raise AgendaError("One of the chosen documents can't be attached.")
    item.documents.add(*docs)


def item_documents(item, user):
    from documents.models import Document

    ids = AgendaItem.documents.through.objects.filter(agendaitem_id=item.pk).values_list(
        "document_id", flat=True
    )
    return list(
        Document.objects.for_user(user).filter(pk__in=list(ids)).select_related("current_version")
    )


EDITABLE = (AgendaState.PROPOSED, AgendaState.FAILED, AgendaState.LAPSED, AgendaState.SENT)


def _open_consent(item):
    return (
        BoardDecision.objects.filter(item=item, path=DecisionPath.CONSENT, result__isnull=True)
        .order_by("-pk")
        .first()
    )


def update_item(
    item,
    *,
    title: str,
    description: str,
    motion_text: str,
    needs_decision: bool,
    private: bool,
    private_topic: str = "",
    private_reason: str = "",
    tags=(),
    document_ids=(),
    actor,
    request=None,
) -> AgendaItem:
    """Edit an item's draft (board or manager) until it is decided. A written
    consent already sent keeps the text the board was asked to approve."""
    require(actor, "agenda.prepare")
    # Nobody edits the motion or text of their own matter (D65, Aikido #7).
    _refuse_own(actor, item, "edit", request)
    if item.state not in EDITABLE or _open_consent(item) is not None:
        raise AgendaError("This item can no longer be changed.")
    title = single_line(title)[:200]
    if not title:
        raise AgendaError("An agenda item needs a title.")
    private, private_topic, private_reason = _clean_private(
        private, private_topic, private_reason, locked=item.private_locked
    )
    refuse_public_on_executive(private, item.meeting)
    if item.meeting_id:
        refuse_blanks(motion_text)
    with transaction.atomic():
        # Again under the item's lock, which a written consent's send takes
        # too: an edit never follows a consent sent meanwhile (Aikido #36).
        locked = _locked(item)
        if locked.state not in EDITABLE or _open_consent(item) is not None:
            raise AgendaError("This item can no longer be changed.")
        if locked.meeting_id:  # put on a meeting since the page was opened
            refuse_public_on_executive(private, locked.meeting)
            refuse_blanks(motion_text)
        if _from_an_old_page(item, motion_text or "", locked.motion_text):
            raise AgendaError(OLD_PAGE)
        from governance.motion_draft import default_text

        if (motion_text or "").strip() == default_text(locked.title):
            motion_text = default_text(title)  # the portal's own words follow a new title
            if locked.meeting_id:  # a new title can bring a blank with it (#507)
                refuse_blanks(motion_text)
        _items().filter(pk=item.pk).update(
            title=title,
            description=(description or "").strip()[:5000],
            motion_text=(motion_text or "").strip()[:5000],
            # Reworded: the board's own from now on (``_motion_for``). The figures
            # captured when it was sent stay, so adoption still checks them.
            motion_reworded=locked.motion_reworded
            or (motion_text or "").strip()[:5000] != locked.motion_text.strip()[:5000],
            needs_decision=bool(needs_decision),
            private=private,
            private_topic=private_topic,
            private_reason=private_reason,
            tags="" if private else _clean_tags(tags),
            publish_outcome=item.publish_outcome and private,
        )
        _set_documents(item, document_ids, actor)
        made_private = private and not locked.private
        if locked.meeting_id:  # a paper added here can be closed to a packet's reader
            recusal_check(locked.meeting_id, made_private=made_private)
        if made_private:  # taken off a meeting first: that one's packets still show it
            here = locked.meeting_id

            def taken_off_first():
                # Looked up once this commits, so that a packet saved meanwhile is found too.
                for meeting_id in _meetings_showing(item.pk) - {here}:
                    recusal_check(meeting_id, made_private=True)

            transaction.on_commit(taken_off_first)
        record_event(
            "agenda.item_changed",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={"item_id": item.pk, "private": private},
        )
    item.refresh_from_db()
    return item


def set_public_outcome(item, *, publish: bool, text: str = "", actor, request=None):
    """For a private item: whether its outcome is published, with the text
    the board writes for owners (it names no home, owner or vendor unless
    the board deliberately writes one). Shown on the publish preview."""
    require(actor, "agenda.publish")
    if not item.private:
        raise AgendaError("Public items are published in full.")
    text = (text or "").strip()[:3000]
    if publish and not text:
        raise AgendaError("Write the outcome as owners should read it.")
    if item.resolution_id:
        raise AgendaError("This outcome has already been published.")
    _items().filter(pk=item.pk).update(publish_outcome=bool(publish), public_outcome_text=text)
    item.publish_outcome, item.public_outcome_text = bool(publish), text
    record_event(
        "agenda.item_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"item_id": item.pk, "private": True},
    )
    return item


# --- Discuss offline ---------------------------------------------------------------------------


def start_offline(item, *, until=None, actor, request=None) -> AgendaItem:
    """The board discusses an item offline: board-only comments until a
    date, then it sends it for approval, puts it on a meeting, or closes an
    owner's topic with a reply two board members agree."""
    require(actor, "agenda.send")
    if item.state not in (AgendaState.PROPOSED, AgendaState.FAILED, AgendaState.LAPSED):
        raise AgendaError("Only an item waiting on the agenda can be discussed offline.")
    _refuse_own(actor, item, "offline", request)
    today = timezone.localdate()
    until = until or today + datetime.timedelta(days=int(rule("board.consent_days") or 7))
    if until < today:
        raise AgendaError("Choose a date from today on.")
    _items().filter(pk=item.pk).update(offline=True, offline_until=until)
    item.offline, item.offline_until = True, until
    _topic_follows(item, actor, considering=True)
    record_event(
        "agenda.item_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"item_id": item.pk, "private": item.private},
    )
    _tell_board(item, actor, "offline")
    return item


# --- Board emails (0.60.0: each names the item, what happened, the outcome,
# what to do and links to it; a private item is named by its number only, never
# its title or motion: board notifications never carry executive-session text).


def email_name(item) -> str:
    """How an email names an agenda item in its text."""
    if item.private:
        return f"private agenda item #{item.pk} (executive session)"
    return f"\u201c{single_line(item.title)}\u201d"


def subject_name(item) -> str:
    """How a subject line names an agenda item (shortened)."""
    if item.private:
        return f"private item #{item.pk}"
    title = single_line(item.title)
    if len(title) > 80:
        title = title[:79].rstrip() + "\u2026"
    return f"\u201c{title}\u201d"


def _who(actor) -> str:
    if actor is SYSTEM or actor is None:
        return "The portal"
    from core.people import display_name

    return display_name(_user(actor)) or "A board member"


def _board_mail(
    recipients, item, *, subject, happened, todo, outcome="", due=None, urgent=False, reminder=""
) -> None:
    """One board email about an agenda item: what happened, the outcome, what
    to do and the item's link (plain text; the branded HTML comes from
    core.email)."""
    from comms.notify import send_now

    parts = [
        happened,
        outcome,
        f"What to do: {todo}",
        f"Open the item:\n{_link('agenda_item', item.pk)}",
    ]
    send_now(
        recipients,
        subject=f"Board agenda: {subject}"[:200],
        body="\n\n".join(p for p in parts if p) + "\n",
        board=True,
        area="Board agenda",
        due=due,
        urgent=urgent,
        reminder=reminder,
    )


def _tell_board(item, actor, what) -> None:
    """The rest of the board, when an item is taken offline (``offline``),
    commented on (``comment``) or a reply to an owner's topic is proposed
    (``reply``)."""
    me = _person(actor)
    recipients = [_email(p) for p in _readers(item) if me is None or p.pk != me.pk]
    name, who = email_name(item), _who(actor)
    until = _day(item.offline_until) if item.offline_until else ""
    if what == "offline":
        _board_mail(
            recipients,
            item,
            subject=f"{subject_name(item)} is discussed offline until {until}",
            happened=(
                f"{who} started an offline discussion of {name}. Board members comment on "
                f"the item's page until {until}; then it is sent for approval, put on a "
                "meeting, or, for an owner's topic, closed with a reply."
            ),
            todo=f"Read the item and add any comments by {until}.",
        )
    elif what == "comment":
        _board_mail(
            recipients,
            item,
            subject=f"New comment on {subject_name(item)}",
            happened=(
                f"{who} commented on {name}, which the board is discussing offline"
                + (f" until {until}." if until else ".")
            ),
            todo="Read the comment on the item's page and answer there if you wish.",
        )
    else:
        _board_mail(
            recipients,
            item,
            subject=f"Reply to the owner's topic {subject_name(item)} needs a second member",
            happened=(
                f"{who} proposed the board's reply that closes the owner's topic {name}. "
                "The owner gets it only once a second board member agrees the wording."
            ),
            todo="Read the reply on the item's page and agree it, or comment there.",
        )


def add_comment(item, *, body: str, actor, request=None):
    """A board member's comment on an item discussed offline (board only)."""
    from governance.models import AgendaComment

    require(actor, "agenda.decide")
    if not item.offline:
        raise AgendaError("Comments are for items the board discusses offline.")
    _refuse_own(actor, item, "comment", request)
    body = (body or "").strip()[:5000]
    if not body:
        raise AgendaError("Write your comment.")
    comment = AgendaComment.objects.create(item=item, author=actor, body=body)
    record_event(
        "agenda.item_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"item_id": item.pk, "private": item.private},
    )
    _tell_board(item, actor, "comment")
    return comment


def comments(item) -> list:
    from governance.models import AgendaComment

    return list(AgendaComment.objects.filter(item=item).select_related("author"))


def propose_reply(item, *, text: str, actor, request=None):
    """Propose the reply that closes an owner's topic offline; a second
    board member must agree before it goes."""
    from governance.models import AgendaReply

    require(actor, "agenda.decide")
    req = topic_request_for_item(item)
    if req is None or req.state not in TOPIC_OPEN_STATES:
        raise AgendaError("Only an owner's topic waiting for an answer is closed with a reply.")
    _refuse_own(actor, item, "reply", request)
    text = (text or "").strip()[:3000]
    if not text:
        raise AgendaError("Write the reply the owner will read.")
    reply = AgendaReply.objects.create(item=item, text=text, proposed_by=actor)
    record_event(
        "agenda.item_changed",
        actor=actor,
        request=request,
        target=item,
        metadata={"item_id": item.pk, "private": item.private},
    )
    _tell_board(item, actor, "reply")
    return reply


def pending_reply(item):
    from governance.models import AgendaReply

    return (
        AgendaReply.objects.filter(item=item, agreement__isnull=True)
        .select_related("proposed_by")
        .first()
    )


def agree_reply(reply, *, actor, request=None):
    """A second board member agrees the reply: the topic is closed and the
    owner gets the reply (never the board's comments)."""
    from core import approval_rules
    from governance.models import AgendaReplyAgreement

    require(actor, "agenda.decide")
    approval_rules.require_fresh(REPLY_RULE, request, error=AgendaError)
    item = reply.item
    alone = ""
    if reply.proposed_by_id == actor.pk:
        # Its approval rule (D181): by default a second board member.
        alone = approval_rules.alone(REPLY_RULE, actor, request, started_at=reply.created_at)
        if not alone:
            raise AgendaError(
                approval_rules.refusal(REPLY_RULE, "A second board member must agree the reply.")
            )
    _refuse_own(actor, item, "reply", request)
    req = topic_request_for_item(item)
    with transaction.atomic():
        if req is None:
            raise AgendaError("This topic has already been answered.")
        _lock_topic(req)
        if AgendaReplyAgreement.objects.filter(reply=reply).exists():
            raise AgendaError("This reply has already been agreed.")
        AgendaReplyAgreement.objects.create(reply=reply, agreed_by=actor)
        if alone:
            approval_rules.record_alone(
                REPLY_RULE, actor, request, "agenda.reply", reply, basis=alone
            )
        TopicRequest.objects.unscoped("answer").filter(pk=req.pk).update(
            state=TopicRequestState.ANSWERED,
            board_reply=reply.text,
            decided_by=actor,
            decided_at=timezone.now(),
        )
        _items().filter(pk=item.pk).update(offline=False)
        _end_consent(item, actor)
        _set_state(item, AgendaState.NOTED, "Closed with a reply to the owner")
        record_event(
            "agenda.topic_decided",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "decision": "answered"},
        )
        _notify_requester(
            req,
            subject=f"The board answered your topic {_quoted(req.title)}",
            happened=(
                f"The board discussed your topic {_quoted(req.title)} and closed it with this "
                f"reply:\n\n{reply.text}"
            ),
            todo="Nothing to do. If you have more to say, you can ask for a new topic.",
        )
    return req


def offline_waiting(user) -> list:
    """Items discussed offline this board member has not commented on yet,
    and replies waiting for a second board member (My items)."""
    from governance.models import AgendaComment, AgendaReply

    if not can(user, "agenda.decide"):
        return []
    out = []
    for item in AgendaItem.objects.for_user(user).filter(offline=True, state__in=OPEN_STATES):
        subject = _subject(item)
        if subject is not None and conflicts.own_matter(user, subject):
            continue
        reply = AgendaReply.objects.filter(item=item, agreement__isnull=True).first()
        if reply is not None and reply.proposed_by_id != user.pk:
            out.append((item, "reply"))
        elif not AgendaComment.objects.filter(item=item, author=user).exists():
            out.append((item, "comment"))
    return out


def topic_status(req) -> str:
    """What the owner who asked reads: never the board's comments."""
    item = req.agenda_item
    if req.state == TopicRequestState.ACCEPTED and item is not None and item.meeting_id:
        when = timezone.localtime(item.meeting.starts_at)
        return f"On the agenda of the board meeting on {when:%B} {when.day}, {when.year}"
    if req.state == TopicRequestState.SUBMITTED and item is not None and item.offline:
        return TopicRequestState.CONSIDERING.label
    return req.get_state_display()


def _end_consent(item, actor) -> None:
    """The item is closed another way: an open written consent ends with it, never adopted."""
    open_consent = _open_consent(item)
    if open_consent is not None:
        _result(open_consent, DecisionOutcome.WITHDRAWN, "withdrawn", actor)


def _locked(item) -> AgendaItem:
    """The item's row as it is now, locked until the transaction ends: a state
    checked before waiting for the lock may have been decided meanwhile. The
    live meeting takes the same named lock, so neither runs beside the other."""
    from core import locks

    locks.lock(AgendaItem, item.pk)
    return AgendaItem.objects.unscoped("lock").select_for_update(of=("self",)).get(pk=item.pk)


def _refuse_open_live_vote(now) -> None:
    """Under the item's lock: closing the vote would adopt an item that was
    withdrawn, declined or answered meanwhile (0.168.0 review SIR-503)."""
    from governance import live_meeting

    live_open = live_meeting.open_decision(now.meeting) if now.meeting_id else None
    if live_open is not None and live_open.item_id == now.pk:
        raise AgendaError(
            "A vote on this item is open at the live meeting: the chair closes it first."
        )


def withdraw_item(item, *, actor, request=None) -> AgendaItem:
    require(actor, "agenda.send")
    _refuse_own(actor, item, "withdraw", request)  # D65, Aikido #7
    if item.state not in OPEN_STATES or item.state == AgendaState.ADOPTED:
        raise AgendaError("This item is already closed.")
    with transaction.atomic():
        now = _locked(item)
        if now.state not in OPEN_STATES or now.state == AgendaState.ADOPTED:
            # The last signature adopted it while this waited for the lock.
            raise AgendaError("This item is already closed.")
        _refuse_open_live_vote(now)
        _end_consent(item, actor)
        _set_state(item, AgendaState.WITHDRAWN, "Withdrawn by the board")
        req = TopicRequest.objects.unscoped("topic of item").filter(agenda_item=item).first()
        if req is not None and req.state in TOPIC_OPEN_STATES:
            TopicRequest.objects.unscoped("withdraw").filter(pk=req.pk).update(
                state=TopicRequestState.WITHDRAWN
            )
        record_event(
            "agenda.item_withdrawn",
            actor=actor,
            request=request,
            target=item,
            metadata={"item_id": item.pk},
        )
    return item


# --- Own matters ---------------------------------------------------------------------------


def _subject(item):
    """The matter an item is about, for the own-matter rule: the source
    record (a collection case), else the item itself (its home), else the
    owner's topic request."""
    source = agenda_sources.source_for(item)
    if source is not None:
        obj = agenda_sources.source_object(item)
        subject = source.subject(obj) if obj is not None else None
        if subject is not None:
            return subject
    if item.subject_lot_id:
        return item
    with system_access("agenda: topic request of item"):
        req = TopicRequest.objects.filter(agenda_item=item).first()
    return req


def _is_own(person, item) -> bool:
    subject = _subject(item)
    if subject is None:
        return False
    if person.user_id is None:
        # A board member with no portal login is left out of their own matter like any
        # other (D65 goes by the person, review G4): read from the record, which needs
        # no login. The sole-board fallback (D177) needs a login, so it never applies.
        lots, people, _users, _on = conflicts.parties(subject)
        return person.pk in people or bool(conflicts.person_ties(person)[0] & lots)
    return conflicts.own_matter(person.user, subject)


def is_own_item(user, item) -> bool:
    """Is this item ``user``'s own matter (D65)? A pure check."""
    subject = _subject(item)
    return subject is not None and conflicts.is_own(user, subject)


def withheld_from(user, item) -> bool:
    """A private item that is this member's own matter: its page, its vote record and the
    email about its vote keep the details from them, as the live meeting, the packet and the
    minutes do (#576; owner 2026-12-23: never their own matter)."""
    return bool(
        item.private
        and user is not None
        and is_own_item(user, item)
        and not sole_board.applies(user)
    )


def _readers(item) -> list[Person]:
    """The serving members an email about the item may go to."""
    return [p for p in serving_people() if not withheld_from(p.user, item)]


def mark_withheld(user, items) -> list:
    """The items, each with ``withheld_here``: how it stands is kept from this member (#576)."""
    items = list(items)
    for item in items:
        item.withheld_here = withheld_from(user, item)
    return items


def _refuse_own(actor, item, action, request):
    subject = _subject(item)
    if subject is not None:
        conflicts.refuse(
            actor, subject, area="agenda", action=action, request=request, error=AgendaError
        )


def has_login(person) -> bool:
    """A portal login that can sign: active, with a passkey or authenticator
    app (setup mode's written consents, owner 2026-11-30)."""
    from accounts.auth import has_strong_authenticator

    user = person.user if person.user_id else None
    return bool(user is not None and user.is_active and has_strong_authenticator(user))


def setup_note(decision) -> str:
    """The setup-mode note on a consent's citation and minutes, or ""."""
    if not decision.setup_seated:
        return ""
    return (
        "in initial setup mode on a test system by the board members with portal logins "
        f"({len(decision.eligible)} of {decision.setup_seated} seated)"
    )


def voters(item) -> tuple[list[Person], list[Person]]:
    """(eligible, excluded): serving board members, and those whose own
    matter it is (they abstain and are left out of the count)."""
    eligible, excluded = [], []
    for person in serving_people():
        (excluded if _is_own(person, item) else eligible).append(person)
    return eligible, excluded


def _doc_hashes(item) -> list[dict]:
    from documents.models import Document

    ids = AgendaItem.documents.through.objects.filter(agendaitem_id=item.pk).values_list(
        "document_id", flat=True
    )
    with system_access("agenda: document hashes"):
        docs = Document.objects.filter(pk__in=list(ids)).select_related("current_version")
        return [
            {
                "document_id": d.pk,
                "version": d.current_version.number if d.current_version else None,
                "sha256": d.current_version.sha256 if d.current_version else "",
            }
            for d in docs
        ]


# --- Send for board approval -----------------------------------------------------------------


def draft_motion(item) -> str:
    if item.motion_text.strip():
        return item.motion_text
    from governance.motion_draft import default_text

    return default_text(item.title)


def next_board_meeting(item=None):
    kinds = meeting_kinds_for(item)
    return (
        Meeting.objects.filter(
            kind__in=kinds, status=MeetingStatus.SCHEDULED, starts_at__gt=timezone.now()
        )
        .order_by("starts_at", "pk")
        .first()
    )


def _figures_moved(item, mark: str) -> bool:
    """The figures behind the item are no longer those its motion was last
    captured with (``source_fingerprint``)."""
    return item.source_fingerprint not in ("", mark)


def _own_words(item, mark: str, current: str) -> bool:
    """The motion is, or may be, a person's words for figures its record no
    longer has. One from before the figures were kept with the item (no
    ``source_fingerprint``) can't be told from the portal's old wording, so
    it is asked about too (stand-in SIR-6153)."""
    if item.motion_reworded:
        return _figures_moved(item, mark)
    stored = item.motion_text.strip()[:5000]
    return bool(mark and current and stored) and not item.source_fingerprint and stored != current


class CheckMotion(AgendaError):
    """A refusal that asks the person to check a motion once, then do the
    same again. ``keep`` remembers it was asked; called again by ``asking``
    once the refused step's transaction is undone (stand-in SIR-6101)."""

    def __init__(self, words: str, keep: Callable):
        super().__init__(words)
        self.keep = keep
        keep()


@contextlib.contextmanager
def asking():
    """``transaction.atomic()`` for a step that sends or brings forward items:
    a refusal undoes all of it but that the motion was asked about, or the
    next try would be refused in the same words, for ever."""
    try:
        with transaction.atomic():
            yield
    except CheckMotion as exc:
        exc.keep()
        raise


ASKED_SECONDS = 24 * 60 * 60  # asked again after a day


OWN_WORDS_MOVED = "its figures changed since its motion was written, so read the motion and send it"


def words_to_check(item) -> bool:
    """Whether the figures behind a motion a person wrote changed since."""
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item)
    if source is None or obj is None:
        return False
    current = (source.motion(obj) or "").strip()[:5000]
    return _own_words(item, source.fingerprint(obj)[:64], current)


def figures_mark(item) -> str:
    """The figures behind the item as they are now; "" for one with no record."""
    source, obj = agenda_sources.source_for(item), agenda_sources.source_object(item)
    return source.fingerprint(obj)[:64] if source is not None and obj is not None else ""


def figures_to_check(item) -> bool:
    """Whether a person has to change the motion before it is sent again: the figures
    changed after the board was last asked (``_motion_for`` refuses it)."""
    source, obj = agenda_sources.source_for(item), agenda_sources.source_object(item)
    if source is None or obj is None or item.state == AgendaState.PROPOSED:
        return False
    current = (source.motion(obj) or "").strip()[:5000]
    return draft_motion(item).strip()[:5000] != current and _figures_moved(
        item, source.fingerprint(obj)[:64]
    )


def _ask_about_own_words(item, mark: str, current: str, actor) -> None:
    """A motion a person wrote is never replaced, but each person who sends it is
    told once that its record's figures changed since: the board would approve the
    words and adopt the new figures. Sending it again sends it as written.
    Remembered beside the item, never in its ``source_fingerprint``: an item
    already on another meeting is still adopted for the figures it was sent
    with, or refused."""
    from django.core.cache import cache

    if actor is SYSTEM:  # meeting preparation: a person looks at it (``words_to_check``)
        raise CheckMotion(OWN_WORDS_MOVED, lambda: None)
    words = hashlib.sha256(f"{actor.pk}|{mark}|{item.motion_text}".encode()).hexdigest()[:32]
    key = f"agenda-motion-asked:{item.pk}:{words}"
    if cache.get(key):
        return
    raise CheckMotion(
        "The figures behind this item changed since its motion was written, and the motion "
        "is in the board's own words. Check it, then do this again. The portal's own wording "
        f"would now read: {current}",
        lambda: cache.set(key, True, ASKED_SECONDS),
    )


REPLACED_SECONDS = 30 * 24 * 60 * 60  # longer than any page stays open
OLD_PAGE = (
    "The figures behind this item changed after this page was opened, and the motion now has the "
    "new ones. Open the item again, check its motion and send that."
)


def _replaced_key(item, text: str) -> str:
    words = hashlib.sha256(text.strip()[:5000].encode()).hexdigest()[:32]
    return f"agenda-motion-replaced:{item.pk}:{words}"


def _note_replaced(item, old: str, new: str) -> None:
    """The portal put ``new``, with new figures, in place of ``old``: a page
    opened before still has the old words, and posting them is no rewording
    (0.168.0 review SIR-501)."""
    from django.core.cache import cache

    if old.strip()[:5000] != new.strip()[:5000]:
        cache.set(_replaced_key(item, old), True, REPLACED_SECONDS)
        cache.delete(_replaced_key(item, new))


def _from_an_old_page(item, text: str, stored: str) -> bool:
    from django.core.cache import cache

    text = text.strip()[:5000]
    if text == stored.strip()[:5000] or not cache.get(_replaced_key(item, text)):
        return False
    # The figures may have gone back since: the record's own wording now is right.
    source, obj = agenda_sources.source_for(item), agenda_sources.source_object(item)
    current = source.motion(obj) if source is not None and obj is not None else ""
    return text != (current or "").strip()[:5000]


def _take_new_figures(item, old: str, current: str, mark: str) -> None:
    """Only in place of the motion that was read: words a person saved meanwhile stay (#522)."""
    replaced = (
        _items()
        .filter(pk=item.pk, state=AgendaState.PROPOSED, motion_text=old, motion_reworded=False)
        .update(motion_text=current, source_fingerprint=mark)
    )
    if replaced:
        _note_replaced(item, old, current)


def _motion_for(item, posted: str, mark: str, current: str, actor) -> str:
    """The motion to send, never one written for figures its record no longer
    has (a budget changed after its item was added): the board would approve
    one figure and adopt another. ``source_fingerprint`` is what the motion
    was last captured for. What a person wrote (``motion_reworded``) is kept;
    they are asked to check it first (``_ask_about_own_words``)."""
    text = (posted or draft_motion(item)).strip()[:5000]
    current = (current or "").strip()[:5000]
    if _from_an_old_page(item, text, item.motion_text):
        raise AgendaError(OLD_PAGE)
    if text != item.motion_text.strip()[:5000] or text == current:
        return text
    if _own_words(item, mark, current):
        _ask_about_own_words(item, mark, current, actor)
        return text
    if item.motion_reworded or not _figures_moved(item, mark):
        return text
    if item.state != AgendaState.PROPOSED:
        raise AgendaError(
            "The figures behind this item changed after the board was last asked. Change the "
            f"motion and send it again. It would now read: {current}"
        )
    if not posted:
        # The sender was shown no wording, but another page may still have the old one.
        _note_replaced(item, item.motion_text, current)
        return current
    raise CheckMotion(
        "The figures behind this item changed after its motion was written. Check the motion as "
        "it now stands, and send it again.",
        functools.partial(_take_new_figures, item, item.motion_text, current, mark),
    )


def send(
    item,
    *,
    path: str,
    motion_text: str = "",
    meeting=None,
    record_outcome: str = "",
    actor,
    request=None,
):
    """Send an item for board approval: a written consent (without a
    meeting) or the next board meeting's agenda. Board only, never on one's
    own matter. Returns the consent's ``BoardDecision`` or the meeting."""
    require(actor, "agenda.send")
    if item.state not in (AgendaState.PROPOSED, AgendaState.FAILED, AgendaState.LAPSED):
        raise AgendaError("This item has already been sent or decided.")
    _refuse_own(actor, item, "send", request)
    text = (motion_text or draft_motion(item)).strip()[:5000]
    if not text:
        raise AgendaError("Write the resolution the board is asked to approve.")
    refuse_owner_vote_words(text)
    refuse_blanks(text)
    # 0.48.0: a source may refuse to be sent (a budget that does not
    # balance), and the figures sent are captured so that exactly those are
    # adopted (BUG-003).
    captured: dict = {}
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item)
    if source is not None and obj is not None:
        reason = source.blocked(obj)
        if reason:
            raise AgendaError(reason)
        mark = source.fingerprint(obj)[:64]
        current = source.motion(obj)
        text = _motion_for(item, motion_text, mark, current, actor)
        # Kept with the motion, in the send's own transaction: a refused send
        # changes nothing.
        captured["source_fingerprint"] = mark
        if text not in (item.motion_text.strip()[:5000], (current or "").strip()[:5000]):
            captured["motion_reworded"] = True
    if path == DecisionPath.CONSENT and item.kind == MINUTES_KIND:
        # Only the board's vote at a meeting approves the previous minutes
        # (0.133 review BUG-002): a consent would be adopted and never apply.
        raise AgendaError(
            "The previous minutes are approved by the board's vote at a meeting: put this "
            "item on a meeting, or approve them from that meeting's Minutes step."
        )
    if path == DecisionPath.CONSENT:
        if not item.needs_decision:
            # An owner's topic or a reminder becomes a decision once the
            # board writes a motion for it.
            _items().filter(pk=item.pk).update(needs_decision=True)
            item.needs_decision = True
        result = _send_consent(
            item, text, captured, actor, request, record_outcome=_outcome_for(item, record_outcome)
        )
        _end_offline(item)
        _topic_waits_again(item)
        _topic_follows(item, actor, considering=True)
        return result
    if path == DecisionPath.MEETING:
        before = item.meeting_id
        result = _send_to_meeting(item, text, captured, meeting, actor, request)
        _end_offline(item)
        if before != result.pk:
            topic_moves(item, actor, result)  # its owner hears the new date
        else:
            _topic_follows(item, actor, meeting=result)
        return result
    raise AgendaError("Choose how the board decides.")


def _end_offline(item) -> None:
    if item.offline:
        _items().filter(pk=item.pk).update(offline=False)
        item.offline = False


def _topic_waits_again(item) -> None:
    """An owner's topic whose item came off the meeting is being considered again: the
    owner is told the new date when it goes on another one."""
    req = topic_request_for_item(item)
    if req is not None:
        TopicRequest.objects.unscoped("off the meeting").filter(
            pk=req.pk, state=TopicRequestState.ACCEPTED
        ).update(state=TopicRequestState.CONSIDERING, decided_by=None, decided_at=None)


def topic_moves(item, actor, meeting) -> None:
    """The item went to another meeting, or to none yet: an owner's topic follows it."""
    _topic_waits_again(item)
    if meeting is not None:
        _topic_follows(item, actor, meeting=meeting)


def _topic_follows(item, actor, *, considering=False, meeting=None) -> None:
    """An owner's topic request follows its item: on a meeting (the owner
    is told the date) or being considered by the board."""
    req = topic_request_for_item(item)
    if req is None or req.state not in TOPIC_OPEN_STATES:
        return
    if meeting is not None:
        # Only while still open: the owner may have withdrawn it since it was read (#507).
        if (
            TopicRequest.objects.unscoped("accept")
            .filter(pk=req.pk, state__in=TOPIC_OPEN_STATES)
            .update(
                state=TopicRequestState.ACCEPTED,
                decided_by=_user(actor),
                decided_at=timezone.now(),
            )
        ):
            _tell_requester_accepted(req, meeting)
    elif considering and req.state == TopicRequestState.SUBMITTED:
        TopicRequest.objects.unscoped("considering").filter(
            pk=req.pk, state=TopicRequestState.SUBMITTED
        ).update(state=TopicRequestState.CONSIDERING)


def _topic_adopted(item, actor, label: str) -> None:
    """An owner's topic request whose item the board adopted is answered:
    it no longer shows "Being considered" nor counts toward the home's open
    requests (0.91.0 walk fix)."""
    req = topic_request_for_item(item)
    if req is None or req.state not in TOPIC_OPEN_STATES:
        return
    when = timezone.localdate()
    TopicRequest.objects.unscoped("adopted").filter(pk=req.pk, state__in=TOPIC_OPEN_STATES).update(
        state=TopicRequestState.ANSWERED,
        board_reply=f"The board adopted this on {_day(when)}" + (f" ({label})." if label else "."),
        decided_by=_user(actor),
        decided_at=timezone.now(),
    )


def _send_consent(item, text, captured, actor, request, *, record_outcome: str = ""):
    if not item.needs_decision:
        raise AgendaError("This item needs no decision: put it on a meeting's agenda.")
    if item.kind in open_meeting_kinds():
        raise AgendaError(
            f"{kind_label(item.kind)} is decided only at a meeting owners may attend "
            "(rule: items the board decides only at a meeting): put it on the next meeting."
        )
    mode, citation = consent_rule()
    eligible, excluded = voters(item)
    if not eligible:
        raise AgendaError("No serving board member can vote on this item.")
    setup_seated = 0
    if setup_mode.on() and setup_mode.reentry_allowed():
        # Initial setup mode on a test system only (owner, 2026-11-30: "just
        # for testing purposes"; the same test as re-entering setup mode:
        # demo data allowed, never production): only the board members who
        # have a portal login with a second factor sign; the list is fixed
        # now, so someone signing up later or setup mode ending changes
        # nothing for this consent. On production every seated member signs.
        setup_seated = len(eligible) + len(excluded)
        eligible = [p for p in eligible if has_login(p)]
        if not eligible:
            raise AgendaError(
                "No board member who may vote on this has a portal login yet: invite one, "
                "or put it on a meeting's agenda."
            )
    days = int(rule("board.consent_days") or 7)
    with transaction.atomic():
        _lock_sendable(item)
        decision = BoardDecision.objects.create(
            item=item,
            path=DecisionPath.CONSENT,
            text=text,
            rule=mode,
            rule_citation=citation[:300],
            closes_at=timezone.now() + datetime.timedelta(days=days),
            eligible=[p.pk for p in eligible],
            excluded=[p.pk for p in excluded],
            setup_seated=setup_seated,
            documents=_doc_hashes(item),
            record_outcome=record_outcome,
            sent_by=actor,
        )
        _note_on_running(item, actor)
        _items().filter(pk=item.pk).update(motion_text=text, meeting=None, **captured)
        _set_state(
            item, AgendaState.SENT, f"Written consent open until {_when(decision.closes_at)}"
        )
        record_event(
            "agenda.sent",
            actor=actor,
            request=request,
            target=item,
            metadata={
                "item_id": item.pk,
                "path": "consent",
                "rule": mode,
                **(
                    {"setup_mode": True, "signers": len(eligible), "seated": setup_seated}
                    if setup_seated
                    else {}
                ),
            },
        )
        _board_mail(
            [_email(p) for p in eligible],
            item,
            subject=(
                f"approve or object to {subject_name(item)} by "
                f"{_day(timezone.localtime(decision.closes_at))}"
            ),
            happened="\n\n".join(
                p
                for p in (
                    f"{_who(actor)} sent {email_name(item)} to the board for approval without "
                    "a meeting (written consent).",
                    motion_text(item, text),
                    # The item's page says which outcome; a private item's email never does.
                    "If it is approved, the request is decided with it and the owner is told."
                    if record_outcome
                    else "",
                )
                if p
            ),
            outcome=f"Open until {_when(decision.closes_at)}. {_rule_words(mode, len(eligible))}",
            todo=(
                f"Approve or object on the item's page by {_when(decision.closes_at)}: "
                "sign in, then choose there."
            ),
            due=decision.closes_at,
        )
    return decision


def motion_text(item, text) -> str:
    """The motion as sent, for a public item's email ("" for a private one)."""
    motion = (text or "").strip()
    if item.private or not motion:
        return ""
    if len(motion) > 1200:
        motion = motion[:1199].rstrip() + "\u2026"
    return f"The motion:\n\n{motion}"


def _rule_words(mode, eligible: int) -> str:
    if mode == MAJORITY:
        return (
            f"It is adopted once a majority of the {eligible} board members who may vote "
            "approve it, and fails once a majority object."
        )
    return (
        f"All {eligible} board members who may vote must approve it; one objection, or a "
        "missing approval at the deadline, moves it to the next board meeting."
    )


def _when(at) -> str:
    local = timezone.localtime(at)
    return f"{local:%B} {local.day}, {local.year} {local:%-I:%M %p}"


def _send_to_meeting(item, text, captured, meeting, actor, request):
    meeting = meeting or next_board_meeting(item)
    if meeting is None:
        raise AgendaError(
            "There is no board meeting scheduled: schedule the next board meeting (Calendar, "
            "New meeting), then put the item on it."
        )
    if meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        raise AgendaError("Choose a board meeting.")
    refuse_public_on_executive(item.private, meeting)
    refuse_closed_meeting(item.kind, meeting)
    _check_meeting_open(meeting)
    with transaction.atomic():
        _lock_sendable(item)
        _note_on_running(item, actor)
        _items().filter(pk=item.pk).update(
            motion_text=text,
            meeting=meeting,
            position=_next_position(meeting),
            added_at_meeting=timezone.now() >= meeting.starts_at,
            **captured,
        )
        when = timezone.localtime(meeting.starts_at)
        _set_state(
            item,
            AgendaState.SENT,
            f"On the agenda of the meeting on {when:%B} {when.day}, {when.year}",
        )
        record_event(
            "agenda.moved_to_meeting",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={"item_id": item.pk, "meeting_id": meeting.pk},
        )
    item.meeting = meeting
    return meeting


SENDABLE_STATES = (AgendaState.PROPOSED, AgendaState.FAILED, AgendaState.LAPSED)


def _lock_sendable(item) -> None:
    """Under the item's row lock, inside the send's transaction: the item is
    still waiting to be sent and no written consent is open, so two sends at
    once (two tabs, two members) never put it on both paths (Aikido #39)."""
    locked = _locked(item)  # the live vote's lock too: never both paths at once
    if locked.state not in SENDABLE_STATES:
        raise AgendaError("This item has already been sent or decided.")
    if _open_consent(item) is not None:
        raise AgendaError("A written consent is already open for this item.")


def waiting_for_a_meeting(user) -> list:
    """Items the board can put on a meeting now (owner 2026-11-30, Board
    agenda: schedule a meeting and pick its items): open, not on a meeting,
    not sent for written consent or decided."""
    if not can(user, "agenda.view"):
        return []
    return list(
        AgendaItem.objects.for_user(user)
        .filter(state__in=SENDABLE_STATES, meeting__isnull=True)
        .order_by("due_on", "pk")
    )


def executive_allowed(item) -> bool:
    """Whether the item may go on an executive session (a private item whose
    kind the governing rule does not keep for an open meeting)."""
    return MeetingKind.EXECUTIVE in meeting_kinds_for(item)


def _check_for_meeting(item, meeting, actor, request) -> None:
    """Every refusal ``send`` to a meeting would give, before anything is
    saved or anyone emailed, so a batch is all or nothing."""
    if item.state not in SENDABLE_STATES:
        raise AgendaError(f"\u201c{item.title}\u201d has already been sent or decided.")
    _refuse_own(actor, item, "send", request)
    try:
        refuse_public_on_executive(item.private, meeting)
        refuse_closed_meeting(item.kind, meeting)
        refuse_blanks(draft_motion(item))
    except AgendaError as exc:
        raise AgendaError(f"\u201c{item.title}\u201d: {exc}") from exc
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item)
    if source is not None and obj is not None:
        reason = source.blocked(obj)
        if reason:
            raise AgendaError(f"\u201c{item.title}\u201d: {reason}")


def send_many_to_meeting(item_ids, meeting, *, actor, request=None) -> list:
    """Put several waiting items on one meeting, each exactly as ``send``
    does one (same checks, same audit events); every item is checked first,
    so one refusal puts none of them on. Board only."""
    require(actor, "agenda.send")
    if meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        raise AgendaError("Choose a board meeting.")
    _check_meeting_open(meeting)
    if timezone.now() >= meeting.starts_at:
        raise AgendaError("This meeting has already started: add items to it one at a time.")
    ids = sorted({int(i) for i in item_ids})
    if not ids:
        raise AgendaError("Check at least one item to put on the meeting.")
    items = list(AgendaItem.objects.for_user(actor).filter(pk__in=ids).order_by("due_on", "pk"))
    if len(items) != len(ids):
        raise AgendaError("One of the checked items is not on the board agenda.")
    for item in items:
        _check_for_meeting(item, meeting, actor, request)
    with asking():
        for item in items:
            send(item, path=DecisionPath.MEETING, meeting=meeting, actor=actor, request=request)
    return items


def schedule_with_items(
    *, meeting_data: dict, item_ids, send_notice: bool = False, actor, request=None
):
    """Schedule a board meeting from the Board agenda and put the chosen
    waiting items on it, in one go (owner 2026-11-30). The meeting is made by
    ``governance.services.create_meeting`` (calendar, audit) and each item put
    on it by ``send``; all or nothing. With ``send_notice`` the owners'
    notice is drafted for the board's approval once everything is saved
    (``services.draft_notice``). Returns (meeting, items, the drafted notice
    or None)."""
    from governance import services as gov

    require(actor, "agenda.send")
    require(actor, "meeting.manage")
    kind = meeting_data.get("kind")
    if kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        raise AgendaError("Choose a board meeting or an executive session.")
    starts_at = meeting_data.get("starts_at")
    if starts_at is None or starts_at <= timezone.now():
        raise AgendaError("Choose a date and time still ahead.")
    ids = sorted({int(i) for i in item_ids})
    items = list(AgendaItem.objects.for_user(actor).filter(pk__in=ids))
    if len(items) != len(ids):
        raise AgendaError("One of the checked items is not on the board agenda.")
    # Check every item against the meeting as it will be, before anything is
    # saved or any owner emailed.
    probe = Meeting(kind=kind, starts_at=starts_at, status=MeetingStatus.SCHEDULED)
    for item in items:
        _check_for_meeting(item, probe, actor, request)
    with asking():
        try:
            meeting = gov.create_meeting(actor=actor, request=request, **meeting_data)
        except gov.GovernanceError as exc:
            raise AgendaError(str(exc)) from exc
        for item in items:
            send(item, path=DecisionPath.MEETING, meeting=meeting, actor=actor, request=request)
    notice = None
    if send_notice and kind == MeetingKind.BOARD:
        # Drafted (owner 2026-12-07): email and paper go out together
        # once a board member sends it (D-ASK).
        notice = gov.draft_notice(meeting, actor=actor, request=request)
    return meeting, items, notice


def _note_on_running(item, actor) -> None:
    """Before an item leaves a meeting that is running: keep that it was on it, so what was
    said about it in executive session stays kept from whoever it concerns
    (``private_notes_withheld``)."""
    from governance.models import LiveItemWork, LiveMeeting

    if item.meeting_id is None:
        return
    if not LiveMeeting.objects.filter(meeting_id=item.meeting_id, ended_at__isnull=True).exists():
        return
    # As old as the item: the newest row is the one read for the outcome the chair chose.
    LiveItemWork.objects.get_or_create(
        meeting_id=item.meeting_id,
        item=item,
        defaults={"updated_by": _user(actor), "updated_at": item.created_at},
    )


TAKEN_OFF = "Taken off the meeting's agenda"  # the item's note once a person did


def remove_from_meeting(item, *, actor, request=None):
    """Take an item off a meeting's agenda before its vote is recorded. Meeting
    preparation doesn't put it back, unless that meeting was canceled (``TAKEN_OFF``)."""
    require(actor, "agenda.send")
    _refuse_own(actor, item, "remove", request)  # D65, Aikido #7
    if item.meeting_id is None or item.state not in (AgendaState.SENT, AgendaState.PROPOSED):
        raise AgendaError("This item is not waiting on a meeting.")
    with transaction.atomic():
        now = _locked(item)
        if now.meeting_id is None or now.state not in (AgendaState.SENT, AgendaState.PROPOSED):
            raise AgendaError("This item is not waiting on a meeting.")
        _note_on_running(now, actor)
        canceled = now.meeting.status == MeetingStatus.CANCELLED
        _items().filter(pk=item.pk).update(meeting=None)
        note = "Taken off the canceled meeting" if canceled else TAKEN_OFF
        _set_state(item, AgendaState.PROPOSED, note)
        _topic_waits_again(item)
        record_event(
            "agenda.item_changed",
            actor=actor,
            request=request,
            target=item,
            metadata={"item_id": item.pk, "private": item.private},
        )
    return item


# --- Brought forward from the floor (owner 2026-12-12, D-FORWARD) -------------------------------

# Items the chair may bring forward to a running meeting: open, not out for
# written consent (SENT with no meeting) and not being voted on.
FORWARD_STATES = (AgendaState.PROPOSED, AgendaState.SENT, AgendaState.FAILED, AgendaState.LAPSED)

# Shown where an item is brought forward and in the minutes (owner's
# choice 2026-12-12: the board may vote, and the record says so).
FORWARD_NOTE = (
    "Brought forward from the floor: it was not in the posted notice of this meeting. The board "
    "may discuss it and vote on it; the minutes record that it was brought forward. The Act's "
    "rule that a notice lists the agenda (68 Pa.C.S. § 5308(a)) covers owners' meetings, "
    "and this is a board meeting."
)


FORWARD_MARK = "brought forward from the floor; not in the posted notice"


def added_mark(item_or_row) -> str:
    """ " (brought forward ...)", " (added at the meeting)" or "": the
    agenda's and the minutes' mark, for an item or a published row."""
    get = (
        item_or_row.get
        if isinstance(item_or_row, dict)
        else lambda k, d=False: getattr(item_or_row, k, d)
    )
    if get("brought_forward", False):
        return f" ({FORWARD_MARK})"
    if get("added_at_meeting", False):
        return " (added at the meeting)"
    return ""


def _forward_refusal(item, meeting) -> str:
    """Why ``item`` can't be brought forward to ``meeting`` ("" when it can)."""
    if item.meeting_id == meeting.pk:
        return "It is already on this meeting's agenda."
    if item.state not in FORWARD_STATES or (
        item.state == AgendaState.SENT and item.meeting_id is None
    ):
        return "It has been decided, or is out for written consent or being voted on."
    other = item.meeting
    if (
        other is not None
        and other.status == MeetingStatus.SCHEDULED
        and other.starts_at <= timezone.now()
    ):
        return "It is on another meeting that is under way."
    try:
        refuse_public_on_executive(item.private, meeting)
        refuse_closed_meeting(item.kind, meeting)
    except AgendaError as exc:
        return str(exc)
    return ""


def _check_forward_meeting(meeting) -> None:
    if meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        raise AgendaError("Items are brought forward to a board meeting.")
    if meeting.status != MeetingStatus.SCHEDULED or timezone.now() < meeting.starts_at:
        raise AgendaError("Items are brought forward while the meeting is under way.")


def forward_where(item) -> str:
    """Where the item was before it was brought forward, in plain words."""
    other = item.meeting
    if other is None:
        return "Waiting for a meeting"
    when = _day(timezone.localdate(other.starts_at))
    if other.status == MeetingStatus.SCHEDULED:
        return f"On the agenda for {when}"
    if item.state in (AgendaState.FAILED, AgendaState.LAPSED):
        return f"Not adopted at the meeting of {when}"
    return f"Left over from the meeting of {when}"


def forward_choices(meeting, user) -> list[dict]:
    """Existing items the chair may bring forward to this running meeting:
    waiting for a meeting, on a later meeting, or left over from an earlier
    one. Never the user's own matter (D65); private items stay private."""
    if not can(user, "agenda.send"):
        return []
    rows = (
        AgendaItem.objects.for_user(user)
        .filter(state__in=FORWARD_STATES)
        .exclude(meeting=meeting)
        .select_related("meeting")
        .order_by("meeting__starts_at", "due_on", "pk")[:200]
    )
    out = []
    for item in rows:
        if _forward_refusal(item, meeting) or is_own_item(user, item):
            continue
        out.append({"item": item, "where": forward_where(item)})
    return out


def bring_forward(item, meeting, *, actor, request=None) -> AgendaItem:
    """The chair brings an existing item forward to the meeting under way
    (raised from the floor). It leaves the meeting it was on (that
    meeting's workspace says where it went), keeps its privacy, and is
    marked "brought forward" for the minutes. Board only (``agenda.send``),
    never on one's own matter. Its source's figures are captured as
    ``send`` captures them, so adoption applies exactly those."""
    require(actor, "agenda.send")
    _check_forward_meeting(meeting)
    reason = _forward_refusal(item, meeting)
    if reason:
        raise AgendaError(f"“{item.title}” can't be brought forward: {reason}")
    _refuse_own(actor, item, "bring_forward", request)
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item)
    mark = current = ""
    if source is not None and obj is not None:
        blocked = source.blocked(obj)
        if blocked:
            raise AgendaError(f"“{item.title}”: {blocked}")
        mark = source.fingerprint(obj)[:64]
        current = (source.motion(obj) or "").strip()[:5000]
        if _own_words(item, mark, current):
            _ask_about_own_words(item, mark, current, actor)
    with transaction.atomic():
        now = _locked(item)
        reason = _forward_refusal(now, meeting)
        if reason:
            raise AgendaError(f"“{item.title}” can't be brought forward: {reason}")
        motion = now.motion_text
        if current and not now.motion_reworded and _figures_moved(now, mark):
            motion = current  # written for figures the record no longer has
            _note_replaced(item, now.motion_text, current)
        earlier = now.meeting
        when = _day(timezone.localdate(meeting.starts_at))
        note = f"Brought forward from the floor at the meeting of {when}"
        if earlier is not None:
            note += f"; it was on the meeting of {_day(timezone.localdate(earlier.starts_at))}"
        _note_on_running(now, actor)
        _items().filter(pk=item.pk).update(
            meeting=meeting,
            position=_next_position(meeting),
            added_at_meeting=True,
            brought_forward=True,
            brought_forward_from=earlier,
            source_fingerprint=mark or now.source_fingerprint,
            motion_text=motion,
        )
        item.motion_text, item.needs_decision = motion, now.needs_decision
        item.meeting, item.added_at_meeting = meeting, True
        item.brought_forward, item.brought_forward_from = True, earlier
        _set_state(
            item,
            AgendaState.SENT if item.needs_decision else AgendaState.PROPOSED,
            note,
        )
        _end_offline(item)
        topic_moves(item, actor, meeting)
        record_event(
            "agenda.item_brought_forward",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={
                "item_id": item.pk,
                "meeting_id": meeting.pk,
                "from_meeting_id": earlier.pk if earlier else None,
                "private": item.private,
            },
        )
    return item


def brought_forward_away(meeting, user) -> list[AgendaItem]:
    """Items that were on this meeting and were brought forward to another
    one (the workspace's Agenda step says where they went)."""
    if not can(user, "agenda.view"):
        return []
    return list(
        AgendaItem.objects.for_user(user)
        .filter(brought_forward_from=meeting)
        .exclude(meeting=meeting)
        .select_related("meeting")
        .order_by("pk")
    )


# --- Written consent ---------------------------------------------------------------------------


def sign(decision, *, approve: bool, fresh: bool = False, note: str = "", actor, request=None):
    """A serving board member approves or objects to a written consent. No
    fresh second-factor check is asked (D168); ``fresh`` records whether
    the session had one."""
    require(actor, "agenda.decide")
    fresh = bool(fresh)
    me = _person(actor)
    item = decision.item
    if me is not None and me.pk in decision.excluded and me.pk not in decision.eligible:
        # Left out because the item is their own matter (D65): the refusal is
        # audited like every other own-matter refusal (owner 2026-12-08), before
        # any transaction so the audit row stays.
        conflicts.audit_refusal(
            actor, _subject(item) or item, area="agenda", action="sign", request=request
        )
        raise AgendaError("This is your own matter: you abstain and are not counted.")
    if me is not None and _is_own(me, item):
        # Became a party since the consent opened (bought or joined the home,
        # became a contact): recusal is a test of today (D65, Aikido #14).
        conflicts.audit_refusal(
            actor, _subject(item) or item, area="agenda", action="sign", request=request
        )
        raise AgendaError("This is your own matter: you abstain and are not counted.")
    with transaction.atomic():
        AgendaItem.objects.unscoped("lock").select_for_update().filter(pk=item.pk).first()
        if BoardDecisionResult.objects.filter(decision=decision).exists():
            raise AgendaError("This written consent is closed.")
        if decision.closes_at and timezone.now() >= decision.closes_at:
            raise AgendaError("This written consent has passed its deadline.")
        if me is None or me.pk not in asked(decision):
            if me is not None and me.pk in decision.excluded:
                raise AgendaError("This is your own matter: you abstain and are not counted.")
            raise AgendaError("Only the board members asked can sign.")
        if me.pk not in {p.pk for p in serving_people()}:
            raise AgendaError("Only serving board members can sign.")
        if me.pk in _signed(decision):
            raise AgendaError("You have already signed.")
        choice = VoteChoice.APPROVE if approve else VoteChoice.OBJECT
        BoardVote.objects.unscoped("sign: board votes").create(
            decision=decision,
            person=me,
            choice=choice,
            how="signed",
            recorded_by=actor,
            fresh_check=fresh,
            note=(note or "").strip()[:500],
        )
        record_event(
            "agenda.vote_signed",
            actor=actor,
            request=request,
            target=item,
            metadata={"decision_id": decision.pk, "choice": choice, "fresh": fresh},
        )
        if item.state == AgendaState.SENT:
            _set_state(item, AgendaState.VOTING)
        _evaluate_consent(decision, actor, request)
    item.refresh_from_db()
    return item


def _kept(ids) -> dict[int, int]:
    """{person: the record it is now}: itself, or the one it was merged into."""
    ids = list(ids)
    with system_access("agenda: merged records of board members"):
        into = dict(
            Person.objects.filter(pk__in=ids, merged_into__isnull=False).values_list(
                "pk", "merged_into_id"
            )
        )
    return {pk: into.get(pk, pk) for pk in ids}


def _signed(decision) -> set[int]:
    """Who answered the written consent, by the record each has now."""
    ids = (
        BoardVote.objects.unscoped("written consent: who answered")
        .filter(decision=decision)
        .values_list("person_id", flat=True)
    )
    return set(_kept(ids).values())


def asked(decision) -> list[int]:
    """Whose signatures a written consent takes (#680). The list is fixed when it is sent,
    and a merged record's place is the kept one's. A unanimous one needs every director in
    office when it takes effect (15 Pa.C.S. § 5727(b)), so while it is open someone seated
    since is asked too, and someone who left without signing no longer is. A board member
    whose own matter it is stays left out (D65)."""
    if decision.path != DecisionPath.CONSENT:
        return list(decision.eligible)
    now = _kept(decision.eligible)
    ids = list(dict.fromkeys(now.values()))
    signed = _signed(decision)
    if decision.rule != MAJORITY:
        if BoardDecisionResult.objects.filter(decision=decision).exists():
            return ids + sorted(signed - set(ids))
        serving = serving_people()
        seated = {p.pk for p in serving}
        ids = [pk for pk in ids if pk in seated or pk in signed]
        # Someone seated since who signed and left stays too, so that their approval
        # never stands in for one still missing.
        ids += sorted(signed - set(ids))
        left_out = set(_kept(decision.excluded).values())
        # In initial setup mode the list stays as sent (owner 2026-11-30).
        ids += [
            p.pk
            for p in serving
            if not decision.setup_seated
            and p.pk not in ids
            and p.pk not in left_out
            and not _is_own(p, decision.item)
        ]
    return ids


def _one_each(answers) -> list:
    """The row of one answer per person from [(person id, choice, row)]: two records merged
    since both signed are one director, and an objection on either stands."""
    now = _kept(person_id for person_id, _choice, _row in answers)
    kept: dict = {}
    for person_id, choice, row in answers:
        pk = now[person_id]
        if pk not in kept or choice == VoteChoice.OBJECT:
            kept[pk] = row
    return list(kept.values())


def tally(decision) -> dict:
    votes = list(BoardVote.objects.unscoped("tally: board votes").filter(decision=decision))
    if decision.path == DecisionPath.CONSENT and len(votes) > 1:
        votes = _one_each([(v.person_id, v.choice, v) for v in votes])
    count = {c: sum(1 for v in votes if v.choice == c) for c in VoteChoice.values}
    return {
        "votes": votes,
        "approvals": count["approve"],
        "objections": count["object"],
        "abstentions": count["abstain"],
        "absent": count["absent"],
        "not_voting": count["novote"],
        "excluded": len(decision.excluded),
        "eligible": len(asked(decision)),
        "setup_note": setup_note(decision),
    }


def approvals_needed(decision, approvals: int) -> int:
    """How many more approvals a written consent needs to pass."""
    n = len(asked(decision))
    if decision.rule == MAJORITY:
        return max(n // 2 + 1 - approvals, 0)
    return max(n - approvals, _short_of_first_asked(decision), 0)


def _short_of_first_asked(decision) -> int:
    """How many approvals a unanimous written consent lacks from a majority of the directors
    it was sent to. Whoever left is no longer asked, so without this one member could end the
    others' seats and have it adopted on their own approval (0.196.0 review EXP-001)."""
    first = set(_kept(decision.eligible).values())
    approved = _kept(
        BoardVote.objects.unscoped("written consent: who approved it")
        .filter(decision=decision, choice=VoteChoice.APPROVE)
        .values_list("person_id", flat=True)
    )
    return len(first) // 2 + 1 - len(first & set(approved.values()))


def consent_signers(decision, votes, me=None, gone=None) -> list[dict]:
    """Who was asked to sign an open written consent and who has. Another
    member's row says only "Signed"; it is not a secret (the counts beside it
    can show it, and an open unanimous consent has only approvals). ``gone``:
    ``unreachable_signers``, when the caller has it already."""
    now = _kept(v.person_id for v in votes)
    answered = {now[v.person_id]: v for v in votes}
    gone = {p.pk for p in (unreachable_signers(decision) if gone is None else gone)}
    signers = asked(decision)
    with system_access("agenda: names of consent signers"):
        names = {
            p.pk: p.display_name
            for p in Person.objects.filter(pk__in=signers + list(decision.excluded))
        }
    rows = []
    for pk in signers:
        vote = answered.get(pk)
        mine = me is not None and me.pk == pk
        if vote is not None:
            state = "signed"
            words = "Signed"
            if mine:
                words = "You approved" if vote.choice == VoteChoice.APPROVE else "You objected"
        elif pk in gone:
            state, words = "gone", "Can no longer sign"
        else:
            state, words = "waiting", "Not signed yet"
        rows.append({"name": names.get(pk, ""), "you": mine, "state": state, "words": words})
    for pk in decision.excluded:
        rows.append(
            {
                "name": names.get(pk, ""),
                "you": me is not None and me.pk == pk,
                "state": "excluded",
                "words": "Abstains (own matter), not counted",
            }
        )
    return rows


def open_consent_counts(items) -> dict[int, dict]:
    """{item id: approvals, objections, eligible} for the items out for written
    consent now, for the Board agenda list (two queries, whatever its length)."""
    decisions = {
        d.item_id: d
        for d in BoardDecision.objects.filter(
            item__in=[i.pk for i in items], path=DecisionPath.CONSENT, result__isnull=True
        ).order_by("pk")
    }
    if not decisions:
        return {}
    chosen: dict[int, list] = {}
    for decision_id, person_id, choice in (
        BoardVote.objects.unscoped("agenda list: consent counts")
        .filter(decision__in=[d.pk for d in decisions.values()])
        .values_list("decision_id", "person_id", "choice")
    ):
        chosen.setdefault(decision_id, []).append((person_id, choice, choice))
    counted = {pk: _one_each(answers) for pk, answers in chosen.items()}
    return {
        item_id: {
            "approvals": counted.get(d.pk, []).count(VoteChoice.APPROVE),
            "objections": counted.get(d.pk, []).count(VoteChoice.OBJECT),
            "eligible": len(asked(d)),
            "closes_at": d.closes_at,
        }
        for item_id, d in decisions.items()
    }


def _evaluate_consent(decision, actor, request) -> None:
    t = tally(decision)
    n = t["eligible"]
    if decision.rule == MAJORITY:
        if t["approvals"] * 2 > n:
            _close(decision, DecisionOutcome.ADOPTED, "signature", actor, request)
        elif t["objections"] * 2 >= n:
            _close(decision, DecisionOutcome.FAILED, "objection", actor, request)
    else:
        if t["objections"]:
            _close(decision, DecisionOutcome.LAPSED, "objection", actor, request)
        elif t["approvals"] >= n and _short_of_first_asked(decision) <= 0:
            _close(decision, DecisionOutcome.ADOPTED, "signature", actor, request)


REMINDER_HOURS = 48


def reminder_needed(args, user=None) -> bool:
    """Whether the written consent is still open (``core.reminders``)."""
    return BoardDecision.objects.filter(
        pk=args[0], result__isnull=True, closes_at__gt=timezone.now()
    ).exists()


def send_reminders(now=None) -> int:
    """About two days before a written consent closes, remind each board
    member who may sign and has not, once (the item named as in every board
    email: a private item by its number only)."""
    from core import reminders
    from governance.models import BoardDecisionReminder

    now = now or timezone.now()
    sent = 0
    for decision in BoardDecision.objects.filter(
        path=DecisionPath.CONSENT,
        result__isnull=True,
        closes_at__gt=now,
        closes_at__lte=now + datetime.timedelta(hours=REMINDER_HOURS),
        reminder__isnull=True,
    ):
        needed = reminders.ref("board_consent", decision.pk)
        if not reminders.still(needed):
            continue  # decided since the list was read
        voted = _signed(decision)
        may_sign = set(asked(decision)) - voted - {p.pk for p in unreachable_signers(decision)}
        waiting = [p for p in serving_people() if p.pk in may_sign]
        with transaction.atomic():
            BoardDecisionReminder.objects.create(decision=decision, people=len(waiting))
            t = tally(decision)
            item = decision.item
            _board_mail(
                [_email(p) for p in waiting],
                item,
                subject=(
                    f"reminder: {subject_name(item)} closes "
                    f"{_day(timezone.localtime(decision.closes_at))}"
                ),
                happened=(
                    f"The written consent on {email_name(item)} closes on "
                    f"{_when(decision.closes_at)}, and you have not approved or objected yet."
                ),
                outcome=(
                    f"So far: {t['approvals']} approved and {t['objections']} objected, of "
                    f"{t['eligible']} board members who may vote."
                ),
                todo=f"Approve or object on the item's page by {_when(decision.closes_at)}.",
                urgent=True,  # closes in two days
                reminder=needed,
            )
        sent += 1
    return sent


def ask_new_director(person) -> int:
    """Someone joined the board while a unanimous written consent is open: it needs their
    signature too (#680), so they are emailed as the others were."""
    sent = 0
    for decision in BoardDecision.objects.filter(
        path=DecisionPath.CONSENT, result__isnull=True, closes_at__gt=timezone.now()
    ).exclude(rule=MAJORITY):
        if person.pk not in asked(decision) or person.pk in _signed(decision):
            continue
        if person.pk in _kept(decision.eligible).values():
            continue  # asked when it was sent
        item = decision.item
        _board_mail(
            [_email(person)],
            item,
            subject=f"your answer is needed: {subject_name(item)}",
            happened=(
                f"The board was asked to approve {email_name(item)} in writing before you "
                "joined it. Every director in office must agree, so your answer is needed too."
            ),
            outcome=f"It closes on {_when(decision.closes_at)}.",
            todo=f"Approve or object on the item's page by {_when(decision.closes_at)}.",
        )
        sent += 1
    return sent


def ask_new_directors() -> int:
    """Each morning: whoever's seat, recorded ahead, starts today (one recorded today was
    asked then)."""
    from community.models import BoardSeat

    today = timezone.localdate()
    midnight = timezone.make_aware(datetime.datetime.combine(today, datetime.time()))
    with system_access("written consents: seats that start today"):
        people = [
            s.person
            for s in BoardSeat.objects.active(today)
            .filter(term_start=today, created_at__lt=midnight)
            .select_related("person")
        ]
    return sum(ask_new_director(p) for p in people)


def unreachable_signers(decision) -> list:
    """The board members asked to sign who have not and no longer can: they became a party
    to the item since it opened (D65: recusal is a test of today) or no longer serve (a
    unanimous consent no longer asks those, ``asked``). Their signature can never come
    (0.118.0 review BUG-006, catch-up #304)."""
    from community.models import Person

    signed = _signed(decision)
    serving = {p.pk for p in serving_people()}
    waiting = [pk for pk in asked(decision) if pk not in signed]
    if not waiting:
        return []
    item = decision.item
    return [
        p
        for p in Person.objects.unscoped("consent signers who can no longer sign")
        .filter(pk__in=waiting)
        .order_by("pk")
        if p.pk not in serving or _is_own(p, item)
    ]


def signers_without_login(decision) -> list:
    """The board members an open written consent still waits for who cannot sign in (no
    login, or no passkey or authenticator app yet): the item's page says so at the top, so
    the board invites them or takes the item to a meeting instead of waiting for the
    deadline (review G4). Those who can never sign are ``unreachable_signers``."""
    if decision is None or decision.path != DecisionPath.CONSENT:
        return []
    signed = _signed(decision)
    gone = {p.pk for p in unreachable_signers(decision)}
    waiting = [pk for pk in asked(decision) if pk not in signed and pk not in gone]
    if not waiting:
        return []
    with system_access("agenda: consent signers with no login"):
        people = list(Person.objects.filter(pk__in=waiting).select_related("user").order_by("pk"))
    return [p for p in people if not has_login(p)]


def consent_unreachable(decision) -> bool:
    """The open written consent can no longer pass: the signatures it still needs include
    one that can never come."""
    if decision is None or decision.path != DecisionPath.CONSENT:
        return False
    stuck = unreachable_signers(decision)
    if not stuck:
        # Everyone still in office may sign, yet too few of those first asked are left.
        first = set(_kept(decision.eligible).values())
        can_count = first & set(asked(decision))
        return decision.rule != MAJORITY and len(can_count) < len(first) // 2 + 1
    t = tally(decision)
    could = t["approvals"] + (t["eligible"] - len(t["votes"]) - len(stuck))
    if decision.rule == MAJORITY:
        return could * 2 <= t["eligible"]
    return True  # unanimous: every signature is needed


def consent_to_meeting(item, *, actor, request=None) -> AgendaItem:
    """Close a written consent that can no longer pass because a signer can no longer sign,
    and send the item to the next board meeting with that reason, as a lapsed consent goes
    (0.118.0 review BUG-006, catch-up #304). Any board member who may send items, not on
    their own matter."""
    require(actor, "agenda.send")
    _refuse_own(actor, item, "close_consent", request)
    with transaction.atomic():
        AgendaItem.objects.unscoped("lock").select_for_update().filter(pk=item.pk).first()
        decision = _open_consent(item)
        if decision is None or BoardDecisionResult.objects.filter(decision=decision).exists():
            raise AgendaError("This written consent is closed.")
        if not consent_unreachable(decision):
            raise AgendaError(
                "Every signature this written consent needs can still come: wait for it or "
                "its deadline."
            )
        how = "unreachable" if unreachable_signers(decision) else "too_few_left"
        _close(decision, DecisionOutcome.LAPSED, how, actor, request)
    item.refresh_from_db()
    return item


def _lock_item(decision) -> None:
    AgendaItem.objects.unscoped(
        "locks the board decision's item while the deadline task closes its written consent"
    ).select_for_update().filter(pk=decision.item_id).first()


def close_due(now=None) -> int:
    """Close every written consent past its deadline (the periodic task,
    as SYSTEM): without the approvals it needs, it lapses. Before that, one
    whose last missing signer left the board is adopted (#680)."""
    now = now or timezone.now()
    closed = 0
    for decision in BoardDecision.objects.filter(
        path=DecisionPath.CONSENT, result__isnull=True, closes_at__gt=now
    ).select_related("item"):
        try:
            with transaction.atomic():
                _lock_item(decision)
                if BoardDecisionResult.objects.filter(decision=decision).exists():
                    continue
                _evaluate_consent(decision, SYSTEM, None)
                closed += BoardDecisionResult.objects.filter(decision=decision).exists()
        except (ValueError, PermissionDenied) as exc:  # never stops the other consents
            log.warning(
                "agenda.consent_stays_open",
                extra={"decision_id": decision.pk, "exc_type": type(exc).__name__},
            )
        except Exception:
            log.exception("written consent %s stays open", decision.pk)
    for decision in BoardDecision.objects.filter(
        path=DecisionPath.CONSENT, result__isnull=True, closes_at__lte=now
    ).select_related("item"):
        with transaction.atomic():
            _lock_item(decision)
            if BoardDecisionResult.objects.filter(decision=decision).exists():
                continue
            _close(decision, DecisionOutcome.LAPSED, "deadline", SYSTEM, None)
            closed += 1
    return closed


# --- At a meeting ------------------------------------------------------------------------------


# The words only "Put to an owner vote" may open a motion with (live_chair
# reads them as a question sent to owners): refused wherever else a motion is
# stored (Aikido, 0.133).
OWNER_VOTE_WORDS = "Send this question to an owner vote:"


def refuse_owner_vote_words(text: str) -> None:
    if (text or "").strip().lower().startswith(OWNER_VOTE_WORDS.lower()):
        raise AgendaError(
            'Reword the motion: to send the question to owners, use "Put to an owner vote" '
            "at the live meeting."
        )


# A blank a drafted motion leaves for the board to complete (D-MOTION-DRAFT).
# Also with a space after the bracket, or the closing bracket lost in an edit.
UNFINISHED = re.compile(r"\[\s*(?:fill in\b[^\]\n]*\]?|removed\s*\])", re.I)


def refuse_blanks(text: str) -> None:
    """A motion with a blank still in it is never sent for approval or voted on."""
    blank = UNFINISHED.search(text or "")
    if blank:
        raise AgendaError(f"Fill in the blanks in the motion first: {blank.group(0)[:120]}")


def record_meeting_votes(
    item,
    *,
    votes: dict,
    motion_text: str = "",
    record_outcome: str = "",
    actor,
    request=None,
):
    """A board member records each serving member's vote on an item at its
    meeting (approve, object, abstain or absent). Own-matter members abstain
    and are left out. Passes with a majority of the votes cast, abstentions
    counted; present without voting counts for the quorum only (#466). Needs a
    majority of the members who may vote are present."""
    require(actor, "agenda.decide")
    meeting = item.meeting
    if meeting is None:
        raise AgendaError("Put the item on a meeting first.")
    if meeting.status == MeetingStatus.CANCELLED:
        raise AgendaError("This meeting was canceled.")
    if timezone.now() < meeting.starts_at:
        raise AgendaError("Votes are recorded at the meeting, once it has started.")
    if not item.needs_decision:
        raise AgendaError("This item needs no decision.")
    if item.state not in (AgendaState.SENT, AgendaState.VOTING, AgendaState.PROPOSED):
        raise AgendaError("This item has already been decided.")
    _refuse_own(actor, item, "record_votes", request)
    from governance import live_meeting

    live_open = live_meeting.open_decision(meeting)
    if live_open is not None and live_open.item_id == item.pk:
        raise AgendaError("A vote on this item is open at the live meeting: the chair closes it.")
    if item.kind == MINUTES_KIND:
        from governance import minutes_item

        reason = minutes_item.recorded_votes_refusal(item)
        if reason:
            raise AgendaError(reason)
    text = (motion_text or draft_motion(item)).strip()[:5000]
    refuse_owner_vote_words(text)
    refuse_blanks(text)
    if _from_an_old_page(item, text, item.motion_text):
        raise AgendaError(OLD_PAGE)
    record_outcome = _outcome_for(item, record_outcome, meeting=meeting)
    eligible, excluded = voters(item)
    choices = {}
    for person in eligible:
        choice = votes.get(person.pk) or votes.get(str(person.pk))
        if choice not in VoteChoice.values:
            raise AgendaError("Record a vote (or absent) for every serving board member.")
        choices[person.pk] = choice
    present = sum(1 for c in choices.values() if c != VoteChoice.ABSENT)
    if present * 2 <= len(eligible):
        raise AgendaError(
            "No quorum: a majority of the board members who may vote must be present."
        )
    with transaction.atomic():
        now = _locked(item)
        if (
            # Sent twice at once: the first recorded the votes, either way.
            now.state not in (AgendaState.SENT, AgendaState.VOTING, AgendaState.PROPOSED)
            or now.meeting_id != meeting.pk
            or BoardDecision.objects.filter(item=item, path=DecisionPath.MEETING, meeting=meeting)
            .filter(result__outcome=DecisionOutcome.ADOPTED)
            .exists()
        ):
            raise AgendaError("This item has already been decided.")
        live_open = live_meeting.open_decision(meeting)
        if live_open is not None and live_open.item_id == item.pk:  # opened meanwhile
            raise AgendaError(
                "A vote on this item is open at the live meeting: the chair closes it."
            )
        if _open_consent(item) is not None:
            # Never decided on both paths at once (Aikido #39).
            raise AgendaError(
                "A written consent is open for this item: it is decided there, or withdrawn first."
            )
        decision = BoardDecision.objects.create(
            item=item,
            path=DecisionPath.MEETING,
            text=text,
            rule="meeting",
            rule_citation=MEETING_RULE,
            meeting=meeting,
            eligible=[p.pk for p in eligible],
            excluded=[p.pk for p in excluded],
            documents=_doc_hashes(item),
            record_outcome=record_outcome,
            sent_by=actor,
        )
        BoardVote.objects.unscoped("record meeting votes: board votes").bulk_create(
            BoardVote(decision=decision, person_id=pk, choice=c, how="recorded", recorded_by=actor)
            for pk, c in choices.items()
        )
        _items().filter(pk=item.pk).update(
            motion_text=text,
            motion_reworded=now.motion_reworded or text != now.motion_text.strip()[:5000],
        )
        t = tally(decision)
        record_event(
            "agenda.votes_recorded",
            actor=actor,
            request=request,
            target=item,
            metadata={
                "decision_id": decision.pk,
                "approvals": t["approvals"],
                "objections": t["objections"],
                "abstentions": t["abstentions"],
                "not_voting": t["not_voting"],
                "absent": t["absent"],
                "excluded": t["excluded"],
            },
        )
        # Of the votes cast, as ``live_meeting.close_vote``: present without voting counts
        # for the quorum only (MEETING_RULE).
        cast = t["approvals"] + t["objections"] + t["abstentions"]
        outcome = DecisionOutcome.ADOPTED if t["approvals"] * 2 > cast else DecisionOutcome.FAILED
        _close(decision, outcome, "meeting", actor, request)
    item.refresh_from_db()
    return item


# --- Outcomes ----------------------------------------------------------------------------------


def _executive_number(year: int) -> str:
    count = BoardDecisionResult.objects.filter(executive_number__startswith=f"EX-{year}-").count()
    return f"EX-{year}-{count + 1:02d}"


def _result(decision, outcome, how, actor, resolution=None, executive_number=""):
    t = tally(decision)
    return BoardDecisionResult.objects.create(
        decision=decision,
        outcome=outcome,
        approvals=t["approvals"],
        objections=t["objections"],
        abstentions=t["abstentions"],
        absent=t["absent"],
        excluded=t["excluded"],
        not_voting=t["not_voting"],
        resolution=resolution,
        executive_number=executive_number,
        how=how,
        decided_by=_user(actor),
    )


def adoption_day(decision, decided_at=None) -> datetime.date:
    """The day the board decided: a meeting's day when its votes are typed in
    later (as the vote record says, #683), else the day of the last act. One
    started live later than planned counts from its start."""
    from governance.live_meeting import held_at

    moment = decided_at or timezone.now()
    if decision.path == DecisionPath.MEETING and decision.meeting_id:
        moment = min(moment, held_at(decision.meeting))
    return timezone.localdate(moment)


def _last_approver(decision):
    """Who approved it last and may still record a resolution."""
    votes = (
        BoardVote.objects.unscoped("written consent: who approved it last")
        .filter(decision=decision, choice=VoteChoice.APPROVE)
        .select_related("recorded_by")
        .order_by("-pk")
    )
    for vote in votes:
        if can(vote.recorded_by, "resolution.record"):
            return vote.recorded_by
    raise AgendaError("Nobody who approved this consent can record it.")


def _close(decision, outcome, how, actor, request, *, apply_source: bool = True) -> None:
    """Record the outcome. ``apply_source=False`` (0.90.0): the board
    adopted sending the question to an owner vote, not the matter itself,
    so the source's adoption point is not applied."""
    item = decision.item
    resolution, executive_number, recorder = None, "", actor
    if outcome == DecisionOutcome.ADOPTED:
        if actor is SYSTEM:
            # The last signer left, so nobody pressed anything: it is recorded, and its
            # source applied, under the last board member who approved it (#680, SIR-501).
            recorder = _last_approver(decision)
        decided_on = adoption_day(decision)
        if item.private:
            executive_number = _executive_number(decided_on.year)
        elif item.kind == MINUTES_KIND:
            # R2 (owner 2026-12-17): approving the previous minutes is the
            # minutes' own approval (governance.minutes_item), not a
            # resolution of the association.
            pass
        else:
            from governance.services import record_resolution

            t = tally(decision)
            resolution = record_resolution(
                kind=ResolutionKind.POLICY if item.kind == "policy" else ResolutionKind.RESOLUTION,
                title=item.title,
                text=decision.text,
                adopted_on=decided_on,
                votes_for=t["approvals"],
                votes_against=t["objections"],
                abstentions=t["abstentions"] + t["excluded"],
                meeting=decision.meeting,
                citation=_citation(decision),
                actor=recorder,
                request=request,
            )
    _result(decision, outcome, how, actor, resolution, executive_number)
    record_event(
        "agenda.decided",
        actor=_user(actor),
        request=request,
        target=item,
        metadata={
            "decision_id": decision.pk,
            "outcome": outcome,
            "how": how,
            **(
                {
                    "setup_mode": True,
                    "signers": len(decision.eligible),
                    "seated": decision.setup_seated,
                }
                if decision.setup_seated
                else {}
            ),
        },
    )
    if decision.setup_seated and outcome == DecisionOutcome.ADOPTED:
        # Told to the whole board, as setup mode tells it of approvals alone.
        setup_mode.tell_board(
            "A board decision was made in initial setup mode",
            f"A written consent was adopted {setup_note(decision)}. Board members without "
            "a portal login were not asked.",
        )
    if outcome == DecisionOutcome.ADOPTED:
        label = f"Resolution {resolution.number}" if resolution else executive_number
        _set_state(
            item,
            AgendaState.ADOPTED,
            f"Adopted, {label}" if label else "Adopted",
            resolution=resolution,
        )
        _topic_adopted(item, actor, label)
        if apply_source:
            from core import fresh_resume

            earlier = fresh_resume.refused(request)
            _apply(item, resolution, recorder, request)
            if not earlier:
                # The decision is recorded. A source that wants a fresh check
                # keeps "Not yet applied" and its Apply again; the vote's own
                # POST is never sent a second time (#446 SIR-592).
                fresh_resume.clear_refused(request)
    elif outcome == DecisionOutcome.WITHDRAWN:
        pass
    elif decision.path == DecisionPath.CONSENT:
        # Asynchronous first (owner, D124): a written consent that fails or
        # lapses goes to the next board meeting, with the reason.
        _lapse_to_meeting(item, actor, request, reason=_why(decision, how), outcome=outcome)
    else:
        word = "Not adopted" if outcome == DecisionOutcome.FAILED else "Lapsed"
        _set_state(item, outcome, f"{word} on {_day(timezone.localdate())}; back on the agenda")
    _tell_closed(decision, item, outcome, how, resolution, executive_number)


OUTCOME_WORDS = {
    DecisionOutcome.ADOPTED: "approved",
    DecisionOutcome.FAILED: "not adopted",
    DecisionOutcome.LAPSED: "lapsed",
    DecisionOutcome.WITHDRAWN: "withdrawn",
}


def closed_email(decision, item, outcome, how, resolution=None, executive_number="") -> dict:
    """The subject and paragraphs of the email that tells the board a
    decision closed: the item, how it was decided, the outcome with the
    count, where the item stands now and what is left to do."""
    t = tally(decision)
    score = f"{t['approvals']}\u2013{t['objections']}"
    word = OUTCOME_WORDS.get(outcome, str(outcome))
    if outcome in (DecisionOutcome.ADOPTED, DecisionOutcome.FAILED):
        word = f"{word} {score}"
    elif outcome == DecisionOutcome.LAPSED:
        word = {
            "deadline": "lapsed at the deadline",
            "objection": f"lapsed after an objection ({score})",
        }.get(how, word)
    name = email_name(item)
    if decision.path == DecisionPath.CONSENT:
        happened = f"The written consent on {name} closed: {word}."
    else:
        from governance.live_meeting import held_at

        when = timezone.localtime(held_at(decision.meeting)) if decision.meeting_id else None
        at = f" at the meeting on {_day(when)}" if when else " at a meeting"
        happened = f"The board voted on {name}{at}: {word}."
    count = (
        f"Votes: {t['approvals']} approved, {t['objections']} objected, "
        f"{t['abstentions']} abstained, {t['absent']} absent"
    )
    if t["not_voting"]:
        count += f", {t['not_voting']} present without voting"
    if t["excluded"]:
        count += f"; {t['excluded']} not counted (their own matter)"
    count += "."
    if resolution is not None:
        count += f" Recorded as Resolution {resolution.number}."
    elif executive_number:
        count += f" Recorded as executive-session decision {executive_number}."
    note = "" if item.private else (item.outcome_note or "")
    if note:
        count += f"\n\nWhere it stands: {note}."
    if outcome == DecisionOutcome.ADOPTED:
        todo = (
            "It was not applied yet: open the item and use Apply again."
            if "Not yet applied" in (item.outcome_note or "")
            else "Nothing to do."
        )
    elif outcome == DecisionOutcome.WITHDRAWN:
        todo = "Nothing to do."
    elif item.state == AgendaState.SENT and item.meeting_id:
        when = timezone.localtime(item.meeting.starts_at)
        todo = f"Nothing to do now: it is on the agenda of the board meeting on {_day(when)}."
    elif decision.path == DecisionPath.CONSENT:
        todo = "Schedule the next board meeting so the board can decide it there."
    else:
        todo = "It is back on the board agenda: send it again, put it on a meeting or withdraw it."
    subject = f"{subject_name(item)} {word}"
    return {"subject": subject, "happened": happened, "outcome": count, "todo": todo}


def _tell_closed(decision, item, outcome, how, resolution, executive_number) -> None:
    mail = closed_email(decision, item, outcome, how, resolution, executive_number)
    _board_mail([_email(p) for p in _readers(item)], item, **mail)


def _citation(decision) -> str:
    if decision.path == DecisionPath.CONSENT:
        word = "Majority" if decision.rule == MAJORITY else "Unanimous"
        note = setup_note(decision)
        if note:
            return f"{word} written consent of the board {note} ({decision.rule_citation})"[:200]
        return f"{word} written consent of the board ({decision.rule_citation})"[:200]
    from governance.live_meeting import held_at

    when = timezone.localtime(held_at(decision.meeting))
    return f"Board meeting of {when:%B} {when.day}, {when.year}"


def _day(d) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _why(decision, how) -> str:
    if how == "unreachable":
        return (
            "a board member asked to sign can no longer sign "
            "(now their own matter, or off the board)"
        )
    if how == "too_few_left":
        return "too few of the directors first asked are left"
    if how == "objection" and decision.rule == MAJORITY:
        return "a majority of the board can no longer approve it"
    if how == "objection":
        return "a board member objected (unanimous written consent)"
    if decision.rule == MAJORITY:
        return "not enough approvals by the deadline"
    return "a missing signature at the deadline (unanimous written consent)"


def _lapse_to_meeting(item, actor, request, *, reason="", outcome=DecisionOutcome.LAPSED) -> None:
    meeting = next_board_meeting(item)
    today = _day(timezone.localdate())
    word = "Not adopted" if outcome == DecisionOutcome.FAILED else "Lapsed"
    reason = reason or "without the approvals it needs"
    if meeting is None:
        _set_state(
            item,
            AgendaState.FAILED if outcome == DecisionOutcome.FAILED else AgendaState.LAPSED,
            f"{word} on {today}: {reason}; schedule the next board meeting to decide it there",
        )
        return
    when = timezone.localtime(meeting.starts_at)
    _items().filter(pk=item.pk).update(meeting=meeting, position=_next_position(meeting))
    item.meeting = meeting
    _set_state(
        item,
        AgendaState.SENT,
        f"{word} on {today}: {reason}; moved to the meeting on {when:%B} {when.day}, {when.year}",
    )
    topic_moves(item, actor, meeting)
    record_event(
        "agenda.moved_to_meeting",
        actor=_user(actor),
        request=request,
        target=item,
        metadata={"item_id": item.pk, "meeting_id": meeting.pk},
    )


def _apply(item, resolution, actor, request, *, outcome: str = "") -> None:
    """The source's own adoption point; a refusal leaves the item adopted
    with the reason, to apply again."""
    source = agenda_sources.source_for(item)
    obj = agenda_sources.source_object(item)
    if source is None or obj is None:
        _set_state(item, AgendaState.RECORDED)
        return

    base = item.outcome_note.split(". Not yet applied")[0]
    import inspect

    kwargs = {}
    if item.source_fingerprint and "fingerprint" in inspect.signature(source.on_adopted).parameters:
        kwargs["fingerprint"] = item.source_fingerprint
    if outcome and "outcome" in inspect.signature(source.on_adopted).parameters:
        kwargs["outcome"] = outcome
    try:
        with transaction.atomic():
            note = source.on_adopted(obj, resolution, actor, request, **kwargs)
    except (ValueError, PermissionError, PermissionDenied) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "not allowed"
        _set_state(item, AgendaState.ADOPTED, f"{base}. Not yet applied: {reason}")
        record_event(
            "agenda.source_applied",
            actor=_user(actor),
            request=request,
            target=item,
            metadata={"item_id": item.pk, "ok": False},
        )
        return
    _set_state(item, AgendaState.RECORDED, note)
    record_event(
        "agenda.source_applied",
        actor=_user(actor),
        request=request,
        target=item,
        metadata={"item_id": item.pk, "ok": True},
    )


def apply_again(item, *, record_outcome: str = "", actor, request=None):
    """Apply an adopted item to its record again. ``record_outcome``: what the board
    decided on an ARC request when the adopted motion's decision carries no outcome (one
    adopted before 0.222.0), so such an item is never stuck (review G3)."""
    require(actor, "agenda.decide")
    if item.state != AgendaState.ADOPTED:
        raise AgendaError("Only an adopted item waiting to be applied can be applied.")
    _refuse_own(actor, item, "apply", request)
    # Asked only where the board's decision names no outcome; otherwise that one stands.
    chosen = (record_outcome or "").strip() if outcome_missing(item) else ""
    if chosen and chosen not in {k for k, _label in outcome_asked(item)}:
        raise AgendaError("Choose what the board decided on the request.")
    _apply(item, item.resolution, actor, request, outcome=chosen)
    return item


def outcome_missing(item) -> bool:
    """An adopted ARC item whose decision names no outcome: Apply again asks for it."""
    if item.state != AgendaState.ADOPTED or not outcome_asked(item):
        return False
    decision = latest_decision(item)
    if decision is None or decision.record_outcome:
        return False
    from governance.models import LiveItemWork

    # The newest work only, as applying it reads it (agenda_sources._arc_adopted).
    work = LiveItemWork.objects.filter(item=item).order_by("-updated_at", "-pk").first()
    return work is None or not work.record_outcome


def latest_decision(item):
    return BoardDecision.objects.filter(item=item).select_related("result").order_by("-pk").first()


def awaiting_signature(user) -> list:
    """Open written consents this board member has not answered (My items)."""
    if not can(user, "agenda.decide"):
        return []
    me = _person(user)
    if me is None:
        return []
    out = []
    for d in BoardDecision.objects.filter(
        path=DecisionPath.CONSENT, result__isnull=True, closes_at__gt=timezone.now()
    ).select_related("item"):
        if (
            me.pk in asked(d)
            and me.pk not in _signed(d)
            # Now their own matter (D65): sign() refuses, so nothing asks them.
            and not _is_own(me, d.item)
        ):
            out.append(d)
    return out


# --- A meeting's agenda ------------------------------------------------------------------------


def renew_words(item, old: re.Pattern, new: str, *, after: str) -> None:
    """The portal's own sentence on an open item, brought up to date: it takes the place of
    ``old``, or follows ``after``. What people wrote stays, and an item whose text the board is
    approving by written consent keeps it (review BUG-005)."""
    with transaction.atomic():
        locked = _locked(item)
        if locked.state not in EDITABLE or _open_consent(locked) is not None:
            return
        text, found = old.subn(lambda _m: new, locked.description, count=1)
        if not found:
            # Reworded there too: the sentence goes at the end (#777).
            text = text.replace(after, after + new, 1) if after in text else text + new
        if text != locked.description:
            _items().filter(pk=item.pk).update(description=text)
        item.description = text


def close_source_items(key: str, object_id: int, note: str) -> None:
    """The record's own step was finished outside the agenda: its open items are noted, so
    nothing asks the board for it again, also one the board voted on that was never applied.
    One being voted on now is left."""
    for item in _items().filter(
        source_key=key,
        source_id=object_id,
        state__in=(
            AgendaState.PROPOSED,
            AgendaState.SENT,
            AgendaState.ADOPTED,
            AgendaState.FAILED,
            AgendaState.LAPSED,
        ),
    ):
        if _open_consent(item) is None:
            _set_state(item, AgendaState.NOTED, note)


def meeting_items(meeting) -> list[AgendaItem]:
    return list(
        _items()
        .filter(meeting=meeting)
        .exclude(state=AgendaState.WITHDRAWN)
        .order_by("position", "pk")
    )


_LIST_MARK = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*\u2022])\s+")


def text_agenda(text: str) -> tuple[str, list[str]]:
    """(prose, lines) of a meeting's typed agenda. When every line is a list
    line ("1. Budget", "- Pond"), its lines without their own numbers, so one
    numbered list carries on into the board agenda's items (WD-BOARD-022:
    the numbering restarted at 1 under the typed list); otherwise the text
    as typed, shown above the list, and no lines."""
    rows = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if rows and all(_LIST_MARK.match(r) for r in rows):
        return "", [_LIST_MARK.sub("", r, count=1).strip() for r in rows]
    return (text or "").strip(), []


PRIVATE_MARK = "E"


def numbered(meeting, *, board: bool, items=None) -> list[dict]:
    """The meeting's one agenda (R1, owner 2026-12-17): the same numbers on
    the chair's and members' screens, the screen share, the owners' page,
    the packets and the minutes. Public items are numbered 1, 2, 3 in their
    order; private items (the executive session) are grouped at the end as
    E1, E2, board only (owners get one generic line instead). A whole
    executive-session meeting numbers its items 1, 2, 3. A meeting made
    before typed agenda lines became items keeps its typed list lines first
    (``item`` None). Once a live meeting has ended, its numbers are the ones
    it ended with (``LiveMeeting.agenda_numbers``), so an item tabled to a
    later meeting keeps its number in these minutes.

    Each row: ``n`` (the label, "3" or "E1"), ``title``, ``item`` (or None)
    and ``private``."""
    _intro, lines = text_agenda(meeting.agenda)
    rows = [
        {"n": str(n), "title": line, "item": None, "private": False}
        for n, line in enumerate(lines, 1)
    ]
    items = list(meeting_items(meeting) if items is None else items)
    frozen = _frozen_numbers(meeting)
    if frozen:
        have = {i.pk for i in items}
        extra = [pk for pk in frozen if pk not in have]
        if extra:
            # A tabled item withdrawn since is no longer on any agenda (Aikido, 0.133).
            items += list(_items().filter(pk__in=extra).exclude(state=AgendaState.WITHDRAWN))
        items.sort(key=lambda i: _frozen_order(frozen, i))
    # A whole executive session numbers its (private) items 1, 2, 3, for
    # the board only; owners never get a private item from here.
    whole_executive = meeting.kind == MeetingKind.EXECUTIVE and board

    def _private(i) -> bool:
        # Private now, or private when the meeting ended (an E label): a
        # tabled item made public later never shows owners it was executive
        # business here (0.131 review EXP-003).
        return i.private or str(frozen.get(i.pk, "")).startswith(PRIVATE_MARK)

    public = [i for i in items if whole_executive or not _private(i)]
    private = [] if whole_executive else [i for i in items if _private(i)]
    n = len(rows)
    for item in public:
        n += 1
        label = frozen.get(item.pk) if frozen else None
        rows.append(
            {
                "n": label or str(n),
                "title": item.title,
                "item": item,
                # Private when the meeting ended counts too (an E label):
                # the minutes and packets read this, never the item's flag now.
                "private": item.private if whole_executive else _private(item),
            }
        )
    if board:
        for e, item in enumerate(private, 1):
            label = frozen.get(item.pk) if frozen else None
            rows.append(
                {
                    "n": label or f"{PRIVATE_MARK}{e}",
                    "title": item.title,
                    "item": item,
                    "private": True,
                }
            )
    return rows


def _frozen_numbers(meeting) -> dict[int, str]:
    """{item id: label} a live meeting ended with (empty before it ends)."""
    from governance.models import LiveMeeting

    row = LiveMeeting.objects.filter(meeting=meeting, ended_at__isnull=False).first()
    if row is None or not row.agenda_numbers:
        return {}
    out = {}
    for key, label in row.agenda_numbers.items():
        try:
            out[int(key)] = str(label)
        except (TypeError, ValueError):
            continue
    return out


def _frozen_order(frozen: dict[int, str], item) -> tuple:
    """Sort key: the frozen labels in agenda order (1, 2, ..., E1, E2), items
    added after the snapshot last in their own order."""
    label = frozen.get(item.pk)
    if label is None:
        return (2, 0, item.position, item.pk)
    if label.startswith(PRIVATE_MARK):
        return (1, int(label[1:] or 0), 0, item.pk)
    return (0, int(label) if label.isdigit() else 0, 0, item.pk)


def number_snapshot(meeting) -> dict[str, str]:
    """{item id: label} of the board's agenda now, kept when a live meeting
    ends (``numbered``)."""
    return {str(r["item"].pk): r["n"] for r in numbered(meeting, board=True) if r["item"]}


def number_of(meeting, item, *, board: bool = True) -> str:
    """The item's label on the meeting's agenda ("" when it is not there)."""
    for row in numbered(meeting, board=board):
        if row["item"] is not None and row["item"].pk == item.pk:
            return row["n"]
    return ""


def owner_agenda(meeting) -> dict:
    """What owners see of a meeting's structured agenda: the public items'
    titles numbered as on every other screen (``numbered``), and one generic
    line at the end for private business (no count, topic or position)."""
    intro, lines = text_agenda(meeting.agenda)
    rows = numbered(meeting, board=False)
    return {
        "intro": intro,
        "lines": lines,
        "rows": rows,
        "items": [r["item"] for r in rows if r["item"] is not None],
        # The same line on every meeting, private business or not (0.48.0):
        # its presence never tells owners that there was any.
        "executive": meeting.kind != MeetingKind.EXECUTIVE,
        "executive_line": EXECUTIVE_LINE,
    }


def move(item, *, up: bool, actor, request=None) -> None:
    """Reorder a meeting's agenda, until the meeting starts."""
    require(actor, "agenda.prepare")
    meeting = item.meeting
    if meeting is None:
        raise AgendaError("This item is not on a meeting's agenda.")
    if timezone.now() >= meeting.starts_at or meeting.status != MeetingStatus.SCHEDULED:
        raise AgendaError("The agenda's order is fixed once the meeting has started.")
    # One agenda (R1): public items first, private ones grouped at the end
    # (E1, E2); an item moves within its own group.
    every = meeting_items(meeting)
    items = [x for x in every if bool(x.private) == bool(item.private)]
    index = next(i for i, x in enumerate(items) if x.pk == item.pk)
    other = index - 1 if up else index + 1
    if not 0 <= other < len(items):
        return
    items[index], items[other] = items[other], items[index]
    public = items if not item.private else [x for x in every if not x.private]
    private = items if item.private else [x for x in every if x.private]
    with transaction.atomic():
        for position, x in enumerate(public + private, start=1):
            _items().filter(pk=x.pk).update(position=position)
        record_event(
            "agenda.reordered",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk},
        )


def save_minutes_notes(
    meeting, *, public_notes: str, private_notes: str | None, actor, request=None
):
    """A member recused from a private item keeps the executive session notes
    as they are: they can't read them (``private_notes_withheld``). None: the
    page did not show them, so they are kept too."""
    require(actor, "agenda.prepare")
    keep_private = private_notes is None or private_notes_withheld(meeting, actor)
    with transaction.atomic():
        notes, _ = MeetingMinutesNotes.objects.select_for_update().get_or_create(
            meeting=meeting, defaults={"updated_by": actor}
        )
        notes.public_notes = (public_notes or "").strip()[:20000]
        if not keep_private:
            notes.private_notes = (private_notes or "").strip()[:20000]
        notes.updated_by = actor
        notes.updated_at = timezone.now()
        notes.save()
        record_event(
            "agenda.minutes_notes_saved",
            actor=actor,
            request=request,
            target=meeting,
            metadata={"meeting_id": meeting.pk},
        )
    return notes


def _vote_rows(decision) -> list[dict]:
    names = {}
    with system_access("agenda: names of voters"):
        # Also someone seated while a written consent was open, who signed it too (#680).
        voted = BoardVote.objects.unscoped("vote rows: who voted").filter(decision=decision)
        for p in Person.objects.filter(
            Q(pk__in=list(decision.eligible) + list(decision.excluded))
            | Q(pk__in=voted.values("person_id"))
        ):
            names[p.pk] = p.display_name
    from governance.models import LiveBallot

    # Guided meeting (D-LIVE): votes the chair recorded for a member present
    # by phone are marked so in the minutes.
    # Not one who then voted on their own device: the last vote counts (#681).
    last = {
        b.person_id: b.how
        for b in LiveBallot.objects.unscoped("vote rows: live ballots")
        .filter(decision=decision)
        .order_by("cast_at", "pk")
    }
    by_phone = {pk for pk, how in last.items() if how == "recorded"}
    rows = [
        {
            "name": names.get(v.person_id, ""),
            "choice": v.get_choice_display()
            + (" (by phone, recorded by the chair)" if v.person_id in by_phone else ""),
        }
        for v in BoardVote.objects.unscoped("vote rows: board votes")
        .filter(decision=decision)
        .order_by("pk")
    ]
    rows += [
        {"name": names.get(pk, ""), "choice": "Abstained (own matter)"} for pk in decision.excluded
    ]
    return rows


def _decision_summary(item, *, with_names: bool, meeting=None) -> dict | None:
    """``meeting``: that meeting's own decision on the item, never one made
    later at another meeting (an item tabled and decided later, CodeRabbit
    sweep). Without one, a written consent adopted by the day of the meeting
    counts; one that failed, is still open or came later does not."""
    if meeting is None:
        decision = latest_decision(item)
    else:
        from governance import live_meeting

        decisions = BoardDecision.objects.filter(item=item).select_related("result").order_by("-pk")
        decision = (
            decisions.filter(meeting=meeting).first()
            or decisions.filter(
                meeting__isnull=True,
                result__outcome=DecisionOutcome.ADOPTED,
                result__decided_at__date__lte=live_meeting.board_day(meeting),
            ).first()
        )
    if decision is None:
        return None
    try:
        r = decision.result
    except BoardDecisionResult.DoesNotExist:
        return None
    out = {
        "motion": decision.text,
        "how": decision.get_path_display(),
        "outcome": r.get_outcome_display(),
        "approvals": r.approvals,
        "objections": r.objections,
        "abstentions": r.abstentions,
        "absent": r.absent,
        "excluded": r.excluded,
        "not_voting": r.not_voting,
        "votes": _vote_rows(decision) if with_names else [],
        "resolution": None,
        "executive_number": r.executive_number,
    }
    if r.resolution_id:
        res = r.resolution
        out["resolution"] = {"number": res.number, "title": res.title, "text": res.text}
    return out


def previous_board_meeting(
    meeting, *, kinds=(MeetingKind.BOARD, MeetingKind.EXECUTIVE), held=False
):
    """The board meeting before this one (``kinds``: the owners' minutes
    line takes board meetings only, never an executive session). ``held``:
    the latest that has begun, never one still to come."""
    rows = Meeting.objects.all()
    if held:
        rows = rows.filter(Q(live__isnull=False) | Q(starts_at__lte=timezone.now()))
    return (
        rows.filter(
            kind__in=list(kinds),
            starts_at__lt=meeting.starts_at,
        )
        .exclude(status=MeetingStatus.CANCELLED)
        .exclude(pk=meeting.pk)
        .order_by("-starts_at")
        .first()
    )


def unmarked_before(meeting):
    """An earlier board meeting nobody marked held or cancelled yet: a written consent since
    it can be listed in both meetings' minutes (SIR-951), so the minutes page says so."""
    from governance import live_meeting

    return (
        Meeting.objects.filter(
            kind=MeetingKind.BOARD,
            status=MeetingStatus.SCHEDULED,
            live__isnull=True,
            starts_at__lt=min(live_meeting.held_at(meeting), timezone.now()),
        )
        .exclude(pk=meeting.pk)
        .order_by("-starts_at")
        .first()
    )


def actions_without_meeting(meeting) -> list[AgendaItem]:
    """Items adopted by written consent since the previous board meeting, up
    to this one's start: listed in this meeting's minutes. Both are when the
    meetings were held, so one held on another day than planned neither misses
    nor repeats any, also when it was held after a later one. Executive sessions have
    none and don't count as the previous meeting: owners never read theirs (#680). Nor do
    an owners' or a committee's meeting."""
    from governance import live_meeting

    if meeting.kind != MeetingKind.BOARD:
        return []

    until = live_meeting.held_at(meeting)
    since = (
        Meeting.objects.filter(kind=MeetingKind.BOARD)
        .exclude(status=MeetingStatus.CANCELLED)
        .exclude(pk=meeting.pk)
        # Planned earlier but not held yet: it is still to come, not the one before.
        .exclude(status=MeetingStatus.SCHEDULED, live__isnull=True)
        .annotate(held=Coalesce("live__started_at", "starts_at"))
        .filter(held__lt=until)
        .aggregate(last=Max("held"))["last"]
    )
    results = BoardDecisionResult.objects.filter(
        decision__path=DecisionPath.CONSENT,
        outcome=DecisionOutcome.ADOPTED,
        decided_at__lte=until,
    )
    if since is not None:
        results = results.filter(decided_at__gt=since)
    ids = list(results.order_by("decided_at").values_list("decision__item_id", flat=True))
    by_id = {i.pk: i for i in _items().filter(pk__in=ids)}
    return [by_id[i] for i in ids if i in by_id]


def private_consents_listed(meeting) -> list[AgendaItem]:
    """The private written consents these minutes are about: those of today's reckoning
    and any whose line stands in the minutes as written. An earlier meeting marked held
    afterward takes a consent out of the reckoning, never out of the text (#775)."""
    from governance.models import LiveMinutes

    listed = [i for i in actions_without_meeting(meeting) if i.private]
    written = (
        LiveMinutes.objects.filter(meeting=meeting).values_list("private", flat=True).first() or ""
    )
    if not written:
        return listed
    seen = {i.pk for i in listed}
    adopted = BoardDecisionResult.objects.filter(
        decision__path=DecisionPath.CONSENT, outcome=DecisionOutcome.ADOPTED
    )
    others = _items().filter(pk__in=adopted.values("decision__item_id")).exclude(pk__in=seen)
    return listed + [i for i in others if consent_line(i).rsplit(": ", 1)[0] + ": " in written]


def consent_line(item) -> str:
    """How the minutes list an item adopted by written consent."""
    return f"- {item.title}: {item.get_state_display()}."


def _reads_private(viewer):
    """``item -> bool``: may ``viewer`` read this item's executive session part?
    Not a member whose own matter it is, the chair included (owner 2026-12-23):
    anyone recused could press Take the chair and read it."""
    # The sole board member decides alone, their own matters too (D177), so
    # reads them, as ``live_chair.action_is_withheld`` has it.
    alone = sole_board.applies(viewer)
    return lambda item: alone or not is_own_item(viewer, item)


def private_notes_withheld(meeting, viewer) -> bool:
    """The executive session notes are one text about every private item, so a
    member recused from any of them doesn't read or replace it: the items on the agenda
    now, those that were on it once the meeting began (withdrawn, tabled, taken off or
    sent elsewhere since) and public ones with an action added in executive session."""
    from governance import live_chair
    from governance.models import LiveMeeting

    reads = _reads_private(viewer)
    private = [i for i in meeting_items(meeting) if i.private]
    private += private_consents_listed(meeting)
    # One withdrawn during the meeting may have been spoken about before.
    began = LiveMeeting.objects.filter(meeting=meeting).values_list("started_at", flat=True).first()
    if began is not None:
        private += list(
            _items().filter(
                meeting=meeting,
                private=True,
                state=AgendaState.WITHDRAWN,
                state_changed_at__gte=began,
            )
        )
        frozen = _frozen_numbers(meeting)
        been_here = [*frozen, *live_chair.works(meeting)]
        # Private then, whatever the item is now: all of an executive session's.
        was_private = [
            pk
            for pk in been_here
            if meeting.kind == MeetingKind.EXECUTIVE or frozen.get(pk, "").startswith(PRIVATE_MARK)
        ]
        acted_on = [
            a.item_id for a in live_chair.meeting_actions(meeting) if a.private and a.item_id
        ]
        private += list(
            _items().filter(Q(private=True, pk__in=been_here) | Q(pk__in=[*was_private, *acted_on]))
        )
    return not all(reads(i) for i in private)


def minutes_draft(meeting, *, viewer=None) -> dict:
    """The board's draft minutes: the public part and, apart, the board-only
    executive session part. ``viewer``: who reads it on a page; a private
    item that is their own matter shows its title only (D65). Without one it
    is the whole record, for filing."""
    notes = MeetingMinutesNotes.objects.filter(meeting=meeting).first()
    reads = _reads_private(viewer) if viewer is not None else (lambda item: True)
    withheld = {"decision": None, "topic": "", "withheld": True}
    public, private = [], []
    for item in meeting_items(meeting):
        if item.private and not reads(item):
            private.append({"item": item, **withheld})
            continue
        row = {
            "item": item,
            "decision": _decision_summary(item, with_names=True, meeting=meeting)
            if item.needs_decision
            else None,
            "topic": TOPIC_LABELS.get(item.private_topic, ""),
        }
        (private if item.private else public).append(row)
    consents = []
    without = actions_without_meeting(meeting)
    for item in without:
        if item.private and not reads(item):
            private.append({"item": item, **withheld})
            continue
        row = {
            "item": item,
            "decision": _decision_summary(item, with_names=True),
            "topic": TOPIC_LABELS.get(item.private_topic, ""),
        }
        (private if item.private else consents).append(row)
    from governance import live_meeting

    day = live_meeting.board_day(meeting)
    attendance = live_meeting.attendance(meeting, on=day)
    offices = capacity.board_offices([a["person_id"] for a in attendance], day)
    return {
        "public": public,
        "private": private,
        "notes": notes,
        "private_notes_withheld": viewer is not None and private_notes_withheld(meeting, viewer),
        "without_meeting": consents,
        "unmarked": unmarked_before(meeting) if viewer is not None and without else None,
        # Guided meeting (D-LIVE): who was present and how, with the office
        # each held on the day of the meeting (D-MINUTES-OFFICES).
        "attendance": [{**a, "office": offices[a["person_id"]]} for a in attendance],
    }


def _board_named(meeting, items) -> list[dict]:
    """The board members of a published meeting, once each with the office
    held on the day of the meeting (D-MINUTES-OFFICES): the attendance of a
    meeting run live to its end and those the published votes
    name. ``absent``: marked so in every vote, and never checked in. Someone
    only ever recused is not called absent: nothing says they were. Empty for
    a committee's meeting, which is not the board's."""
    from governance import live_meeting
    from governance.models import LiveMinutes

    if meeting.kind == MeetingKind.COMMITTEE:
        return []
    if LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=False).exists():
        # The approved text says who was there, with the chair's corrections:
        # publishing the agenda again never lists the uncorrected attendance.
        return []
    day = live_meeting.board_day(meeting)
    here = {a["person_id"]: a["present"] for a in live_meeting.attendance(meeting, on=day)}
    live = live_meeting.live_of(meeting)
    if live is None or live.ended_at is None:
        # Started live, then run on paper: not checking in says nothing about
        # who was absent, so only the votes do.
        here = {pk: True for pk, present in here.items() if present}
    decisions = list(BoardDecision.objects.filter(item__in=items, meeting=meeting))
    for v in BoardVote.objects.unscoped("published minutes: board members named").filter(
        decision__in=decisions
    ):
        here[v.person_id] = here.get(v.person_id, False) or v.choice != VoteChoice.ABSENT
    for d in decisions:
        for pk in d.excluded:
            here.setdefault(pk, True)
    if not here:
        return []
    offices = capacity.board_offices(here, day)
    with system_access("published minutes: names of board members"):
        people = Person.objects.filter(pk__in=here).order_by("display_name", "pk")
        return [
            {"name": p.display_name, "office": offices[p.pk], "absent": not here[p.pk]}
            for p in people
        ]


def publication_content(meeting) -> dict:
    """What owners will see: public items in full with their votes, every
    public resolution, one generic line for any private business, and the
    outcomes of private items the board chose to publish (text only, apart
    from the items, no position or topic)."""
    # The one agenda's numbers (0.131 review BUG-007): the same as the live
    # screens, the packet and the live minutes.
    items = meeting_items(meeting)
    numbered_rows = [
        r for r in numbered(meeting, board=False, items=items) if r["item"] is not None
    ]
    notes = MeetingMinutesNotes.objects.filter(meeting=meeting).first()
    when = timezone.localtime(_held_at(meeting))
    rows, resolutions = [], []
    for row in numbered_rows:
        position, item = row["n"], row["item"]
        decision = (
            _decision_summary(item, with_names=True, meeting=meeting)
            if item.needs_decision
            else None
        )
        rows.append(
            {
                "position": position,
                "title": item.title,
                "description": item.description,
                "added_at_meeting": item.added_at_meeting,
                "brought_forward": item.brought_forward,
                "tags": item.tag_list,
                "decision": decision,
            }
        )
        if decision and decision["resolution"]:
            resolutions.append({**decision["resolution"], "tags": item.tag_list})
    # Actions taken without a meeting since the last meeting: public ones in
    # full; private ones only inside the one generic line.
    consents = actions_without_meeting(meeting)
    without = []
    for item in consents:
        if item.private:
            continue
        decision = _decision_summary(item, with_names=True)
        without.append({"title": item.title, "tags": item.tag_list, "decision": decision})
        if decision and decision["resolution"]:
            resolutions.append({**decision["resolution"], "tags": item.tag_list})
    outcomes = []
    for item in [*items, *consents]:
        if (
            item.private
            and item.publish_outcome
            and item.state
            in (
                AgendaState.ADOPTED,
                AgendaState.RECORDED,
            )
        ):
            outcomes.append({"text": item.public_outcome_text, "item_id": item.pk})
    return {
        "meeting": {
            "id": meeting.pk,
            "title": meeting.title,
            "kind": meeting.get_kind_display(),
            "date": when.date().isoformat(),
            "time": f"{when:%-I:%M %p}",
            "location": meeting.location,
        },
        "items": rows,
        "board": _board_named(meeting, [r["item"] for r in numbered_rows]),
        "without_meeting": without,
        # Always the same line (0.48.0): never a sign of whether any private
        # item existed.
        "executive_session": meeting.kind != MeetingKind.EXECUTIVE,
        "executive_line": EXECUTIVE_LINE,
        "outcomes": outcomes,
        "notes": notes.public_notes if notes else "",
        "resolutions": resolutions,
    }


def _held_at(meeting) -> datetime.datetime:
    from governance import live_meeting

    return live_meeting.held_at(meeting)


def _public_outcome_resolutions(meeting, content, actor, request) -> None:
    """Record each published private outcome as a public resolution now (the
    next public number, so the sequence has no gaps)."""
    from governance.services import record_resolution

    for outcome in content["outcomes"]:
        item = _items().get(pk=outcome.pop("item_id"))
        if item.resolution_id is None:
            result = (
                BoardDecisionResult.objects.filter(
                    decision__item=item, outcome=DecisionOutcome.ADOPTED
                )
                .select_related("decision__meeting")
                .order_by("-decided_at", "-pk")
                .first()
            )
            res = record_resolution(
                kind=ResolutionKind.RESOLUTION,
                title=PRIVATE_RESOLUTION_TITLE,
                text=item.public_outcome_text,
                adopted_on=(
                    adoption_day(result.decision, result.decided_at)
                    if result
                    else timezone.localdate(min(meeting.starts_at, timezone.now()))
                ),
                meeting=meeting,
                citation="Board decision in executive session",
                actor=actor,
                request=request,
            )
            _items().filter(pk=item.pk).update(resolution=res)
            item.resolution = res
        res = item.resolution
        outcome.update({"number": res.number, "title": res.title})
        content["resolutions"].append(
            {"number": res.number, "title": res.title, "text": res.text, "tags": []}
        )


def board_words(board: list[dict]) -> str:
    """ "Jane Smith, Treasurer; Casey Jones, Director (absent)"."""
    return "; ".join(
        f"{b['name']}, {b['office']}{' (absent)' if b['absent'] else ''}" for b in board
    )


def _not_voting_words(d: dict) -> str:
    """Members who were present without voting: they count for the quorum (#503 SIR-531)."""
    return f", {d['not_voting']} present without voting" if d.get("not_voting") else ""


def _render_pdf(content: dict, *, board_part: list | None = None) -> bytes:
    from community.models import CommunityProfile

    m = content["meeting"]
    p = [
        *pdf.letterhead(CommunityProfile.get().legal_name),
        ("heading", "Agenda and minutes" if board_part is None else "Executive session minutes"),
        ("heading", pdf.plain(m["title"])),
        ("normal", f"{pdf.plain(m['kind'])}, {m['date']} at {m['time']}"),
    ]
    if m["location"]:
        p.append(("normal", pdf.plain(f"Location: {m['location']}")))
    if board_part is not None:
        p += [("normal", ""), ("heading", "CONFIDENTIAL - BOARD ONLY")]
        for row in board_part:
            p += [("normal", ""), ("normal", f"**{pdf.plain(row['title'])}**")]
            if row.get("topic"):
                p.append(("small", pdf.plain(f"Topic: {row['topic']}")))
            if row.get("description"):
                p.append(("normal", pdf.plain(row["description"])))
            for line in row.get("lines", []):
                p.append(("normal", pdf.plain(line)))
        return pdf.render(p, title=f"Executive session minutes: {m['title']}")
    p += [("normal", ""), ("heading", "Agenda")]
    for row in content["items"]:
        mark = added_mark(row)
        p.append(("normal", f"{row['position']}. {pdf.plain(row['title'])}{mark}"))
    if content["executive_session"]:
        p.append(("normal", content["executive_line"]))
    p += [("normal", ""), ("heading", "Minutes")]
    if content.get("board"):
        p.append(("normal", pdf.plain(f"Board members: {board_words(content['board'])}.")))
    for row in content["items"]:
        p += [("normal", ""), ("normal", f"**{row['position']}. {pdf.plain(row['title'])}**")]
        if row["description"]:
            p.append(("normal", pdf.plain(row["description"])))
        d = row["decision"]
        if d:
            p.append(("normal", pdf.plain(f"Motion: {d['motion']}")))
            p.append(
                (
                    "normal",
                    f"{d['outcome']} ({d['how'].lower()}): {d['approvals']} for, "
                    f"{d['objections']} against, {d['abstentions'] + d['excluded']} abstaining"
                    f"{', ' + str(d['absent']) + ' absent' if d['absent'] else ''}"
                    f"{_not_voting_words(d)}.",
                )
            )
            for v in d["votes"]:
                p.append(("small", pdf.plain(f"    {v['name']}: {v['choice']}")))
            if d["resolution"]:
                p.append(("normal", f"Resolution {d['resolution']['number']}."))
    if content.get("without_meeting"):
        p += [("normal", ""), ("heading", "Actions taken without a meeting since the last meeting")]
        for row in content["without_meeting"]:
            d = row["decision"] or {}
            p.append(("normal", f"**{pdf.plain(row['title'])}**"))
            if d:
                p.append(("normal", pdf.plain(f"Motion: {d['motion']}")))
                p.append(
                    (
                        "normal",
                        f"{d['outcome']} by written consent: {d['approvals']} for, "
                        f"{d['objections']} against, "
                        f"{d['abstentions'] + d['excluded']} abstaining.",
                    )
                )
                for v in d["votes"]:
                    p.append(("small", pdf.plain(f"    {v['name']}: {v['choice']}")))
                if d["resolution"]:
                    p.append(("normal", f"Resolution {d['resolution']['number']}."))
    if content["executive_session"]:
        p += [("normal", ""), ("normal", content["executive_line"])]
    for o in content["outcomes"]:
        p.append(("normal", pdf.plain(f"Resolution {o['number']}: {o['text']}")))
    if content["notes"]:
        p += [("normal", ""), ("heading", "Notes"), ("normal", pdf.plain(content["notes"]))]
    if content["resolutions"]:
        p += [("normal", ""), ("heading", "Resolutions adopted")]
        for r in content["resolutions"]:
            p += [
                ("normal", f"**Resolution {r['number']}: {pdf.plain(r['title'])}**"),
                ("normal", pdf.plain(r["text"])),
            ]
    return pdf.render(p, title=f"Agenda and minutes: {m['title']}")


def _search_text(content: dict) -> str:
    parts = [content["meeting"]["title"], content["notes"]]
    for row in content["items"]:
        parts += [row["title"], row["description"]]
        if row["decision"]:
            parts.append(row["decision"]["motion"])
    for row in content.get("without_meeting", []):
        parts.append(row["title"])
        if row["decision"]:
            parts.append(row["decision"]["motion"])
    for r in content["resolutions"]:
        parts += [r["number"], r["title"], r["text"]]
    return "\n".join(x for x in parts if x)[:200000]


def _folder(name, visibility):
    from documents import services as documents
    from documents.models import Folder

    existing = Folder.objects.filter(parent__isnull=True, name=name).first()
    if existing is not None:
        if existing.visibility != visibility:
            raise AgendaError(f'The "{name}" folder has the wrong visibility.')
        return existing
    return documents.create_folder(name=name, visibility=visibility, actor=SYSTEM)


def _file_pdf(data, *, title, filename, folder, earlier, actor, request):
    from documents import services as documents
    from documents.models import Category
    from governance.services import REPUBLISHED

    upload = SimpleUploadedFile(filename, data, content_type="application/pdf")
    try:
        if earlier is not None:
            documents.add_version(
                earlier, file=upload, note=REPUBLISHED, actor=actor, request=request
            )
            earlier.refresh_from_db()
            return earlier
        return documents.create_document(
            title=title[:200],
            category=Category.MINUTES,
            visibility=folder.visibility,
            folder=folder,
            file=upload,
            actor=actor,
            request=request,
        )
    except documents.DocumentError as exc:
        raise AgendaError(str(exc)) from exc


def _approved_live_text(meeting) -> str | None:
    """The text of the live meeting's minutes the board approved and published, if any."""
    from governance.live_minutes import undraft
    from governance.models_live import LiveMinutes

    text = (
        LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=False)
        .values_list("text", flat=True)
        .first()
    )
    return None if text is None else undraft(text)


def _held_document(document):
    """``document`` as it stands now, held until the transaction ends: a correction uploaded
    in the same moment (``documents.services._store_version`` takes the same lock) is seen
    or waits (#615)."""
    from documents.models import Document

    return (
        Document.objects.unscoped("approved minutes: the current file")
        .select_for_update(of=("self",))
        .select_related("current_version")
        .get(pk=document.pk)
    )


def _approved_file_back(meeting, document, actor, request):
    """The document of the approved minutes. Before 0.179.2, publishing the agenda again
    put a file made from the agenda in their place: the approved file is filed again as the
    newest version (#590). A correction the board filed since is left as it is."""
    from documents.models import Visibility
    from governance.models import LiveMinutes, MinutesApproval
    from governance.services import REPUBLISHED

    # Minutes uploaded before the live ones were published hold the approval instead.
    # Only those owners may read: this files them for owners.
    kept = LiveMinutes.objects.filter(
        meeting=meeting, document__visibility=Visibility.OWNERS
    ).values_list("document_id", flat=True)
    approval = (
        MinutesApproval.objects.filter(meeting=meeting, document_id__in={document.pk, *kept})
        .select_related("version")
        .order_by("-pk")
        .first()
    )
    if approval is not None:
        document = _held_document(document)
    current = document.current_version
    if (
        approval is None
        or current is None
        or current.sha256 == approval.version.sha256
        or not MeetingPublication.objects.filter(meeting=meeting, version=current).exists()
        or current.note != REPUBLISHED
        or not current.original_filename.startswith("agenda-and-minutes-")
    ):
        return document
    from documents import services as documents

    if documents.disposed(approval.version):
        return document
    try:
        with approval.version.file.open("rb") as fh:
            data = fh.read()
    except FileNotFoundError:  # gone for good: the agenda can still be published
        return document
    except Exception as exc:  # the file store is away
        raise AgendaError(
            "The approved minutes' file can't be read right now. Try again in a few minutes."
        ) from exc
    return _file_pdf(
        data,
        title=document.title,
        filename=approval.version.original_filename,
        folder=None,
        earlier=document,
        actor=actor,
        request=request,
    )


def live_minutes_waiting(meeting) -> bool:
    """Minutes taken live and not yet published from their own step: the
    agenda's Publish to owners waits for them (SIR-505)."""
    from governance.models import LiveMinutes

    return LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=True).exists()


def publish(
    meeting,
    *,
    actor,
    request=None,
    minutes_pdf=None,
    private_pdf=None,
    minutes_text="",
    _from_live_minutes: bool = False,
) -> MeetingPublication:
    """Publish a held meeting's agenda and minutes to owners (board, one
    member, audited). Republishing adds a new version.

    0.90.0 (D195, one path): minutes the board approved from the live
    meeting are published here too, as their own approved text
    (``minutes_pdf``, ``minutes_text`` for the archive's search) and the
    board-only executive part (``private_pdf``), instead of the PDF made
    from the agenda; everything else (the archive entry, resolutions,
    noted items, the folders) is the same."""
    from documents.models import Visibility

    require(actor, "agenda.publish")
    if meeting.kind == MeetingKind.EXECUTIVE:
        raise AgendaError("An executive session is board only: nothing is published.")
    if meeting.status != MeetingStatus.HELD:
        raise AgendaError("Publish once the meeting is marked held.")
    # Minutes taken live are published only through their own step: the
    # board's majority, no open phone-vote dispute, no hold (CodeRabbit
    # sweep). Once published, a republish here adds a version as before.
    if not _from_live_minutes and live_minutes_waiting(meeting):
        raise AgendaError(
            "These minutes were taken live: publish them from the minutes page once a "
            "majority of the board approves them."
        )
    for item in meeting_items(meeting):
        if item.private and item.publish_outcome and not item.public_outcome_text.strip():
            raise AgendaError("A private outcome marked for publishing has no text.")
    with transaction.atomic():
        Meeting.objects.select_for_update().filter(pk=meeting.pk).exists()
        content = publication_content(meeting)
        if minutes_pdf is not None:
            # The approved text says who was there, with the chair's
            # corrections: never a second list beside it.
            content["board"] = []
        earlier = MeetingPublication.objects.filter(meeting=meeting).order_by("-number").first()
        # The board approved these minutes' own text: publishing the agenda again never
        # puts a file made from the agenda in its place (#565).
        approved = _approved_live_text(meeting) if earlier and not _from_live_minutes else None
        if approved is not None:
            content["board"], minutes_text = [], approved
        _public_outcome_resolutions(meeting, content, actor, request)
        when = timezone.localtime(_held_at(meeting))
        if approved is not None:
            document = _approved_file_back(meeting, earlier.document, actor, request)
        else:
            document = _file_pdf(
                minutes_pdf or _render_pdf(content),
                title=f"Agenda and minutes: {meeting.title} ({when:%b} {when.day}, {when.year})",
                filename=f"agenda-and-minutes-{when:%Y-%m-%d}.pdf",
                folder=_folder(OWNERS_FOLDER, Visibility.OWNERS),
                earlier=earlier.document if earlier else None,
                actor=actor,
                request=request,
            )
        private_doc = earlier.private_document if approved is not None else None
        draft = minutes_draft(meeting)
        notes = draft["notes"]
        if private_pdf is not None:
            private_doc = _file_pdf(
                private_pdf,
                title=(
                    f"Executive session minutes: {meeting.title} "
                    f"({when:%b} {when.day}, {when.year})"
                ),
                filename=f"executive-session-minutes-{when:%Y-%m-%d}.pdf",
                folder=_folder(BOARD_FOLDER, Visibility.BOARD),
                earlier=earlier.private_document
                if earlier and earlier.private_document_id
                else None,
                actor=actor,
                request=request,
            )
        elif (
            minutes_pdf is None
            and private_doc is None
            and (draft["private"] or (notes and notes.private_notes))
        ):
            board_rows = []
            for row in draft["private"]:
                lines = []
                d = row["decision"]
                if d:
                    lines.append(f"Motion: {d['motion']}")
                    lines.append(
                        f"{d['outcome']}: {d['approvals']} for, {d['objections']} against, "
                        f"{d['abstentions'] + d['excluded']} abstaining{_not_voting_words(d)}. "
                        f"{d['executive_number']}"
                    )
                    lines += [f"    {v['name']}: {v['choice']}" for v in d["votes"]]
                board_rows.append(
                    {
                        "title": row["item"].title,
                        "topic": row["topic"],
                        "description": row["item"].description,
                        "lines": lines,
                    }
                )
            if notes and notes.private_notes:
                board_rows.append({"title": "Notes", "description": notes.private_notes})
            private_doc = _file_pdf(
                _render_pdf(content, board_part=board_rows),
                title=(
                    f"Executive session minutes: {meeting.title} "
                    f"({when:%b} {when.day}, {when.year})"
                ),
                filename=f"executive-session-minutes-{when:%Y-%m-%d}.pdf",
                folder=_folder(BOARD_FOLDER, Visibility.BOARD),
                earlier=earlier.private_document
                if earlier and earlier.private_document_id
                else None,
                actor=actor,
                request=request,
            )
        # The file the archive's button gives, a correction filed since included.
        version = document.current_version
        publication = MeetingPublication.objects.create(
            meeting=meeting,
            number=(earlier.number + 1) if earlier else 1,
            content=content,
            search_text=(_search_text(content) + "\n" + minutes_text)[:200000],
            document=document,
            version=version,
            sha256=version.sha256,
            private_document=private_doc,
            published_by=actor,
        )
        from governance.minutes_withheld import withhold_from_recused

        withhold_from_recused(meeting, private_doc)
        for item in meeting_items(meeting):
            if not item.needs_decision and item.state in (AgendaState.PROPOSED, AgendaState.SENT):
                _set_state(item, AgendaState.NOTED, "Discussed at the meeting")
                _finish_topic(item)
        record_event(
            "agenda.published",
            actor=actor,
            request=request,
            target=meeting,
            metadata={
                "meeting_id": meeting.pk,
                "number": publication.number,
                "public_items": len(content["items"]),
                "resolutions": len(content["resolutions"]),
            },
        )
    return publication


def _finish_topic(item) -> None:
    pass


def latest_publication(meeting):
    return MeetingPublication.objects.filter(meeting=meeting).order_by("-number").first()


# --- The owners' meeting archive ------------------------------------------------------------------


def _latest_publications():
    latest = {}
    for pub in MeetingPublication.objects.select_related("meeting").order_by(
        "meeting_id", "-number"
    ):
        latest.setdefault(pub.meeting_id, pub)
    return sorted(latest.values(), key=lambda p: p.content["meeting"]["date"], reverse=True)


ARCHIVE_HITS = 50  # the board's own matches shown
ARCHIVE_SEARCHED = 500  # how many are looked at for them


def archive(user, *, q: str = "", year: str = "", tag: str = "") -> dict:
    """Published meetings (newest first) for everyone who may open the
    archive; owners search only published text. The board's search also
    covers the agenda's drafts and private items (board side)."""
    require(user, "meetings.archive")
    q = single_line(q)[:100]
    rows = []
    for pub in _latest_publications():
        c = pub.content
        if year and not c["meeting"]["date"].startswith(year):
            continue
        if tag and not any(tag in row["tags"] for row in c["items"]):
            continue
        if q and q.lower() not in pub.search_text.lower():
            continue
        rows.append(pub)
    years = sorted({p.content["meeting"]["date"][:4] for p in _latest_publications()}, reverse=True)
    board_hits = []
    if q and can(user, "agenda.view"):
        found = (
            AgendaItem.objects.for_user(user)
            .filter(
                Q(title__icontains=q)
                | Q(description__icontains=q)
                | Q(motion_text__icontains=q)
                | Q(public_outcome_text__icontains=q)
            )
            .order_by("-created_at", "-pk")
        )
        # Nor do words found only inside one of their own matter say that it has them; such
        # ones take no place on the list from what they may read (#622).
        for start in range(0, ARCHIVE_SEARCHED, ARCHIVE_HITS):
            rows_here = mark_withheld(user, found[start : start + ARCHIVE_HITS])
            board_hits += [
                i for i in rows_here if not i.withheld_here or q.lower() in i.title.lower()
            ]
            if len(rows_here) < ARCHIVE_HITS or len(board_hits) >= ARCHIVE_HITS:
                break
        board_hits = board_hits[:ARCHIVE_HITS]
    return {"publications": rows, "years": years, "tags": TOPIC_TAGS, "board_hits": board_hits}


def resolutions_index(*, year: str = "", tag: str = "") -> list[dict]:
    out = []
    for pub in _latest_publications():
        c = pub.content
        for r in c["resolutions"]:
            if year and not c["meeting"]["date"].startswith(year):
                continue
            if tag and tag not in r.get("tags", []):
                continue
            out.append({**r, "date": c["meeting"]["date"], "meeting_id": pub.meeting_id})
    return sorted(out, key=lambda r: r["number"], reverse=True)


def archive_meeting(user, meeting_id):
    require(user, "meetings.archive")
    meeting = Meeting.objects.for_user(user).filter(pk=meeting_id).first()
    if meeting is None:
        return None
    return latest_publication(meeting)


# --- Owners ask for a topic --------------------------------------------------------------------


def topic_lots(user) -> list:
    """Homes this person may ask for a topic for: owners on the deed and
    household members."""
    from community.models import Lot

    roles = roles_for(user)
    ids = set(roles.owned_lot_ids) | set(roles.authorized_lot_ids)
    if not ids:
        return []
    return list(Lot.objects.for_user(user).filter(pk__in=ids).order_by("street_address"))


def request_topic(
    *,
    lot,
    title: str,
    description: str = "",
    wants_to_speak: bool = False,
    about_own_home: bool = False,
    file=None,
    actor,
    request=None,
) -> TopicRequest:
    require(actor, "agenda.request_topic")
    from community.services import _refuse_read_only

    _refuse_read_only(actor)
    if lot is None or lot.pk not in {x.pk for x in topic_lots(actor)}:
        raise AgendaError("Choose your home.")
    title = single_line(title)[:200]
    if not title:
        raise AgendaError("Give your topic a short title.")
    if file is not None:
        from documents.validation import convert_ahead

        convert_ahead(file)  # before the home is locked
    with transaction.atomic():
        from community.models import Lot

        with system_access("lock home"):
            Lot.objects.select_for_update().filter(pk=lot.pk).exists()
        # The whole household's, but never a former owner's, which a buyer can't see.
        open_count = sum(
            lot.pk in {x.pk for x in topic_lots(r.requested_by)}
            for r in TopicRequest.objects.unscoped("rate limit")
            .filter(lot=lot, state__in=TOPIC_OPEN_STATES)
            .select_related("requested_by")
        )
        if open_count >= MAX_OPEN_TOPIC_REQUESTS:
            raise AgendaError(
                f"Your home already has {MAX_OPEN_TOPIC_REQUESTS} topic requests waiting for the "
                "board. Please wait for an answer before asking for another."
            )
        req = TopicRequest.objects.create(
            lot=lot,
            requested_by=actor,
            title=title,
            description=(description or "").strip()[:5000],
            wants_to_speak=bool(wants_to_speak),
            about_own_home=bool(about_own_home),
        )
        item = AgendaItem.objects.create(
            kind="other",
            title=title,
            description=req.description,
            source_key="topic_request",
            source_id=req.pk,
            needs_decision=False,
            private=bool(about_own_home),
            private_topic="personnel" if about_own_home else "",
            private_locked=bool(about_own_home),
            subject_lot=lot if about_own_home else None,
            position=_next_position(None),
        )
        TopicRequest.objects.unscoped("link item").filter(pk=req.pk).update(agenda_item=item)
        req.agenda_item = item
        if file is not None:
            from documents import attachments
            from documents.services import DocumentError

            try:
                attachments.attach(req, file, actor=actor, request=request)
            except DocumentError as exc:
                raise AgendaError(str(exc)) from exc
        record_event(
            "agenda.topic_requested",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "private": req.about_own_home},
        )
    return req


def _quoted(title) -> str:
    title = single_line(title or "")
    if len(title) > 80:
        title = title[:79].rstrip() + "\u2026"
    return f"\u201c{title}\u201d"


def _notify_requester(req, *, subject, happened, todo) -> None:
    """The owner who asked for a topic: what the board did with it, what to
    do, and the link to My requests (their own topic only)."""
    from comms.notify import send_now
    from core.site_name import short_name

    body = (
        f"{happened}\n\nWhat to do: {todo}\n\nYour topic requests:\n"
        f"{_link('my_topic_requests')}\n\n-- \n{settings.SITE_NAME}"
    )
    send_now(
        [req.requested_by.email],
        subject=f"[{short_name()}] {subject}"[:200],
        body=body,
        about=("agenda_topic", req.pk),
    )


def _tell_requester_accepted(req, meeting) -> None:
    when = timezone.localtime(meeting.starts_at)
    day = f"{when:%B} {when.day}, {when.year}"
    _notify_requester(
        req,
        subject=f"Your topic {_quoted(req.title)} is on the {day} board meeting agenda",
        happened=(
            f"The board put your topic {_quoted(req.title)} on the agenda of the board meeting "
            f"on {day} at {when:%-I:%M %p}."
        ),
        todo="Nothing to do.",
    )


def _lock_topic(req) -> None:
    """Inside the transaction: the item's lock, always taken before the request changes,
    then the request as it is now, so two answers at once never both count."""
    now = _locked(req.agenda_item)
    req.refresh_from_db()
    if req.state not in TOPIC_OPEN_STATES:
        raise AgendaError("This request has already been answered.")
    _refuse_open_live_vote(now)


def accept_topic(
    req, *, meeting, private: bool = False, private_topic: str = "", actor, request=None
):
    """The board puts an owner's topic on a meeting's agenda (public unless
    the owner or the board makes it private); the owner is told the date."""
    require(actor, "agenda.send")
    if req.state not in TOPIC_OPEN_STATES:
        raise AgendaError("This request has already been answered.")
    conflicts.refuse(actor, req, area="agenda", action="accept", request=request, error=AgendaError)
    if meeting is None or meeting.kind not in (MeetingKind.BOARD, MeetingKind.EXECUTIVE):
        raise AgendaError("Choose a scheduled board meeting.")
    _check_meeting_open(meeting)
    with transaction.atomic():
        # Checked before anything is saved or the owner is emailed, on the rows as they are
        # under the lock: never both on a meeting and out for written consent.
        _lock_sendable(req.agenda_item)
        _lock_topic(req)
        item = _items().get(pk=req.agenda_item_id)
        private, topic, _reason = _clean_private(
            private or item.private, private_topic or item.private_topic or "personnel", ""
        )
        refuse_public_on_executive(private, meeting)
        refuse_closed_meeting(item.kind, meeting)
        refuse_blanks(item.motion_text)  # the meeting's packet prints the motion
        _items().filter(pk=item.pk).update(
            meeting=meeting,
            position=_next_position(meeting),
            private=private,
            private_topic=topic,
            tags="" if private else item.tags,
        )
        if item.state != AgendaState.PROPOSED:
            # A written consent failed or lapsed: the meeting may decide it now.
            state = AgendaState.SENT if item.needs_decision else AgendaState.PROPOSED
            when = _day(timezone.localdate(meeting.starts_at))
            _set_state(item, state, f"On the agenda of the meeting of {when}")
        TopicRequest.objects.unscoped("accept").filter(pk=req.pk).update(
            state=TopicRequestState.ACCEPTED, decided_by=actor, decided_at=timezone.now()
        )
        record_event(
            "agenda.topic_decided",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "decision": "accepted"},
        )
        _tell_requester_accepted(req, meeting)
    req.refresh_from_db()
    return req


def decline_topic(req, *, reason: str, actor, request=None):
    require(actor, "agenda.send")
    if req.state not in TOPIC_OPEN_STATES:
        raise AgendaError("This request has already been answered.")
    conflicts.refuse(
        actor, req, area="agenda", action="decline", request=request, error=AgendaError
    )
    reason = (reason or "").strip()[:500]
    if not reason:
        raise AgendaError("Tell the owner why the board declines it.")
    with transaction.atomic():
        _lock_topic(req)
        TopicRequest.objects.unscoped("decline").filter(pk=req.pk).update(
            state=TopicRequestState.DECLINED,
            decline_reason=reason,
            decided_by=actor,
            decided_at=timezone.now(),
        )
        _end_consent(req.agenda_item, actor)
        _set_state(req.agenda_item, AgendaState.WITHDRAWN, "Owner's topic declined")
        record_event(
            "agenda.topic_decided",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "decision": "declined"},
        )
        _notify_requester(
            req,
            subject=f"The board declined your topic {_quoted(req.title)}",
            happened=(
                f"The board decided not to put your topic {_quoted(req.title)} on a meeting "
                f"agenda.\n\nThe board's reason: {reason}"
            ),
            todo="Nothing to do.",
        )
    req.refresh_from_db()
    return req


def withdraw_topic(req, *, actor, request=None):
    """The person who asked withdraws a request still waiting."""
    if req.requested_by_id != getattr(actor, "pk", None):
        raise AgendaError("Only the person who asked can withdraw it.")
    if req.state not in TOPIC_OPEN_STATES:
        raise AgendaError("The board has already answered this request.")
    with transaction.atomic():
        _lock_topic(req)
        TopicRequest.objects.unscoped("withdraw").filter(pk=req.pk).update(
            state=TopicRequestState.WITHDRAWN
        )
        _end_consent(req.agenda_item, actor)
        _set_state(req.agenda_item, AgendaState.WITHDRAWN, "Withdrawn by the owner")
        record_event(
            "agenda.topic_decided",
            actor=actor,
            request=request,
            target=req,
            metadata={"request_id": req.pk, "decision": "withdrawn"},
        )
    return req


def my_topic_requests(user):
    """This person's homes' topic requests (owners and household members
    see their account's), never anyone else's."""
    if not can(user, "agenda.request_topic"):
        return TopicRequest.objects.for_user(user).none()
    roles = roles_for(user)
    # for_user, then the owner rule again: a board member reads only their own
    # homes' requests here, not every home's (the board's view is the agenda).
    qs = TopicRequest.scope_for_owner(TopicRequest.objects.for_user(user), roles)
    return qs.select_related("agenda_item__meeting").order_by("-created_at")


def topic_request_for_item(item):
    return (
        TopicRequest.objects.unscoped("topic of item")
        .filter(agenda_item=item)
        .select_related("lot", "requested_by")
        .first()
    )


def packet_agenda_lines(meeting, *, board: bool, private: bool | None = None) -> list[str]:
    """The structured agenda in a meeting packet: the board packet lists
    every item (private ones marked); the owner packet the public items and
    one generic line. ``private=False``: the board packet's copy for people
    who may not see the executive session (the auditor, 0.85.0 review):
    no private item, the generic line instead."""
    if private is None:
        private = board
    lines = []
    # One agenda (R1): the numbers of every other screen; private items at
    # the end as E1, E2.
    for row in numbered(meeting, board=private):
        mark = " [Private: executive session]" if row["private"] else ""
        lines.append(f"{row['n']}. {row['title']}{mark}")
    if not private and meeting.kind != MeetingKind.EXECUTIVE:
        lines.append(EXECUTIVE_LINE)  # always, private business or not (0.48.0)
    return lines


# --- Several decisions under one confirmation (core/batch_decisions.py) ------------------------


def _batch_consent(target_id, choice, note, actor, request) -> None:
    decision = (
        BoardDecision.objects.filter(pk=target_id, path=DecisionPath.CONSENT)
        .select_related("item")
        .first()
    )
    if decision is None:
        raise AgendaError("This written consent no longer exists.")
    sign(
        decision,
        approve=choice == "approve",
        fresh=SIGNING_CHECK(request) if request is not None else False,
        note=note,
        actor=actor,
        request=request,
    )


def _register_batch() -> None:
    from core import batch_decisions

    batch_decisions.register("board_consent", _batch_consent, label="Written consents")


_register_batch()

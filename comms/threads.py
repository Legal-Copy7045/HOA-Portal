"""Message threads on requests, ARC requests, violations and work orders.

The subject object is always fetched through its own scoped manager first
(``subject_for``), so a thread is only reachable by someone who may see the
subject. On top of that:

* owner-side people (applicant, lot owners, requester) read and post public
  messages only, and only if they may act (not view-only or former owners);
* staff with the subject's view permission also read internal messages, and
  post with its manage permission;
* an ARC reviewer who is recused is treated as owner side (no deliberations);
* emails never carry the message (CLAUDE.md: no personal data in mail beyond
  what is needed): they name the item, what happened, its status, what to do
  and the link (0.60.0, docs/emails.md).
* one board voice (0.70.0): a message written with the board's or staff's
  powers (``as_board``) reaches the owner side, on the page and in email, as
  "The board" or the management company's name (``comms.inbox.board_name``);
  the writer's name is kept with it and shown on the board side only
  ("Sent as the board · written by ...");
* replies by email (0.70.0): every thread email carries a reply address of
  its own, ``board+<code>@`` (``comms.inbox.reply_address``), for that person
  and that thread, and is sent inside ``mail_about(thread_about(kind), pk)``;
  a reply that passes the inbox's checks lands here through
  ``post_from_email`` and is marked "sent by email".
"""

from __future__ import annotations

from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.http import Http404
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import ThreadMessage
from core import policy
from core.scoping import system_access
from core.site_name import short_name

MAX_BODY = 5000


class ThreadError(ValueError):
    pass


@dataclass(frozen=True)
class Access:
    read: bool = False
    read_internal: bool = False
    post: bool = False
    post_internal: bool = False


def _model(kind: str):
    if kind == "request":
        from operations.models import OwnerRequest

        return OwnerRequest
    if kind == "arc":
        from arc.models import ArcRequest

        return ArcRequest
    if kind == "violation":
        from compliance.models import Violation

        return Violation
    if kind == "work_order":
        from operations.models import WorkOrder

        return WorkOrder
    if kind == "committee_topic":
        from governance.models import CommitteeTopic

        return CommitteeTopic
    if kind == "committee_mail":
        from governance.models import CommitteeConversation

        return CommitteeConversation
    raise Http404


# ``committee_mail`` (0.72.0): one person's conversation with a committee;
# replies to the committee's emails land here, never on the board's threads
# (comms.social).
KINDS = ("request", "arc", "violation", "work_order", "committee_topic", "committee_mail")
LABELS = {
    "request": "request",
    "arc": "architectural request",
    "violation": "notice",
    "work_order": "work order",
    "committee_topic": "committee discussion",
    "committee_mail": "conversation with a committee",
}
DETAIL_URLS = {
    "request": "request_detail",
    "arc": "arc_detail",
    "violation": "violation_detail",
    "work_order": "work_order_detail",
    "committee_topic": "committee_topic_detail",
    "committee_mail": "committee_conversation",
}
# Thread kinds that belong to a committee (no internal notes, never the
# board's voice).
COMMITTEE_KINDS = frozenset({"committee_topic", "committee_mail"})
STAFF = {
    # kind: (view internal, post as staff)
    "request": ("request.manage", "request.manage"),
    "arc": ("arc.view_all", "arc.intake"),
    "violation": ("violation.view_all", "violation.manage"),
    "work_order": ("workorder.manage", "workorder.manage"),
}


def subject_for(kind: str, pk: int, user):
    """The subject, fetched through its own scoping (404 if out of scope)."""
    model = _model(kind)
    if kind == "committee_topic":
        from governance.services import can_view_committee

        topic = model.objects.select_related("committee").filter(pk=pk).first()
        if topic is None or not can_view_committee(user, topic.committee):
            raise Http404
        return topic
    if kind == "committee_mail":
        from comms import social

        return social.conversation_for_user(pk, user)
    if kind == "work_order":
        if not policy.can(user, "workorder.manage"):
            raise Http404
        qs = model.objects.all()
    else:
        qs = model.objects.for_user(user)
    obj = qs.filter(pk=pk).first()
    if obj is None:
        raise Http404
    return obj


def _owner_side_may_post(kind: str, obj, user) -> bool:
    """Owner side posts only while they may still act on the lot: never
    view-only contacts, and never former owners (read-only history)."""
    roles = policy.roles_for(user)
    if kind == "request":
        if not policy.can(user, "request.submit"):
            return False
        # D184: its raiser; others only when the raiser shared it with the
        # household (scoping already hides a private one from them). Owners
        # and household members of that lot; never a view-only contact of
        # it, even one who owns another home (streamlining).
        if obj.requested_by_id != user.pk and not obj.shared_with_household:
            return False
        if obj.lot_id in roles.owned_lot_ids | roles.authorized_lot_ids:
            return True
        return obj.requested_by_id == user.pk and obj.lot_id in roles.tenant_lot_ids
    if kind == "arc":
        return (
            obj.applicant_id == roles.person_id
            and obj.lot_id in roles.owned_lot_ids
            and policy.can(user, "arc.submit")
        )
    if kind == "violation":
        return obj.lot_id in roles.owned_lot_ids and obj.noticed_at is not None
    return False


OWN_MATTER_KINDS = ("request", "arc", "violation")


def _recused(kind: str, obj, user) -> bool:
    """A recused ARC reviewer, and since D65 anyone on their own matter (a
    request, ARC request or notice about their own home, or one they
    raised), reads and posts on the owner side only: no internal notes."""
    if kind not in OWN_MATTER_KINDS:
        return False
    from core import conflicts

    return conflicts.own_matter(user, obj)


def access(kind: str, obj, user) -> Access:
    """What ``user`` may do on the thread of ``obj`` (already scoped)."""
    if kind == "committee_topic":
        from governance.services import can_view_committee, can_work_in_committee

        committee = obj.committee
        read = can_view_committee(user, committee)
        return Access(
            read=read, post=read and not obj.closed and can_work_in_committee(user, committee)
        )
    if kind == "committee_mail":
        from comms import social

        read, post = social.conversation_access(obj, user)
        return Access(read=read, post=post)
    view_perm, post_perm = STAFF[kind]
    if policy.can(user, view_perm) and not _recused(kind, obj, user):
        staff_post = policy.can(user, post_perm) or (
            kind == "arc" and policy.can(user, "arc.decide")
        )
        return Access(True, True, staff_post, staff_post)
    # 0.73.0 (D-MULTI-REPLY): someone the board added to the conversation
    # posts on it (public messages only) while they stay on it.
    from comms import thread_people

    # Review F7: never on a closed item.
    return Access(
        read=True,
        post=_owner_side_may_post(kind, obj, user)
        or (
            thread_people.is_participant(kind, obj.pk, user) and not thread_people.item_closed(obj)
        ),
    )


def messages_for(kind: str, obj, user):
    acc = access(kind, obj, user)
    with system_access("thread messages"):
        qs = ThreadMessage.objects.filter(subject_kind=kind, subject_id=obj.pk).select_related(
            "author", "added_by", "inbound_email", "outside_code__person"
        )
        if not acc.read_internal:
            # Discarded as spam or phishing (0.73.0): the board side only.
            qs = qs.filter(internal=False, discarded__isnull=True)
        rows = list(qs)
    if acc.read_internal or kind != "violation":
        return rows
    return [m for m in rows if in_owners_era(obj.lot_id, m.created_at, user)]


def in_owners_era(lot_id, at, user) -> bool:
    """A buyer reads a notice that carried over from the seller, but not the
    seller's earlier messages on it (CodeRabbit sweep; security review
    2026-11 A4): only what came once their ownership began, the sale day
    split at the moment the transfer was recorded (EXP-002), and never what an
    earlier owner still on record wrote or got before the sale was recorded.
    A former owner: ``community.services.former_period_at``."""
    from community.services import former_period_at, home_deeds
    from core.scoping import on_record_then

    roles = policy.roles_for(user)
    since = roles.lot_since.get(lot_id)
    if since is None:
        if not any(lot == lot_id for lot, _start, _end in roles.former_periods):
            return True  # not an owner-side reader of this home (handled by access)
        # A seller who can still open a carried notice reads only what came in
        # their own time, never the buyer's messages after the sale (SIR-001).
        return former_period_at(roles, lot_id, at) is not None
    theirs = on_record_then(roles, lot_id, at)
    if theirs is not None:
        return theirs  # the home's sale was changed since
    day = timezone.localdate(at)
    moment = {(lot, on): when for lot, on, when in roles.era_moments}.get((lot_id, since))
    if day < since or (day == since and moment is not None and at < moment):
        return False
    return not home_deeds(lot_id).another_owners(roles.filer_person_id, at)


def post(kind: str, obj, *, body: str, internal: bool = False, actor, request=None):
    """Post a message. ``obj`` must come from ``subject_for`` (scoped)."""
    acc = access(kind, obj, actor)
    if internal and not acc.post_internal:
        raise ThreadError("Only the board, manager or reviewers can post internal notes.")
    if not acc.post:
        raise ThreadError("You can read this thread but not post to it.")
    body = (body or "").strip()
    if not body:
        raise ThreadError("Write a message first.")
    if len(body) > MAX_BODY:
        raise ThreadError(f"Please keep messages under {MAX_BODY:,} characters.")
    if kind in COMMITTEE_KINDS and internal:
        raise ThreadError("Committee discussions have no internal notes.")
    staff = acc.post_internal
    with transaction.atomic(), system_access("post thread message"):
        message = ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            author=actor,
            body=body,
            internal=internal,
            as_board=staff and kind not in COMMITTEE_KINDS,
        )
        record_event(
            "thread.message_posted",
            actor=actor,
            request=request,
            target=obj,
            metadata={"kind": kind, "object_id": obj.pk, "internal": internal},
        )
    _after_post(kind, obj, message, actor=actor, staff=staff)
    return message


def _after_post(kind: str, obj, message, *, actor, staff: bool) -> None:
    """What follows a new message: the request's response clock, and the
    emails (never the text; internal notes notify nobody outside the staff
    page)."""
    internal = message.internal
    if kind == "request" and staff and not internal:
        from operations.services import mark_request_responded, start_on_staff_reply

        mark_request_responded(obj)
        # Owner 2026-12-08: a public staff reply moves it to In progress.
        start_on_staff_reply(obj, actor)
    if kind == "committee_topic":
        _notify_committee(obj, exclude=actor)
    elif kind == "committee_mail":
        from comms import social

        social.after_conversation_post(obj, message, actor=actor)
    elif internal:
        pass  # internal notes notify nobody outside the staff page
    elif staff:
        notify_owner_side(kind, obj, exclude=actor, event="board_reply", message=message)
        if kind == "request":
            from comms import sms_helper

            sms_helper.board_replied(obj, message)
    else:
        notify_staff(kind, obj, exclude=actor)
    if not internal:
        # 0.73.0 (D-MULTI-REPLY): the people the board added to the thread.
        from comms import thread_people

        thread_people.after_message(kind, obj, message)


def post_from_email(
    kind: str,
    obj,
    *,
    author,
    body: str,
    inbound_email,
    added_by=None,
    internal: bool = False,
    request=None,
):
    """Put an emailed reply on the thread (0.70.0), as ``author`` (the login
    of the person the email is from), marked "sent by email". The caller
    (``comms.inbox.add_to_thread``) has already decided that the email may
    land here: the three-part match, or "Confirm and add to the thread" by
    ``added_by``; this checks again that ``author`` may post. A board member's
    own emailed reply is written with their powers on that thread, like a
    reply typed on the page. An email never does more than add words."""
    if kind not in KINDS:
        raise ThreadError("Not a thread.")
    acc = access(kind, obj, author)
    if not acc.post:
        raise ThreadError("The sender cannot post on this thread.")
    if internal and not acc.post_internal:
        raise ThreadError("Only the board, manager or reviewers can post internal notes.")
    body = (body or "").strip() or "(attachments only)"
    if len(body) > MAX_BODY:
        body = body[: MAX_BODY - 1].rstrip() + "\u2026"
    staff = acc.post_internal
    with transaction.atomic(), system_access("post emailed thread message"):
        message = ThreadMessage.objects.create(
            subject_kind=kind,
            subject_id=obj.pk,
            author=author,
            body=body,
            internal=internal,
            as_board=staff and kind not in COMMITTEE_KINDS,
            inbound_email=inbound_email,
            added_by=added_by,
        )
        record_event(
            "thread.message_posted",
            actor=added_by or author,
            request=request,
            target=obj,
            metadata={
                "kind": kind,
                "object_id": obj.pk,
                "internal": internal,
                "via_email": True,
                "added_from_inbox": added_by is not None,
            },
        )
    _after_post(kind, obj, message, actor=author, staff=staff)
    return message


# --- Who wrote it, as each reader may see it (0.70.0) -----------------------------------------


def is_board_message(message) -> bool:
    """Written with the board's or staff's powers. Messages without the flag
    (before 0.70.0, or written by the inbox's receiving code): decided from
    how they were written, and the writer's roles when they wrote it."""
    if message.as_board is not None:
        return bool(message.as_board)
    if message.subject_kind in COMMITTEE_KINDS:
        return False
    if message.inbound_email_id:
        # Written by the inbox (comms.inbox_receive): a reply lands as an
        # internal note exactly when its writer has staff powers on that
        # thread, and mail a staff member adds for someone who cannot post is
        # an internal note under their own name.
        return bool(message.internal)
    # The writer's roles on the day it was written, not today's (Aikido #56):
    # a member who later left the board keeps the board's voice on what they
    # wrote with its powers. Role history is kept, so no data step is needed.
    if message.author is None:
        return False
    on = timezone.localdate(message.created_at)
    groups = policy._compute_roles(message.author, on).groups
    return bool(groups & {policy.BOARD, policy.MANAGER, policy.ARC_REVIEWER})


def _display_name(user) -> str:
    from core.people import display_name

    return display_name(user)


def board_voice(*, capitalized: bool = True) -> str:
    """ "The board" or the management company's name (one voice, in the portal
    and in email); "the board" inside a sentence."""
    from comms.inbox import board_name

    name = board_name()
    if not capitalized and name == "The board":
        return "the board"
    return name


def byline(message, viewer, acc: Access, rows=None) -> dict:
    """How ``message`` is labeled for ``viewer`` on the thread: ``who`` (the
    name line), ``tag`` (board side: "Sent as the board · written by ..."),
    ``by_email`` ("sent by email", everyone), ``email_mark`` and ``sender``
    (board side: "Email checked" / "Email not checked" and the address),
    ``added`` (board side: "Sender not confirmed by the mail server · added
    by ..." or "Added from the Inbox by ..."), ``address_added`` (board side:
    "Address added by ... on ..." for 30 days after the sender's address was
    saved from the Inbox, D-INBOX-ADDRESS) and ``after_closed``. The owner
    side never sees a board member's name (spec, 0.70.0)."""
    board_side = acc.read_internal and message.subject_kind not in COMMITTEE_KINDS
    mine = viewer is not None and message.author_id == getattr(viewer, "pk", None)
    if message.subject_kind == "committee_mail":
        from comms import social

        return social.conversation_byline(message, viewer, mine=mine)
    board_msg = is_board_message(message)
    out = {
        "who": "",
        "tag": "",
        "by_email": False,
        "email_mark": "",
        "sender": "",
        "added": "",
        "address_added": "",
        "after_closed": False,
        # Shown as the one board voice on the owner side (grouping, review F4).
        "voice": False,
        "outside": False,
        # A generic label that hides who wrote it (Anonymous mode's "Another
        # Homeowner", an unnamed outside writer, a former owner): such a
        # line never groups, so grouping cannot tell who wrote what.
        "anonymous": False,
    }
    if message.outside_code_id:
        # A reply from an outside address (0.73.0, D-MULTI-REPLY): the board
        # side sees the address; everyone else the name the board gave it.
        from comms import thread_people

        out["outside"] = True
        out["who"] = (
            thread_people.board_side_outside_label(message.outside_code)
            if board_side
            else thread_people.writer_label(message, viewer=viewer, rows=rows)
        )
    elif board_side:
        out["who"] = "You" if mine else _display_name(message.author)
        if board_msg:
            out["tag"] = f"Sent as {board_voice(capitalized=False)} \u00b7 written by " + (
                "you" if mine else _display_name(message.author)
            )
    elif board_msg:
        out["who"] = board_voice()
        out["voice"] = True
    elif mine:
        out["who"] = "You"
    else:
        out["who"] = _owner_side_label(message, viewer, rows)
    if not board_side and not out["voice"]:
        from comms import thread_anonymity, thread_people

        out["anonymous"] = out["who"] in (
            thread_anonymity.ANON_LABEL,
            thread_people.OUTSIDE_LABEL,
            thread_people.FORMER_LABEL,
        )
    email = message.inbound_email if message.inbound_email_id else None
    if email is not None:
        out["by_email"] = True
        out["after_closed"] = bool(email.after_closed)
        if board_side:
            from comms.models import InboxAuth

            checked = email.auth == InboxAuth.CHECKED
            out["email_mark"] = "Email checked" if checked else "Email not checked"
            out["sender"] = email.sender_address
            if message.added_by_id:
                adder = (
                    "you"
                    if viewer and message.added_by_id == viewer.pk
                    else (_display_name(message.added_by))
                )
                out["added"] = (
                    f"Added from the Inbox by {adder}"
                    if checked
                    else f"Sender not confirmed by the mail server \u00b7 added by {adder}"
                )
            from comms.inbox_ui import address_added_note

            out["address_added"] = address_added_note(email, message.created_at)
    return out


# Consecutive messages from the same writer within this many minutes share one
# name-and-time line (chat bubbles, 0.73.0).
GROUP_MINUTES = 5


def _writer_key(message):
    """Who wrote ``message``, for grouping: the outside code for a reply
    from an outside address (no login), else the login."""
    if message.outside_code_id:
        return ("code", message.outside_code_id)
    return ("user", message.author_id)


def group_bylines(entries: list) -> None:
    """Mark each ``(message, byline)`` whose name-and-time line can be left
    out: the same writer, shown under the same name, as the message just
    before, within ``GROUP_MINUTES``, and neither one by email nor an internal
    note (those always keep their markers). Sets ``byline["grouped"]``.

    A line under a generic label that hides the writer (``anonymous``:
    Anonymous mode's "Another Homeowner", an unnamed outside writer, a former
    owner) never groups and never lets the next one group under it: grouping
    two such lines would tell the reader they share a writer, and keeping
    them apart only when the writers differ would tell the reverse
    (0.73.0 integration, D-MULTI-REPLY with review F4)."""
    prev = None
    for message, by in entries:
        by["grouped"] = bool(
            prev is not None
            and not (by.get("anonymous") or prev[1].get("anonymous"))
            # A discarded message (board side) keeps its own line and note.
            and not (by.get("discarded") or prev[1].get("discarded"))
            # The same writer; on the owner side any two board replies, so the
            # grouping never tells an owner whether one member wrote both
            # (owner 2026-12-04, review F4).
            and (
                _writer_key(prev[0]) == _writer_key(message)
                or (by.get("voice") and prev[1].get("voice"))
            )
            and prev[1].get("who") == by.get("who")
            and not (message.internal or prev[0].internal)
            and not (by.get("by_email") or prev[1].get("by_email"))
            and by.get("tag") == prev[1].get("tag")
            and not by.get("after_closed")
            and (message.created_at - prev[0].created_at).total_seconds() <= GROUP_MINUTES * 60
        )
        prev = (message, by)


def _owner_side_label(message, viewer, rows=None) -> str:
    """An owner-side writer as another owner-side reader sees them (owner
    2026-12-04, D-MULTI-REPLY): by name, so a thread with several homeowners
    shows who said what; "Another Homeowner" while the thread's Anonymous
    mode hides them (``comms.thread_anonymity``). Never an address."""
    from comms import thread_people

    return thread_people.writer_label(message, viewer=viewer, rows=rows)


# --- Notifications (never the message text) --------------------------------------------------


def _link(kind: str, obj) -> str:
    return settings.PORTAL_BASE_URL + reverse(DETAIL_URLS[kind], args=[obj.pk])


# What each email says happened, by side (0.60.0: every email names the item,
# what happened, its status, what to do and the link; never a message's text).
# event: (subject words, what happened, what to do). {name} is the item.
OWNER_EVENTS = {
    "message": (
        "new message",
        "There is a new message for you on {name}.",
        "Read it on the page and reply there if you need to.",
    ),
    # A board or staff reply (0.70.0): one voice, "The board" or the
    # management company's name ({board}); a button to the reply itself.
    "board_reply": (
        "{board} has replied",
        "{board} has replied to {name}.",
        "Open the reply below and answer it on the page. You can also reply to this email: "
        "your reply is added to the {label}.",
    ),
    "resolved": (
        "marked resolved",
        "{board} marked {name} resolved.",
        "Nothing to do. Read the conversation on the request's page; if it isn't "
        "fully sorted out, you can reopen it there.",
    ),
    "permit_returned": (
        "township permit returned",
        "The architectural committee looked at the township permit you sent for {name}, and it "
        "does not match your approved plans.",
        "Read the committee's reasons on the request's page and upload another permit.",
    ),
    # A violation's hearing and the board's decision (#682): sent at once.
    "hearing": (
        "hearing set",
        "The board set a hearing on {name}.",
        "Read the hearing's date and place on the page. You may come and tell the board your "
        "side, or answer in writing before it.",
    ),
    "decision": (
        "the board decided",
        "The board decided {name}.",
        "Read the decision and the board's words on the page.",
    ),
}
# Never held for the weekly summary.
OWNER_EVENTS_AT_ONCE = {"hearing", "decision"}
STAFF_EVENTS = {
    "message": (
        "new message",
        "A homeowner wrote a new message on {name}.",
        "Read it and answer on the page.",
    ),
    "submitted": (
        "new request",
        "A new request was submitted: {name}.",
        "Read it and answer the owner on the request's page.",
    ),
    "reopened": (
        "reopened",
        "{name} was reopened.",
        "Read why on the request's page and continue it there.",
    ),
    "permit_submitted": (
        "township permit sent",
        "The homeowner sent the township permit for {name}.",
        "Check the permit against the approved plans on the request's page.",
    ),
    "permit_to_check": (
        "township permit to check",
        "The review time for {name} ran out with the township permit already uploaded.",
        "Check the permit against the approved plans on the request's page.",
    ),
    "late_acknowledgement": (
        "late neighbor answer",
        "A neighbor answered after the deadline on {name}.",
        "Read the late answer on the request's page before the request is decided.",
    ),
    "late_objection": (
        "late neighbor objection",
        "A neighbor objected after the deadline on {name}.",
        "Read the objection on the request's page before the request is decided.",
    ),
    "new_objection": (
        "neighbor objection",
        "A neighbor objected on {name}.",
        "Read the objection on the request's page before the request is decided.",
    ),
    # Review 12-25 (#706): a home sold with an open ARC request or notice.
    "home_sold": (
        "home sold",
        "The home was sold, so the portal changed {name}.",
        "An architectural request was closed as withdrawn: nothing to do. A violation "
        "notice went back to Reported: send the new owner a notice of their own, or "
        "withdraw it, on its page.",
    ),
}
COMMITTEE_EVENT = (
    "new message",
    "A committee member posted a new message in {name}.",
    "Read it on the page and reply there if you wish.",
)
# 0.72.0: a person wrote to the committee (its members are told).
COMMITTEE_MAIL_EVENT = (
    "new message to the committee",
    "There is a new message in {name}.",
    "Read it on the page and answer there for the committee.",
)


def _quoted(text: str) -> str:
    from core.text import single_line

    text = single_line(text or "")
    if len(text) > 80:
        text = text[:79].rstrip() + "\u2026"
    return f"\u201c{text}\u201d"


def _state(obj) -> str:
    display = getattr(obj, "get_state_display", None)
    if callable(display):
        return str(display())
    return str(getattr(obj, "state", "") or "").replace("_", " ").capitalize()


def describe(kind: str, obj, *, yours: bool = False, board: bool = False) -> tuple[str, str]:
    """(short name, details line) of a thread's item for its emails: the
    number, its title, the home's address (for those who may see the item:
    staff with access and its own owner side) and its status. Never a
    message's text."""
    whose = "your " if yours else ""
    if kind == "committee_mail":
        # Sent to the committee's members (the person is emailed by
        # comms.social under the committee's sender name).
        name = f"a conversation with the {obj.committee.name} committee (#{obj.pk})"
        return name, f"Conversation with the {obj.committee.name} committee."
    if kind == "committee_topic":
        name = f"the {obj.committee.name} committee discussion {_quoted(obj.title)}"
        return name, f"Committee discussion: {_quoted(obj.title)} ({obj.committee.name})."
    number = f"WO-{obj.pk}" if kind == "work_order" else f"#{obj.pk}"
    name = f"{whose}{LABELS[kind]} {number}"
    if kind == "request":
        what = f"{_quoted(obj.subject)} ({obj.get_request_type_display()})"
    elif kind == "violation":
        what = obj.get_category_display()
    else:
        what = _quoted(obj.title)
    lot = getattr(obj, "lot", None) if kind != "work_order" else None
    where = f", {lot.street_address}" if lot is not None and lot.street_address else ""
    status = _state(obj)
    details = f"{LABELS[kind].capitalize()} {number}: {what}{where}."
    if board and kind == "request":
        # Owner 2026-12-08: the board side sees who asked, so replies are
        # addressed to the person, not only the home (never in Anonymous mode).
        from operations.services import asker_name

        asker = asker_name(obj)
        if asker:
            details += f" Asked by {asker}."
    if status:
        details += f" Status: {status}."
    if kind == "violation" and obj.state == "hearing" and obj.hearing_at:
        from compliance.services import hearing_words

        details += f" Hearing: {hearing_words(obj)}."
    return name, details


def compose(
    kind: str,
    obj,
    *,
    board: bool,
    event: str = "message",
    anchor: str = "",
    greeting: str = "",
    follower: bool = False,
) -> tuple[str, str]:
    """The subject and text of a thread email. ``anchor``: the message the
    button opens (``#msg-<id>``). ``greeting``: the recipient's name ("Hello
    Pat,", owner 2026-12-08: replies are addressed to the person);
    ``follower``: a household member following a request shared with them."""
    if kind == "committee_topic":
        words, happened, todo = COMMITTEE_EVENT
    elif kind == "committee_mail":
        words, happened, todo = COMMITTEE_MAIL_EVENT
    elif board:
        words, happened, todo = STAFF_EVENTS.get(event, STAFF_EVENTS["message"])
    else:
        words, happened, todo = OWNER_EVENTS.get(event, OWNER_EVENTS["message"])
    name, details = describe(
        kind, obj, yours=not board and kind not in COMMITTEE_KINDS and not follower, board=board
    )
    voice = {"board": board_voice(), "label": LABELS[kind]}
    sentence = happened.format(name=name, **voice)
    sentence = sentence[0].upper() + sentence[1:]
    todo = todo.format(**voice)
    if kind == "committee_topic":
        head = f"{obj.committee.name} committee discussion #{obj.pk}"
    elif kind == "committee_mail":
        head = f"{obj.committee.name} committee"
    else:
        head = name[0].upper() + name[1:]
    if event == "board_reply" and not board and kind != "committee_topic":
        # "The board has replied to your request #12" (spec, 0.70.0).
        subject = f"[{short_name()}] {sentence.rstrip('.')}"[:200]
        opener = "Read the reply (sign in first):"
    else:
        subject = f"[{short_name()}] {head}: {words.format(**voice)}"[:200]
        opener = "Open it (sign in first):"
    staff_note = f"{STAFF_REPLY_NOTE}\n\n" if board and kind not in COMMITTEE_KINDS else ""
    hello = f"Hello {greeting},\n\n" if greeting else ""
    if follower:
        details += " You get this because it was shared with your household."
    body = (
        f"{hello}{sentence}\n\n{details}\n\nWhat to do: {todo}\n\n{staff_note}"
        f"{opener}\n{_link(kind, obj)}{anchor}\n\n-- \n{settings.SITE_NAME}"
    )
    return subject, body


# D185 (0.86.0, owner 2026-12-08): on every thread email to the board side.
STAFF_REPLY_NOTE = (
    "If you reply to this email, your reply is posted on the thread and seen by "
    "everyone on it, the owner included. Internal notes can only be written in the portal."
)


def _send(
    kind: str,
    obj,
    emails: set[str],
    board: bool = False,
    event: str = "message",
    message=None,
    greeting: str = "",
    follower: bool = False,
) -> None:
    """``board``: to the staff who work on it ("[Board] Request #12: new
    message", D64); otherwise to the owner side ("Your request #12: ...").
    Each address gets its own reply address (``board+<code>@``, 0.70.0) when
    the association inbox is set up, and every email is sent inside
    ``mail_about(thread_about(kind), pk)`` so a reply without a code still
    finds the thread by its message ID."""
    if not emails:
        return
    anchor = f"#msg-{message.pk}" if message is not None and event == "board_reply" else ""
    subject, body = compose(
        kind, obj, board=board, event=event, anchor=anchor, greeting=greeting, follower=follower
    )

    from comms.inbox import thread_about
    from comms.notify import send_update

    send_update(
        emails,
        subject=subject,
        body=body,
        link=_link(kind, obj),  # push and digest: the page; the button opens the reply
        board=board,
        area="Requests and discussions",
        reply_to=_reply_addresses(kind, obj, emails),
        about=(thread_about(kind), obj.pk),
        time_bound=not board and event in OWNER_EVENTS_AT_ONCE,
    )


def _reply_addresses(kind: str, obj, emails: set[str]) -> dict[str, str]:
    """address -> ``board+<code>@domain``: the code issued to the person whose
    login has that address, for this thread only (``comms.inbox``). Empty when
    the inbox feature is off or its reply address is not set up."""
    from comms import inbox

    if not emails or not inbox.feature_on() or not inbox.configured_reply_address():
        return {}
    from accounts.models import User

    out = {}
    with system_access("thread reply addresses"):
        users = User.objects.filter(email__in=list(emails), is_active=True).select_related("person")
        for user in users:
            person = getattr(user, "person", None)
            if person is None:
                continue
            address = inbox.reply_address(person, kind, obj.pk)
            if address:
                out[user.email] = address
    return out


def _owner_side_emails(kind: str, obj) -> set[str]:
    from community.models import Ownership, Person

    with system_access("thread owner emails"):
        if kind == "request":
            return _request_followers(obj)
        if kind == "arc":
            person = Person.objects.filter(pk=obj.applicant_id).select_related("user").first()
            return {person.user.email} if person and person.user_id else set()
        if kind == "violation":
            return set(
                Ownership.objects.active()
                .filter(lot_id=obj.lot_id, person__user__isnull=False)
                .values_list("person__user__email", flat=True)
            )
    return set()


def _request_followers(obj) -> set[str]:
    """Who gets an owner request's emails (D184): its raiser; and, only when
    the raiser shared it with the household, the home's current owners and
    household members with a login who can see it through the same scoping
    as the page (so never one whose time at the home began after it)."""
    from accounts.models import User
    from community.models import AccountContact, Ownership
    from operations.models import OwnerRequest

    out = {obj.requested_by.email} if obj.requested_by.is_active else set()
    if not obj.shared_with_household:
        return out
    user_ids = set(
        Ownership.objects.active()
        .filter(lot_id=obj.lot_id, person__user__isnull=False)
        .values_list("person__user_id", flat=True)
    )
    user_ids |= set(_household_user_ids(AccountContact, obj.lot_id))
    user_ids.discard(obj.requested_by_id)
    for user in User.objects.filter(pk__in=user_ids, is_active=True):
        # Scoping again (``_who_can_open`` checks it once more for every
        # address); view-only contacts read a shared request but get no email.
        if OwnerRequest.objects.for_user(user).filter(pk=obj.pk).exists() and _owner_side_may_post(
            "request", obj, user
        ):
            out.add(user.email)
    return out


def _household_user_ids(AccountContact, lot_id) -> list[int]:
    """Logins of the lot's current account contacts (household members and
    view-only contacts; ``_owner_side_may_post`` then leaves out view-only)."""
    return list(
        AccountContact.objects.active()
        .filter(account__lot_id=lot_id, person__user__isnull=False)
        .values_list("person__user_id", flat=True)
    )


def _staff_emails(kind: str, obj) -> set[str]:
    from accounts.models import User

    if kind == "request" and obj.assignee_id:
        with system_access("assignee email"):
            user = User.objects.filter(person__pk=obj.assignee_id, is_active=True).first()
        if user:
            return {user.email}
    _view, post_perm = STAFF[kind]
    from core import elevation

    # D164: someone the elevation guard holds back is still addressed by
    # their role, so the email backend can swap the mail for its notice.
    return {
        u.email
        for u in User.objects.filter(is_active=True)
        if (policy.can(u, post_perm) or elevation.role_could(u, post_perm))
        and not _recused(kind, obj, u)
    }


def notify_owner_side(
    kind: str, obj, exclude=None, *, event: str = "message", message=None, only=None
) -> None:
    """``event``: a key of OWNER_EVENTS (what the email says happened);
    ``message``: the board reply the email's button opens; ``only``: the one
    address, by its keyed hash (``owner_side_hashes``)."""
    emails = _owner_side_emails(kind, obj)
    if only is not None:
        from comms.bounces import address_hash

        emails = {e for e in emails if address_hash(e) == only}
    if exclude is not None:
        emails.discard(exclude.email)
    emails = _who_can_open(kind, obj, emails)
    if kind != "request":
        _send(kind, obj, emails, event=event, message=message)
        return
    # Owner 2026-12-08: a request's emails greet each person by name; the
    # raiser's household (when shared) gets them as followers.
    from accounts.models import User
    from core.people import known_name

    for user in User.objects.filter(email__in=list(emails), is_active=True):
        _send(
            kind,
            obj,
            {user.email},
            event=event,
            message=message,
            greeting=known_name(user),
            follower=user.pk != obj.requested_by_id,
        )


def owner_side_hashes(kind: str, obj) -> list[str]:
    """The keyed hash of each address ``notify_owner_side`` writes to."""
    from comms.bounces import address_hash

    emails = _who_can_open(kind, obj, _owner_side_emails(kind, obj))
    return [address_hash(e) for e in sorted(emails)]


def _who_can_open(kind: str, obj, emails: set[str]) -> set[str]:
    """Only the addresses whose login opens the item through the page's own
    scoped lookup (``subject_for``): e.g. owners never hear of a notice
    before it was sent to them."""
    from accounts.models import User

    keep = set()
    for user in User.objects.filter(email__in=[e for e in emails if e], is_active=True):
        try:
            subject_for(kind, obj.pk, user)
        except Http404:
            continue
        keep.add(user.email)
    return keep


def notify_staff(kind: str, obj, exclude=None, *, event: str = "message") -> None:
    """``event``: a key of STAFF_EVENTS (what the email says happened)."""
    emails = _staff_emails(kind, obj)
    if exclude is not None:
        emails.discard(exclude.email)
    _send(kind, obj, emails, board=True, event=event)


def _notify_committee(topic, exclude=None) -> None:
    from governance.services import committee_members

    with system_access("committee emails"):
        emails = {
            m.person.user.email
            for m in committee_members(topic.committee)
            if m.person.user_id and m.person.user.is_active
        }
    if exclude is not None:
        emails.discard(exclude.email)
    _send("committee_topic", topic, emails)


# --- Replies after the item closed (0.70.0) ---------------------------------------------------

AFTER_CLOSED_AREAS = {
    "request": "Owner requests",
    "arc": "Architectural review",
    "violation": "Violations",
    "work_order": "Work orders",
}


def replies_after_closed(user) -> list[tuple[str, object, object]]:
    """(kind, item, message) for each emailed reply that arrived after its
    item closed and that no board-side message has followed yet, on items
    ``user`` works on as staff (the item's own scoping; never their own
    matter). The item does not reopen by itself; it shows again in the
    board's My items until someone on the board side answers on the thread
    (a reply or an internal note)."""
    from django.db.models import Exists, OuterRef

    out = []
    with system_access("replies after closed"):
        later_board = ThreadMessage.objects.filter(
            subject_kind=OuterRef("subject_kind"),
            subject_id=OuterRef("subject_id"),
            created_at__gt=OuterRef("created_at"),
            as_board=True,
        )
        rows = list(
            ThreadMessage.objects.filter(
                inbound_email__after_closed=True, subject_kind__in=list(AFTER_CLOSED_AREAS)
            )
            .exclude(Exists(later_board))
            .order_by("created_at", "id")
        )
    seen = set()
    for message in rows:
        key = (message.subject_kind, message.subject_id)
        if key in seen:
            continue
        kind = message.subject_kind
        view_perm, _post = STAFF[kind]
        if not policy.can(user, view_perm):
            continue
        try:
            obj = subject_for(kind, message.subject_id, user)
        except Http404:
            continue
        acc = access(kind, obj, user)
        if not acc.post_internal:  # recused, own matter, or read-only
            continue
        seen.add(key)
        out.append((kind, obj, message))
    return out


def after_closed_items(user) -> list:
    """My items rows for ``replies_after_closed``."""
    from django.utils import timezone

    from core.dates import short_date
    from core.my_items import Item

    items = []
    for kind, obj, message in replies_after_closed(user):
        name, _details = describe(kind, obj)
        when = short_date(timezone.localdate(message.created_at))
        items.append(
            Item(
                AFTER_CLOSED_AREAS[kind],
                f"Reply after the item closed: {name[0].upper() + name[1:]}",
                f"An emailed reply arrived on {when}. The item stays closed; answer or add "
                "a note on its thread.",
                reverse(DETAIL_URLS[kind], args=[obj.pk]) + f"#msg-{message.pk}",
                "warning",
            )
        )
    return items


# --- Held emailed replies: "Confirm and add to the thread" (0.70.0) ----------------------------

HELD_KINDS = ("request", "arc", "violation", "work_order")


def _inbox_on() -> bool:
    from comms import inbox

    return inbox.feature_on()


def held_emails(kind: str, obj, user) -> list[dict]:
    """Emailed replies pointing at this thread that wait in the Inbox, for
    the board side of the thread with ``inbox.act`` (never one's own matter;
    rows through the Inbox's own scoping). ``can_confirm`` only for mail
    the mail server could not confirm (``not_checked``): every other hold
    (a sender who cannot post, a reply to a ballot, over the hourly limit,
    an unknown sender) stays held here and is worked from the Inbox."""
    if kind not in HELD_KINDS or not _inbox_on() or not policy.can(user, "inbox.act"):
        return []
    if not access(kind, obj, user).post_internal:
        return []
    from comms import inbox
    from comms.models import InboundEmail, InboxHold, InboxState

    rows = inbox.in_state(
        InboundEmail.objects.for_user(user).filter(subject_kind=kind, subject_id=obj.pk),
        InboxState.INBOX,
    ).order_by("received_at", "id")
    return [
        {
            "email": e,
            "why": InboxHold(e.hold).label if e.hold in InboxHold.values else "",
            "can_confirm": e.hold == InboxHold.NOT_CHECKED,
        }
        for e in rows
    ]


def held_email_for(kind: str, obj, email_id: int, user):
    """The held email ``email_id`` on this thread, through the Inbox's
    scoping (404 when out of scope, not this thread's, or not waiting)."""
    if not _inbox_on() or not policy.can(user, "inbox.act"):
        raise Http404
    from comms import inbox
    from comms.models import InboundEmail, InboxState

    email = (
        InboundEmail.objects.for_user(user)
        .filter(pk=email_id, subject_kind=kind, subject_id=obj.pk)
        .first()
    )
    if email is None or inbox.current_state(email) != InboxState.INBOX:
        raise Http404
    return email


def confirm_held_email(kind: str, obj, email, *, actor, request=None):
    """ "Confirm and add to the thread": the person working the Inbox has read
    the email and adds it although the mail server could not confirm the
    sender. Shown on the thread as "Sender not confirmed by the mail server
    · added by <name>" (board side) and "sent by email" (everyone). Only
    for ``not_checked`` holds: a sender who cannot post, a reply to a ballot
    or acknowledgement, and the other holds stay held."""
    from comms import inbox
    from comms.models import InboxHold

    policy.require(actor, "inbox.act", request=request)
    if not access(kind, obj, actor).post_internal:
        raise ThreadError("Another board member handles this item's emails.")
    if email.hold != InboxHold.NOT_CHECKED:
        raise ThreadError("Only an email whose sender could not be confirmed can be added here.")
    try:
        return inbox.add_to_thread(
            email, actor, kind=kind, subject_id=obj.pk, confirmed=True, request=request
        )
    except inbox.InboxError as exc:
        raise ThreadError(str(exc)) from exc

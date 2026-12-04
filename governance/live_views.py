"""Pages of the guided meeting (0.71.0 part C, D-LIVE).

* ``meeting_live``: the board's live page (board members act; the manager
  only reads). ``?part=1`` returns only the region the page refreshes every
  few seconds, so every board screen follows the chair.
* ``meeting_live_action``: every change, by POST; each service checks who
  may do it (``core.policy``, the chair, own matters, the check-in).
* ``meeting_live_status``: what owners watching see ("Now discussing", the
  results), refreshed the same way.
* ``meeting_present``: the screen-share window (board and manager only):
  read-only, no menus, no personal data beyond the board's open vote.
* ``phone_votes``: a member confirms or disputes the votes the chair
  recorded for them by phone; other board members settle disputes.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from community.models import Person
from core import policy
from core.scoping import system_access
from governance import agenda
from governance import live_meeting as live
from governance.models import DisputeOutcome, Meeting

ACTIONS = (
    "start",
    "check_in",
    "take_chair",
    "item",
    "phase",
    "amend",
    "open_vote",
    "cast",
    "close_vote",
    "withdraw_vote",
    "phone_present",
    "phone_vote",
    "end",
)


def _board_meeting(request, pk):
    """Board and manager only (agenda.view); everyone else 404."""
    if not policy.can(request.user, "agenda.view"):
        raise Http404
    return get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)


@login_required
def meeting_live(request, pk):
    meeting = _board_meeting(request, pk)
    ctx = {
        "m": meeting,
        **live.board_view(meeting, request.user, request),
        "choices": live.CHOICES,
    }
    template = (
        "governance/live/_board.html" if request.GET.get("part") else "governance/live/board.html"
    )
    return render(request, template, ctx)


def _person_from_post(request) -> Person:
    try:
        pk = int(request.POST.get("person", ""))
    except ValueError:
        raise live.LiveMeetingError("Choose a board member.") from None
    with system_access("live meeting: a serving board member"):
        person = Person.objects.filter(pk=pk).first()
    if person is None:
        raise live.LiveMeetingError("Choose a board member.")
    return person


@login_required
@require_POST
def meeting_live_action(request, pk, action):
    meeting = _board_meeting(request, pk)
    if action not in ACTIONS:
        raise Http404
    user, post = request.user, request.POST
    done = {
        "start": "The meeting has started. Check in (I'm here) to vote.",
        "check_in": "You're checked in on this device for this meeting.",
        "take_chair": "You are the chair.",
        "item": "",
        "phase": "",
        "amend": "Motion amended.",
        "open_vote": "Vote open.",
        "cast": "",
        "close_vote": "Vote closed.",
        "withdraw_vote": "Vote withdrawn.",
        "phone_present": "Marked present by phone.",
        "phone_vote": "",
        "end": "The meeting has ended and is marked held.",
    }[action]
    try:
        if action == "start":
            live.start(meeting, actor=user, request=request)
        elif action == "check_in":
            live.check_in(meeting, actor=user, request=request)
        elif action == "take_chair":
            live.take_chair(meeting, actor=user, request=request)
        elif action == "item":
            live.set_current_item(meeting, post.get("item"), actor=user, request=request)
        elif action == "phase":
            live.set_phase(
                meeting, executive=post.get("executive") == "1", actor=user, request=request
            )
        elif action == "amend":
            live.amend_motion(meeting, post.get("motion", ""), actor=user, request=request)
        elif action == "open_vote":
            live.open_vote(meeting, actor=user, request=request)
        elif action == "cast":
            live.cast(
                meeting,
                post.get("choice", ""),
                decision_id=post.get("decision") or None,
                actor=user,
                request=request,
            )
        elif action == "close_vote":
            live.close_vote(meeting, actor=user, request=request)
        elif action == "withdraw_vote":
            live.withdraw_vote(meeting, actor=user, request=request)
        elif action == "phone_present":
            live.mark_present_by_phone(
                meeting, _person_from_post(request), actor=user, request=request
            )
        elif action == "phone_vote":
            live.record_phone_vote(
                meeting,
                _person_from_post(request),
                post.get("choice", ""),
                decision_id=post.get("decision") or None,
                actor=user,
                request=request,
            )
        elif action == "end":
            live.end(meeting, actor=user, request=request)
    except agenda.AgendaError as exc:  # LiveMeetingError, and the own-matter refusal
        messages.error(request, str(exc))
    else:
        if done:
            messages.success(request, done)
    return redirect(reverse("meeting_live", args=[meeting.pk]) + "#live")


@login_required
def meeting_live_status(request, pk):
    """Owners watching an open meeting: "Now discussing" and the results."""
    policy.require(request.user, "meeting.view")
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    return render(
        request,
        "governance/live/_owner.html",
        {"m": meeting, "watch": live.public_view(meeting)},
    )


@login_required
def meeting_present(request, pk):
    """The screen-share window (board and manager only)."""
    meeting = _board_meeting(request, pk)
    ctx = {"m": meeting, "p": live.present_view(meeting)}
    template = (
        "governance/live/_present.html"
        if request.GET.get("part")
        else "governance/live/present.html"
    )
    return render(request, template, ctx)


@login_required
def phone_votes(request):
    """Votes the chair recorded for me by phone (confirm or dispute), and,
    for the board, disputes waiting to be settled."""
    policy.require(request.user, "agenda.decide")
    if request.method == "POST":
        what = request.POST.get("action", "")
        try:
            if what in ("confirm", "dispute"):
                live.answer_phone_vote(
                    _int(request.POST.get("vote")),
                    confirmed=what == "confirm",
                    note=request.POST.get("note", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(
                    request,
                    "Confirmed."
                    if what == "confirm"
                    else "Recorded. The board settles it before the minutes are approved.",
                )
            elif what == "resolve":
                live.resolve_dispute(
                    _int(request.POST.get("answer")),
                    outcome=request.POST.get("outcome", ""),
                    note=request.POST.get("note", ""),
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Dispute settled.")
            else:
                raise Http404
        except agenda.AgendaError as exc:
            messages.error(request, str(exc))
        return redirect("phone_votes")
    return render(
        request,
        "governance/live/phone_votes.html",
        {
            "mine": live.phone_votes_to_answer(request.user),
            "disputes": live.disputes_waiting(request.user),
            "outcomes": DisputeOutcome.choices,
            "choices": live.CHOICES,
        },
    )


def _int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise live.LiveMeetingError("Choose one.") from None

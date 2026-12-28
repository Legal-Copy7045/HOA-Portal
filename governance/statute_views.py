"""Pages for the Act 115 of 2022 meeting rules (governance/statute_rules.py):
a recording of an owners' meeting, a meeting adjourned for lack of a quorum,
and the independent reviewer of a Bylaws amendment vote. Each POST goes
through the service, which checks the permission; anything out of the
user's scope is a 404."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from community.models import Person
from core import policy
from core.scoping import system_access
from governance import statute_rules
from governance.models import OWNER_MEETING_KINDS, Meeting, Vote
from governance.services import GovernanceError


def _run(request, fn, ok) -> None:
    try:
        fn()
    except (statute_rules.StatuteError, GovernanceError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, ok)


def _meeting(request, pk) -> Meeting:
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    if not policy.can(request.user, "meeting.manage"):
        raise Http404
    return meeting


@login_required
@require_POST
def meeting_recording_add(request, pk):
    meeting = _meeting(request, pk)
    _run(
        request,
        lambda: statute_rules.add_recording(
            meeting,
            url=request.POST.get("url", ""),
            announced=request.POST.get("announced") == "1",
            actor=request.user,
            request=request,
        ),
        "Recording added. Owners can open it from the meeting page.",
    )
    return redirect("meeting_detail", pk=meeting.pk)


@login_required
@require_POST
def meeting_no_quorum(request, pk):
    meeting = _meeting(request, pk)
    raw = request.POST.get("to_meeting", "")
    to_meeting = get_object_or_404(
        Meeting.objects.for_user(request.user).filter(kind__in=OWNER_MEETING_KINDS),
        pk=int(raw) if raw.isdigit() else 0,
    )
    _run(
        request,
        lambda: statute_rules.record_no_quorum(
            meeting, to_meeting=to_meeting, actor=request.user, request=request
        ),
        "Recorded: no quorum, adjourned. An election without its own quorum and the proxies go "
        "on at the next meeting.",
    )
    return redirect("meeting_detail", pk=meeting.pk)


def _vote(request, pk) -> Vote:
    policy.require(request.user, "vote.view")
    # A question of an amendment ballot is named and certified on the ballot
    # (governance/amendments.py), never one question at a time.
    vote = get_object_or_404(Vote, pk=pk, amends_bylaws=True, amendment__isnull=True)
    if vote.status == "draft" and not policy.can(request.user, "vote.manage"):
        raise Http404
    return vote


@login_required
@require_POST
def vote_reviewer(request, pk):
    vote = _vote(request, pk)
    policy.require(request.user, "vote.manage")
    raw = request.POST.get("person", "")
    with system_access("reviewer by id"):
        person = Person.objects.filter(pk=int(raw) if raw.isdigit() else 0).first()
    if person is None:
        raise Http404
    _run(
        request,
        lambda: statute_rules.name_reviewer(
            vote, person=person, actor=request.user, request=request
        ),
        "Independent reviewer named.",
    )
    return redirect("vote_detail", pk=vote.pk)


@login_required
@require_POST
def vote_certify(request, pk):
    vote = _vote(request, pk)
    raw = request.POST.get("absentee_ballots", "")
    if not raw.strip().isdigit():
        messages.error(request, "Enter the number of absentee ballots.")
        return redirect("vote_detail", pk=vote.pk)
    _run(
        request,
        lambda: statute_rules.certify_absentee(
            vote,
            absentee_ballots=int(raw),
            on_paper=request.POST.get("on_paper") == "1",
            actor=request.user,
            request=request,
        ),
        "Absentee count certified.",
    )
    return redirect("vote_detail", pk=vote.pk)

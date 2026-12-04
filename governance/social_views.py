"""The social committee's pages (owner 2026-12-04, 0.72.0).

* The board's settings for a committee (kind, sender name, budget line) and
  its decision on a member's proposed sender name.
* The committee's spending (a view only: it approves nothing).
* The committee's inbox: people's conversations with it (replies to its
  emails land there, never on the board's threads), and each conversation.
* Its members' Social events: new, change, cancel, announce.

Out of scope is 404: another committee's pages, a conversation that is not
one's own or one's committee's, an event the committee does not run.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from comms import social
from comms.models import Event
from core import policy
from governance import committee_settings as cs
from governance.models import (
    SENDER_NAME_MAX,
    Committee,
    CommitteeKind,
    CommitteeSenderProposal,
)
from governance.services import GovernanceError, can_view_committee

SPENDING_NOTE = (
    "The committee cannot approve spending. Any contract, purchase or other commitment the "
    "association pays for goes to the board first: ask the board on the committee's page or "
    "through a request, or claim back something you already paid with an expense claim. "
    "The board approves it through its usual steps."
)


def _committee(request, pk) -> Committee:
    committee = get_object_or_404(Committee, pk=pk)
    if not can_view_committee(request.user, committee):
        raise Http404
    return committee


def _social(request, pk) -> Committee:
    """A social committee this person runs the events of; else 404."""
    committee = get_object_or_404(Committee, pk=pk)
    if not social.runs(request.user, committee):
        raise Http404
    return committee


# --- The board's settings ---------------------------------------------------------------------


class CommitteeSettingsForm(forms.Form):
    kind = forms.ChoiceField(label="Kind of committee", choices=CommitteeKind.choices)
    sender_name = forms.CharField(
        label="Sender name on its emails",
        max_length=SENDER_NAME_MAX,
        required=False,
        help_text='For example "Oak Creek Social Committee". The sending address stays the '
        "association's; only the name changes. It may not contain Board or Manager and must "
        "differ from the association's own name. Leave empty to send as the association.",
    )
    budget_category = forms.TypedChoiceField(
        label="Budget line (expense category)",
        coerce=int,
        required=False,
        empty_value=None,
        help_text="The category its spending is shown against. It approves nothing.",
    )

    def __init__(self, *args, **kwargs):
        from operations.models import ExpenseCategory

        super().__init__(*args, **kwargs)
        self.fields["budget_category"].choices = [("", "None")] + [
            (c.pk, str(c)) for c in ExpenseCategory.objects.filter(active=True)
        ]


@login_required
@require_POST
def committee_settings_save(request, pk):
    committee = _committee(request, pk)
    policy.require(request.user, "committee.manage")
    form = CommitteeSettingsForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Check the committee's settings and try again.")
        return redirect("committee_detail", pk=committee.pk)
    from operations.models import ExpenseCategory

    category_id = form.cleaned_data.get("budget_category")
    category = ExpenseCategory.objects.filter(pk=category_id).first() if category_id else None
    if category_id and category is None:
        raise Http404
    try:
        cs.update_settings(
            committee,
            kind=form.cleaned_data["kind"],
            sender_name=form.cleaned_data.get("sender_name") or "",
            budget_category=category,
            set_budget_category=True,
            actor=request.user,
            request=request,
        )
    except GovernanceError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Committee settings saved.")
    return redirect("committee_detail", pk=committee.pk)


@login_required
@require_POST
def committee_sender_propose(request, pk):
    committee = _committee(request, pk)
    if not cs.can_propose(request.user, committee):
        raise Http404
    try:
        cs.propose_sender_name(
            committee, name=request.POST.get("name", ""), actor=request.user, request=request
        )
    except GovernanceError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    else:
        messages.success(request, "Proposed. The board decides; you will see it here.")
    return redirect("committee_detail", pk=committee.pk)


@login_required
@require_POST
def committee_sender_decide(request, pk, decision):
    policy.require(request.user, "committee.manage")
    proposal = get_object_or_404(CommitteeSenderProposal, pk=pk)
    if decision not in ("accept", "decline"):
        raise Http404
    try:
        cs.decide_sender_proposal(
            proposal, accept=decision == "accept", actor=request.user, request=request
        )
    except GovernanceError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request, "Sender name accepted." if decision == "accept" else "Proposal declined."
        )
    return redirect("committee_detail", pk=proposal.committee_id)


# --- Spending (a view only) ------------------------------------------------------------------


@login_required
def committee_spending(request, pk):
    committee = _committee(request, pk)
    if not cs.can_view_spending(request.user, committee):
        raise Http404
    return render(
        request,
        "governance/committee_spending.html",
        {
            "committee": committee,
            "s": cs.spending(committee, actor=request.user),
            "spending_note": SPENDING_NOTE,
            "can_claim": policy.can(request.user, "reimbursement.submit"),
        },
    )


# --- The committee's inbox -------------------------------------------------------------------


@login_required
def committee_inbox(request, pk):
    committee = _committee(request, pk)
    return render(
        request,
        "governance/committee_inbox.html",
        {"committee": committee, "conversations": social.conversations_of(committee, request.user)},
    )


@login_required
def committee_conversation(request, pk):
    conversation = social.conversation_for_user(pk, request.user)
    own = conversation.person_id == policy.roles_for(request.user).person_id
    return render(
        request,
        "governance/committee_conversation.html",
        {
            "conversation": conversation,
            "committee": conversation.committee,
            "own": own,
            "voice": social.committee_voice(conversation.committee),
        },
    )


@login_required
@require_POST
def committee_conversation_start(request, pk):
    """Write to a social committee from one of its events: one's own
    conversation with it."""
    committee = get_object_or_404(Committee, pk=pk, active=True, kind=CommitteeKind.SOCIAL)
    person_id = policy.roles_for(request.user).person_id
    if person_id is None or not policy.can(request.user, "event.bring"):
        raise Http404
    from community.models import Person
    from community.services import _refuse_read_only
    from core.scoping import system_access

    try:
        _refuse_read_only(request.user)
    except PermissionDenied as exc:
        raise Http404 from exc
    with system_access("own person for a committee conversation"):
        person = Person.objects.get(pk=person_id)
    conversation = social.conversation_for(committee, person)
    return redirect("committee_conversation", pk=conversation.pk)


# --- Social events ---------------------------------------------------------------------------


class SocialEventForm(forms.Form):
    title = forms.CharField(label="Title", max_length=social.TITLE_MAX)
    starts_at = forms.DateTimeField(
        label="Starts", widget=forms.DateTimeInput(attrs={"type": "datetime-local"})
    )
    ends_at = forms.DateTimeField(
        label="Ends",
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
    )
    location = forms.CharField(label="Place", max_length=social.LOCATION_MAX, required=False)
    description = forms.CharField(
        label="Description",
        max_length=social.DESCRIPTION_MAX,
        required=False,
        widget=forms.Textarea(attrs={"rows": 4}),
    )


class AnnounceForm(forms.Form):
    title = forms.CharField(label="Title", max_length=social.TITLE_MAX)
    body = forms.CharField(
        label="Message",
        max_length=social.ANNOUNCEMENT_BODY_MAX,
        widget=forms.Textarea(attrs={"rows": 6}),
    )


def _local(value):
    if value is None:
        return None
    return value if timezone.is_aware(value) else timezone.make_aware(value)


def _initial(event: Event) -> dict:
    fmt = "%Y-%m-%dT%H:%M"
    return {
        "title": event.title,
        "starts_at": timezone.localtime(event.starts_at).strftime(fmt),
        "ends_at": timezone.localtime(event.ends_at).strftime(fmt) if event.ends_at else None,
        "location": event.location,
        "description": event.description,
    }


@login_required
def social_event_new(request, pk):
    committee = _social(request, pk)
    form = SocialEventForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            event = social.create_event(
                committee,
                title=data["title"],
                starts_at=_local(data["starts_at"]),
                ends_at=_local(data.get("ends_at")),
                location=data.get("location") or "",
                description=data.get("description") or "",
                actor=request.user,
                request=request,
            )
        except social.SocialError as exc:
            form.add_error(None, str(exc))
        except PermissionDenied as exc:
            raise Http404 from exc
        else:
            messages.success(
                request, "Event added to the calendar. Set up RSVPs and the bring list below."
            )
            return redirect("event_detail", pk=event.pk)
    return render(
        request,
        "governance/social_event_form.html",
        {"committee": committee, "form": form, "event": None, "spending_note": SPENDING_NOTE},
        status=400 if request.method == "POST" else 200,
    )


def _hosted_event(request, pk) -> Event:
    event = get_object_or_404(Event.objects.for_user(request.user), pk=pk)
    if not social.can_manage_event(request.user, event):
        raise Http404
    return event


@login_required
def social_event_edit(request, pk):
    event = _hosted_event(request, pk)
    form = SocialEventForm(request.POST or None, initial=_initial(event))
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            social.update_event(
                event,
                title=data["title"],
                starts_at=_local(data["starts_at"]),
                ends_at=_local(data.get("ends_at")),
                location=data.get("location") or "",
                description=data.get("description") or "",
                actor=request.user,
                request=request,
            )
        except social.SocialError as exc:
            form.add_error(None, str(exc))
        except PermissionDenied as exc:
            raise Http404 from exc
        else:
            messages.success(request, "Event changed.")
            return redirect("event_detail", pk=event.pk)
    return render(
        request,
        "governance/social_event_form.html",
        {
            "committee": event.hosted_by,
            "form": form,
            "event": event,
            "spending_note": SPENDING_NOTE,
        },
        status=400 if request.method == "POST" else 200,
    )


@login_required
@require_POST
def social_event_cancel(request, pk):
    event = _hosted_event(request, pk)
    try:
        social.cancel_event(event, actor=request.user, request=request)
    except social.SocialError as exc:
        messages.error(request, str(exc))
    except PermissionDenied as exc:
        raise Http404 from exc
    else:
        messages.success(request, "Event canceled. People going were told by email.")
    return redirect("event_detail", pk=event.pk)


@login_required
def social_event_announce(request, pk):
    event = _hosted_event(request, pk)
    if not policy.can(request.user, "social.announce"):
        raise Http404
    when = timezone.localtime(event.starts_at)
    initial = {
        "title": event.title,
        "body": (
            f"Join us for {event.title} on {when:%A, %B} {when.day} at "
            f"{when.strftime('%I:%M %p').lstrip('0')}"
            + (f", {event.location}" if event.location else "")
            + ". RSVP and see the bring list on the event's page."
        ),
    }
    form = AnnounceForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            announcement = social.publish_announcement(
                event,
                title=form.cleaned_data["title"],
                body=form.cleaned_data["body"],
                actor=request.user,
                request=request,
            )
        except social.SocialError as exc:
            form.add_error(None, str(exc))
        except PermissionDenied as exc:
            raise Http404 from exc
        else:
            messages.success(request, "Announcement published and emailed.")
            return redirect("announcement_detail", pk=announcement.pk)
    return render(
        request,
        "governance/social_announce.html",
        {
            "event": event,
            "committee": event.hosted_by,
            "form": form,
            "sender": cs.from_address(event.hosted_by),
        },
        status=400 if request.method == "POST" else 200,
    )


def committee_page_extra(request, committee) -> dict:
    """What the committee page adds for 0.72.0 (governance.committee_views)."""
    user = request.user
    can_manage = policy.can(user, "committee.manage")
    proposal = cs.waiting_proposal(committee)
    return {
        "social_runs": social.runs(user, committee),
        "social_events": social.hosted_events(committee) if committee.is_social else [],
        "settings_form": CommitteeSettingsForm(
            initial={
                "kind": committee.kind,
                "sender_name": committee.sender_name,
                "budget_category": committee.budget_category_id,
            }
        )
        if can_manage
        else None,
        "sender_proposal": proposal,
        "can_propose": cs.can_propose(user, committee) and proposal is None,
        "can_decide_proposal": bool(proposal and can_manage and proposal.proposed_by_id != user.pk),
        "can_view_spending": cs.can_view_spending(user, committee),
        "spending_note": SPENDING_NOTE,
        "sender_max": SENDER_NAME_MAX,
        "today": datetime.date.today(),
    }

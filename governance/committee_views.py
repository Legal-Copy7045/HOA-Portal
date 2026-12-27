"""Committees: the list, each committee's space, and its discussions."""

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.models import Person
from core import policy
from governance import services
from governance.models import Committee, CommitteeMembership, CommitteeRole, CommitteeTopic


def _committee(request, pk) -> Committee:
    committee = get_object_or_404(Committee, pk=pk)
    if not services.can_view_committee(request.user, committee):
        raise Http404
    return committee


def _flash(request, fn, ok):
    try:
        result = fn()
    except services.GovernanceError as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, ok)
    return result


def _create_committee(request):
    """New committee (the board's Committees page): its setup page next."""
    policy.require(request.user, "committee.manage")
    committee = _flash(
        request,
        lambda: services.create_committee(
            name=request.POST.get("name", ""),
            purpose=request.POST.get("purpose", ""),
            citation=request.POST.get("citation", ""),
            actor=request.user,
            request=request,
        ),
        "Committee created. Appoint its members next.",
    )
    if committee:
        return redirect("committee_manage", pk=committee.pk)
    return _committees_page(request, typed=request.POST)


@login_required
def committee_list(request):
    """The old Committees address (0.78.0): the board's bookmark lands on its
    Committees setup page, a member's on My committees; the manager and
    auditor keep the read-only list of every committee."""
    policy.require(request.user, "committee.view")
    if request.method == "POST":
        return _create_committee(request)
    if policy.can(request.user, "committee.manage"):
        return redirect("committees_manage")
    if not policy.can(request.user, "committee.view_all"):
        return redirect("my_committees")
    rows = [(c, services.committee_members(c)) for c in services.committees_for(request.user)]
    return render(request, "governance/committees.html", {"rows": rows})


@login_required
def my_committees(request):
    """My committees (0.78.0, owner 2026-12-05): the workspaces of the
    committees this person sits on now. Nobody else's; no setup controls."""
    policy.require(request.user, "committee.mine")
    ids = policy.roles_for(request.user).committee_ids
    committees = Committee.objects.filter(pk__in=ids, active=True).order_by("name")
    rows = [(c, services.committee_members(c)) for c in committees]
    return render(request, "governance/my_committees.html", {"rows": rows})


@login_required
def committees_manage(request):
    """Committees, the board's setup side (0.78.0): every committee, New
    committee, and each one's setup page. committee.manage (board only)."""
    policy.require(request.user, "committee.manage")
    if request.method == "POST":
        return _create_committee(request)
    return _committees_page(request)


def _committees_page(request, *, typed=None):
    """``typed``: a new committee that was not saved, shown again as typed."""
    rows = [(c, services.committee_members(c)) for c in services.committees_for(request.user)]
    return render(
        request, "governance/committees_manage.html", {"rows": rows, "typed": typed or {}}
    )


@login_required
def committee_manage(request, pk):
    """One committee's setup (0.78.0): settings (type, sender name, budget
    line), the decision on a proposed sender name, members (appoint, end)
    and retire or reactivate. The same services and permissions as before;
    only the page moved off the shared workspace."""
    policy.require(request.user, "committee.manage")
    committee = _committee(request, pk)
    from governance.social_views import committee_page_extra

    return render(
        request,
        "governance/committee_manage.html",
        {
            **committee_page_extra(request, committee, setup=True),
            "committee": committee,
            "members": services.committee_members(committee),
            "people": Person.objects.for_user(request.user)
            .filter(merged_into__isnull=True)
            .order_by("display_name"),
            "roles": CommitteeRole.choices,
        },
    )


@login_required
def committee_detail(request, pk):
    return render_committee(request, _committee(request, pk))


def render_committee(request, committee, *, survey_form=None):
    from comms.models import Event
    from core import features
    from governance import surveys
    from governance.survey_views import CommitteeSurveyForm
    from operations.models import BoardTask

    can_manage = policy.can(request.user, "committee.manage")
    members = services.committee_members(committee)
    surveys_on = features.enabled("surveys", request)
    can_survey = bool(
        surveys_on
        and committee.active
        and policy.can(request.user, "survey.committee_manage")
        and (
            committee.pk in policy.roles_for(request.user).committee_ids
            or policy.can(request.user, "survey.manage")
        )
    )
    from governance.social_views import committee_page_extra

    return render(
        request,
        "governance/committee_detail.html",
        {
            **committee_page_extra(request, committee),
            "committee": committee,
            "members": members,
            "topics": CommitteeTopic.objects.filter(committee=committee),
            "tasks": BoardTask.objects.unscoped("render committee: board tasks").filter(
                committee=committee, status="open"
            ),
            "events": Event.objects.for_user(request.user)
            .filter(committee=committee, cancelled=False)
            .filter(starts_at__gte=timezone.now() - datetime.timedelta(hours=6)),
            "documents": _committee_documents(request.user, committee),
            "surveys_on": surveys_on,
            "committee_surveys": surveys.committee_surveys(committee, request.user)
            if surveys_on
            else [],
            "can_survey": can_survey,
            "survey_form": (survey_form or CommitteeSurveyForm(prefix="cs"))
            if can_survey
            else None,
            "can_work": services.can_work_in_committee(request.user, committee),
            # The board's way to the setup page (0.78.0); no setup controls here.
            "can_manage": can_manage,
            "is_member": committee.pk in policy.roles_for(request.user).committee_ids,
        },
    )


def _committee_documents(user, committee):
    from documents.services import committee_documents

    return committee_documents(user, committee)


@login_required
@require_POST
def committee_action(request, pk, action):
    committee = _committee(request, pk)
    user = request.user
    if action == "appoint":
        policy.require(user, "committee.manage")
        person = get_object_or_404(Person.objects.for_user(user), pk=request.POST.get("person"))
        _flash(
            request,
            lambda: services.appoint_committee_member(
                committee,
                person=person,
                role=request.POST.get("role", "member"),
                actor=user,
                request=request,
            ),
            "Member appointed.",
        )
        return redirect("committee_manage", pk=committee.pk)
    elif action == "retire" or action == "reactivate":
        policy.require(user, "committee.manage")
        services.set_committee_active(
            committee, active=action == "reactivate", actor=user, request=request
        )
        return redirect("committee_manage", pk=committee.pk)
    elif action == "topic":
        topic = _flash(
            request,
            lambda: services.start_topic(
                committee,
                title=request.POST.get("title", ""),
                body=request.POST.get("body", ""),
                actor=user,
                request=request,
            ),
            "Discussion started.",
        )
        if topic:
            return redirect("committee_topic_detail", pk=topic.pk)
    elif action == "task":
        services.require_committee_member(user, committee)
        due = request.POST.get("due_date") or None
        try:
            due = datetime.date.fromisoformat(due) if due else None
        except ValueError:
            due = None
        from operations.services import OperationsError

        try:
            services.add_committee_task(
                committee, title=request.POST.get("title", ""), due_date=due, actor=user
            )
        except OperationsError as exc:
            messages.error(request, str(exc))
    elif action == "event":
        # One way to add an event (0.73.0): the full form, whatever the committee's kind.
        services.require_committee_member(user, committee)
        return redirect(
            "social_event_new" if committee.is_social else "committee_event_new", pk=committee.pk
        )
    else:
        raise Http404
    return redirect("committee_detail", pk=committee.pk)


@login_required
@require_POST
def committee_member_end(request, pk):
    policy.require(request.user, "committee.manage")
    membership = get_object_or_404(CommitteeMembership.objects.for_user(request.user), pk=pk)
    services.end_committee_membership(membership, actor=request.user, request=request)
    messages.success(request, "Membership ended.")
    return redirect("committee_manage", pk=membership.committee_id)


@login_required
@require_POST
def committee_task_close(request, pk, task_id):
    committee = _committee(request, pk)
    from operations.models import BoardTask
    from operations.services import OperationsError

    task = get_object_or_404(
        BoardTask.objects.unscoped("committee task close: board tasks"),
        pk=task_id,
        committee=committee,
    )
    try:
        services.close_committee_task(
            committee, task, status=request.POST.get("status", "done"), actor=request.user
        )
    except OperationsError as exc:
        messages.error(request, str(exc))
    return redirect("committee_detail", pk=committee.pk)


@login_required
def committee_topic_detail(request, pk):
    from comms import threads

    topic = threads.subject_for("committee_topic", pk, request.user)
    return render(
        request,
        "governance/committee_topic.html",
        {"topic": topic, "committees_crumb": committees_crumb(request.user)},
    )


def committees_crumb(user) -> tuple[str, str]:
    """(label, url) of the committees list this login lands on, by
    ``committee_list``'s own checks, so a breadcrumb never goes through its
    redirect (0.89.0, walkthrough P5)."""
    if policy.can(user, "committee.manage"):
        return "Committees", reverse("committees_manage")
    if policy.can(user, "committee.view_all"):
        return "Committees", reverse("committees")
    if policy.can(user, "committee.mine"):
        return "My committees", reverse("my_committees")
    return "Board and committees", reverse("board_and_committees")

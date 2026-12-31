"""Owner requests: raise, follow, and (board/manager) work them."""

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from comms import sms_helper, threads
from community.models import CommonArea, Person
from community.services import staff_people
from community.terms import term_text
from core import conflicts, policy
from core.lists import paginate
from core.workflow import WorkflowError
from documents import attachments
from operations import services
from operations.models import OPEN_REQUEST_STATES, OwnerRequest, RequestType

# One line each, so owners know which to pick.
TYPE_HELP = {
    RequestType.GENERAL: "A question about the rules, the community or this website.",
    RequestType.BILLING: "Your {term}, a charge or a payment on your account.",
    RequestType.MAINTENANCE: "Something that needs fixing, such as a streetlight, sign or drain.",
    RequestType.COMMON_AREA: "A problem in a shared space, such as damage, misuse or a hazard.",
}


def _address(lot) -> str:
    """Owners know their street address, not their lot number."""
    return lot.label


class RequestForm(forms.Form):
    lot = forms.ChoiceField(label="Home")
    request_type = forms.ChoiceField(
        choices=RequestType.choices, label="What is it about?", widget=forms.RadioSelect
    )
    subject = forms.CharField(max_length=200)
    description = forms.CharField(
        label="Details", widget=forms.Textarea(attrs={"rows": 6}), max_length=10_000
    )
    common_area = forms.ModelChoiceField(
        queryset=CommonArea.objects.none(), required=False, label="Common area (if any)"
    )
    # D184 (owner 2026-12-08): private unless ticked; off by default.
    share_with_household = forms.BooleanField(
        required=False,
        label="Share with my household",
        help_text=(
            "Off: only you and the board see this request. On: your home's other "
            "owners and household members can see it, reply and get its emails too."
        ),
    )

    def __init__(self, *args, lots, **kwargs):
        super().__init__(*args, **kwargs)
        self.lots = {str(lot.pk): lot for lot in lots}
        self.fields["lot"].choices = [(k, _address(v)) for k, v in self.lots.items()]
        self.only_lot = next(iter(self.lots.values())) if len(self.lots) == 1 else None
        if self.only_lot:
            # One home (nearly everyone): no dropdown, the address is shown as text.
            self.fields["lot"].widget = forms.HiddenInput()
            self.fields["lot"].initial = str(self.only_lot.pk)
        self.fields["common_area"].queryset = CommonArea.objects.filter(active=True)
        self.type_help = [
            (value, label, term_text(TYPE_HELP.get(value, "")))
            for value, label in RequestType.choices
        ]


def _detail_crumb(request, staff, req) -> str:
    """A request page's breadcrumb: "mine", "inbox" or "" (plain text)."""
    from comms import inbox_one

    user = request.user
    if (not staff or req.requested_by_id == user.pk) and policy.can(user, "request.view_own"):
        return "mine"
    if inbox_one.may_open(user, request) and inbox_one.unified(user, request):
        return "inbox"
    return ""


@login_required
def requests_list(request):
    user = request.user
    staff = policy.can(user, "request.manage")
    if not staff and not policy.can(user, "request.view_own"):
        if policy.can(user, "history.view_own"):
            # Former owners read their old requests inside My history.
            return redirect("my_history")
        policy.require(user, "request.view_own")
    qs = OwnerRequest.objects.for_user(user).select_related("lot", "assignee")
    show = request.GET.get("show", "open")
    if show == "open":
        qs = qs.filter(state__in=OPEN_REQUEST_STATES)
    elif show == "closed":
        qs = qs.exclude(state__in=OPEN_REQUEST_STATES)
    from core.scoping import own_records, wants_mine

    mine = wants_mine(request) or not staff
    # Anyone who can read more than their own homes (staff, or an auditor who
    # also owns a home) has My requests narrowed to their own (0.61.0 review
    # BUG-002).
    if mine and (staff or policy.can(user, "lot.view_all")):
        qs = own_records(qs, user)
    from core.lists import csv_response, filter_list, wants_csv

    if staff and not mine and request.method == "GET" and not wants_csv(request):
        # D179 (owner 2026-12-08): the board's list of owner questions is the
        # one Inbox; old links land on its Owners (or Mine) filter. The CSV
        # download stays here (the Inbox links it).
        from comms.inbox_one import from_requests_query

        return redirect(from_requests_query(request.GET))
    if staff and not mine and request.GET.get("assigned") == "1":
        person = Person.objects.for_user(user).filter(user=user).first()
        qs = qs.filter(assignee=person)
    kind = request.GET.get("type")
    if kind in RequestType.values:
        qs = qs.filter(request_type=kind)
    qs, tools = filter_list(request, qs, date_field="created_at")
    tools["has_states"] = False  # the Open/Closed/All tabs above do this
    if wants_csv(request) and staff and not mine:
        # Who asked: "" while a thread is in Anonymous mode (release review B6).
        rows = list(qs)
        asked_by = services.asker_names(rows)
        return csv_response(
            request,
            "owner-requests",
            [
                "Address",
                "Asked by",
                "Number",
                "Subject",
                "Type",
                "Assigned",
                "Respond by",
                "Answered",
                "Status",
            ],
            (
                [
                    r.lot.label,
                    asked_by.get(r.pk, ""),
                    r.pk,
                    r.subject,
                    r.get_request_type_display(),
                    r.assignee.display_name if r.assignee else "",
                    r.respond_by or "",
                    timezone.localdate(r.first_response_at) if r.first_response_at else "",
                    r.get_state_display(),
                ]
                for r in rows
            ),
            audit_kind="requests",
        )
    form = None
    if mine and policy.can(user, "request.submit"):
        lots = services.request_lots(user)
        if lots:
            # "Ask the board" from a help page (D73) preselects its kind.
            about = request.GET.get("about")
            initial = {"request_type": about} if about in RequestType.values else None
            form = RequestForm(request.POST or None, lots=lots, initial=initial)
            # D184: a tenant's request stays theirs alone (no household to share with).
            form.can_share = any(services._may_share(user, lot.pk) for lot in lots)
            if request.method == "POST" and form.is_valid():
                try:
                    req = services.submit_request(
                        lot=form.lots[form.cleaned_data["lot"]],
                        request_type=form.cleaned_data["request_type"],
                        subject=form.cleaned_data["subject"],
                        description=form.cleaned_data["description"],
                        common_area=form.cleaned_data["common_area"],
                        share_with_household=form.cleaned_data["share_with_household"],
                        actor=user,
                        request=request,
                    )
                except services.OperationsError as exc:
                    form.add_error(None, str(exc))
                else:
                    messages.success(request, "Request sent. You'll get an email when we reply.")
                    photos = request.FILES.getlist("photos")
                    if photos and services.can_add_request_photos(user, req):
                        attachments.attach_many(request, req, photos, actor=user)
                    return redirect("request_detail", pk=req.pk)
            # Invalid: shown again below with what was typed and the errors.
    elif request.method == "POST":
        policy.require(user, "request.submit")
        return redirect(reverse("requests") + "?mine=1")
    from core import features

    # D95: owners' records requests are a section of My requests (with an
    # "Ask for records" button to the records request form).
    records = None
    if (
        mine
        and policy.can(user, "records_request.submit")
        and features.url_name_enabled("records_requests", request)
    ):
        from governance.services import my_records_requests

        records = list(my_records_requests(user)[:50])
    # D124: owners' board meeting topics are a section of My requests too.
    topics = None
    if mine and policy.can(user, "agenda.request_topic"):
        from governance import agenda

        topics = [(t, agenda.topic_status(t)) for t in agenda.my_topic_requests(user)[:20]]
    # D-MENUS (owner 2026-12-02): My requests lists one's ARC requests and
    # violations too, with filter chips and counts (operations/my_requests.py,
    # scoped to one's own homes); the board's list is unchanged.
    combined = None
    asked = 0
    if mine:
        from operations import my_requests

        combined = my_requests.combined(request, qs.order_by("-created_at"), show)
        if my_requests.ARC in combined["kinds"]:
            from arc.signoff_views import asked_of_me_waiting

            asked = asked_of_me_waiting(user)
    return render(
        request,
        "operations/requests.html",
        {
            "page": paginate(request, combined["rows"] if combined else qs),
            "combined": combined,
            "asked_count": asked,
            # 0.70.0: "or email arc@..." on My requests (association inbox).
            "email_topics": _email_topics() if mine or not staff else [],
            "show": show,
            "staff": staff and not mine,
            "is_staff": staff,
            "mine": mine,
            "tools": tools,
            "can_export": staff and not mine,
            "form": form,
            "types": RequestType.choices,
            "type": kind,
            "open_form": bool(
                form and (form.errors or request.GET.get("new") or request.GET.get("about"))
            ),
            # View-only contacts: the account's requests, read-only.
            "read_only": mine and not policy.can(user, "request.submit"),
            "records": records,
            "topics": topics,
        },
    )


@login_required
def request_detail(request, pk):
    req = get_object_or_404(
        OwnerRequest.objects.for_user(request.user).select_related("lot", "assignee", "work_order"),
        pk=pk,
    )
    # Own matters (D65): on one's own home's request (or one they raised)
    # the board member sees the homeowner's page: no staff controls.
    own = conflicts.page_context(request.user, req, services.OWNER_REQUEST)
    staff = policy.can(request.user, "request.manage") and not own["own_matter"]
    acc = threads.access("request", req, request.user)
    actions = services.OWNER_REQUEST.available(req, request.user)
    # WD-HOME-020: the requester reads what happens next in plain words, and
    # Withdraw is a quiet link at the bottom, not a red button by a note box.
    withdraw = None
    staff_steps = []
    if not staff:
        withdraw = next((t for t in actions if t.action == "withdraw"), None)
        actions = [t for t in actions if t.action != "withdraw"]
    else:
        # Owner 2026-12-08: one place for messages (the thread). The board
        # side keeps only "Mark as resolved" (and Close once resolved).
        staff_steps = [t for t in actions if t.action in ("resolve", "close")]
        actions = []
    if own.get("blocked_steps"):
        # On one's own matter the board steps shown disabled are the same
        # ones (no "start": a reply does that).
        own["blocked_steps"] = [
            (t, why) for t, why in own["blocked_steps"] if t.action in ("resolve", "close")
        ]
    return render(
        request,
        "operations/request_detail.html",
        {
            **own,
            "obj": req,
            "staff": staff,
            "actions": actions,
            "staff_steps": staff_steps,
            "withdraw": withdraw,
            "requester_next": "" if staff else services.requester_next(req),
            "owner_status": "" if staff else services.owner_statuses([req])[req.pk],
            "history": services.OWNER_REQUEST.history(req),
            "action_url_name": "request_action",
            "thread_kind": "request",
            "thread": threads.messages_for("request", req, request.user),
            "thread_access": acc,
            "assignees": staff_people("request.manage") if staff else [],
            "can_make_work_order": (
                policy.can(request.user, "workorder.manage")
                and not own["own_matter"]
                and req.work_order_id is None
                and req.request_type in (RequestType.MAINTENANCE, RequestType.COMMON_AREA)
                and req.is_open
            ),
            "can_see_work_order": policy.can(request.user, "workorder.manage"),
            "photos": _files(req),
            "can_add_photos": services.can_add_request_photos(request.user, req),
            "owner_view": not staff or req.requested_by_id == request.user.pk,
            # 0.89.0 (walkthrough P1/P5): the breadcrumb leads only where this
            # login may go, by the views' own checks: My requests, or the
            # Inbox's Owners filter where the Inbox shows it.
            "crumb": _detail_crumb(request, staff, req),
            # D184 follow-up: only its raiser changes who sees it.
            "may_share": services.may_change_sharing(request.user, req),
            # Owner 2026-12-08: the board side sees who asked (never owners).
            "asked_by": services.asker_name(req) if staff else "",
            # D179: where the conversation came from (portal form, email).
            "sources": _sources(req) if staff else [],
        },
    )


def _sources(req) -> list[str]:
    from comms import inbox_one

    made, joined = inbox_one._requests_with_email([req.pk])[req.pk]
    out = [inbox_one.SOURCE_EMAIL if made else inbox_one.SOURCE_PORTAL]
    if joined and inbox_one.SOURCE_EMAIL not in out:
        out.append(inbox_one.SOURCE_EMAIL)
    return out


def _files(req):
    from documents.services import scan_allows_download

    files = list(attachments.attachments_for(req))
    for f in files:
        f.thumbnail = f.content_type.startswith("image/") and scan_allows_download(
            attachments.current_scan(f)
        )
    return files


def _scoped(request, pk) -> OwnerRequest:
    return get_object_or_404(OwnerRequest.objects.for_user(request.user), pk=pk)


@login_required
@require_POST
def request_sharing(request, pk):
    """D184 follow-up: the raiser turns "Share with my household" on or off."""
    req = _scoped(request, pk)
    if not services.may_change_sharing(request.user, req):
        raise PermissionDenied
    shared = request.POST.get("shared") == "1"
    try:
        services.set_request_sharing(req, shared=shared, actor=request.user, request=request)
    except services.OperationsError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Shared with your household."
            if shared
            else "Only you and the board see this request now.",
        )
    return redirect("request_detail", pk=req.pk)


@login_required
@require_POST
def request_attach(request, pk):
    """Photos on a request: the person who raised it, while it is open, or staff."""
    req = _scoped(request, pk)
    uploads = request.FILES.getlist("photos")
    if not services.can_add_request_photos(request.user, req):
        raise PermissionDenied
    if not uploads:
        messages.error(request, "Choose a photo first.")
    else:
        attachments.attach_many(request, req, uploads, actor=request.user)
    return redirect("request_detail", pk=req.pk)


@login_required
def request_file(request, pk, file_id):
    return attachments.serve(request, _scoped(request, pk), file_id)


@login_required
@require_POST
def request_action(request, pk, action):
    req = get_object_or_404(OwnerRequest.objects.for_user(request.user), pk=pk)
    try:
        if action not in services.OWNER_REQUEST.transitions:
            raise WorkflowError("Unknown action.")
        req = services.OWNER_REQUEST.apply(
            req, action, actor=request.user, note=request.POST.get("note", ""), request=request
        )
        if action == "resolve":
            threads.notify_owner_side("request", req, exclude=request.user, event="resolved")
            sms_helper.board_resolved(req, request.user)
        elif action == "reopen":
            threads.notify_staff("request", req, exclude=request.user, event="reopened")
    except WorkflowError as exc:
        messages.error(request, str(exc))
    return redirect("request_detail", pk=req.pk)


@login_required
@require_POST
def request_assign(request, pk):
    policy.require(request.user, "request.manage")
    req = get_object_or_404(OwnerRequest.objects.for_user(request.user), pk=pk)
    person = None
    if request.POST.get("person"):
        person = get_object_or_404(Person.objects.for_user(request.user), pk=request.POST["person"])
    try:
        services.assign_request(req, person, actor=request.user, request=request)
    except services.OperationsError as exc:
        messages.error(request, str(exc))
    return redirect("request_detail", pk=req.pk)


@login_required
@require_POST
def request_work_order(request, pk):
    policy.require(request.user, "workorder.manage")
    req = get_object_or_404(OwnerRequest.objects.for_user(request.user), pk=pk)
    try:
        wo = services.request_to_work_order(req, actor=request.user, request=request)
    except services.OperationsError as exc:
        messages.error(request, str(exc))
        return redirect("request_detail", pk=req.pk)
    messages.success(request, f"Work order #{wo.pk} created.")
    return redirect("request_detail", pk=req.pk)


def _email_topics() -> list:
    from comms.inbox_ui import published_topics

    return published_topics()

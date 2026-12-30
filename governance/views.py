from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import conflicts, policy
from core.dashboard import proxy_meetings
from core.workflow import WorkflowError
from documents.models import Document
from governance import elections, meeting_workspace, routine_answers, services
from governance.election_views import meeting_extras
from governance.models import (
    AttendMode,
    Ballot,
    Meeting,
    MeetingKind,
    MeetingPlace,
    MeetingStatus,
    PacketVariant,
    RecordsRequest,
    Resolution,
    ResolutionKind,
    Vote,
    VoteKind,
)
from governance.packets import visible_packets


def _form_id(value) -> int:
    """A record id from a form field; anything else (letters, a huge number)
    is 0, which the service refuses with a message, never a 500 (BUG-007)."""
    value = (value or "").strip()
    return int(value) if value.isascii() and value.isdigit() and len(value) <= 9 else 0


def _flash(request, fn, ok: str):
    try:
        result = fn()
    except services.GovernanceError as exc:
        messages.error(request, str(exc))
        return None
    messages.success(request, ok)
    return result


def _saved(request, form, fn, ok: str):
    """Like _flash, but a refusal is shown on the form, which the page shows
    again with everything that was typed (nothing is thrown away)."""
    try:
        result = fn()
    except services.GovernanceError as exc:
        form.add_error(None, str(exc))
        return None
    messages.success(request, ok)
    return result or True


# --- Meetings -----------------------------------------------------------------------


NEW_PLACE = "new"


class MeetingForm(forms.Form):
    title = forms.CharField(max_length=200)
    kind = forms.ChoiceField(choices=MeetingKind.choices, label="Type")
    starts_at = forms.DateTimeField(
        label="Starts", widget=forms.DateTimeInput(attrs={"type": "datetime-local"})
    )
    ends_at = forms.DateTimeField(
        label="Ends",
        required=False,
        widget=forms.DateTimeInput(attrs={"type": "datetime-local"}),
        help_text="Optional. Calendars assume one hour if left empty.",
    )
    # Owner 2026-12-16: say how people attend, so a web link is never typed
    # in as a place; places are a saved list (the community has no
    # clubhouse), a new one entered once as a street address.
    attend_mode = forms.ChoiceField(
        choices=AttendMode.choices,
        widget=forms.RadioSelect(attrs={"class": "mode-choice"}),
        label="How will people attend?",
        initial=AttendMode.IN_PERSON,
    )
    place = forms.ChoiceField(
        required=False,
        label="Where",
        help_text="Places you have met before. Choose \u201cA new place\u201d to add one.",
    )
    place_name = forms.CharField(
        max_length=80,
        required=False,
        label="Name of the place (optional)",
        widget=forms.TextInput(attrs={"placeholder": "e.g. Township building, meeting room B"}),
    )
    street = forms.CharField(max_length=120, required=False, label="Street address")
    town = forms.CharField(max_length=80, required=False, label="Town")
    zip_code = forms.CharField(
        max_length=10,
        required=False,
        label="ZIP code",
        widget=forms.TextInput(attrs={"inputmode": "numeric"}),
    )
    join_url = forms.CharField(
        max_length=500,
        required=False,
        label="Link to the online meeting",
        widget=forms.URLInput(attrs={"placeholder": "https://"}),
        help_text=(
            "Any https meeting link. It is never sent in emails: invitations carry the "
            "portal's join link, which asks each person to sign in and counts them as attending."
        ),
    )
    agenda = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 4}))
    # 0.90.0 review C-4: a committee meeting's committee (its chair runs the
    # check-in code).
    committee = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Committee",
        help_text="For a committee meeting: the committee whose chair runs its check-in.",
    )

    def __init__(self, *args, **kwargs):
        from governance.models import Committee

        kwargs.setdefault("auto_id", "meeting_%s")
        super().__init__(*args, **kwargs)
        self.fields["committee"].queryset = Committee.objects.filter(active=True).order_by("name")
        places = list(MeetingPlace.objects.filter(active=True))
        self.fields["place"].choices = [
            ("", "(choose)"),
            *[(str(p.pk), p.label) for p in places],
            (NEW_PLACE, "A new place\u2026"),
        ]
        if not places:
            self.fields["place"].initial = NEW_PLACE

    def clean_join_url(self):
        from comms.calendar_links import clean_join_url

        return clean_join_url(self.cleaned_data.get("join_url"))

    def clean(self):
        data = super().clean()
        mode = data.get("attend_mode")
        new_place = {
            "name": data.pop("place_name", ""),
            "street": data.pop("street", ""),
            "town": data.pop("town", ""),
            "zip_code": data.pop("zip_code", ""),
        }
        chosen = data.pop("place", "")
        data["place"], data["new_place"] = None, None
        if mode in (AttendMode.IN_PERSON, AttendMode.BOTH):
            if chosen == NEW_PLACE or not chosen:
                from governance.services import GovernanceError, clean_new_place

                try:
                    data["new_place"] = clean_new_place(new_place)
                except GovernanceError as exc:
                    self.add_error("street", str(exc))
                else:
                    if data["new_place"] is None:
                        self.add_error("place", "Choose where the meeting is, or add a new place.")
            else:
                data["place"] = MeetingPlace.objects.filter(active=True, pk=chosen).first()
                if data["place"] is None:
                    self.add_error("place", "Choose where the meeting is, or add a new place.")
        if mode in (AttendMode.ONLINE, AttendMode.BOTH) and "join_url" in data:
            if not data["join_url"]:
                self.add_error("join_url", "Give the link to the online meeting.")
        elif mode == AttendMode.IN_PERSON:
            data["join_url"] = ""
        if data.get("ends_at") and data.get("starts_at") and data["ends_at"] < data["starts_at"]:
            self.add_error("ends_at", "A meeting cannot end before it starts.")
        if data.get("committee") is not None and data.get("kind") != MeetingKind.COMMITTEE:
            self.add_error("committee", "Only a committee meeting belongs to a committee.")
        if data.get("kind") == MeetingKind.COMMITTEE and data.get("committee") is None:
            self.add_error("committee", "Choose the committee this meeting is for.")
        return data


def _calendar_on(request) -> bool:
    from core import features

    return features.enabled("calendar", request)


@login_required
def meetings(request):
    """Meetings live on the Calendar (D49): the old address leads to its
    Meetings filter, and takes the "New meeting" form. With the Calendar
    switched off, this page lists the meetings itself."""
    policy.require(request.user, "meeting.view")
    form = MeetingForm(request.POST or None)
    if request.method == "POST":
        policy.require(request.user, "meeting.manage")
        if form.is_valid():
            m = _saved(
                request,
                form,
                lambda: services.create_meeting(
                    actor=request.user, request=request, **form.cleaned_data
                ),
                "Meeting scheduled."
                if form.cleaned_data["kind"] == MeetingKind.EXECUTIVE
                else "Meeting scheduled and added to the calendar.",
            )
            if m:
                return redirect("meeting_detail", pk=m.pk)
        # Invalid: show the form again with what was typed and the errors.
        if _calendar_on(request) and policy.can(request.user, "calendar.view"):
            from comms.views import render_calendar

            return render_calendar(request, meeting_form=form)
    elif _calendar_on(request) and policy.can(request.user, "calendar.view"):
        from django.urls import reverse

        past = request.GET.get("view") == "past"
        return redirect(reverse("calendar") + ("?type=past" if past else "?type=meetings"))
    return render(
        request,
        "governance/meetings.html",
        {
            "meetings": Meeting.objects.for_user(request.user)[:200],
            "form": form,
            "can_manage": policy.can(request.user, "meeting.manage"),
        },
    )


class ApproveMinutesForm(forms.Form):
    approved_on = forms.DateField(
        label="Approved on",
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="The day the board approved them, usually at its next meeting.",
    )
    note = forms.CharField(
        max_length=200,
        required=False,
        label="Note",
        help_text="Optional, e.g. which meeting approved them or with what corrections.",
    )
    # The version shown on the page: the one approved (fixres BUG-006).
    version = forms.IntegerField(widget=forms.HiddenInput)

    def __init__(self, *args, version=None, **kwargs):
        kwargs.setdefault("auto_id", "approve_%s")
        super().__init__(*args, **kwargs)
        self.fields["approved_on"].initial = timezone.localdate()
        if version is not None:
            self.fields["version"].initial = version.pk


class MinutesUploadForm(forms.Form):
    file = forms.FileField(label="Minutes file", help_text="A PDF or Word file.")
    title = forms.CharField(
        max_length=200,
        required=False,
        help_text="Leave empty to name it after the meeting and its date.",
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "minutes_%s")
        super().__init__(*args, **kwargs)


def _linked(request, meeting) -> dict:
    """Votes, elections and resolutions that belong to this meeting."""
    from core import features
    from governance.models import Election

    user = request.user
    out = {"linked_votes": [], "linked_elections": [], "linked_resolutions": []}
    if policy.can(user, "vote.view"):
        if features.enabled("votes", request):
            rows = Vote.objects.filter(meeting=meeting)
            if not policy.can(user, "vote.manage"):
                rows = rows.exclude(status="draft")
            out["linked_votes"] = list(rows)
        if features.enabled("elections", request):
            out["linked_elections"] = list(Election.objects.filter(meeting=meeting))
    if policy.can(user, "resolution.view"):
        out["linked_resolutions"] = list(Resolution.objects.filter(meeting=meeting))
    return out


def _for_version(form, version):
    """A refused approval form, offering the version now current (the page
    names it), with what was typed kept (fixres BUG-006)."""
    if form is None or version is None or not form.is_bound:
        return form
    if str(form.data.get("version")) != str(version.pk):
        form.data = form.data.copy()
        form.data["version"] = str(version.pk)
    return form


def _notice_delivery(meeting):
    """Email delivery of the notice: its owner communication's emails (owner
    2026-12-07), or a notice sent before that (tagged by the meeting)."""
    from comms import delivery

    if not meeting.notice_sent_at:
        return None
    drafted = services.notice_status(meeting)
    if drafted is not None and drafted["state"] == "sent":
        return delivery.summary_for(f"owner_comm:{drafted['communication'].pk}")
    return delivery.summary_for(f"meeting_notice:{meeting.pk}")


def render_meeting(
    request,
    meeting,
    *,
    minutes_form=None,
    approve_form=None,
    step="",
    packet=None,
    status=200,
):
    """The meeting page: the public meeting page for owners, and for the
    board in Board Mode the meeting workspace (decision 3) with its five
    steps (governance/meeting_workspace.py)."""
    user = request.user
    can_manage = policy.can(user, "meeting.manage")
    approval = services.minutes_approval(meeting)
    from governance.models import LiveMinutes

    can_approve = (
        policy.can(user, "minutes.adopt")
        and meeting.minutes_document_id
        and meeting.status == MeetingStatus.HELD
        and approval is None
        # Minutes of a live meeting are approved on their own page, by a majority.
        and not LiveMinutes.objects.filter(meeting=meeting, published_at__isnull=True).exists()
    )
    minutes_version = None
    if can_approve:
        doc = (
            Document.objects.for_user(user)
            .select_related("current_version")
            .filter(pk=meeting.minutes_document_id)
            .first()
        )
        minutes_version = doc.current_version if doc else None
    can_upload = can_manage and policy.can(user, "document.manage")
    from governance import certified_minutes, vote_record

    minutes_choices = (
        Document.objects.for_user(user)
        .filter(category="minutes")
        .exclude(pk__in=vote_record.record_document_ids())
        .exclude(pk__in=certified_minutes.document_ids())
        if can_manage
        else []
    )
    deadlines, deadline_default = (
        services.notice_deadlines(meeting)
        if can_manage and policy.can(user, "compliance.manage")
        else ([], None)
    )
    workspace = meeting_workspace.wanted(request)
    extra = _workspace_context(request, meeting, approval, step, packet) if workspace else {}
    # The owner notice (owner 2026-12-07): drafted here, approved by a board
    # member on its own page, then email and paper together.
    notice = services.notice_status(meeting) if can_manage else None
    from comms import notice_auto

    # The guided meeting (D-LIVE): the board's workspace links to the live
    # page; owners watching see "Now discussing" and the results.
    from governance import live_meeting

    live_state = live_meeting.live_of(meeting)
    extra["live_state"] = live_state
    if not workspace and live_state is not None:
        extra["live_watch"] = live_meeting.public_view(meeting)
    if not workspace:
        from governance import attendance_log

        # Owner 2026-12-16: the meeting's page open while it is live counts
        # as present (the page's refreshes keep it so).
        if live_state is not None:
            attendance_log.seen(meeting, user, request)
        extra["my_attendance"] = attendance_log.my_status(meeting, user)
    return render(
        request,
        "governance/meeting_detail.html",
        {
            **extra,
            "workspace": workspace,
            # A board member in Homeowner Mode gets one link back to the workspace.
            "workspace_link": not workspace and meeting_workspace.has_tools(user),
            "m": meeting,
            "can_manage": can_manage,
            "notice": notice,
            "auto_notice": notice_auto.meeting_words(meeting) if can_manage else "",
            "can_draft_notice": can_manage
            and policy.can(user, "owner_comms.draft")
            and (
                notice is None
                or notice["state"] == "cancelled"
                or (notice["state"] == "sent" and services.may_notice_again(meeting))
            ),
            "minutes_choices": minutes_choices,
            "minutes_form": minutes_form
            or (MinutesUploadForm() if can_upload and not meeting.minutes_document_id else None),
            "minutes_approval": approval,
            "can_certify": approval is not None
            and meeting.kind in certified_minutes.KINDS
            and policy.can(user, "agenda.view"),
            "approve_form": (
                _for_version(approve_form, minutes_version)
                or ApproveMinutesForm(version=minutes_version)
            )
            if can_approve
            else None,
            "minutes_version": minutes_version,
            "deadlines": deadlines,
            # How the emailed notice fared (counts only; meeting.manage).
            "notice_delivery": _notice_delivery(meeting) if can_manage else None,
            "deadline_default": deadline_default,
            "can_record_resolution": policy.can(user, "resolution.record"),
            "attendance": meeting.attendance.unscoped("meeting attendance list").select_related(
                "person"
            )
            if can_manage
            else [],
            "short_days": services.notice_shortfall_days(meeting) if can_manage else None,
            "notice_fits_on": services.notice_fits_on(meeting) if can_manage else None,
            # "See the page owners see" (?view=owner) shows only what owners
            # get: the owner packet, never the board's (review M1, 0.69.0).
            "packets": _packets_for_view(request, user, meeting),
            "can_build_packet": policy.can(user, "meeting.packet_build"),
            "cal": _calendar_menu(meeting),
            "calendar_on": _calendar_on(request),
            "can_upload_minutes": can_upload,
            # D124: the board agenda's items for this meeting. Owners see
            # public titles and one generic line for private business.
            "structured_agenda": _structured_agenda(meeting),
            "can_agenda": policy.can(user, "agenda.view"),
            **_linked(request, meeting),
            **meeting_extras(user, meeting),
            **_paper_notice(user, meeting),
        },
        status=status,
    )


def _packets_for_view(request, user, meeting) -> dict:
    packets = visible_packets(user, meeting)
    if request.GET.get("view") == "owner":
        return {k: v for k, v in packets.items() if k == PacketVariant.OWNER}
    return packets


def _workspace_context(request, meeting, approval, step, packet) -> dict:
    """The board's steps: the strip, the next thing to do, the agenda and
    minutes (was the meeting agenda page) and the packet builder."""
    from governance import agenda, meeting_prep
    from governance.agenda_views import meeting_agenda_context
    from governance.packet_views import packet_context

    user = request.user
    ctx = meeting_agenda_context(request, meeting)
    packet = packet if packet is not None else packet_context(user, meeting)
    publication = ctx.get("publication")
    if publication is None and "publication" not in ctx:
        publication = agenda.latest_publication(meeting)
    built = visible_packets(user, meeting)
    strip = meeting_workspace.steps(
        meeting,
        items=len(ctx["items"]) if "items" in ctx else len(agenda.meeting_items(meeting)),
        packets=built,
        approval=approval,
        publication=publication,
    )
    current = next((s for s in strip if s.status == "current"), None)
    notice = meeting_workspace.notice_rule(meeting)
    chosen = step or meeting_workspace.chosen_step(request)
    open_step = chosen or (current.key if current else "minutes")
    _intro, typed = agenda.text_agenda(meeting.agenda)
    rows = []
    if policy.can(user, "agenda.view"):
        rows = [r for r in agenda.numbered(meeting, board=True) if r["item"] is not None]
        agenda.mark_withheld(user, [r["item"] for r in rows])
    return {
        **ctx,
        **packet,
        "strip_steps": strip,
        "strip_current": current,
        "strip_ended": meeting.status == MeetingStatus.CANCELLED,
        "next_line": meeting_workspace.next_line(
            meeting,
            current,
            approval=approval,
            publication=publication,
            notice_by=notice.get("send_by"),
        ),
        "open_step": open_step,
        "notice_rule": notice,
        "typed_agenda": typed,
        # One agenda (R1): the items as every screen numbers them.
        # Only for who may see the board agenda, private items included (0.133 review EXP-003).
        "agenda_rows": rows,
        "decide_items": [i for i in ctx.get("items", []) if i.needs_decision],
        # Only who may decide is offered "Record the board's votes" (M2).
        "can_decide": policy.can(request.user, "agenda.decide"),
        "agenda_intro": _intro,
        "publication": publication,
        "prep": meeting_prep.panel(meeting) if policy.can(user, "agenda.prepare") else None,
    }


def _structured_agenda(meeting) -> dict:
    from governance import agenda

    return agenda.owner_agenda(meeting)


def _paper_notice(user, meeting) -> dict:
    """Paper notices for this meeting (D55, board and manager): homes that
    need one, and whether they were prepared or mailed."""
    from comms import services as comms_services

    return {"paper": comms_services.paper_notice_status(meeting, user)}


def _calendar_menu(meeting) -> dict:
    from django.urls import reverse

    from comms import calendar_links

    return calendar_links.menu(
        calendar_links.item_for_meeting(meeting), reverse("meeting_ics", args=[meeting.pk])
    )


@login_required
def meeting_detail(request, pk):
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    return render_meeting(request, meeting)


@login_required
def meeting_ics(request, pk):
    """The meeting as an .ics file, after sign-in and through the same
    scoping as its page: executive sessions only for the board (404 for
    everyone else). Never the agenda (comms.calendar_links)."""
    from comms import calendar_links

    policy.require(request.user, "meeting.view")
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    return calendar_links.ics_response(calendar_links.item_for_meeting(meeting))


@login_required
@require_POST
def meeting_action(request, pk, action):
    from governance.agenda_views import workspace_url

    policy.require(request.user, "meeting.manage")
    meeting = get_object_or_404(Meeting.objects.for_user(request.user), pk=pk)
    if action == "notice":
        # Drafted for the board's approval (owner 2026-12-07): the manager
        # or a board member drafts; a board member, who may be the drafter,
        # sends it from the notice's page (D-ASK); then email and paper go together.
        deadline_id = _form_id(request.POST.get("deadline"))
        try:
            comm = services.draft_notice(
                meeting, actor=request.user, deadline_id=deadline_id, request=request
            )
        except (services.GovernanceError, PermissionDenied) as exc:
            messages.error(request, str(exc) or "You cannot draft this notice.")
            return redirect(workspace_url(meeting, "notice"))
        from comms import owner_comms

        messages.success(
            request,
            f"The notice is drafted. {owner_comms.approvers_line()}; then the emails "
            "go out and the paper letters are queued.",
        )
        return redirect("owner_communication", pk=comm.pk)
    elif action in ("held", "cancelled"):
        _flash(
            request,
            lambda: services.set_meeting_status(
                meeting, MeetingStatus(action), actor=request.user, request=request
            ),
            "Meeting canceled and taken off the calendar."
            if action == "cancelled" and meeting.calendar_event_id
            else "Updated.",
        )
        if action == "cancelled" and any(
            elections.called_off(e) for e in meeting.elections.select_related("meeting")
        ):
            messages.info(
                request,
                "The election set for this meeting goes on. Once the new owners' meeting is "
                "scheduled, move the election to it from the election's page.",
            )
    elif action == "minutes" and request.POST.get("how") == "upload":
        form = MinutesUploadForm(request.POST, request.FILES)
        if form.is_valid() and _saved(
            request,
            form,
            lambda: services.upload_minutes(
                meeting,
                file=form.cleaned_data["file"],
                title=form.cleaned_data["title"],
                actor=request.user,
                request=request,
            ),
            "Minutes uploaded and attached.",
        ):
            return redirect(workspace_url(meeting, "minutes"))
        return render_meeting(request, meeting, minutes_form=form, step="minutes")
    elif action == "approve_minutes":
        policy.require(request.user, "minutes.adopt")
        form = ApproveMinutesForm(request.POST)
        if form.is_valid() and _saved(
            request,
            form,
            lambda: services.approve_minutes(
                meeting,
                approved_on=form.cleaned_data["approved_on"],
                note=form.cleaned_data["note"],
                version_id=form.cleaned_data["version"],
                actor=request.user,
                request=request,
            ),
            "Minutes marked approved. Owner packets now include them as approved minutes.",
        ):
            return redirect(workspace_url(meeting, "minutes"))
        return render_meeting(request, meeting, approve_form=form, step="minutes")
    elif action == "minutes":
        doc = get_object_or_404(
            Document.objects.for_user(request.user), pk=_form_id(request.POST.get("document"))
        )
        _flash(
            request,
            lambda: services.attach_minutes(meeting, doc, actor=request.user, request=request),
            "Minutes attached.",
        )
    # Back to the step the action belongs to (decision 3).
    step = {"notice": "notice", "held": "meeting", "cancelled": "meeting"}.get(action, "minutes")
    return redirect(workspace_url(meeting, step))


# --- Resolutions and policies ----------------------------------------------------------


class ResolutionForm(forms.Form):
    kind = forms.ChoiceField(choices=ResolutionKind.choices)
    title = forms.CharField(max_length=200)
    text = forms.CharField(widget=forms.Textarea(attrs={"rows": 5}))
    adopted_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    meeting = forms.ModelChoiceField(
        label="Adopted at meeting",
        queryset=Meeting.objects.none(),
        required=False,
        empty_label="(none)",
    )
    votes_for = forms.IntegerField(min_value=0, initial=0)
    votes_against = forms.IntegerField(min_value=0, initial=0)
    abstentions = forms.IntegerField(min_value=0, initial=0)
    supersedes = forms.ModelChoiceField(queryset=Resolution.objects.none(), required=False)
    citation = forms.CharField(max_length=200, required=False)

    def __init__(self, *args, user, **kwargs):
        kwargs.setdefault("auto_id", "res_%s")
        super().__init__(*args, **kwargs)
        self.fields["supersedes"].queryset = services.in_force()
        # A resolution is shown to every owner, so an executive session is no choice here:
        # its decisions are recorded with its agenda items (#712).
        self.fields["meeting"].queryset = (
            Meeting.objects.for_user(user)
            .exclude(status=MeetingStatus.CANCELLED)
            .exclude(kind=MeetingKind.EXECUTIVE)
        )
        self.fields["meeting"].label_from_instance = lambda m: (
            f"{m.title} · {timezone.localtime(m.starts_at):%b %-d, %Y}"
        )


class ConsentForm(forms.Form):
    title = forms.CharField(max_length=200)
    text = forms.CharField(label="Resolution text", widget=forms.Textarea(attrs={"rows": 6}))
    citation = forms.CharField(
        label="Authority",
        max_length=200,
        required=False,
        help_text="The section that allows action without a meeting, for example Bylaws §4.6.",
    )

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("auto_id", "consent_%s")
        super().__init__(*args, **kwargs)


def _consents_on(request) -> bool:
    from core import features

    return features.enabled("consents", request) and policy.can(request.user, "resolution.record")


def render_resolutions(request, *, form=None, consent_form=None, open_panel=""):
    """Resolutions and policies, with (for the board) the written consents
    waiting for signatures and the form to adopt one by written consent.
    Consent signatures stay their own records: an adopted consent is recorded
    as a resolution by the consent service, never typed in here."""
    from governance.models import ConsentRequest, ConsentState

    user = request.user
    show_all = request.GET.get("all") == "1"
    rows = Resolution.objects.all() if show_all else services.in_force()
    can_record = policy.can(user, "resolution.record")
    consents_on = _consents_on(request)
    initial = {}
    meeting_id = _form_id(request.GET.get("meeting"))
    if can_record and meeting_id:
        meeting = Meeting.objects.for_user(user).filter(pk=meeting_id).first()
        if meeting is not None:
            initial = {"meeting": meeting.pk, "adopted_on": timezone.localdate(meeting.starts_at)}
            open_panel = open_panel or "record"
    if form is None:
        form = ResolutionForm(initial=initial, user=user)
    waiting, past_consents = [], []
    if consents_on:
        consents = list(
            ConsentRequest.objects.unscoped("render resolutions: written consents").all()[:100]
        )
        waiting = [c for c in consents if c.state == ConsentState.OPEN]
        past_consents = [c for c in consents if c.state != ConsentState.OPEN]
    # Unread marks (0.60.0): the same set as the menu's count.
    unread = services.unread_resolution_ids(user, request)
    rows = rows.select_related("supersedes", "meeting")
    told = {}
    if can_record:
        # The board's proof owners were told (0.60.0): the daily summary's
        # send log per resolution.
        from governance.resolution_summary import told_status

        rows = list(rows)
        told = told_status(rows)
    return render(
        request,
        "governance/resolutions.html",
        {
            "rows": rows,
            "unread": unread,
            "told": told,
            "show_all": show_all,
            "form": form,
            "can_record": can_record,
            "consents_on": consents_on,
            "waiting": waiting,
            "past_consents": past_consents,
            "consent_form": consent_form or (ConsentForm() if consents_on else None),
            "open_panel": open_panel or request.GET.get("new", ""),
        },
    )


@login_required
def resolutions(request):
    policy.require(request.user, "resolution.view")
    if request.method != "POST":
        return render_resolutions(request)
    policy.require(request.user, "resolution.record")
    form = ResolutionForm(request.POST, user=request.user)
    if form.is_valid() and _saved(
        request,
        form,
        lambda: services.record_resolution(
            actor=request.user, request=request, **form.cleaned_data
        ),
        "Recorded.",
    ):
        meeting = form.cleaned_data.get("meeting")
        if meeting is not None:
            return redirect("meeting_detail", pk=meeting.pk)
        return redirect("resolutions")
    return render_resolutions(request, form=form, open_panel="record")


def _back_to_resolutions(request, anchor: str):
    query = "?all=1" if request.POST.get("all") == "1" else ""
    return redirect(f"{reverse('resolutions')}{query}#{anchor}")


@login_required
@require_POST
def resolution_mark_read(request, pk):
    """Marks one resolution read for the signed-in login only (0.60.0). One
    it may not see is not found."""
    resolution = get_object_or_404(services.visible_resolutions(request.user), pk=pk)
    services.mark_resolution_read(resolution, request.user, request=request)
    return _back_to_resolutions(request, f"res-{resolution.pk}")


@login_required
def resolution_open(request, pk):
    """The daily summary's link (0.60.0): opening it marks the resolution
    read for the signed-in login and shows it on Resolutions and policies
    (a superseded one under All). One it may not see is not found."""
    resolution = get_object_or_404(services.visible_resolutions(request.user), pk=pk)
    services.mark_resolution_read(resolution, request.user, request=request)
    superseded = not services.in_force().filter(pk=resolution.pk).exists()
    query = "?all=1" if superseded else ""
    return redirect(f"{reverse('resolutions')}{query}#res-{resolution.pk}")


@login_required
@require_POST
def resolutions_mark_all_read(request):
    """Marks every unread resolution read for the signed-in login only."""
    policy.require(request.user, "resolution.view")
    if services.mark_all_resolutions_read(request.user, request=request):
        messages.success(request, "All resolutions and policies marked as read.")
    return _back_to_resolutions(request, "results")


# --- Records requests -------------------------------------------------------------------


@login_required
def records_requests(request):
    can_manage = policy.can(request.user, "records_request.manage")
    can_submit = policy.can(request.user, "records_request.submit")
    if not (can_manage or can_submit):
        policy.require(request.user, "records_request.manage")
    if request.method == "POST":
        policy.require(request.user, "records_request.submit")
        obj = _flash(
            request,
            lambda: services.submit_records_request(
                description=request.POST.get("description", ""), actor=request.user, request=request
            ),
            "Request submitted.",
        )
        return (
            redirect("records_request_detail", pk=obj.pk) if obj else redirect("records_requests")
        )
    from core.scoping import own_records, wants_mine

    rows = RecordsRequest.objects.for_user(request.user).select_related("requester")
    mine = wants_mine(request) or not can_manage
    if mine and can_manage:
        rows = own_records(rows, request.user)
    return render(
        request,
        "governance/records_requests.html",
        {
            "rows": rows,
            "can_submit": can_submit,
            "can_manage": can_manage and not mine,
            "mine": mine,
            # Documents' "Ask to inspect it" opens the form (WT-017).
            "open_form": request.GET.get("new") == "1",
        },
    )


@login_required
def records_request_detail(request, pk):
    obj = get_object_or_404(
        RecordsRequest.objects.for_user(request.user).select_related("requester"), pk=pk
    )
    own = conflicts.page_context(request.user, obj, services.RECORDS)
    actions = services.RECORDS.available(obj, request.user)
    # 0.88.0 (owner 2026-12-08): the staff side sees who asked and their
    # home, and shares portal documents; the requester sees what was shared.
    staff = policy.can(request.user, "records_request.manage") and not own["own_matter"]
    staff_steps = {t.action: t for t in actions if t.action in ("acknowledge", "fulfil", "deny")}
    homes = (
        services.requester_homes([obj.requester_id]).get(obj.requester_id, [])
        if policy.can(request.user, "records_request.manage")
        else []
    )
    shared = services.shared_documents(obj, request.user)
    return render(
        request,
        "governance/records_request_detail.html",
        {
            # Own matters (D65): one's own records request.
            **own,
            "obj": obj,
            # D95: one's own request goes back to My requests.
            "own_request": obj.requester_id == policy.roles_for(request.user).person_id,
            "staff_view": policy.can(request.user, "records_request.manage"),
            "staff": staff,
            "requester_homes": homes,
            "staff_steps": staff_steps,
            # The requester's own steps (Withdraw) through the shared partial.
            "actions": [t for t in actions if t.action not in staff_steps],
            "history": services.RECORDS.history(obj),
            "action_url_name": "records_request_action",
            "shared": shared,
            "offered": [d for d in routine_answers.offered(obj) if d not in shared],
            "shareable": services.shareable_documents(obj, request.user) if staff else [],
            "may_share": staff and obj.state in services.RECORDS_OPEN,
        },
    )


@login_required
@require_POST
def records_request_action(request, pk, action):
    obj = get_object_or_404(RecordsRequest.objects.for_user(request.user), pk=pk)
    if action not in services.RECORDS.transitions:
        raise Http404
    try:
        services.take_records_step(
            obj, action, actor=request.user, note=request.POST.get("note", ""), request=request
        )
    except (services.GovernanceError, WorkflowError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"{services.RECORDS.transitions[action].label}: done.")
    return redirect("records_request_detail", pk=obj.pk)


@login_required
@require_POST
def records_request_share(request, pk):
    """Share a portal document with the request, or take one back."""
    obj = get_object_or_404(RecordsRequest.objects.for_user(request.user), pk=pk)
    policy.require(request.user, "records_request.manage")
    remove = request.POST.get("remove", "")
    if remove:
        try:
            doc_id = int(remove)
        except ValueError:
            raise Http404 from None
        _flash(
            request,
            lambda: services.unshare_document(obj, doc_id, actor=request.user, request=request),
            "Document taken back.",
        )
    else:
        try:
            doc_id = int(request.POST.get("document", ""))
        except ValueError:
            messages.error(request, "Choose a document to share.")
            return redirect("records_request_detail", pk=obj.pk)
        document = Document.objects.for_user(request.user).filter(pk=doc_id).first()
        if document is None:
            messages.error(request, "Choose a document to share.")
            return redirect("records_request_detail", pk=obj.pk)
        _flash(
            request,
            lambda: services.share_document(obj, document, actor=request.user, request=request),
            "Document shared. The person who asked sees it on their request.",
        )
    return redirect("records_request_detail", pk=obj.pk)


# --- Votes ---------------------------------------------------------------------------------


@login_required
def vote_detail(request, pk):
    policy.require(request.user, "vote.view")
    vote = get_object_or_404(Vote, pk=pk)
    if vote.status == "draft" and not policy.can(request.user, "vote.manage"):
        raise Http404  # drafts are invisible, not merely refused
    from governance import amendments

    ballot = amendments.of_vote(vote)
    if ballot is not None:  # one question of an amendment ballot: shown on the ballot
        return redirect(f"{amendments.page_url(ballot)}#amendment-{vote.amendment.position}")
    return _render_vote(request, vote)


def _render_vote(request, vote, *, window_form=None, extend_form=None, status=200):
    from governance import window
    from governance.voting_views import ExtendForm, WindowForm

    can_manage = policy.can(request.user, "vote.manage")
    # No running tallies for anyone while voting is open (D61): results
    # appear once it has closed.
    show_results = vote.status == "closed"
    voters = []
    if show_results and services.can_see_voters(vote, request.user):
        voters = (
            Ballot.objects.unscoped("render vote: ballots")
            .filter(vote=vote)
            .select_related("person", "lot", "option")
        )
    choices = services.ballot_choices_for(vote, request.user)
    if vote.kind == VoteKind.FORMAL:
        services.mark_shared_homes(choices["lots"])  # one ballot per home (0.60.0)
    context = {
        "vote": vote,
        "choices": choices,
        "my_ballots": services.my_ballots(vote, request.user),
        "proxy_meetings": proxy_meetings(request.user),
        "results": services.results(vote) if show_results else None,
        "can_manage": can_manage,
        "voters": voters,
        "window_form": window_form
        or (
            WindowForm(initial=WindowForm.initial_for(vote.opens_at, vote.closes_at))
            if can_manage and vote.status == "draft"
            else None
        ),
        "extend_form": extend_form or ExtendForm(),
        "extend_open": extend_form is not None,
        "who_voted_url": reverse("vote_who_voted_csv", args=[vote.pk])
        if vote.kind == VoteKind.FORMAL
        else "",
    }
    context.update(window.page_context(vote, request.user))
    if vote.amends_bylaws:  # § 5306(a)(6)(ii) (0.95.0, D-STATUTE-0.95)
        from governance import statute_rules

        context.update(statute_rules.amendment_context(vote, request.user))
    # WD-BOARD-020 (warn only): unfinished quorum or pass rules, board only.
    from governance import vote_rules

    context.update(vote_rules.page_context(vote, request.user))
    return render(request, "governance/vote_detail.html", context, status=status)


@login_required
def vote_who_voted_csv(request, pk):
    from governance import window

    policy.require(request.user, "vote.turnout")
    # Aikido PR 232: a question of an amendment ballot shows the board only its
    # turnout until the teller certifies, never which homes voted.
    vote = get_object_or_404(Vote, pk=pk, kind=VoteKind.FORMAL, amendment__isnull=True)
    if vote.status == "draft":
        raise Http404
    return window.export_who_has_voted(vote, actor=request.user, request=request)


@login_required
def ballot_link(request, token):
    from governance import ballot_links

    target = ballot_links.resolve(token, request.user)
    if target is None:
        return render(request, "governance/ballot_link_invalid.html", status=404)
    return redirect(target)


@login_required
@require_POST
# Casting a ballot needs only the signed-in session (D168 withdrew D24/D29's
# re-authentication); a ballot stays a single-use personal link for members.
def vote_action(request, pk, action):
    vote = get_object_or_404(Vote, pk=pk)
    from governance import amendments

    ballot = amendments.of_vote(vote)
    if ballot is not None:
        # An amendment ballot's questions open, close and are cast together,
        # on the ballot's own page.
        messages.error(request, "This is one question of an amendment ballot: use the ballot.")
        return redirect(amendments.page_url(ballot))
    if action == "cast":
        lot = request.POST.get("lot")
        _flash(
            request,
            lambda: services.cast_ballot(
                vote,
                option_id=_form_id(request.POST.get("option")),
                lot_id=_form_id(lot) if lot else None,
                actor=request.user,
                request=request,
            ),
            "Ballot recorded. Ballots cannot be changed.",
        )
    elif action == "open":
        from governance.voting_views import WindowForm

        policy.require(request.user, "vote.manage")
        form = WindowForm(request.POST)
        if form.is_valid():
            try:
                services.open_vote(
                    vote,
                    opens_at=form.cleaned_data["opens_at"],
                    closes_at=form.cleaned_data["closes_at"],
                    actor=request.user,
                    request=request,
                )
            except services.GovernanceError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Vote opened. It closes by itself at its closing time.")
                return redirect("vote_detail", pk=vote.pk)
        return _render_vote(request, vote, window_form=form)
    elif action == "close":
        policy.require(request.user, "vote.manage")
        _flash(
            request,
            lambda: services.close_vote(
                vote, actor=request.user, reason=request.POST.get("reason", ""), request=request
            ),
            "Vote closed.",
        )
    elif action == "extend":
        from governance import window
        from governance.voting_views import ExtendForm

        policy.require(request.user, "vote.manage")
        form = ExtendForm(request.POST)
        if form.is_valid():
            try:
                window.extend(
                    vote,
                    closes_at=form.cleaned_data["closes_at"],
                    reason=form.cleaned_data["reason"],
                    actor=request.user,
                    request=request,
                )
            except window.WindowError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Deadline extended. Owners are told by email.")
                return redirect("vote_detail", pk=vote.pk)
        return _render_vote(request, vote, extend_form=form)
    return redirect("vote_detail", pk=vote.pk)

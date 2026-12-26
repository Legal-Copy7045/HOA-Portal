from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from django.views.decorators.http import require_POST

from arc import appeals, choices, form_files, permits, services, shown, signoffs
from arc import notify as arc_notify
from arc.models import OPEN_STATES, ArcRequest, ArcState, Decision, Position
from arc.signoff_views import asked_of_me_waiting, panel_context
from audit.services import record_event
from community.models import Lot
from core import conflicts, policy
from core.workflow import WorkflowError
from documents import attachments


class _AddressChoice(forms.ModelChoiceField):
    """Owners know their street address, not their lot number."""

    def label_from_instance(self, obj):
        return obj.label


LOCATIONS = choices.LOCATIONS


class ProjectForm(forms.Form):
    """What the owner tells the committee about the project. Kind first, so
    its guidance (drawings, samples...) shows before they start writing."""

    project_types = forms.MultipleChoiceField(
        label="Project type",
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Check every type that applies, for example a patio and a hot tub.",
    )
    title = forms.CharField(
        max_length=200,
        label="Short name for the project",
        help_text="For example: Rear fence, 4 ft black aluminum.",
    )
    description = forms.CharField(
        label="What you plan to do",
        widget=forms.Textarea(attrs={"rows": 5}),
        help_text="Sizes, colors and anything the committee should know.",
    )
    locations = forms.MultipleChoiceField(
        label="Where on your property",
        choices=LOCATIONS,
        widget=forms.CheckboxSelectMultiple,
        help_text="Check every place that applies, for example the side and the back.",
        error_messages={"required": "Check at least one place on your property."},
    )
    location_detail = forms.CharField(max_length=200, required=False, label="If other, where?")
    planned_start = forms.DateField(
        label="Planned start",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    planned_completion = forms.DateField(
        required=False,
        label="Approximate completion",
        widget=forms.DateInput(attrs={"type": "date"}),
    )
    materials = forms.CharField(
        required=False,
        label="Materials and contractors",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Materials (or shrubs) to be installed or removed, quantities, contractors.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        types = services.active_project_types()
        self._types = types
        # A kind with a size rule asks for the size (number and unit).
        self._size_fields: dict[str, str] = {}
        for t in types:
            if t.permit_rule == permits.ABOVE_SIZE and t.permit_threshold:
                fname = f"size_{t.pk}"
                self._size_fields[t.name] = fname
                self.fields[fname] = forms.DecimalField(
                    label=f"{t.name}: size ({t.permit_unit})",
                    required=False,
                    min_value=Decimal("0.01"),
                    max_value=permits.MAX_SIZE,
                    max_digits=8,
                    decimal_places=2,
                    widget=forms.NumberInput(attrs={"step": "any", "inputmode": "decimal"}),
                    help_text=(
                        f"The township asks for a permit above {permits.threshold_text(t)}. "
                        "Your best estimate is fine."
                    ),
                    initial=(self.initial.get("project_sizes") or {}).get(t.name),
                )
        # Guidance and permit rules show under the choice, one line per
        # kind; the ticked kinds only once something is ticked (static/js/forms.js
        # keeps it live; without JavaScript every kind shows until then).
        checked = self._checked_names()
        self.type_notes = [
            {
                "name": t.name,
                "guidance": t.guidance,
                "citation": t.citation,
                "permit": permits.rule_sentence(t),
                "permit_citation": t.permit_citation if t.permit_rule else "",
                "hidden": bool(checked) and t.name not in checked,
            }
            for t in types
            if t.guidance or t.permit_rule
        ]
        self.type_guidance = [(t.name, t.guidance, t.citation) for t in types if t.guidance]
        self.fields["project_types"].required = True
        self.fields["project_types"].error_messages["required"] = (
            "Check at least one type of project."
        )
        if types:
            self.fields["project_types"].choices = [(t.name, t.name) for t in types]
        else:
            # The board retired every type: still a choice, never free text.
            self.fields["project_types"].choices = [("Other", "Other")]

    def _checked_names(self) -> list[str]:
        if self.is_bound:
            raw = (
                self.data.getlist("project_types")
                if hasattr(self.data, "getlist")
                else self.data.get("project_types") or []
            )
            if isinstance(raw, str):
                raw = [raw]
            return [n for n in raw if n]
        return list(self.initial.get("project_types") or [])

    @property
    def size_items(self):
        checked = self._checked_names()
        return [
            {"name": name, "field": self[fname], "hidden": bool(checked) and name not in checked}
            for name, fname in self._size_fields.items()
        ]

    def permit_hint(self):
        """What the township permit rules say about what is ticked now (shown
        again with the form when it is edited or has an error)."""
        names = self._checked_names()
        if self.is_bound:
            sizes = {n: self.data.get(f) for n, f in self._size_fields.items()}
        else:
            sizes = self.initial.get("project_sizes") or {}
        return permits.summarize(names, sizes, {t.name: t for t in self._types if t.permit_rule})

    def clean(self):
        data = super().clean()
        if "other" not in (data.get("locations") or []):
            data["location_detail"] = ""
        start, end = data.get("planned_start"), data.get("planned_completion")
        if start and end and end < start:
            self.add_error("planned_completion", "Completion cannot be before the start.")
        # The sizes become one value, {kind: size}, for the kinds ticked.
        chosen = data.get("project_types") or []
        sizes = {}
        for name, fname in self._size_fields.items():
            value = data.pop(fname, None)
            if name not in chosen:
                continue
            if value is None:
                if not self.has_error(fname):
                    self.add_error(fname, f"Enter the approximate size of the {name.lower()}.")
            else:
                sizes[name] = str(value)
        data["project_sizes"] = sizes
        return data


# Nobody records an approval they didn't choose (issue 694): the outcome starts empty.
NO_OUTCOME = ("", "Choose…")
CHOOSE_OUTCOME = {"required": "Choose an outcome first. Nothing was recorded."}


class PermitDecisionForm(forms.Form):
    """D119: the committee's check of the uploaded township permit."""

    outcome = forms.ChoiceField(
        error_messages=CHOOSE_OUTCOME,
        choices=[
            NO_OUTCOME,
            (ArcState.APPROVED, "Permit confirmed: approve the project"),
            ("returned", "Return to the owner: not the permit asked for (they upload another)"),
            (ArcState.DENIED, "Deny"),
        ],
    )
    reasons = forms.CharField(
        required=False,
        label="Comments for the owner",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Needed to return or deny: what is wrong with what was uploaded.",
    )
    citation = forms.CharField(
        max_length=200,
        required=False,
        label="Governing section (needed to deny)",
        help_text="E.g. Declaration Article VI. Not needed to confirm the permit.",
    )


class NewRequestForm(ProjectForm):
    lot = _AddressChoice(queryset=Lot.objects.none(), label="Property", empty_label="Choose...")

    field_order = ["lot", *ProjectForm.base_fields]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        lots = Lot.objects.for_user(user).filter(pk__in=policy.roles_for(user).owned_lot_ids)
        self.fields["lot"].queryset = lots
        self.only_lot = lots.first() if lots.count() == 1 else None
        if self.only_lot:
            # One home (nearly everyone): no dropdown, the address is shown as text.
            self.fields["lot"].widget = forms.HiddenInput()
            self.fields["lot"].initial = self.only_lot.pk


class DecisionForm(forms.Form):
    outcome = forms.ChoiceField(
        error_messages=CHOOSE_OUTCOME,
        choices=[
            NO_OUTCOME,
            (ArcState.APPROVED, "Approve"),
            (ArcState.APPROVED_WITH_CONDITIONS, "Approve with conditions"),
            # D119: conditional on the township permit(s) named in conditions.
            (ArcState.APPROVED_PENDING_PERMIT, "Approve pending township permit"),
            (ArcState.DENIED, "Deny"),
            # Owner 2026-12-01: back to the owner for changes (not a decision).
            (services.SEND_BACK, "Send back for changes"),
        ],
    )
    conditions = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Needed to approve with conditions: the owner reads them in the letter.",
    )
    # Owner 2026-12-12: the permits an approval pending the township permit
    # asks for have their own box, shown only with that choice (it was the
    # unlabelled "Conditions" box before). Stored as the decision's conditions.
    permits_needed = forms.CharField(
        required=False,
        label="Township permit(s) the owner must still upload",
        widget=forms.Textarea(attrs={"rows": 2}),
    )
    reasons = forms.CharField(
        required=False,
        label="Reasons or comments (the owner reads them)",
        widget=forms.Textarea(attrs={"rows": 3}),
        # Every matching vote's words go on the decision and in the letter
        # (services._combined), an approval's too.
        help_text=(
            "Sent to the owner with the decision, an approval too, and can't be changed once it "
            "is decided. Required to deny or to send back. For reviewers only, use the private "
            "opinion below or an internal note under Messages."
        ),
    )
    citation = forms.CharField(
        max_length=200,
        required=False,
        label="Governing section (needed to deny)",
        help_text="E.g. Declaration Article VI. Not needed to approve.",
    )
    affects_neighbors = forms.BooleanField(
        required=False,
        label="Ask the neighbors again after the owner's changes",
        help_text=(
            "Only when sending back for changes: check it if the changes you ask for affect the "
            "neighbors (a new location or size, for example). When the owner resubmits, the "
            "neighbors are asked to acknowledge the changed project before the committee reviews "
            "it again."
        ),
    )
    at_meeting = forms.CharField(
        max_length=200,
        required=False,
        label="Board meeting minutes or resolution",
        help_text="You are voting at the board meeting this request was referred to.",
    )

    def __init__(self, *args, needs_minutes: bool = False, permit_state=None, **kwargs):
        super().__init__(*args, **kwargs)
        _minutes_field(self, needs_minutes)
        self.fields["permits_needed"].help_text = _permits_help(permit_state)

    def clean(self):
        data = super().clean()
        # One stored field: the permits named are the decision's conditions.
        permits_needed = data.pop("permits_needed", "")
        outcome = data.get("outcome")
        if outcome == ArcState.APPROVED_PENDING_PERMIT:
            data["conditions"] = permits_needed
        elif outcome != ArcState.APPROVED_WITH_CONDITIONS:
            # A box hidden with its outcome never carries text into another vote.
            data["conditions"] = ""
        return data


def _vote_initial(vote, *, agree=None) -> dict:
    """What the vote form starts on: the person's own vote and its words when
    they change it, or the outcome and conditions of the vote they agree with."""
    if agree is not None:
        start = {"outcome": agree.outcome, "conditions": agree.conditions}
    elif vote is not None:
        start = {
            "outcome": vote.outcome,
            "conditions": vote.conditions,
            "reasons": vote.reasons,
            # Only a denial's own: other votes keep the review period's section, which a
            # vote changed to a denial must never cite by itself (#684).
            "citation": vote.citation if vote.outcome == ArcState.DENIED else "",
            "affects_neighbors": vote.affects_neighbors,
            "at_meeting": vote.at_board_meeting,
        }
    else:
        return {}
    if start["outcome"] == ArcState.APPROVED_PENDING_PERMIT:
        start["permits_needed"] = start.pop("conditions")
    return start


def _split_votes(votes, mine) -> str:
    """Why the votes don't match and what to do, when the outcomes differ."""
    if len({v.outcome for v in votes}) < 2:
        return ""
    if len(votes) == 2 and mine is not None:
        return (
            "You two chose different outcomes. Change your vote, or talk it over in Messages with "
            "an internal note, which the owner doesn't see."
        )
    return (
        "The votes so far chose different outcomes. They count together only when they are the "
        "same: a reviewer can change their vote, or talk it over in Messages with an internal "
        "note, which the owner doesn't see."
    )


def _permits_help(permit_state) -> str:
    """What the permits box says, from the request's permit status (D172)."""
    base = "The owner reads this in the conditional approval letter."
    if not permit_state:
        return base
    # The form shows help text as markup (templates/django/forms/field.html):
    # project-type names and file names are typed by people, so escape them
    # (full check 2026-12-17 EXP-001).
    names = ", ".join(escape(n) for n in permit_state["names"])
    files = ", ".join(escape(f.original_filename) for f in permit_state["files"] if f.counts)
    if permit_state["missing"]:
        text = (
            "Leave blank to ask for the permit the board's rules require: "
            + ", ".join(escape(m) for m in permit_state["missing"])
            + "."
        )
        if files:
            text += f" Already on file: {files}."
        return f"{text} {base}"
    if permit_state["required"]:
        return (
            f"The permit the board requires for {names} is already on file ({files}), so "
            "you can choose Approve instead. Use this only to ask for another permit."
        )
    return f"The board's rules do not require a permit for this project: name it here. {base}"


def _minutes_field(form, needs_minutes: bool) -> None:
    """Owner 2026-12-09 (0.88.0): the minutes field shows only to someone
    whose vote is cast at a board meeting (a board member on a referred
    request); a committee member's form never asks for it. Bound forms keep
    the field so the service decides."""
    if form.is_bound:
        return
    if needs_minutes:
        form.fields["at_meeting"].required = True
    else:
        del form.fields["at_meeting"]


class AppealForm(forms.Form):
    outcome = forms.ChoiceField(
        error_messages=CHOOSE_OUTCOME,
        choices=[
            NO_OUTCOME,
            (ArcState.APPROVED, "Approve"),
            (ArcState.APPROVED_WITH_CONDITIONS, "Approve with conditions"),
            (ArcState.DENIED, "Deny"),
        ],
    )
    conditions = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Needed to approve with conditions: the owner reads them in the letter.",
    )
    reasons = forms.CharField(
        label="Reasons (the owner reads them)",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "Sent to the owner with the decision, whatever it is, and can't be changed once it is "
            "decided. For the board and reviewers only, use an internal note under Messages."
        ),
    )
    citation = forms.CharField(
        max_length=200, required=False, help_text="Governing section, e.g. Declaration Article VI"
    )
    at_meeting = forms.CharField(
        max_length=200,
        required=False,
        label="Board meeting minutes or resolution",
        help_text="You are voting at the board meeting this appeal was referred to.",
    )

    def __init__(self, *args, needs_minutes: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        _minutes_field(self, needs_minutes)


def _affected_value(req) -> str:
    """The affected homes as the picker shows them: "address; address" (D96)."""
    from community.home_picker import picker_values
    from core.scoping import system_access

    with system_access("affected homes for intake form"):
        lots = sorted(req.affected_lots.all(), key=lambda lot: lot.sort_key)
    return picker_values(lots)


def _affected_labels(req) -> list[str]:
    from core.scoping import system_access

    with system_access("affected homes for intake form"):
        return [lot.label for lot in req.affected_lots.all()]


def _get(request, pk):
    return get_object_or_404(ArcRequest.objects.for_user(request.user), pk=pk)


@login_required
def arc_list(request):
    can_submit = policy.can(request.user, "arc.submit")
    can_view_all = policy.can(request.user, "arc.view_all")
    if not (can_submit or can_view_all):
        policy.require(request.user, "arc.view_all")
    form = NewRequestForm(request.POST or None, user=request.user)
    if request.method == "POST":
        policy.require(request.user, "arc.submit")
        if form.is_valid():
            try:
                req = services.create_request(
                    actor=request.user, request=request, **form.cleaned_data
                )
            except services.ArcError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(
                    request,
                    f"Request #{req.pk} is saved as a draft. Next, add plans or photos, "
                    "then send it on (the steps are below).",
                )
                return redirect(reverse("arc_detail", args=[req.pk]) + "#steps")
        # Invalid: the page is shown again with what was typed, a summary at
        # the top of the form and the errors beside each field.
    from core.lists import csv_response, filter_list, paginate, wants_csv
    from core.scoping import own_records, wants_mine

    mine = wants_mine(request) or not can_view_all
    rows = ArcRequest.objects.for_user(request.user).select_related("lot")
    if mine and can_view_all:
        rows = own_records(rows, request.user)
    # WD-BOARD-028: the review queue opens on what needs action, soonest
    # decision first, with who each one waits on; closed ones under a filter.
    action = not mine and request.GET.get("show", "action") == "action"
    rows, tools = filter_list(
        request,
        rows,
        date_field="created_at",
        open_states=OPEN_STATES,
    )
    if not mine:
        tools["action_filter"] = True
    # Township permits (0.73.0, D172): reviewers can show only the requests the
    # board requires a permit for (a missing size counts). "likely" is the
    # 0.73.0 spelling of the same filter.
    permit_filter = not mine and request.GET.get("permit") in ("likely", "required")
    tools["permit"] = "likely" if permit_filter else ""
    if action:
        rows = rows.filter(state__in=services.NEEDS_ACTION).order_by(
            F("review_due_on").asc(nulls_last=True), "created_at"
        )
        tools["show"] = "action"
    if permit_filter:
        rows = rows.filter(pk__in=services.permit_required_ids(rows))
    if wants_csv(request) and can_view_all and not mine:
        rules = services.permit_rules()
        return csv_response(
            request,
            "arc-requests",
            [
                "Address",
                "Number",
                "Project",
                "Type",
                "Size given",
                "Township permit",
                "Where",
                "Status",
                "Decision due",
                "Created",
            ],
            (
                [
                    r.lot.label,
                    f"ARC-{r.pk}",
                    r.title,
                    r.types_display,
                    "; ".join(services.size_lines(r, rules)),
                    ("Permit on file" if r.permit_on_file else "Permit required")
                    if r.permit_summary.required
                    # 0.81.0: advice only, never a requirement.
                    else "Permit sometimes needed (advice shown to the owner)"
                    if r.permit_summary.check
                    else "",
                    r.locations_display,
                    shown.label(r),
                    shown.decision_due(r) or "",
                    timezone.localdate(r.created_at),
                ]
                for r in services.with_permit_hints(rows.select_related("lot"))
            ),
            audit_kind="arc",
        )
    page = paginate(request, rows)
    rows = services.with_permit_hints(page.object_list) if not mine else page.object_list
    if not mine:
        for r in rows:
            r.waiting_on = services.waiting_on(r)
        objecting = signoffs.open_objections(
            r.pk for r in rows if r.state in signoffs.OBJECTION_STATES
        )
        for r in rows:
            # Never pointed out to someone recused from the request.
            if r.pk in objecting and not services.is_recused(request.user, r):
                r.objections = objecting[r.pk]
    return render(
        request,
        "arc/list.html",
        {
            "rows": rows,
            "form": form,
            "can_submit": can_submit and mine,
            "can_view_all": can_view_all,
            "mine": mine,
            "page": page,
            "tools": tools,
            "can_export": can_view_all and not mine,
            # Owner side: tabs "Mine" / "Asked of me" (neighbor acknowledgements).
            "arc_tab": "mine" if mine and can_submit else "",
            "asked_count": asked_of_me_waiting(request.user) if mine and can_submit else 0,
        },
    )


# Steps the owner sends from the draft checklist rather than "Next steps".
CHECKLIST_ACTIONS = {"submit", "request_acknowledgements"}

# What the owner (or the board) is told after each step, in plain sentences.
DONE_MESSAGES = {
    "submit": "Sent to the committee. We'll email you when there's a decision.",
    "request_acknowledgements": (
        "Sent to your neighbors. When they have all responded, your request goes to "
        "the committee automatically."
    ),
    "withdraw": "Your request has been withdrawn.",
    "appeal": "Your appeal has been sent to the board.",
    "accept": "Marked complete. The committee's review period has started.",
    "return_incomplete": "Returned to the owner as incomplete, with your note.",
    "complete": "The project is marked as complete.",
}


def _files(req):
    """Plans and photos, with a thumbnail for images the scanner has cleared."""
    from documents.services import scan_allows_download

    # Permit uploads (D172) are kept apart: they have their own section.
    files = list(
        attachments.attachments_for(req)
        .exclude(label__startswith=services.PERMIT_LABEL)
        .exclude(pk__in=services.removed_file_ids(req))
    )
    for f in files:
        f.thumbnail = f.content_type.startswith("image/") and scan_allows_download(
            attachments.current_scan(f)
        )
    return files


def _removed_files(req) -> list:
    """Plans and photos the applicant took off the draft (0.88.0): named with
    the date, never opened from the request any more."""
    from arc.models import ArcFileRemoval
    from core.scoping import system_access

    with system_access("arc removed files"):
        return list(
            ArcFileRemoval.objects.filter(request=req)
            .select_related("attachment")
            .order_by("removed_at", "pk")
        )


# Upload areas (owner 2026-12-09): a refused upload's error is shown beside
# the control that failed (and in the summary at the top), and the page
# opens at that area.
UPLOAD_FILES, UPLOAD_PERMIT = "upload-files", "upload-permit"
UPLOAD_ANCHORS = {UPLOAD_FILES: "arc-files", UPLOAD_PERMIT: "permit"}


def _back_to(req, area: str, request=None):
    anchor = UPLOAD_ANCHORS[area]
    if request is not None and request.POST.get("back") == "add-files":
        anchor = "add-files"  # the draft's checklist upload
    return redirect(reverse("arc_detail", args=[req.pk]) + "#" + anchor)


def _checklist(req, user, actions, files, signoff) -> dict | None:
    """Draft only, for an owner of the lot: describe, add files, neighbors,
    send. The step that sends it is the one the workflow allows now."""
    if not services.can_edit(user, req):
        return None
    send = next((t for t in actions if t.action in CHECKLIST_ACTIONS), None)
    blocked = {
        t.action: reason
        for t, reason in services.ARC.blocked(req, user)
        if t.action in CHECKLIST_ACTIONS
    }
    return {
        "has_files": bool(files),
        "neighbors_waiting": signoff["counts"].get("pending", 0),
        "send": send,
        "blocked_reason": None if send else next(iter(blocked.values()), None),
    }


@login_required
def arc_detail(request, pk):
    req = _get(request, pk)
    user = request.user
    actions = [
        t for t in services.ARC.available(req, user) if t.action not in services.DECISION_ACTIONS
    ]
    # Owner 2026-12-01: decisions need matching votes; too few people who may
    # decide refers the request to the next board meeting.
    stage = (
        services.VoteStage.APPEAL
        if req.state == ArcState.APPEAL
        else services.VoteStage.REVIEW
        if req.state == ArcState.IN_REVIEW
        else None
    )
    staff_view = policy.can(user, "arc.view_all") and not services.is_recused(user, req)
    # 0.88.0 review (B1): who may cast the next vote, counting a request
    # that vote would refer to the board meeting as referred already.
    eligible = services.voting_ids(req, stage) if stage and staff_view else set()
    mine = agree = None
    vote_tally = (
        {
            "need": services.required_votes(req, stage),
            "votes": services.mark_condition_splits(services.votes_now(req, stage)),
            "referred": req.referred_stage == stage,
        }
        if stage and staff_view
        else None
    )
    if vote_tally is not None:
        # WD-BOARD-010 (0.68.0): the decision panel's "votes so far": the
        # largest group of matching votes, and this person's own vote.
        votes = vote_tally["votes"]
        vote_tally["best"] = max(
            (sum(1 for o in votes if services.votes_match(o, v)) for v in votes), default=0
        )
        vote_tally["mine"] = next((v for v in votes if v.voter_id == user.pk), None)
        mine = vote_tally["mine"]
        vote_tally["split"] = _split_votes(votes, mine)
        # One press for the same words (issue 694). A vote that must carry more than the
        # conditions (the meeting's minutes, the board's reasons on an appeal) opens the
        # form filled in instead.
        for v in votes:
            v.can_agree = (
                bool(v.conditions)
                and user.pk in eligible
                and v.voter_id != user.pk
                and not (mine is not None and services.votes_match(v, mine))
            )
        vote_tally["agree_on_form"] = stage == services.VoteStage.APPEAL or (
            services.needs_meeting_reference(req, stage, user)
        )
        asked = request.GET.get("agree", "")
        agree = next((v for v in votes if v.can_agree and str(v.pk) == asked), None)
    can_decide = req.state == ArcState.IN_REVIEW and user.pk in eligible
    can_decide_permit = (
        req.state == ArcState.PERMIT_REVIEW
        and policy.can(user, "arc.decide")
        and not services.is_recused(user, req)
    )
    can_decide_appeal = req.state == ArcState.APPEAL and user.pk in eligible
    # Own matters (D65): a recused person (their own home's request, or an
    # affected neighbor's) sees the homeowner's page, without the Board badge.
    own = conflicts.page_context(user, req)
    can_attach = (services.owns_lot(user, req) and req.state in services.OWNER_EDIT_STATES) or (
        policy.can(user, "arc.intake")
        and not own["own_matter"]
        and req.state not in (ArcState.COMPLETED, ArcState.WITHDRAWN)
    )
    # D172: the township permits section shows only while the board requires a
    # permit (or the committee asked for one); uploads already made stay listed.
    permit_state = services.permit_status(req)
    size_items = (
        [
            {"kind": k, "value": (req.project_sizes or {}).get(k.name, "")}
            for k in services.size_kinds(req)
        ]
        if services.owns_lot(user, req)
        and policy.can(user, "arc.submit")
        and req.state in services.SIZE_STATES - services.OWNER_EDIT_STATES
        else []
    )
    owner_can_upload = (
        services.owns_lot(user, req)
        and policy.can(user, "arc.submit")
        and req.state in services.PERMIT_UPLOAD_STATES
    )
    can_upload_permit = owner_can_upload and (
        permit_state["required"] or req.state in services.PERMIT_STATES
    )
    staff_permit_view = staff_view and not own["own_matter"]
    show_permit_section = bool(
        can_upload_permit
        or can_decide_permit
        or (staff_permit_view and (permit_state["required"] or permit_state["files"]))
        or (
            permit_state["files"]
            and (permit_state["required"] or req.state in services.PERMIT_STATES)
        )
    )
    panel = panel_context(user, req)
    from arc import paper_views

    panel.update(paper_views.panel_context(user, req))
    files = _files(req)
    checklist = _checklist(req, user, actions, files, panel["signoff"])
    if checklist:
        actions = [t for t in actions if t.action not in CHECKLIST_ACTIONS]
    blocked = [
        (t, reason)
        for t, reason in services.ARC.blocked(req, user)
        if t.action not in services.DECISION_ACTIONS
        and not (checklist and t.action in CHECKLIST_ACTIONS)
    ]
    roles = policy.roles_for(user)
    deliberation = services.deliberation(req, user)
    from arc import approval_notice

    panel.update(approval_notice.page_context(user, req))
    # 0.75.0 item layout: a card goes in the item-top when it holds the
    # viewer's next step (acknowledging an approval, stopping reminders the
    # board was told about; uploading the permit after an approval pending
    # it, or checking it), otherwise with the details beside the conversation.
    # Owner 2026-12-12 (D-ARC-APPEAL): an acknowledgment to do goes front and
    # centre instead (main column, after the description), and the next steps
    # and the permit card follow it there (templates/arc/detail.html).
    # Owner 2026-12-14: "Submit all Permits" sits in the permit box, blue.
    submit_permit_step = next((t for t in actions if t.action == "submit_permit"), None)
    # D-APPEAL-CLEAR (owner 2026-12-24): the appeal has a section of its own.
    appeal_step = next((t for t in actions if t.action == "appeal"), None)
    actions = [t for t in actions if t.action not in ("submit_permit", "appeal")]
    # Until a permit is uploaded the button shows there disabled, with the
    # reason, rather than in What do you want to do?.
    submit_permit_blocked = next((r for t, r in blocked if t.action == "submit_permit"), "")
    blocked = [(t, r) for t, r in blocked if t.action != "submit_permit"]
    # The recusal note is for a step barred as one's own matter, never for an
    # owner's own step that is merely not ready yet.
    own_blocked = any(isinstance(r, conflicts.OwnMatter) for _, r in blocked)
    approval_top = bool(panel.get("can_acknowledge") or panel.get("can_stop_reminders"))
    permit_top = bool(
        can_decide_permit or (can_upload_permit and req.state == ArcState.APPROVED_PENDING_PERMIT)
    )
    return render(
        request,
        "arc/detail.html",
        {
            **panel,
            **own,
            "obj": req,
            "actions": actions,
            "submit_permit_step": submit_permit_step,
            "permits_requested": services.permits_requested(req)
            if req.state in services.PERMIT_STATES
            else "",
            "blocked_steps": blocked,
            "own_note_hidden": not own_blocked,
            "submit_permit_blocked": submit_permit_blocked,
            "checklist": checklist,
            "can_edit": services.can_edit(user, req),
            "owner_view": req.lot_id in roles.owned_lot_ids or not policy.can(user, "arc.view_all"),
            "history": services.ARC.history(req),
            "action_url_name": "arc_action",
            "decisions": req.decisions.all(),
            "decision_notices": approval_notice.decision_notices(req),
            "decision_delivery": arc_notify.delivery_for(req, user),
            "decision_unsent": arc_notify.unsent_for(req, user),
            "files": files,
            # Whether the printed paper form has anything behind it (arc.form_files).
            "signoff_has_plans": any(form_files.prints(f) for f in files),
            "revisions": req.revisions.all(),
            "can_attach": can_attach,
            "deliberation": deliberation,
            "my_position": next((v for v in deliberation or () if v.reviewer_id == user.pk), None),
            "recused": services.is_recused(user, req) and policy.can(user, "arc.view_all"),
            "can_decide": can_decide,
            "vote_tally": vote_tally,
            "can_resubmit": req.state == ArcState.CHANGES_REQUESTED
            and services.may_resubmit(req, user),
            "resubmit_by": services.resubmit_by(req),
            "changes_comments": services.changes_requested_comments(req)
            if req.state == ArcState.CHANGES_REQUESTED
            else "",
            "can_decide_appeal": can_decide_appeal,
            "can_decide_permit": can_decide_permit,
            "appeal_form": AppealForm(
                initial=_vote_initial(mine, agree=agree),
                needs_minutes=bool(
                    can_decide_appeal and services.needs_meeting_reference(req, stage, user)
                ),
            ),
            "permit_form": PermitDecisionForm(),
            "can_upload_permit": can_upload_permit,
            "permit_state": permit_state,
            "size_items": size_items,
            "size_lines": permit_state["sizes"],
            "permit_kinds": permit_state["names"] or req.type_names,
            "staff_permit_view": staff_permit_view,
            "show_permit_section": show_permit_section,
            "approval_top": approval_top,
            "appeal_step": appeal_step,
            "appeal_days_left": (req.appeal_by - timezone.localdate()).days
            if appeal_step and req.appeal_by
            else None,
            "appeal_filed": appeals.filed(req) if req.state == ArcState.APPEAL else None,
            "permit_top": permit_top,
            "decision_form": DecisionForm(
                initial=_vote_initial(mine, agree=agree),
                needs_minutes=bool(
                    can_decide and services.needs_meeting_reference(req, stage, user)
                ),
                permit_state=permit_state,
            ),
            "voters": services.voters(req, stage, viewer=user) if vote_tally is not None else [],
            "may_remind": vote_tally is not None and services.may_send_reminders(user, req),
            "can_remove_files": services.may_remove_files(user, req),
            "removed_files": _removed_files(req),
            "positions": Position.choices,
            "can_set_affected": policy.can(user, "arc.intake")
            and not own["own_matter"]
            and req.state in (ArcState.SUBMITTED, ArcState.IN_REVIEW),
            "affected": _affected_value(req),
            "affected_labels": _affected_labels(req),
        },
    )


@login_required
def arc_edit(request, pk):
    """The owner corrects their draft (title, description, dates...)."""
    req = _get(request, pk)
    if not services.can_edit(request.user, req):
        raise PermissionDenied
    initial = {f: getattr(req, f) for f in services.EDITABLE_FIELDS}
    initial["project_types"] = req.type_names
    initial["project_sizes"] = dict(req.project_sizes or {})
    initial["locations"] = req.location_codes
    form = ProjectForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            services.edit_request(req, actor=request.user, request=request, **form.cleaned_data)
        except services.ArcError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Your changes are saved.")
            return redirect("arc_detail", pk=req.pk)
    return render(request, "arc/edit.html", {"obj": req, "form": form})


@login_required
@require_POST
def arc_action(request, pk, action):
    req = _get(request, pk)
    try:
        if action == "resubmit":
            # Owner 2026-12-01: back into review, or to the neighbors first.
            services.resubmit(req, actor=request.user, request=request)
        else:
            services.assert_decision_action_not_generic(action)
            if action not in services.ARC.transitions:
                raise WorkflowError("Unknown action.")
            # A browser counts a line break as one character and sends two.
            note = request.POST.get("note", "").replace("\r\n", "\n").strip()
            if action == "appeal" and len(note) > 4000:
                raise WorkflowError(
                    "Your reason is too long (4,000 characters at most). Shorten it and send "
                    "it again."
                )
            services.ARC.apply(req, action, actor=request.user, note=note, request=request)
    except WorkflowError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            DONE_MESSAGES.get(action, f"{services.ARC.transitions[action].label}: done."),
        )
    return redirect("arc_detail", pk=req.pk)


@login_required
@require_POST
def arc_decide(request, pk, kind):
    req = _get(request, pk)
    form = (AppealForm if kind == "appeal" else DecisionForm)(request.POST)
    back = reverse("arc_detail", args=[req.pk]) + "#vote"
    agree = request.POST.get("agree_with", "") if kind != "appeal" else ""
    if not agree and not form.is_valid():
        chosen = form.errors.get("outcome")
        messages.error(request, chosen[0] if chosen else "Check the decision form.")
        return redirect(back)
    data = {} if agree else form.cleaned_data
    if data and data["outcome"] != ArcState.DENIED:
        # The form started on the section of their denial: it never goes with another outcome.
        stage = services.VoteStage.APPEAL if kind == "appeal" else services.VoteStage.REVIEW
        mine = [v for v in services.votes_now(req, stage) if v.voter_id == request.user.pk]
        if any(v.outcome == ArcState.DENIED and v.citation == data["citation"] for v in mine):
            data["citation"] = ""
    try:
        if agree:
            result = services.agree_with_vote(req, agree, actor=request.user, request=request)
        elif kind == "appeal":
            result = services.decide_appeal(req, actor=request.user, request=request, **data)
        else:
            result = services.decide(req, actor=request.user, request=request, **data)
    except (services.ArcError, WorkflowError) as exc:
        messages.error(request, str(exc))
        return redirect(back)
    req.refresh_from_db()
    if result:
        messages.success(request, "Decision made. The decision letter is ready.")
    elif req.state == ArcState.CHANGES_REQUESTED:
        messages.success(request, "Sent back to the owner with your comments.")
    elif req.state == ArcState.APPROVED_PENDING_PERMIT:
        # 0.108 review BUG-002: the vote already returned it to the owner.
        messages.success(
            request,
            "Returned to the owner to upload the township permit. A committee member "
            "checks it once it is in.",
        )
    else:
        messages.success(
            request,
            f"Your vote is recorded ({result.have} of {result.need}). The decision takes "
            "effect when enough members not recused agree"
            + (
                ". You chose the same decision with different conditions, and votes match only "
                "when the conditions are the same: press Agree with these conditions on the "
                "other vote, or talk it over in Messages with an internal note, which the owner "
                "doesn't see."
                if result.conditions_differ
                else "."
            ),
        )
    # After a vote: the decision panel at the top (votes so far); a refused or
    # invalid vote goes back to the form itself, under the description.
    return redirect(reverse("arc_detail", args=[req.pk]) + "#decide")


@login_required
@require_POST
def arc_permit(request, pk):
    """D119: the owner uploads the township permit(s) (scanned, private)."""
    req = _get(request, pk)
    if not (services.owns_lot(request.user, req) and policy.can(request.user, "arc.submit")):
        raise Http404  # a tenant, a former owner, another home or staff: not theirs to upload
    uploads = request.FILES.getlist("file")
    if not uploads:
        messages.error(request, "Choose the permit file(s) to upload.", extra_tags=UPLOAD_PERMIT)
        return _back_to(req, UPLOAD_PERMIT)
    try:
        added = services.add_permit_files(
            req,
            uploads,
            actor=request.user,
            request=request,
            kind=request.POST.get("kind", ""),
            error_tags=UPLOAD_PERMIT,
        )
    except services.ArcError as exc:
        messages.error(request, str(exc), extra_tags=UPLOAD_PERMIT)
    else:
        if added:
            messages.success(
                request, "Permit uploaded. Send it to the committee when every permit is there."
            )
    return _back_to(req, UPLOAD_PERMIT)


@login_required
@require_POST
def arc_size(request, pk):
    """D172: the owner gives or corrects a size while the request is open and
    before a decision (each change is kept as a revision)."""
    req = _get(request, pk)
    if not (services.owns_lot(request.user, req) and policy.can(request.user, "arc.submit")):
        raise Http404
    rules = {t.pk: t.name for t in services.size_kinds(req)}
    sizes = {name: request.POST.get(f"size_{pk_}", "") for pk_, name in rules.items()}
    try:
        services.set_project_sizes(req, sizes, actor=request.user, request=request)
    except services.ArcError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "The size is saved. The committee sees it.")
    return redirect("arc_detail", pk=req.pk)


@login_required
@require_POST
def arc_permit_decide(request, pk):
    """D119: the committee confirms the permit (full approval), returns it
    or denies the request."""
    req = _get(request, pk)
    form = PermitDecisionForm(request.POST)
    if not form.is_valid():
        chosen = form.errors.get("outcome")
        messages.error(request, chosen[0] if chosen else "Check the permit form.")
        return redirect("arc_detail", pk=req.pk)
    try:
        decision = services.decide_permit(
            req, actor=request.user, request=request, **form.cleaned_data
        )
    except (services.ArcError, WorkflowError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            "Permit returned to the owner with your reasons."
            if decision is None
            else "Decision recorded. The decision letter is ready.",
        )
    return redirect("arc_detail", pk=req.pk)


@login_required
@require_POST
def arc_position(request, pk):
    req = _get(request, pk)
    try:
        services.record_position(
            req,
            position=request.POST.get("position", ""),
            comment=request.POST.get("comment", ""),
            actor=request.user,
            request=request,
        )
    except services.ArcError as exc:
        messages.error(request, str(exc))
    return redirect("arc_detail", pk=req.pk)


@login_required
@require_POST
def arc_attach(request, pk):
    req = _get(request, pk)
    # The owner adds files to their draft; intake adds them while the request
    # is open, and never to a request they are recused from (review A5).
    by_owner = services.owns_lot(request.user, req) and req.state in services.OWNER_EDIT_STATES
    allowed = by_owner or (
        policy.can(request.user, "arc.intake")
        and req.state in services.AFFECTED_LOTS_STATES
        and not services.is_recused(request.user, req)
    )
    uploads = request.FILES.getlist("file")
    if not allowed:
        messages.error(
            request,
            "Files can be added to a draft by the owner, or by intake.",
            extra_tags=UPLOAD_FILES,
        )
        return _back_to(req, UPLOAD_FILES, request)
    if not uploads:
        messages.error(request, "Choose the file(s) to add.", extra_tags=UPLOAD_FILES)
        return _back_to(req, UPLOAD_FILES, request)
    label = request.POST.get("label", "")
    if by_owner:
        # Through the service, so the neighbors are asked again (BUG-001).
        try:
            services.add_owner_files(
                req,
                uploads,
                actor=request.user,
                request=request,
                label=label,
                error_tags=UPLOAD_FILES,
            )
        except services.ArcError as exc:
            messages.error(request, str(exc), extra_tags=UPLOAD_FILES)
    else:
        try:
            services.check_plain_label(label)
        except services.ArcError as exc:
            messages.error(request, str(exc), extra_tags=UPLOAD_FILES)
        else:
            attachments.attach_many(
                request, req, uploads, actor=request.user, label=label, error_tags=UPLOAD_FILES
            )
    return _back_to(req, UPLOAD_FILES, request)


@login_required
@require_POST
def arc_file_remove(request, pk, file_id):
    """Owner 2026-12-09: the applicant takes a wrongly uploaded plan or
    photo off their draft (an append-only removal; the file is kept)."""
    req = _get(request, pk)
    try:
        removed = services.remove_file(req, file_id, actor=request.user, request=request)
    except services.ArcError as exc:
        messages.error(request, str(exc), extra_tags=UPLOAD_FILES)
    else:
        messages.success(request, f"Removed {removed.original_filename} from your request.")
        if removed.asked_again:
            messages.info(
                request,
                "The neighbors acknowledged the earlier plans. "
                "Request their acknowledgments again before you submit.",
            )
    return _back_to(req, UPLOAD_FILES, request)


@login_required
@require_POST
def arc_remind(request, pk):
    """Owner 2026-12-09: remind one person who may vote and has not."""
    req = _get(request, pk)
    try:
        voter_id = int(request.POST.get("voter", ""))
    except ValueError:
        voter_id = 0
    try:
        services.remind_voter(req, voter_id, actor=request.user, request=request)
    except (services.ArcError, WorkflowError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Reminder emailed.")
    return redirect(reverse("arc_detail", args=[req.pk]) + "#who-votes")


@login_required
def arc_file(request, pk, file_id):
    # 0.88.0 review (B2): a file removed from a draft is served to nobody,
    # the applicant included (the record of it stays, append-only).
    req = _get(request, pk)
    return attachments.serve(request, req, file_id, exclude_ids=services.removed_file_ids(req))


@login_required
def arc_letter(request, pk, decision_id):
    req = _get(request, pk)
    decision = Decision.objects.filter(request=req, pk=decision_id).first()
    if decision is None:
        raise Http404
    record_event("arc.letter_downloaded", request=request, actor=request.user, target=req)
    from core import pdf

    # The download is laid out like the print-and-mail service's copy (D180
    # PLAIN; owner 2026-12-12: "the letter that goes through PostGrid is
    # fine"): the recipient under the letterhead, no envelope-window gap.
    with pdf.plain_layout():
        data = services.decision_letter(
            req,
            decision,
            private_address=services.letter_shows_mailing_address(request.user, req),
        )
    return attachments.pdf_response(data, f"arc-decision-{req.pk}-{decision.pk}.pdf")


@login_required
@require_POST
def arc_approval_acknowledge(request, pk):
    """D-ARC-ACK: a signed-in owner of the home acknowledges the approval
    wording (the request comes through their scoped queryset: 404 out of
    scope; anyone else who can see it is refused)."""
    from arc import approval_notice

    req = _get(request, pk)
    try:
        approval_notice.acknowledge(
            req,
            read=request.POST.get("read") == "on",
            decision_id=request.POST.get("decision_id"),
            notice_id=request.POST.get("notice_id"),
            actor=request.user,
            request=request,
        )
    except approval_notice.NoticeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Thank you: the approval is acknowledged for your home.")
    return redirect(reverse("arc_detail", args=[req.pk]) + "#approval-notice")


@login_required
@require_POST
def arc_approval_stop(request, pk):
    """D-ARC-ACK: the board stops the reminders for an approval nobody
    acknowledged (audited)."""
    from arc import approval_notice

    req = _get(request, pk)
    try:
        approval_notice.stop_reminders(req, actor=request.user, request=request)
    except approval_notice.NoticeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Reminders stopped.")
    return redirect(reverse("arc_detail", args=[req.pk]) + "#approval-notice")


@login_required
def approval_wording(request):
    """Board: the "About this approval" wording printed on every approval."""
    from arc import approval_notice

    policy.require(request.user, "arc.configure")
    text = approval_notice.current_text()
    citation = approval_notice.current_citation()
    if request.method == "POST":
        text = request.POST.get("text", "")
        citation = request.POST.get("citation", "")
        try:
            approval_notice.save(text=text, citation=citation, actor=request.user, request=request)
        except approval_notice.NoticeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Wording saved. Approvals from now on use it; earlier approvals keep the "
                "wording they were sent with.",
            )
            return redirect("arc_approval_wording")
    return render(
        request,
        "arc/approval_wording.html",
        {
            "text": text,
            "citation": citation,
            "preview": approval_notice.paragraphs(approval_notice.fill(text)),
            "history": approval_notice.history(),
            "max_length": approval_notice.MAX_LENGTH,
            "default_text": approval_notice.DEFAULT_TEXT,
        },
    )


@login_required
@require_POST
def arc_affected(request, pk):
    req = _get(request, pk)
    policy.require(request.user, "arc.intake")
    # Picked by street address (D96); a lot number is still accepted. Any
    # home may be affected, so the picker resolves against every home.
    from community import home_picker

    lots, errors = home_picker.resolve_many(request.POST.get("lots", ""), home_picker.all_homes())
    if errors:
        for error in errors:
            messages.error(request, f"Affected homes not saved. {error}")
        return redirect(f"{reverse('arc_detail', args=[req.pk])}#affected")
    try:
        asked = services.set_affected_lots(req, lots, actor=request.user, request=request)
    except services.ArcError as exc:
        messages.error(request, str(exc))
    else:
        if asked:
            messages.success(
                request,
                f"Affected homes recorded. {asked} home{'' if asked == 1 else 's'} "
                "added to the neighbor acknowledgments"
                + (" and asked to acknowledge." if req.state != "draft" else "."),
            )
        else:
            messages.success(request, "Affected homes recorded.")
    return redirect("arc_detail", pk=req.pk)


@login_required
def project_types(request):
    """Board: the project types owners choose from."""
    from arc.models import ArcProjectType

    policy.require(request.user, "arc.configure")
    if request.method == "POST":
        existing = None
        if request.POST.get("pk"):
            existing = get_object_or_404(ArcProjectType, pk=request.POST["pk"])
        try:
            services.save_project_type(
                name=request.POST.get("name", ""),
                guidance=request.POST.get("guidance", ""),
                citation=request.POST.get("citation", ""),
                active=request.POST.get("active") == "on",
                sort_order=request.POST.get("sort_order") or 100,
                permit_rule=request.POST.get("permit_rule", ""),
                permit_threshold=request.POST.get("permit_threshold", ""),
                permit_unit=request.POST.get("permit_unit", ""),
                permit_note=request.POST.get("permit_note", ""),
                permit_citation=request.POST.get("permit_citation", ""),
                project_type=existing,
                actor=request.user,
                request=request,
            )
        except (services.ArcError, ValueError) as exc:
            messages.error(
                request,
                str(exc) if isinstance(exc, services.ArcError) else "Check the order number.",
            )
        else:
            messages.success(request, "Project type saved.")
        return redirect("arc_project_types")
    types = ArcProjectType.objects.all()
    return render(
        request,
        "arc/project_types.html",
        {
            "types": types,
            "permit_rules": permits.RULE_CHOICES,
            "permit_units": permits.UNIT_CHOICES,
            "permits_unset": sum(1 for t in types if t.active and not t.permit_rule),
        },
    )

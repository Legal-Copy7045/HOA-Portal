from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from audit.services import record_event
from community.home_picker import HomeField
from community.models import Lot
from compliance import services
from compliance.models import Violation, ViolationCategory
from core import conflicts, policy
from core.workflow import WorkflowError
from documents import attachments
from governance import record_sources
from governance.statute_rules import parse_local

OPEN_STATES = ("open", "noticed", "responded", "hearing")


class ReportForm(forms.Form):
    lot = HomeField(label="Home")  # picked by street address (D96)
    category = forms.ChoiceField(choices=ViolationCategory.choices)
    description = forms.CharField(widget=forms.Textarea(attrs={"rows": 4}))
    observed_on = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lot"].queryset = Lot.objects.for_user(user).order_by(
            "street_address", "number"
        )


def _get(request, pk):
    return get_object_or_404(Violation.objects.for_user(request.user), pk=pk)


@login_required
def violations(request):
    can_manage = policy.can(request.user, "violation.manage")
    if not (
        can_manage
        or policy.can(request.user, "violation.view_all")
        or policy.can(request.user, "lot.view_own")
    ):
        policy.require(request.user, "violation.view_all")
    form = ReportForm(request.POST or None, user=request.user)
    if request.method == "POST":
        policy.require(request.user, "violation.manage")
        if form.is_valid():
            try:
                v = services.report(actor=request.user, request=request, **form.cleaned_data)
            except services.ComplianceError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Violation recorded. Send the notice when ready.")
                return redirect("violation_detail", pk=v.pk)
        # Invalid: the page is shown again with what was typed and the errors.
    from core.scoping import own_records, wants_mine

    staff = policy.can(request.user, "violation.view_all")
    mine = wants_mine(request) or not staff
    from core.lists import csv_response, filter_list, paginate, wants_csv

    rows = Violation.objects.for_user(request.user).select_related("lot")
    if mine and staff:
        rows = own_records(rows, request.user)
    rows, tools = filter_list(
        request,
        rows,
        date_field="observed_on",
        open_states=OPEN_STATES,
        open_q=services.open_as_read(request.user, OPEN_STATES),
    )
    if wants_csv(request) and staff and not mine:
        return csv_response(
            request,
            "violations",
            ["Address", "Number", "Category", "Status", "Observed", "Cure by", "Follow up"],
            (
                [
                    v.lot.label,
                    f"V-{v.pk}",
                    v.get_category_display(),
                    v.get_state_display(),
                    v.observed_on,
                    v.cure_by or "",
                    v.follow_up_on or "",
                ]
                for v in rows
            ),
            audit_kind="violations",
        )
    page = paginate(request, rows)
    rows = services.rows_as_read(request.user, page.object_list)
    return render(
        request,
        "compliance/list.html",
        {
            "rows": rows,
            "form": form,
            "can_manage": can_manage and not mine,
            "mine": mine,
            "staff": staff,
            "page": page,
            "tools": tools,
            "can_export": staff and not mine,
        },
    )


@login_required
def violation_detail(request, pk):
    v = _get(request, pk)
    available = services.VIOLATION.available(v, request.user)
    # The hearing has its own form (its date, time and place).
    own_forms = (*services.RESPOND_ACTIONS, "schedule_hearing")
    actions = [t for t in available if t.action not in own_forms]
    letters = services.letters_for(v, request.user)
    # Own matters (D65): a notice about one's own home reads as the owner's.
    own = conflicts.page_context(request.user, v, services.VIOLATION)
    # A former owner reads the notice as it stood when they left (#706).
    history = services.history_for(request.user, v)
    photos = _photos(v, request.user)
    v = services.as_it_stood(request.user, v, history)
    return render(
        request,
        "compliance/detail.html",
        {
            **own,
            "obj": v,
            "actions": actions,
            "history": history,
            "action_url_name": "violation_action",
            # Owners see only their own written responses, never an earlier
            # owner's (review A4); the board sees them all.
            "responses": v.responses.for_user(request.user),
            "photos": photos,
            # 0.91.0 (D204): put it on the board agenda, where the board decides it.
            "put_agenda": record_sources.put_offer(request.user, "violation", v),
            "can_respond": any(t.action in services.RESPOND_ACTIONS for t in available),
            "hearing_step": next((t for t in available if t.action == "schedule_hearing"), None),
            "hearing_from": services.earliest_hearing(),
            "hearing_letter_by": services.hearing_letter_by(v),
            "hearing": services.hearing_words(v) if v.state == "hearing" else "",
            "letters": [(p, services.LETTERS[p]) for p in letters],
            "letter_to_go": services.still_to_go(v),
            "can_manage": policy.can(request.user, "violation.manage") and not own["own_matter"],
            "can_add_fix_photo": services.owner_may_add_photo(request.user, v),
            "owner_view": own["own_matter"]
            or v.lot_id in policy.roles_for(request.user).account_lot_ids
            or not policy.can(request.user, "violation.view_all"),
        },
    )


def _photos(v, user):
    from documents.services import scan_allows_download

    files = services.readable_files(user, v, attachments.attachments_for(v))
    for f in files:
        f.thumbnail = f.content_type.startswith("image/") and scan_allows_download(
            attachments.current_scan(f)
        )
    return files


@login_required
@require_POST
def violation_action(request, pk, action):
    v = _get(request, pk)
    if action in services.RESPOND_ACTIONS or action not in services.VIOLATION.transitions:
        messages.error(request, "Use the response form.")
        return redirect("violation_detail", pk=v.pk)
    note = request.POST.get("note", "")
    try:
        if action == "schedule_hearing":
            services.schedule_hearing(
                v,
                at=parse_local(request.POST.get("hearing_at", "")),
                place=request.POST.get("hearing_place", ""),
                note=note,
                actor=request.user,
                request=request,
            )
        else:
            services.VIOLATION.apply(v, action, actor=request.user, note=note, request=request)
    except (services.ComplianceError, WorkflowError) as exc:
        messages.error(request, str(exc))
    return redirect("violation_detail", pk=v.pk)


@login_required
@require_POST
def violation_respond(request, pk):
    v = _get(request, pk)
    try:
        services.respond(v, text=request.POST.get("text", ""), actor=request.user, request=request)
    except (services.ComplianceError, WorkflowError) as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Your response was sent to the board.")
    return redirect("violation_detail", pk=v.pk)


OWNER_FIX_LABEL = services.OWNER_FIX_LABEL
OWNER_FIX_PHOTOS_MAX = 10


def _owner_photo_room(v, others: int) -> int:
    """Photos the owner may still add, ``others`` being the count from another owner's
    time at the home (a first, unlocked look for the message;
    attach() enforces the allowance under the lock)."""
    used = attachments.attachments_for(v).filter(label=OWNER_FIX_LABEL).count()
    return max(OWNER_FIX_PHOTOS_MAX + others - used, 0)


@login_required
@require_POST
def violation_photo(request, pk):
    """Board or manager: evidence photos. An owner of the lot: photos of the
    fix, while the notice is open."""
    v = _get(request, pk)
    owner = services.owner_may_add_photo(request.user, v)
    # Own matters (D65): on one's own home's notice only the owner's path.
    own = conflicts.own_matter(request.user, v)
    if not owner:
        policy.require(request.user, "violation.manage")
        conflicts.refuse(request.user, v, area="violation", action="photo", request=request)
    uploads = request.FILES.getlist("file")
    if not uploads:
        messages.error(request, "Choose a photo first.")
    else:
        by_owner = owner and (own or not policy.can(request.user, "violation.manage"))
        label = OWNER_FIX_LABEL if by_owner else request.POST.get("label", "")
        room = None
        if by_owner:
            # Owners have their own allowance, so their photos can never use
            # up the board's room for evidence (review R2-003).
            others = len(services.other_owners_files(v, request.user))
            room = _owner_photo_room(v, others)
        if room == 0:
            messages.error(
                request,
                f"You've added {OWNER_FIX_PHOTOS_MAX} photos already. Send the board a message"
                " if there's more to show.",
            )
        else:
            # The allowance is enforced again under the upload lock, so
            # parallel uploads cannot pass it (review R2-006).
            attachments.attach_many(
                request,
                v,
                uploads[:room] if room else uploads,
                actor=request.user,
                label=label,
                label_max=OWNER_FIX_PHOTOS_MAX + others if by_owner else None,
            )
    return redirect("violation_detail", pk=v.pk)


@login_required
def violation_file(request, pk, file_id):
    v = _get(request, pk)
    # Each owner opens only the files from their own time (#706).
    files = list(attachments.attachments_for(v))
    readable = {f.pk for f in services.readable_files(request.user, v, files)}
    others = [f.pk for f in files if f.pk not in readable]
    return attachments.serve(request, v, file_id, exclude_ids=others)


@login_required
def violation_letter(request, pk):
    v = _get(request, pk)
    part = request.GET.get("letter") or "notice"
    if part != "notice" and part not in services.letters_for(v, request.user):
        raise Http404
    record_event(
        "violation.letter_downloaded",
        request=request,
        actor=request.user,
        target=v,
        metadata={"letter": part},
    )
    return attachments.pdf_response(
        services.notice_letter(v, part, reader=request.user), f"violation-{part}-{v.pk}.pdf"
    )

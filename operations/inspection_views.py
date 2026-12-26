"""Inspections and upkeep pages (D-INSPECT, owner 2026-12-18).

Every page checks ``inspection.view`` (or more) and reads plans, inspections
and findings only through ``inspections.plans_for`` / ``inspections_for`` /
``findings_for``: a facilities committee member never reaches another plan
(404), an owner never reaches any of it (403).
"""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.forms import PersonChoiceField
from community.models import CommonArea, Person
from core import policy
from documents import attachments
from operations import inspections as svc
from operations.inspection_models import (
    Finding,
    FindingState,
    InspectionPhoto,
    InspectionState,
    PlanKind,
    Rating,
    Reason,
    Result,
    Schedule,
)


class PlanForm(forms.Form):
    title = forms.CharField(max_length=200, label="Name")
    kind = forms.ChoiceField(choices=PlanKind.choices, widget=forms.RadioSelect)
    citation = forms.CharField(
        max_length=200,
        required=False,
        label="Why (shown on every record)",
        help_text=(
            "The Declaration section or board resolution, e.g. Declaration § 4.2 and Exhibit C."
        ),
    )
    places = forms.ModelMultipleChoiceField(
        queryset=CommonArea.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple,
        label="Places",
    )
    schedule = forms.ChoiceField(choices=Schedule.choices, widget=forms.RadioSelect, label="When")
    dates_text = forms.CharField(
        max_length=200,
        required=False,
        label="Fixed dates every year",
        help_text="On or before each date, e.g. Mar 1, Jun 1, Sep 1, Dec 1.",
    )
    every_months = forms.IntegerField(
        required=False, min_value=1, max_value=60, label="Every how many months"
    )
    starts_on = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        label="Counting from",
        help_text="Nothing before this date is ever overdue.",
    )
    remind_days = forms.IntegerField(
        min_value=0, max_value=90, initial=14, label="Remind this many days before"
    )
    rain_inches = forms.DecimalField(
        required=False,
        min_value=0.01,
        max_value=20,
        decimal_places=2,
        label="After rain over (inches in a day)",
        help_text="Leave empty for no after-storm inspections.",
    )
    rain_days = forms.IntegerField(
        min_value=1, max_value=30, initial=2, label="Inspect within (days)"
    )
    checklist_text = forms.CharField(
        required=False,
        widget=forms.Textarea(attrs={"rows": 10}),
        label="Checklist",
        help_text="One item per line. Add what to look for after a | sign.",
    )
    committee = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Facilities committee that also records it",
        help_text="Its members can record this plan's inspections, and nothing else.",
    )
    assignee = PersonChoiceField(
        queryset=Person.objects.none(), required=False, label="Reminders go to"
    )
    category = forms.ModelChoiceField(queryset=None, required=False, label="Costs coded to")
    contract = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Done under a contract",
        help_text="For upkeep a vendor does under contract (mowing, sweeping): its invoices count "
        "in this plan's costs.",
    )

    def clean_starts_on(self):
        day = self.cleaned_data["starts_on"]
        if day and (day - timezone.localdate()).days > svc.LATEST_START:
            raise forms.ValidationError("Choose a date within the next ten years.")
        return day

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from governance.models import Committee, CommitteeKind
        from operations.models import ExpenseCategory

        self.fields["places"].queryset = CommonArea.objects.filter(active=True).order_by("name")
        self.fields["committee"].queryset = Committee.objects.filter(
            active=True, kind=CommitteeKind.FACILITIES
        ).order_by("name")
        # Only people who may record inspections: the reminder names the plan
        # and links to board-only pages (Aikido PR 236; save_plan checks too).
        people = Person.objects.for_user(user).filter(user__isnull=False, user__is_active=True)
        ok = [
            p.pk
            for p in people.select_related("user")
            if svc.may_get_reminders(p) or svc.on_a_facilities_committee(p.user)
        ]
        self.fields["assignee"].queryset = Person.objects.for_user(user).filter(pk__in=ok)
        self.fields["category"].queryset = ExpenseCategory.objects.filter(active=True).order_by(
            "code"
        )
        from operations.models import Contract

        self.fields["contract"].queryset = Contract.objects.filter(state="active").order_by("title")

    def values(self) -> dict:
        data = dict(self.cleaned_data)
        rain = data.pop("rain_inches")
        data["rain_hundredths"] = round(rain * 100) if rain is not None else None
        return data


def _plan(request, pk):
    return get_object_or_404(svc.plans_for(request.user), pk=pk)


def _inspection(request, pk):
    return get_object_or_404(svc.inspections_for(request.user).select_related("plan"), pk=pk)


def _fail(request, exc) -> None:
    messages.error(request, str(exc))


@login_required
def inspections(request):
    """The board's page: what is due, the plans, open findings, recent work."""
    policy.require(request.user, "inspection.view")
    today = timezone.localdate()
    plans = list(svc.plans_for(request.user).prefetch_related("places"))
    active = [p for p in plans if p.active]
    due = svc.due_list(active, today, window=False)
    rows = []
    for plan in plans:
        last = svc.last_filed(plan)
        nxt = svc.next_round(plan, today)
        rows.append(
            {
                "plan": plan,
                "schedule": svc.schedule_words(plan),
                "rain": svc.rain_words(plan),
                "next": nxt,
                "overdue": bool(nxt and nxt < today),
                "last": last,
                "may_record": svc.may_record(request.user, plan),
            }
        )
    year = today.year
    spent = svc.costs(plans=active, year=year) if policy.can(request.user, "finance.view") else None
    rounds_done = rounds_total = 0
    for plan in active:
        for r in svc.year_rounds(plan, year):
            if r["when"] <= today:
                rounds_total += 1
                rounds_done += bool(r["inspection"])
    recent = (
        svc.inspections_for(request.user)
        .filter(state=InspectionState.FILED)
        .select_related("plan", "started_by")
        .order_by("-filed_at")[:8]
    )
    return render(
        request,
        "operations/inspections/overview.html",
        {
            "rows": rows,
            "due": due,
            "next_due": next((d for d in due), None),
            "findings": svc.open_findings(request.user)[:20],
            "can_work_order": policy.can(request.user, "workorder.manage"),
            "open_count": svc.open_findings(request.user).count(),
            "spent": spent,
            "year": year,
            "rounds_done": rounds_done,
            "rounds_total": rounds_total,
            "recent": recent,
            "can_manage": policy.can(request.user, "inspection.plan_manage"),
            "templates": svc.TEMPLATES,
            "today": today,
            "by_place": svc.costs_by_place(year) if spent is not None else [],
            "rain": _rain_watch(today),
        },
    )


def _rain_watch(today) -> dict:
    """Where the rain watch measures rain and its last days (D-INSPECT)."""
    from core import weather
    from operations import rain_watch
    from operations.inspection_models import RainReading

    loc = rain_watch.location()
    if loc is None:
        return {"place": ""}
    place = rain_watch.place_key(loc)
    readings = list(RainReading.objects.filter(station=place).order_by("-day")[:7])
    return {
        "place": f"{loc[0]:.2f}, {loc[1]:.2f}",
        # The data credit is on the Help page (owner 2026-12-19), not here.
        "keyed": weather.configured(),
        "readings": [(r.day, f"{svc.inches(r.hundredths)} in") for r in readings],
        "read_at": readings[0].read_at if readings else None,
    }


@login_required
def inspection_plan_new(request):
    policy.require(request.user, "inspection.plan_manage")
    initial = {
        "kind": PlanKind.INSPECTION,
        "schedule": Schedule.DATES,
        "remind_days": 14,
        "rain_days": 2,
    }
    template = svc.TEMPLATES.get(request.GET.get("template", ""))
    if template:
        initial.update(template)
        if template.get("rain_hundredths"):
            initial["rain_inches"] = template["rain_hundredths"] / 100
    form = PlanForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            plan = svc.save_plan(actor=request.user, request=request, **form.values())
        except svc.InspectionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Plan saved.")
            return redirect("inspection_plan", plan.pk)
    return render(request, "operations/inspections/plan_form.html", {"form": form, "plan": None})


@login_required
def inspection_plan_edit(request, pk):
    policy.require(request.user, "inspection.plan_manage")
    plan = _plan(request, pk)
    initial = {
        "title": plan.title,
        "kind": plan.kind,
        "citation": plan.citation,
        "places": list(plan.places.all()),
        "schedule": plan.schedule,
        "dates_text": ", ".join(svc.date_words(d) for d in plan.dates),
        "every_months": plan.every_months,
        "starts_on": plan.starts_on,
        "remind_days": plan.remind_days,
        "rain_inches": plan.rain_hundredths / 100 if plan.rain_hundredths else None,
        "rain_days": plan.rain_days,
        "checklist_text": svc.checklist_text(plan.checklist),
        "committee": plan.committee,
        "assignee": plan.assignee,
        "category": plan.category,
        "contract": plan.contract,
    }
    form = PlanForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            svc.save_plan(actor=request.user, plan=plan, request=request, **form.values())
        except svc.InspectionError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Plan saved.")
            return redirect("inspection_plan", plan.pk)
    return render(request, "operations/inspections/plan_form.html", {"form": form, "plan": plan})


@login_required
def inspection_plan(request, pk):
    policy.require(request.user, "inspection.view")
    plan = _plan(request, pk)
    today = timezone.localdate()
    try:
        year = int(request.GET.get("year") or today.year)
    except ValueError:
        year = today.year
    year = min(max(year, plan.starts_on.year), today.year + 1)
    spent = svc.costs(plans=[plan], year=year) if policy.can(request.user, "finance.view") else None
    return render(
        request,
        "operations/inspections/plan.html",
        {
            "plan": plan,
            "places": plan.places.order_by("name"),
            "schedule": svc.schedule_words(plan),
            "rain": svc.rain_words(plan),
            "next": svc.next_round(plan, today),
            "rounds": svc.year_rounds(plan, year),
            "storms": svc.storms(plan, year),
            "history": svc.history(plan)[:50],
            "findings": svc.open_findings(request.user).filter(inspection__plan=plan),
            "spent": spent,
            "year": year,
            "years": list(range(plan.starts_on.year, today.year + 1)),
            "may_record": svc.may_record(request.user, plan),
            "can_manage": policy.can(request.user, "inspection.plan_manage"),
            "today": today,
            "storm_max": today.isoformat(),
            "storm_min": (today - _dt.timedelta(days=30)).isoformat(),
        },
    )


@login_required
@require_POST
def inspection_plan_action(request, pk, action):
    policy.require(request.user, "inspection.view")
    plan = _plan(request, pk)
    try:
        if action == "start":
            inspection = svc.start_inspection(plan, actor=request.user, request=request)
            return redirect("inspection_detail", inspection.pk)
        if action == "extra":
            inspection = svc.start_inspection(
                plan, actor=request.user, reason=Reason.EXTRA, request=request
            )
            return redirect("inspection_detail", inspection.pk)
        if action == "storm":
            try:
                storm_on = _dt.date.fromisoformat(request.POST.get("storm_on", ""))
            except ValueError:
                raise svc.InspectionError("Give the day it rained.") from None
            rain = request.POST.get("rain", "").strip()
            hundredths = None
            if rain:
                try:
                    value = Decimal(rain)
                except InvalidOperation:
                    value = None
                if value is None or not value.is_finite() or not 0 <= value <= 20:
                    raise svc.InspectionError("Rain in inches, like 1.4.")
                hundredths = round(value * 100)
            inspection = svc.start_inspection(
                plan,
                actor=request.user,
                reason=Reason.STORM,
                storm_on=storm_on,
                rain_hundredths=hundredths,
                request=request,
            )
            return redirect("inspection_detail", inspection.pk)
        if action in ("retire", "restore"):
            svc.set_plan_active(plan, action == "restore", actor=request.user, request=request)
            messages.success(
                request, "Plan retired." if action == "retire" else "Plan back in use."
            )
            return redirect("inspection_plan", plan.pk)
    except svc.InspectionError as exc:
        _fail(request, exc)
        return redirect("inspection_plan", plan.pk)
    raise Http404


def _shown_answer(answer: dict) -> str:
    """What an item showed when the page was drawn, sent back with it (``svc.merge_answer``)."""
    return "-".join(svc.field_print(answer.get(name)) for name in svc.ANSWER_FIELDS)


def _answers_from_post(request, inspection) -> dict:
    out = {}
    for item in svc.checklist_of(inspection):
        key = item["key"]
        answer = {
            "result": request.POST.get(f"r_{key}", ""),
            "note": request.POST.get(f"n_{key}", ""),
            "urgent": request.POST.get(f"u_{key}") == "1",
        }
        shown = request.POST.get(f"s_{key}")
        if shown is None:
            changed = bool(answer["result"] or answer["note"].strip())
        else:  # an emptied note is saved too (#321)
            changed = shown != _shown_answer(answer)
            answer["seen"] = dict(zip(svc.ANSWER_FIELDS, shown.split("-"), strict=False))
        if changed:
            out[key] = answer
    return out


def _left_out(request, inspection) -> list[str]:
    """What was typed for items that left the checklist since the page was drawn: an
    inspection the rain watch opened follows its plan until someone begins it."""
    known = {item["key"] for item in svc.checklist_of(inspection)}
    out = []
    for name in request.POST:
        key = name[2:]
        if not name.startswith("s_") or key in known or key in VISIT_FIELDS:
            continue
        note = request.POST.get(f"n_{key}", "")
        sent = {
            "result": request.POST.get(f"r_{key}", ""),
            "note": note,
            "urgent": request.POST.get(f"u_{key}") == "1",
        }
        if request.POST[name] != _shown_answer(sent) or request.FILES.getlist(f"p_{key}"):
            out.append(" ".join(note.split())[: svc.NOTE_MAX])
    return out


def _text_from_post(request, name: str) -> str | None:
    """A text field of the visit, or None when it was left as the page showed it."""
    value = request.POST.get(name)
    if value is None or request.POST.get(f"s_{name}") == svc.field_print(value):
        return None
    return value


PHOTOS_PER_SAVE = 12
VISIT_FIELDS = ("weather", "summary", "rating")


def _save_from_post(request, inspection) -> int:
    """Save the page's answers, then any photos picked with them (per item
    ``p_<key>``, for the visit ``p_``). Returns how many photos were added."""
    left_out = _left_out(request, inspection)
    saved = svc.save_answers(
        inspection,
        actor=request.user,
        answers=_answers_from_post(request, inspection),
        weather=_text_from_post(request, "weather"),
        summary=_text_from_post(request, "summary"),
        rating=_text_from_post(request, "rating") or "",
        seen={n: request.POST[f"s_{n}"] for n in VISIT_FIELDS if f"s_{n}" in request.POST},
        request=request,
    )
    if saved.kept_results:
        # Before the photos: one that is refused must not hide it.
        messages.warning(
            request,
            "Someone else answered this since you opened the page, and their result was kept: "
            + "; ".join(saved.kept_results)
            + ". Everything else you entered was saved.",
        )
    if left_out:
        n = len(left_out)
        notes = "; ".join(f'"{note}"' for note in left_out if note)
        messages.warning(
            request,
            f"The plan's checklist changed since you opened this page, so {n} "
            f"answer{'s were' if n != 1 else ' was'} not saved, nor any photo with "
            f"{'them' if n != 1 else 'it'}. Answer the new checklist below."
            + (f" You had written: {notes}" if notes else ""),
        )
    picked = []
    for key in ["", *(i["key"] for i in svc.checklist_of(inspection))]:
        picked += [(key, f) for f in request.FILES.getlist(f"p_{key}")]
    if len(picked) > PHOTOS_PER_SAVE:
        raise svc.InspectionError(
            f"Add up to {PHOTOS_PER_SAVE} photos at a time; your answers were saved."
        )
    for key, uploaded in picked:
        svc.add_photo(
            inspection, actor=request.user, uploaded=uploaded, item_key=key, request=request
        )
    if saved.kept_results:
        raise svc.InspectionError("Look at what was kept, then save or file.")
    if left_out:
        raise svc.InspectionError("Look at the new checklist, then save or file.")
    return len(picked)


@login_required
def inspection_detail(request, pk):
    policy.require(request.user, "inspection.view")
    inspection = _inspection(request, pk)
    plan = inspection.plan
    may_record = svc.may_record(request.user, plan)
    if request.method == "POST":
        if not may_record:
            raise Http404
        action = request.POST.get("action", "save")
        try:
            if action == "discard":
                svc.discard_inspection(inspection, actor=request.user, request=request)
                messages.success(request, "Inspection discarded.")
                return redirect("inspection_plan", plan.pk)
            added = _save_from_post(request, inspection)
            if action == "file":
                svc.file_inspection(inspection, actor=request.user, request=request)
                messages.success(request, "Inspection filed. Problems are listed as findings.")
            else:
                messages.success(
                    request,
                    "Saved."
                    + (f" {added} photo{'s' if added != 1 else ''} added." if added else ""),
                )
        except svc.InspectionError as exc:
            _fail(request, exc)
        return redirect("inspection_detail", inspection.pk)
    photos = svc.photos_of(inspection)
    by_item: dict[str, list] = {}
    for row in photos:
        by_item.setdefault(row["photo"].item_key, []).append(row)
    items = []
    record = (
        getattr(inspection, "record", None) if inspection.state == InspectionState.FILED else None
    )
    checklist = svc.checklist_of(inspection)
    answers = record.answers if record else inspection.answers
    for item in checklist:
        answer = answers.get(item["key"], {})
        items.append(
            {
                **item,
                **answer,
                "photos": by_item.get(item["key"], []),
                "shown": _shown_answer(answer),
            }
        )
    answered = sum(1 for i in items if i.get("result"))
    findings = list(
        Finding.objects.filter(inspection=inspection).select_related("work_order", "resolved_by")
    )
    for f in findings:
        f.photos = by_item.get(f.item_key, [])
    wo_ids = [f.work_order for f in findings if f.work_order_id]
    spent = (
        svc.costs(work_orders=wo_ids)
        if wo_ids and policy.can(request.user, "finance.view")
        else None
    )
    return render(
        request,
        "operations/inspections/inspection.html",
        {
            "inspection": inspection,
            "plan": plan,
            "record": record,
            "items": items,
            "answered": answered,
            "percent": int(100 * answered / len(items)) if items else 100,
            "photos": photos,
            "general_photos": by_item.get("", []),
            "findings": findings,
            "notes": inspection.notes.select_related("by"),
            "reports": svc.reports_of(inspection),
            "missing": svc.what_is_missing(inspection)
            if inspection.state == InspectionState.DRAFT
            else [],
            "may_record": may_record,
            "may_add": svc.may_record(
                request.user, plan, filed=inspection.state == InspectionState.FILED
            ),
            "shown": {name: svc.field_print(getattr(inspection, name)) for name in VISIT_FIELDS},
            "editable": may_record and inspection.state == InspectionState.DRAFT,
            "can_work_order": policy.can(request.user, "workorder.manage"),
            "can_close": policy.can(request.user, "inspection.finding_close"),
            "can_follow_up": policy.can(request.user, "inspection.plan_manage"),
            "can_violation": policy.can(request.user, "violation.manage"),
            "owner_cost_source": svc.owner_cost_source(),
            "lots": _lots(request.user) if policy.can(request.user, "violation.manage") else [],
            "spent": spent,
            "rain": svc.inches(inspection.rain_hundredths),
            "results": Result,
            "ratings": Rating.choices,
            "joined_max": svc.JOINED_MAX,
            "states": FindingState,
        },
    )


@login_required
@require_POST
def inspection_photo_remove(request, pk, photo_id):
    policy.require(request.user, "inspection.record")
    inspection = _inspection(request, pk)
    photo = get_object_or_404(InspectionPhoto, pk=photo_id, inspection=inspection, removed=False)
    if not svc.may_record(request.user, inspection.plan):
        raise Http404
    try:
        # The remove button sits in the answers form: keep what was typed.
        _save_from_post(request, inspection)
        svc.remove_photo(photo, actor=request.user, request=request)
        messages.success(request, "Photo removed.")
    except svc.InspectionError as exc:
        _fail(request, exc)
    return redirect("inspection_detail", inspection.pk)


@login_required
def inspection_photo(request, pk, photo_id):
    """The picture, streamed after the same check as the inspection."""
    policy.require(request.user, "inspection.view")
    inspection = _inspection(request, pk)
    photo = get_object_or_404(InspectionPhoto, pk=photo_id, inspection=inspection, removed=False)
    label = svc.THUMB if request.GET.get("view") == "thumb" else svc.FULL
    att = svc.photo_file(photo, label)
    if att is None:
        raise Http404
    return attachments.serve(request, photo, att.pk, inline=True)


@login_required
@require_POST
def inspection_report(request, pk):
    """Upload a vendor's or engineer's report to the inspection."""
    policy.require(request.user, "inspection.record")
    inspection = _inspection(request, pk)
    uploaded = request.FILES.get("report")
    try:
        if uploaded is None:
            raise svc.InspectionError("Choose the report file.")
        svc.add_report(inspection, actor=request.user, uploaded=uploaded, request=request)
        messages.success(request, "Report added to the record.")
    except svc.InspectionError as exc:
        _fail(request, exc)
    return redirect(reverse("inspection_detail", args=[inspection.pk]) + "#reports")


@login_required
def inspection_report_file(request, pk, file_id):
    policy.require(request.user, "inspection.view")
    inspection = _inspection(request, pk)
    if not svc.reports_of(inspection).filter(pk=file_id).exists():
        raise Http404
    return attachments.serve(request, inspection, file_id)


@login_required
@require_POST
def inspection_note(request, pk):
    policy.require(request.user, "inspection.record")
    inspection = _inspection(request, pk)
    try:
        svc.add_note(
            inspection, actor=request.user, text=request.POST.get("text", ""), request=request
        )
        messages.success(request, "Note added to the record.")
    except svc.InspectionError as exc:
        _fail(request, exc)
    return redirect("inspection_detail", inspection.pk)


@login_required
@require_POST
def inspection_finding_action(request, pk, finding_id, action):
    policy.require(request.user, "inspection.view")
    inspection = _inspection(request, pk)
    finding = get_object_or_404(Finding, pk=finding_id, inspection=inspection)
    back = reverse("inspection_detail", args=[inspection.pk]) + f"#finding-{finding.pk}"
    try:
        if action == "work_order":
            wo = svc.finding_to_work_order(finding, actor=request.user, request=request)
            messages.success(request, f"Work order WO-{wo.pk} made. Assign a vendor next.")
            return redirect("work_order_detail", wo.pk)
        if action == "close":
            svc.close_finding(
                finding, actor=request.user, note=request.POST.get("note", ""), request=request
            )
            messages.success(request, "Finding closed.")
        elif action == "violation":
            from community.models import Lot

            lot = Lot.objects.for_user(request.user).filter(pk=request.POST.get("lot") or 0).first()
            if lot is None:
                raise svc.InspectionError("Choose the home.")
            violation = svc.finding_to_violation(
                finding, lot=lot, actor=request.user, request=request
            )
            messages.success(
                request, "Violation started. Send the notice from the violation's page next."
            )
            return redirect("violation_detail", violation.pk)
        elif action == "follow_up":
            raw = request.POST.get("follow_up_on", "")
            on = _dt.date.fromisoformat(raw) if raw else None
            svc.set_finding_follow_up(finding, on, actor=request.user, request=request)
            messages.success(request, "Follow-up date saved.")
        else:
            raise Http404
    except ValueError as exc:  # InspectionError is one too
        _fail(request, exc)
    return redirect(back)


@login_required
def inspection_records(request):
    """The township package: every inspection and corrective action for a
    period, as one PDF (the costs only when asked)."""
    policy.require(request.user, "inspection.view")
    today = timezone.localdate()
    plans = svc.plans_for(request.user).order_by("title")
    start = _date(request.GET.get("start"), _dt.date(today.year, 1, 1))
    end = _date(request.GET.get("end"), today)
    if request.GET.get("make") == "pdf":
        from operations import inspection_pdf

        chosen = [int(x) for x in request.GET.getlist("plan") if x.isdigit()]
        picked = list(plans.filter(pk__in=chosen)) if chosen else list(plans)
        with_costs = request.GET.get("costs") == "1" and policy.can(request.user, "finance.view")
        with_photos = request.GET.get("photos") == "1"
        if end < start:
            messages.error(request, "The period ends before it starts.")
            return redirect("inspection_records")
        if start.year < 1900 or end.year > 2100:  # a mistyped year
            messages.error(request, "Check the years of the two dates.")
            return redirect("inspection_records")
        if end > svc.years_on(start, inspection_pdf.MAX_YEARS):
            messages.error(request, f"Choose a period of {inspection_pdf.MAX_YEARS} years at most.")
            return redirect("inspection_records")
        data = inspection_pdf.records_pdf(
            picked,
            start,
            end,
            actor=request.user,
            with_costs=with_costs,
            with_photos=with_photos,
            request=request,
        )
        name = f"inspection-records-{start.isoformat()}-to-{end.isoformat()}.pdf"
        return attachments.pdf_response(data, name)
    return render(
        request,
        "operations/inspections/records.html",
        {
            "plans": plans,
            "start": start,
            "end": end,
            "can_costs": policy.can(request.user, "finance.view"),
        },
    )


def _lots(user):
    from community.models import Lot

    return Lot.objects.for_user(user).order_by("number")


def _date(raw, default):
    try:
        return _dt.date.fromisoformat(raw) if raw else default
    except ValueError:
        return default

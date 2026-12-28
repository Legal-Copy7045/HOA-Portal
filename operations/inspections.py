"""Inspections and upkeep (D-INSPECT, owner 2026-12-18): the services.

Who may do what (owner's choices, 2026-12-18):

* Board members and the manager see every plan, record inspections, set
  plans up and turn findings into work orders (``workorder.manage``).
* Members of a facilities committee named on a plan see that plan and record
  its inspections; nothing else (``inspection.record`` held through
  ``committee_member`` is checked against the plan's committee here).
* The auditor reads everything; only the board closes a finding without work.

Every write is audited (ids only); filed inspections never change.
"""

from __future__ import annotations

import calendar
import datetime as _dt
import hashlib
import itertools
import re
import secrets
from dataclasses import dataclass

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from core import policy, reminders
from core.policy import SYSTEM
from operations.inspection_models import (
    CHECKLIST_MAX,
    ITEM_TEXT_MAX,
    NOTE_MAX,
    PHOTOS_PER_INSPECTION,
    Finding,
    FindingState,
    Inspection,
    InspectionNote,
    InspectionPhoto,
    InspectionPlan,
    InspectionRecord,
    InspectionReminderMark,
    InspectionState,
    PlanKind,
    Rating,
    Reason,
    Result,
    Schedule,
)

FULL, THUMB = "full", "thumb"
RAIN_MAX_HUNDREDTHS = 2000  # 20 inches in a day: anything above is a typo
_DATE_RE = re.compile(r"^(\d{1,2})-(\d{1,2})$")


class InspectionError(ValueError):
    """A refusal whose message is safe to show."""


# --- Who may do what -------------------------------------------------------------------------


def is_staff(user) -> bool:
    """Board members and the manager: every plan."""
    return policy.can(user, "inspection.plan_manage")


def _facilities_committee_ids(user) -> frozenset[int]:
    """Active facilities committees this login sits on."""
    if user is SYSTEM or not policy.can(user, "inspection.record"):
        return frozenset()
    ids = policy.roles_for(user).committee_ids
    if not ids:
        return frozenset()
    from governance.models import Committee, CommitteeKind

    return frozenset(
        Committee.objects.filter(
            pk__in=ids, active=True, kind=CommitteeKind.FACILITIES
        ).values_list("pk", flat=True)
    )


def plans_for(user):
    """The plans this person may see: every plan for the board, the manager
    and the auditor; a facilities committee member's own committee's plans."""
    if not policy.can(user, "inspection.view"):
        return InspectionPlan.objects.none()
    roles = policy.roles_for(user)
    if user is SYSTEM or roles.groups & {policy.BOARD, policy.MANAGER, policy.AUDITOR}:
        return InspectionPlan.objects.all()
    return InspectionPlan.objects.filter(committee_id__in=_facilities_committee_ids(user))


def inspections_for(user):
    return Inspection.objects.filter(plan__in=plans_for(user))


def findings_for(user):
    return Finding.objects.filter(inspection__plan__in=plans_for(user))


def may_record(user, plan: InspectionPlan, *, filed: bool = False) -> bool:
    """``filed``: adding a note or a report to a filed inspection, which stays
    possible after its plan is retired (catch-up #315)."""
    if not (plan.active or filed) or not policy.can(user, "inspection.record"):
        return False
    if is_staff(user):
        return True
    return plan.committee_id is not None and plan.committee_id in _facilities_committee_ids(user)


def may_get_reminders(person, committee=None) -> bool:
    """Reminders name the plan, its due dates and a board-only link, so they
    go only to someone who may record it: a board member or the manager, or
    a member of the plan's facilities committee (Aikido PR 236)."""
    user = getattr(person, "user", None) if person is not None else None
    if user is None or not user.is_active or not policy.can(user, "inspection.record"):
        return False
    if is_staff(user):
        return True
    return committee is not None and committee.pk in _facilities_committee_ids(user)


def on_a_facilities_committee(user) -> bool:
    return bool(_facilities_committee_ids(user))


def reminder_email(plan: InspectionPlan) -> str:
    """The plan's assignee's address, if they may still get its reminders."""
    person = plan.assignee if plan.assignee_id else None
    if person is None or not person.email or not may_get_reminders(person, plan.committee):
        return ""
    return person.email


def _require_record(user, plan: InspectionPlan, *, filed: bool = False) -> None:
    if user is SYSTEM:  # a person records an inspection (the rain watch only opens one)
        raise PermissionDenied("a person records inspections")
    policy.require(user, "inspection.record")
    if not may_record(user, plan, filed=filed):
        raise PermissionDenied("not this plan")


# --- Schedules -------------------------------------------------------------------------------


def parse_dates(text: str) -> list[str]:
    """ "03-01, 06-01" or "Mar 1, Jun 1" -> ["03-01", "06-01"] (sorted, unique)."""
    out = set()
    for raw in re.split(r"[,;\n]+", text or ""):
        part = raw.strip()
        if not part:
            continue
        month = day = None
        m = _DATE_RE.match(part.replace("/", "-"))
        if m:
            month, day = int(m.group(1)), int(m.group(2))
        else:
            bits = part.replace(".", " ").split()
            if len(bits) == 2:
                names = {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
                names.update({n.lower(): i for i, n in enumerate(calendar.month_name) if n})
                month = names.get(bits[0].lower())
                day = int(bits[1]) if bits[1].isdecimal() else None
        if not month or not day or not 1 <= month <= 12:
            raise InspectionError(f'"{part}" is not a date like Mar 1 or 03-01.')
        if not 1 <= day <= calendar.monthrange(2023, month)[1]:  # never Feb 29
            raise InspectionError(f'"{part}" is not a day that comes every year.')
        out.add(f"{month:02d}-{day:02d}")
    return sorted(out)


def date_words(mmdd: str) -> str:
    month, day = (int(x) for x in mmdd.split("-"))
    return f"{calendar.month_abbr[month]} {day}"


SCHEDULE_FIELDS = ("schedule", "dates", "every_months", "starts_on")


def schedule_changes(plan: InspectionPlan, start, end=None) -> list:
    """The days from ``start`` to today on which the plan's schedule (its
    kind, dates, months or first due day) changed, from the plan's history,
    oldest first (catch-up #267: the records package's "Not done" rows follow
    the schedule as it is now, so a change after the period counts too;
    stand-in SIR-505). ``end`` is accepted and ignored."""
    rows = list(plan.history.order_by("history_date", "history_id"))
    days = []
    for before, after in itertools.pairwise(rows):
        day = timezone.localdate(after.history_date)
        if day < start:
            continue
        moved = any(getattr(before, f) != getattr(after, f) for f in SCHEDULE_FIELDS)
        if moved and day not in days:
            days.append(day)
    return days


def schedule_words(plan: InspectionPlan) -> str:
    if plan.schedule == Schedule.DATES and plan.dates:
        words = " · ".join(date_words(d) for d in plan.dates)
    elif plan.schedule == Schedule.MONTHS and plan.every_months:
        n = plan.every_months
        words = "Every month" if n == 1 else f"Every {n} months"
    else:
        words = "When started"
    return words


def rain_words(plan: InspectionPlan) -> str:
    if not plan.rain_hundredths:
        return ""
    return f"after more than {inches(plan.rain_hundredths)} in of rain in a day"


def inches(hundredths: int | None) -> str:
    if hundredths is None:
        return ""
    whole, frac = divmod(int(hundredths), 100)
    return f"{whole}.{frac:02d}".rstrip("0").rstrip(".") if frac else f"{whole}.0"


def _add_months(day: _dt.date, months: int) -> _dt.date:
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return _dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def years_on(day: _dt.date, years: int) -> _dt.date:
    """The same day ``years`` later (Feb 29 becomes the 28th)."""
    return _add_months(day, 12 * years)


def due_dates(plan: InspectionPlan, start: _dt.date, end: _dt.date) -> list[_dt.date]:
    """Scheduled dates from ``start`` to ``end`` (both included), never
    before the plan's own start."""
    start = max(start, plan.starts_on)
    out: list[_dt.date] = []
    if end < start:
        return out
    if plan.schedule == Schedule.DATES:
        for year in range(start.year, end.year + 1):
            for mmdd in plan.dates or []:
                month, day = (int(x) for x in mmdd.split("-"))
                when = _dt.date(year, month, day)
                if start <= when <= end:
                    out.append(when)
    elif plan.schedule == Schedule.MONTHS and plan.every_months:
        # Each date counted from the plan's start, so a 31st that falls on a short
        # month's 28th comes back to the 31st (release 0.144 review SIR-003).
        step = 0
        when = plan.starts_on
        while when <= end:
            if when >= start:
                out.append(when)
            step += 1
            when = _add_months(plan.starts_on, plan.every_months * step)
    return sorted(out)


def answered_rounds(plan: InspectionPlan) -> set[_dt.date]:
    return set(
        Inspection.objects.filter(plan=plan, state=InspectionState.FILED, round_due__isnull=False)
        # An after-storm inspection never answers a scheduled round, even when its
        # due date falls on one (release 0.144 review SIR-002).
        .exclude(reason=Reason.STORM)
        .values_list("round_due", flat=True)
    )


LATEST_START = 10 * 366  # days ahead; far beyond any real plan, far before the last date


def next_round(plan: InspectionPlan, today: _dt.date | None = None) -> _dt.date | None:
    """The earliest scheduled date not yet answered by a filed inspection:
    in the past when overdue. Looks back one year, or one whole turn of a
    plan due less often, so its missed round stays overdue (catch-up #315)."""
    today = today or timezone.localdate()
    if plan.schedule == Schedule.ON_DEMAND or not plan.active:
        return None
    done = answered_rounds(plan)
    turn = 31 * (plan.every_months or 0) if plan.schedule == Schedule.MONTHS else 0
    start = today - _dt.timedelta(days=max(366, turn))
    end = max(today, plan.starts_on) + _dt.timedelta(days=max(800, 2 * turn))
    for when in due_dates(plan, start, end):
        if when not in done:
            return when
    return None


def last_filed(plan: InspectionPlan):
    return (
        Inspection.objects.filter(plan=plan, state=InspectionState.FILED)
        .order_by("-filed_at", "-pk")
        .first()
    )


@dataclass
class Due:
    plan: InspectionPlan
    when: _dt.date
    reason: str  # scheduled or storm
    inspection: Inspection | None = None  # a draft already started

    @property
    def overdue(self) -> bool:
        return self.when < timezone.localdate()


def due_list(plans, today: _dt.date | None = None, *, window: bool = True) -> list[Due]:
    """What is due: each plan's next round (within its reminder window when
    ``window``) and every storm inspection not yet filed."""
    today = today or timezone.localdate()
    out: list[Due] = []
    for plan in plans:
        if not plan.active:
            continue
        when = next_round(plan, today)
        if when is not None and (
            not window or when - _dt.timedelta(days=plan.remind_days) <= today
        ):
            draft = Inspection.objects.filter(
                plan=plan, state=InspectionState.DRAFT, round_due=when, reason=Reason.SCHEDULED
            ).first()
            out.append(Due(plan, when, Reason.SCHEDULED, draft))
        for storm in Inspection.objects.filter(
            plan=plan, state=InspectionState.DRAFT, reason=Reason.STORM
        ):
            out.append(Due(plan, storm.round_due or today, Reason.STORM, storm))
    out.sort(key=lambda d: (d.when, d.plan.title))
    return out


# --- Plans -----------------------------------------------------------------------------------


def parse_checklist(text: str, old: list | None = None) -> list[dict]:
    """One item per line: "What to check | what to look for". An item whose
    words are unchanged keeps its key, so earlier answers still match."""
    editing = old is not None  # an existing plan, even one emptied (release review BUG-001)
    old = old or []
    by_text = {i["text"]: i["key"] for i in old}
    used = {i["key"] for i in old}
    n = max([int(k[1:]) for k in used if k[1:].isdigit()] or [0])
    items: list[dict] = []
    seen = set()
    for line in (text or "").splitlines():
        line = " ".join(line.split())
        if not line:
            continue
        words, _sep, hint = line.partition("|")
        words, hint = words.strip()[:ITEM_TEXT_MAX], hint.strip()[:ITEM_TEXT_MAX]
        if not words or words in seen:
            continue
        seen.add(words)
        key = by_text.get(words)
        if key is None:
            # A new item never takes the key of one removed earlier, so a draft's
            # answers and photos stay with their own item (release 0.144 review
            # SIR-006): past the highest key, with a random tail no removed item had.
            n += 1
            key = f"k{n}"
            if editing:
                key = f"k{n}-{secrets.token_hex(3)}"
        items.append({"key": key, "text": words, "hint": hint})
    if len(items) > CHECKLIST_MAX:
        raise InspectionError(f"A checklist can have {CHECKLIST_MAX} items at most.")
    return items


def checklist_text(items: list[dict]) -> str:
    return "\n".join(f"{i['text']} | {i['hint']}" if i.get("hint") else i["text"] for i in items)


def save_plan(
    *, actor, plan: InspectionPlan | None = None, request=None, **fields
) -> InspectionPlan:
    """Create or change a plan (board or manager)."""
    policy.require(actor, "inspection.plan_manage")
    title = " ".join((fields.get("title") or "").split())[:200]
    if not title:
        raise InspectionError("A plan needs a name.")
    kind = fields.get("kind") or PlanKind.INSPECTION
    if kind not in PlanKind.values:
        raise InspectionError("Choose inspection or maintenance.")
    schedule = fields.get("schedule") or Schedule.DATES
    if schedule not in Schedule.values:
        raise InspectionError("Choose when it is due.")
    dates = parse_dates(fields.get("dates_text", ""))
    every = fields.get("every_months")
    if schedule == Schedule.DATES and not dates:
        raise InspectionError("Give at least one date, like Mar 1.")
    if schedule == Schedule.MONTHS and not (isinstance(every, int) and 1 <= every <= 60):
        raise InspectionError("Every 1 to 60 months.")
    remind = fields.get("remind_days")
    remind = 14 if remind is None else remind
    if not 0 <= remind <= 90:
        raise InspectionError("Remind 0 to 90 days before.")
    rain = fields.get("rain_hundredths")
    if rain is not None and not 1 <= rain <= RAIN_MAX_HUNDREDTHS:
        raise InspectionError("Rain between 0.01 and 20 inches.")
    rain_days = fields.get("rain_days") or 2
    if not 1 <= rain_days <= 30:
        raise InspectionError("Inspect within 1 to 30 days after rain.")
    checklist = parse_checklist(fields.get("checklist_text", ""), plan.checklist if plan else None)
    if kind == PlanKind.INSPECTION and not checklist:
        raise InspectionError("An inspection plan needs at least one checklist item.")
    committee = fields.get("committee")
    if committee is not None:
        from governance.models import CommitteeKind

        if committee.kind != CommitteeKind.FACILITIES or not committee.active:
            raise InspectionError("Only an active facilities committee can record inspections.")
    assignee = fields.get("assignee")
    if assignee is not None and not may_get_reminders(assignee, committee):
        raise InspectionError(
            "Reminders go only to a board member, the manager or a member of the plan's "
            "facilities committee."
        )
    values = {
        "title": title,
        "kind": kind,
        "citation": " ".join((fields.get("citation") or "").split())[:200],
        "schedule": schedule,
        "dates": dates if schedule == Schedule.DATES else [],
        "every_months": every if schedule == Schedule.MONTHS else None,
        "starts_on": fields.get("starts_on") or (plan.starts_on if plan else timezone.localdate()),
        "remind_days": remind,
        "rain_hundredths": rain,
        "rain_days": rain_days,
        "checklist": checklist,
        "committee": committee,
        "assignee": assignee,
        "category": fields.get("category"),
        "contract": fields.get("contract"),
    }
    places = fields.get("places")
    with transaction.atomic():
        if plan is None:
            plan = InspectionPlan.objects.create(created_by=actor, **values)
            action = "inspection.plan_created"
        else:
            plan = InspectionPlan.objects.select_for_update().get(pk=plan.pk)
            for name, value in values.items():
                setattr(plan, name, value)
            plan.save()
            action = "inspection.plan_changed"
        if places is not None:
            plan.places.set(places)
        record_event(
            action, actor=actor, request=request, target=plan, metadata={"plan_id": plan.pk}
        )
    return plan


def set_plan_active(plan: InspectionPlan, active: bool, *, actor, request=None) -> InspectionPlan:
    """Retire a plan (it stops coming due; its records stay) or bring it back."""
    policy.require(actor, "inspection.plan_manage")
    with transaction.atomic():
        plan = InspectionPlan.objects.select_for_update().get(pk=plan.pk)
        if plan.active == active:
            return plan
        plan.active = active
        plan.save()
        record_event(
            "inspection.plan_restored" if active else "inspection.plan_retired",
            actor=actor,
            request=request,
            target=plan,
            metadata={"plan_id": plan.pk},
        )
    return plan


# Templates the board starts from (owner 2026-12-18: the stormwater basin first).
TEMPLATES = {
    "stormwater": {
        "title": "Stormwater facilities inspection",
        "kind": PlanKind.INSPECTION,
        "citation": "Declaration § 4.2 and Exhibit C",
        "schedule": Schedule.DATES,
        "dates_text": "Mar 1, Jun 1, Sep 1, Dec 1",
        "rain_hundredths": 100,
        "rain_days": 2,
        "checklist_text": "\n".join(
            [
                "Inflow pipes and headwalls | Clear of debris, no cracks or scour at the outlet",
                "Basin floor: sediment and trash | Sediment over 3 inches deep, or trash to remove",
                "Outlet riser, orifices and trash rack | Nothing blocking the openings",
                "Embankment and side slopes | Erosion, slumping, animal burrows, woody growth",
                "Vegetation height | 12 inches at most in the basin areas (Exhibit C item 5)",
                "Standing water 72 hours after rain | Ponding means the soil media may need "
                "replacing (Exhibit C item 8)",
                "Emergency spillway | Clear, stable, no erosion",
                "Inlets and storm sewer pipes | Silt, debris and trash (Exhibit C item 2)",
                "Paved roads | Debris build-up on the streets (Exhibit C item 3)",
            ]
        ),
    },
    "pipes": {
        "title": "Storm sewer pipes and inlets: clean out",
        "kind": PlanKind.MAINTENANCE,
        "citation": "Declaration Exhibit C item 2",
        "schedule": Schedule.MONTHS,
        "every_months": 3,
        "checklist_text": "",
    },
    "sweeping": {
        "title": "Street sweeping",
        "kind": PlanKind.MAINTENANCE,
        "citation": "Declaration Exhibit C item 7",
        "schedule": Schedule.MONTHS,
        "every_months": 3,
        "checklist_text": "",
    },
}


# --- Inspections -----------------------------------------------------------------------------


def lock_plan(plan: InspectionPlan) -> InspectionPlan:
    """Hold the plan's row until the transaction ends (call inside one) and
    return it as it is now, so what follows never uses an older copy."""
    return InspectionPlan.objects.select_for_update().get(pk=plan.pk)


def start_inspection(
    plan: InspectionPlan,
    *,
    actor,
    reason: str = Reason.SCHEDULED,
    storm_on: _dt.date | None = None,
    rain_hundredths: int | None = None,
    request=None,
) -> Inspection:
    """Open (or return) a draft. A scheduled one answers the plan's next
    round; a storm one is due ``rain_days`` after the rain; an extra one
    answers nothing on the schedule."""
    _require_record(actor, plan)
    if reason not in Reason.values:
        raise InspectionError("Choose why this inspection is done.")
    with transaction.atomic():
        # One draft per round or rainy day: the plan's row is the lock, so two
        # people starting the same round at once get the same draft (Aikido PR 236).
        plan = lock_plan(plan)
        _require_record(actor, plan)  # again on the locked row: retired meanwhile refuses
        today = timezone.localdate()
        round_due = None
        if reason == Reason.SCHEDULED:
            round_due = next_round(plan, today)
            if round_due is None:
                raise InspectionError("Nothing is scheduled for this plan: start an extra one.")
            existing = Inspection.objects.filter(
                plan=plan, state=InspectionState.DRAFT, round_due=round_due, reason=reason
            ).first()
            if existing is not None:
                return existing
        elif reason == Reason.STORM:
            if storm_on is None or storm_on > today or storm_on < today - _dt.timedelta(days=30):
                raise InspectionError("Give the day it rained (within the last 30 days).")
            if rain_hundredths is not None and not 0 <= rain_hundredths <= RAIN_MAX_HUNDREDTHS:
                raise InspectionError("Rain between 0 and 20 inches.")
            existing = (
                Inspection.objects.filter(plan=plan, reason=reason, storm_on=storm_on)
                .exclude(state=InspectionState.DISCARDED)
                .first()
            )
            if existing is not None:
                return existing
            round_due = storm_on + _dt.timedelta(days=plan.rain_days)
        inspection = Inspection.objects.create(
            plan=plan,
            reason=reason,
            round_due=round_due,
            storm_on=storm_on if reason == Reason.STORM else None,
            rain_hundredths=rain_hundredths if reason == Reason.STORM else None,
            started_by=actor,
            checklist=plan.checklist,
            places=[p.name for p in plan.places.all()],
            place_ids=[p.pk for p in plan.places.all()],
        )
        record_event(
            "inspection.started",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"plan_id": plan.pk, "inspection_id": inspection.pk, "reason": reason},
        )
    return inspection


def _draft_for_update(inspection: Inspection, actor) -> Inspection:
    inspection = Inspection.objects.select_for_update().select_related("plan").get(pk=inspection.pk)
    _require_record(actor, inspection.plan)
    if inspection.state != InspectionState.DRAFT:
        raise InspectionError("This inspection is filed and can no longer change.")
    return inspection


def checklist_of(inspection: Inspection) -> list[dict]:
    """The items this inspection answers: as filed, else as they were when
    someone began it, else (not begun yet) the plan's own."""
    if inspection.state == InspectionState.FILED and hasattr(inspection, "record"):
        return inspection.record.checklist
    if inspection.checklist is not None:
        return inspection.checklist
    return inspection.plan.checklist


def places_of(inspection: Inspection) -> list[str]:
    """The names of the places it looked at, kept the same way."""
    if inspection.state == InspectionState.FILED and hasattr(inspection, "record"):
        return inspection.record.places
    if inspection.places is not None:
        return inspection.places
    return [p.name for p in inspection.plan.places.all()]


def _begin(inspection: Inspection) -> None:
    """Keep the checklist and places from the first answer or photo on."""
    if inspection.checklist is None:
        inspection.checklist = inspection.plan.checklist
    if inspection.places is None:
        inspection.places = [p.name for p in inspection.plan.places.all()]
        inspection.place_ids = [p.pk for p in inspection.plan.places.all()]


JOINED_MAX = 5 * NOTE_MAX
ANSWER_FIELDS = ("result", "note", "urgent")


def field_print(value) -> str:
    """A short print of a field's value: a page sends back the one of what it showed, so it is
    known what was changed on it and what someone else saved since."""
    text = "1" if value is True else str(value or "").replace("\r\n", "\n").strip()
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _joined(theirs: str, mine: str) -> str:
    """Two texts written at the same time, both whole; words both have are there once."""
    theirs, mine = (theirs or "").strip(), (mine or "").strip()[:JOINED_MAX]
    if theirs in mine or mine in theirs:
        return max(theirs, mine, key=len)
    return f"{theirs}\n{mine}"


def merge_answer(saved: dict, sent: dict) -> tuple[dict, bool]:
    """``sent`` from a page that showed ``sent["seen"]``, put into what is saved now. Only what
    was changed on that page counts. Where someone else changed the same thing since: their
    result stays (True comes back), both notes are kept, and an urgent mark stays, with the
    problem it was put on."""
    out, kept = {}, False
    for name in ANSWER_FIELDS:
        mine, theirs = sent.get(name), saved.get(name)
        seen = sent["seen"].get(name)
        if seen == field_print(mine):
            out[name] = theirs
        elif field_print(theirs) in (seen, field_print(mine)):
            out[name] = mine
        elif name == "result":
            out[name], kept = theirs, True
        elif name == "note":
            out[name] = _joined(theirs, mine)
        else:
            out[name] = bool(theirs or mine)
    marked = saved.get("urgent") and sent["seen"].get("urgent") != field_print(True)
    if marked and out["result"] != saved.get("result"):
        out["result"], kept = saved.get("result"), True
    return out, kept


def save_answers(
    inspection: Inspection,
    *,
    actor,
    answers: dict,
    weather: str | None = None,
    summary: str | None = None,
    rating: str = "",
    seen: dict | None = None,
    request=None,
) -> Inspection:
    """Keep what has been answered so far (only for this inspection's items).
    Items not in ``answers``, and a text that is None, stay as they are. ``seen``: the prints
    of the weather, summary and rating the page showed. What someone else changed meanwhile,
    and which therefore kept their result, is on the returned inspection (``kept_results``,
    the items' texts)."""
    seen = seen or {}
    kept_results = []
    with transaction.atomic():
        inspection = _draft_for_update(inspection, actor)
        _begin(inspection)
        texts = {i["key"]: i["text"] for i in checklist_of(inspection)}
        clean = dict(inspection.answers)
        for key, value_sent in (answers or {}).items():
            if key not in texts:
                continue
            value = value_sent
            if "seen" in value:
                if value.get("result") and value["result"] not in Result.values:
                    raise InspectionError("Answer OK, Problem or N/A.")
                value, kept = merge_answer(clean.get(key, {}), value)
                if kept:
                    kept_results.append(texts[key])
            result = value.get("result") or ""
            urgent = bool(value.get("urgent"))
            if not result and clean.get(key, {}).get("result"):
                # A result can't be unselected: this page was opened before it was chosen.
                result = clean[key]["result"]
                urgent = urgent or bool(clean[key].get("urgent"))
            if not result and not (value.get("note") or "").strip() and key not in clean:
                continue  # nothing typed, nothing to clear
            if result and result not in Result.values:
                raise InspectionError("Answer OK, Problem or N/A.")
            # Joined notes may be longer than one person can type at once.
            most = JOINED_MAX if "seen" in value_sent else NOTE_MAX
            clean[key] = {
                "result": result,
                "note": (value.get("note") or "").strip()[:most],
                "urgent": urgent and result == Result.PROBLEM,
            }
        if rating and rating not in Rating.values:
            raise InspectionError("Choose Good, Fair or Poor.")
        inspection.answers = clean

        def clash(name: str, sent) -> bool:
            theirs = field_print(getattr(inspection, name))
            return name in seen and theirs not in (seen[name], field_print(sent))

        if weather is not None and clash("weather", weather):
            weather = None
            kept_results.append("Weather")
        if rating and clash("rating", rating):
            rating = ""
            kept_results.append("Overall result")
        if weather is not None:
            inspection.weather = " ".join(weather.split())[:120]
        if summary is not None:
            both = clash("summary", summary)
            # One the page showed may be two people's, longer than one can type at once.
            summary = summary.strip()[: JOINED_MAX if "summary" in seen else NOTE_MAX]
            summary = _joined(inspection.summary, summary) if both else summary
            inspection.summary = summary[:JOINED_MAX]
        inspection.rating = rating or inspection.rating
        inspection.save()
    inspection.kept_results = kept_results
    return inspection


def _photos(inspection: Inspection):
    return InspectionPhoto.objects.filter(inspection=inspection, removed=False)


def problems_without_photo(inspection: Inspection) -> list[str]:
    with_photo = set(_photos(inspection).values_list("item_key", flat=True))
    return [
        i["text"]
        for i in checklist_of(inspection)
        if inspection.answers.get(i["key"], {}).get("result") == Result.PROBLEM
        and i["key"] not in with_photo
    ]


def what_is_missing(inspection: Inspection) -> list[str]:
    """Why the inspection cannot be filed yet, in plain words."""
    out = []
    plan = inspection.plan
    checklist = checklist_of(inspection)
    unanswered = [
        i["text"] for i in checklist if not inspection.answers.get(i["key"], {}).get("result")
    ]
    if unanswered:
        out.append(f"Answer every item ({len(unanswered)} left).")
    no_note = [
        i["text"]
        for i in checklist
        if inspection.answers.get(i["key"], {}).get("result") == Result.PROBLEM
        and not inspection.answers[i["key"]].get("note")
    ]
    if no_note:
        out.append("Say what you saw for each problem.")
    if problems_without_photo(inspection):
        out.append("Add a photo for each problem.")
    if plan.kind == PlanKind.INSPECTION and not inspection.rating:
        out.append("Choose the overall result: Good, Fair or Poor.")
    return out


def file_inspection(inspection: Inspection, *, actor, request=None) -> Inspection:
    """File it: the record is frozen and every problem becomes a finding.
    Urgent findings are emailed to the board at once."""
    with transaction.atomic():
        inspection = _draft_for_update(inspection, actor)
        plan = inspection.plan
        if plan.kind == PlanKind.MAINTENANCE and not inspection.rating:
            inspection.rating = Rating.GOOD
        missing = what_is_missing(inspection)
        if missing:
            raise InspectionError(" ".join(missing))
        _begin(inspection)
        checklist, places = checklist_of(inspection), places_of(inspection)
        now = timezone.now()
        inspection.state = InspectionState.FILED
        inspection.filed_at = now
        inspection.save()
        InspectionRecord.objects.create(
            inspection=inspection,
            plan_title=plan.title,
            citation=plan.citation,
            places=places,
            checklist=checklist,
            answers=inspection.answers,
            rating=inspection.rating,
            summary=inspection.summary,
            reason=inspection.reason,
            round_due=inspection.round_due,
            storm_on=inspection.storm_on,
            rain_hundredths=inspection.rain_hundredths,
            weather=inspection.weather,
            filed_by=actor,
            filed_at=now,
        )
        urgent = []
        for item in checklist:
            answer = inspection.answers.get(item["key"], {})
            if answer.get("result") != Result.PROBLEM:
                continue
            finding = Finding.objects.create(
                inspection=inspection,
                item_key=item["key"],
                item_text=item["text"],
                note=answer.get("note", ""),
                urgent=bool(answer.get("urgent")),
            )
            if finding.urgent:
                urgent.append(finding)
        record_event(
            "inspection.filed",
            actor=actor,
            request=request,
            target=inspection,
            metadata={
                "plan_id": plan.pk,
                "inspection_id": inspection.pk,
                "rating": inspection.rating,
                "findings": inspection.findings.count(),
            },
        )
        if urgent:
            alert_due(inspection, URGENT)
            transaction.on_commit(lambda: _tell_board_urgent(inspection.pk))
    return inspection


# --- Alerts sent as something happens (catch-up #321) ------------------------------------------

URGENT, RAIN = "urgent", "rain"
ALERT_TRIES_DAYS = 3
_ALERT_SETTLE = _dt.timedelta(minutes=10)


def _alert_mark(inspection: Inspection, what: str) -> dict:
    day = timezone.localdate(inspection.filed_at or inspection.started_at)
    if what == RAIN:
        day = inspection.storm_on
    return {
        "plan": inspection.plan,
        "reason": f"{what}:{inspection.pk}",
        "due_on": day,
        "sent_on": day,
    }


def alert_due(inspection: Inspection, what: str) -> None:
    """Record that this alert is owed (call it in the transaction that decides
    it): if the email then fails, ``send_owed_alerts`` sends it again."""
    InspectionReminderMark.objects.create(
        **_alert_mark(inspection, what), kind=InspectionReminderMark.DUE
    )


def send_owed_alerts(now: _dt.datetime | None = None) -> int:
    """Send the alerts whose own email did not reach everyone, for a few days.
    Runs with the inspection tasks; whoever has it already is not told twice."""
    from core import locks
    from operations.rain_watch import _tell

    now = now or timezone.now()
    owed = InspectionReminderMark.objects.filter(
        kind=InspectionReminderMark.DUE,
        at__gte=now - _dt.timedelta(days=ALERT_TRIES_DAYS),
        at__lte=now - _ALERT_SETTLE,  # its own email may still be going out
    )
    sent = 0
    for row in owed.order_by("at", "pk"):
        # The two inspection jobs may run at the same moment: one of them sends it (#574).
        with locks.held_alone(InspectionReminderMark, row.pk) as mine:
            if mine:
                sent += _send_owed(row, _tell)
    return sent


def _send_owed(row, tell_rain) -> int:
    done = InspectionReminderMark.objects.filter(
        plan=row.plan, reason=row.reason, kind=InspectionReminderMark.DONE
    )
    if done.exists():
        return 0
    what, _sep, pk = row.reason.partition(":")
    inspection = Inspection.objects.filter(pk=pk).first() if pk.isdigit() else None
    if inspection is None:
        return 0
    if what == RAIN and (inspection.state != InspectionState.DRAFT or not inspection.plan.active):
        return 0  # filed, discarded or the plan retired meanwhile: nothing left to do
    return tell_rain(inspection.pk) if what == RAIN else _tell_board_urgent(inspection.pk)


def _mail_each(
    mark: dict, emails, *, subject: str, body: str, due=None, urgent=False, reminder=""
) -> int:
    """One email per person who does not have this one yet (``mark``), each
    remembered as it goes, so a later try mails only those whose email failed
    (catch-up #321). Marked done once everyone has it. Returns how many went.

    Members who chose a digest get it collected; the rest are mailed now.
    Durable marks (catch-up #265): each member's digest hold is recorded in
    the same transaction as the hold, so a retry never holds it twice
    (Aikido PR 236). A retry reads each member's delivery choice again: a
    member who moved from the digest to email at once since the hold is
    mailed now."""
    from django.db import IntegrityError

    from comms import mailhold
    from comms.notify import board_digest_modes, hold_for_board_digest, mail_board

    to = {e for e in emails if e}
    have = _have_it(mark)
    direct = {e for e in to if e.lower() not in have}
    if not urgent:
        with transaction.atomic():
            held_before = _marked(mark, InspectionReminderMark.HELD)
            new = hold_for_board_digest(
                direct - held_before,
                subject=subject,
                body=body,
                area="Inspections",
                due=due,
                reminder=reminder,
            )
            if new:
                _mark(mark, InspectionReminderMark.HELD, new)
        held = (held_before | set(new)) & set(board_digest_modes(held_before | set(new)))
        direct -= held
    went = kept = 0
    for address in sorted(direct):
        if mail_board(
            {address},
            subject=subject,
            body=body,
            area="Inspections",
            due=due,
            urgent=urgent,
            audience=to,
            reminder=reminder,
        ):
            went += 1
        elif mailhold.active() and not mailhold.address_allowed(address):
            kept += 1  # the message hold keeps this copy: another try would only add a second
        else:
            continue
        _mark(mark, InspectionReminderMark.SENT, {address})
    if went + kept == len(direct):
        try:
            with transaction.atomic():
                InspectionReminderMark.objects.create(**mark, kind=InspectionReminderMark.DONE)
        except IntegrityError:
            pass
    return went


def _marked(mark: dict, kind: str) -> set[str]:
    """The addresses already marked ``kind`` for this email (catch-up #265)."""
    return set(
        InspectionReminderMark.objects.filter(**mark, kind=kind)
        .exclude(user__email="")
        .values_list("user__email", flat=True)
    )


def _have_it(mark: dict) -> set[str]:
    """The addresses (small letters) of everyone already mailed this one: the login's and
    the person's own, as a plan's assignee is mailed at the latter."""
    rows = InspectionReminderMark.objects.filter(
        **mark, kind=InspectionReminderMark.SENT, user__isnull=False
    ).values_list("user__email", "user__person__email")
    return {e.lower() for row in rows for e in row if e}


def _mark(mark: dict, kind: str, emails) -> None:
    from accounts.models import User

    emails = list(emails)
    theirs = Q(email__in=emails) | Q(person__email__in=emails)
    for user in User.objects.filter(theirs, is_active=True).distinct():
        InspectionReminderMark.objects.get_or_create(**mark, kind=kind, user=user)


def _tell_board_urgent(inspection_id: int) -> int:
    from django.conf import settings
    from django.urls import reverse

    from community.services import board_emails

    inspection = Inspection.objects.select_related("plan").get(pk=inspection_id)
    rows = inspection.findings.filter(urgent=True)
    lines = "\n".join(f"- {f.item_text}: {f.note}" for f in rows)
    url = settings.PORTAL_BASE_URL + reverse("inspection_detail", args=[inspection.pk])
    places = ", ".join(places_of(inspection))
    where = f" at {places}" if places else ""
    done = inspection.done_on
    when = "today" if done == timezone.localdate() else f"on {done:%B} {done.day}"
    return _mail_each(
        _alert_mark(inspection, URGENT),
        board_emails(),
        subject=f"Urgent: {inspection.plan.title} found a problem"[:200],
        body=(
            f"An inspection{where}, filed {when}, marked these problems urgent:\n\n{lines}\n\n"
            f"What to do: open the inspection and make a work order:\n{url}\n\n"
            f"-- \n{settings.SITE_NAME}"
        ),
        urgent=True,
    )


def discard_inspection(inspection: Inspection, *, actor, request=None) -> Inspection:
    """Throw a draft away (it stays in the history as discarded)."""
    with transaction.atomic():
        inspection = _draft_for_update(inspection, actor)
        inspection.state = InspectionState.DISCARDED
        inspection.save()
        record_event(
            "inspection.discarded",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"inspection_id": inspection.pk},
        )
    return inspection


def add_note(inspection: Inspection, *, actor, text: str, request=None) -> InspectionNote:
    """A correction or later remark on a filed inspection (never an edit)."""
    _require_record(actor, inspection.plan, filed=inspection.state == InspectionState.FILED)
    text = (text or "").strip()[:NOTE_MAX]
    if not text:
        raise InspectionError("Write the note.")
    if inspection.state != InspectionState.FILED:
        raise InspectionError("Notes are added to filed inspections; change the draft instead.")
    with transaction.atomic():
        note = InspectionNote.objects.create(inspection=inspection, text=text, by=actor)
        record_event(
            "inspection.note_added",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"inspection_id": inspection.pk, "note_id": note.pk},
        )
    return note


REPORT = "report"
REPORTS_PER_INSPECTION = 10


def add_report(inspection: Inspection, *, actor, uploaded, request=None):
    """A vendor's or engineer's report (PDF or photo of it) kept with the
    inspection, on a draft or after filing (reports often come later). Never
    removed: it is part of the record."""
    from documents import attachments
    from documents.services import DocumentError
    from documents.validation import convert_ahead

    _require_record(actor, inspection.plan, filed=inspection.state == InspectionState.FILED)
    convert_ahead(uploaded)  # before the inspection is locked
    with transaction.atomic():
        # Read again under its lock: discarded in another tab meanwhile refuses (#321).
        inspection = (
            Inspection.objects.select_for_update().select_related("plan").get(pk=inspection.pk)
        )
        _require_record(actor, inspection.plan, filed=inspection.state == InspectionState.FILED)
        if inspection.state == InspectionState.DISCARDED:
            raise InspectionError("This inspection was discarded.")
        try:
            att = attachments.attach(
                inspection,
                uploaded,
                actor=actor,
                label=REPORT,
                request=request,
                label_max=REPORTS_PER_INSPECTION,
            )
        except DocumentError as exc:
            raise InspectionError(str(exc)) from exc
        record_event(
            "inspection.report_added",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"inspection_id": inspection.pk, "attachment_id": att.pk},
        )
    return att


def reports_of(inspection: Inspection):
    from documents import attachments

    return attachments.attachments_for(inspection).filter(label=REPORT).order_by("uploaded_at")


# --- Photos ----------------------------------------------------------------------------------


def add_photo(
    inspection: Inspection,
    *,
    actor,
    uploaded,
    item_key: str = "",
    caption: str = "",
    request=None,
) -> InspectionPhoto:
    """One photo for a checklist item (or the visit). Checked, scanned, then
    re-encoded so no location or camera data is kept; the original is never
    stored."""
    from community.vendor_review_photos import PhotoError, made_safe
    from documents import attachments
    from documents.services import DocumentError

    def check(inspection):
        keys = {i["key"] for i in checklist_of(inspection)}
        if item_key and item_key not in keys:
            raise InspectionError("That checklist item is not on this inspection.")
        if _photos(inspection).count() >= PHOTOS_PER_INSPECTION:
            raise InspectionError(f"An inspection can have {PHOTOS_PER_INSPECTION} photos at most.")

    # Whose inspection it is, before the photo is read; all of it again under the lock.
    now = Inspection.objects.select_related("plan").get(pk=inspection.pk)
    _require_record(actor, now.plan)
    check(now)
    try:
        made = made_safe(uploaded)
    except PhotoError as exc:
        raise InspectionError(str(exc)) from exc
    with transaction.atomic():
        inspection = _draft_for_update(inspection, actor)
        check(inspection)
        if inspection.checklist is None:
            _begin(inspection)
            inspection.save()
        photo = InspectionPhoto.objects.create(
            inspection=inspection,
            item_key=item_key,
            caption=" ".join((caption or "").split())[:120],
            width=made["width"],
            height=made["height"],
            added_by=actor,
        )
        try:
            for label in (FULL, THUMB):
                file = SimpleUploadedFile(
                    f"inspection-{label}.jpg", made[label], content_type="image/jpeg"
                )
                attachments.attach(photo, file, actor=actor, label=label, allowed={"jpg"})
        except DocumentError as exc:
            raise InspectionError(str(exc)) from exc
        record_event(
            "inspection.photo_added",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"inspection_id": inspection.pk, "photo_id": photo.pk},
        )
    return photo


def remove_photo(photo: InspectionPhoto, *, actor, request=None) -> None:
    """Take a photo off a draft (the files are kept, never shown)."""
    with transaction.atomic():
        inspection = _draft_for_update(photo.inspection, actor)
        photo = InspectionPhoto.objects.select_for_update().get(pk=photo.pk, inspection=inspection)
        if photo.removed:
            return
        photo.removed = True
        photo.save()
        record_event(
            "inspection.photo_removed",
            actor=actor,
            request=request,
            target=inspection,
            metadata={"inspection_id": inspection.pk, "photo_id": photo.pk},
        )


def photo_file(photo: InspectionPhoto, label: str = FULL):
    from documents import attachments

    return attachments.attachments_for(photo).filter(label=label).order_by("-uploaded_at").first()


def photos_of(inspection: Inspection) -> list[dict]:
    """Photos shown on the page (removed ones never), each with its item."""
    from django.urls import reverse

    texts = {i["key"]: i["text"] for i in checklist_of(inspection)}
    return [
        {
            "photo": p,
            "item": texts.get(p.item_key, ""),
            "url": reverse("inspection_photo", args=[inspection.pk, p.pk]),
            "thumb_url": reverse("inspection_photo", args=[inspection.pk, p.pk]) + "?view=thumb",
        }
        for p in _photos(inspection)
    ]


# --- Findings --------------------------------------------------------------------------------


def finding_to_work_order(finding: Finding, *, actor, request=None):
    """Make a work order from a finding: its words, the place inspected (as
    filed: the plan may look after another place by now, #321) and a link
    back. The work order's own steps (estimate, approval, invoice) follow."""
    from community.models import CommonArea
    from operations.services import create_work_order

    policy.require(actor, "workorder.manage")
    with transaction.atomic():
        finding = (
            Finding.objects.select_for_update()
            .select_related("inspection__plan")
            .get(pk=finding.pk)
        )
        if finding.state != FindingState.OPEN:
            raise InspectionError("This finding already has a work order or is closed.")
        plan = finding.inspection.plan
        names = places_of(finding.inspection)
        place = CommonArea.objects.filter(name__in=names).order_by("name").first()
        # Named too when there are several, or when the one inspected was renamed.
        where = f" Inspected: {', '.join(names)}." if len(names) > 1 or not place else ""
        description = (
            f"{finding.note}\n\nFound by the inspection on "
            f"{finding.inspection.done_on:%B} {finding.inspection.done_on.day}, "
            f"{finding.inspection.done_on.year} ({plan.title})." + (where if names else "")
        ).strip()
        wo = create_work_order(
            title=f"{finding.item_text}"[:200],
            description=description,
            common_area=place,
            priority="urgent" if finding.urgent else "normal",
            actor=actor,
            request=request,
        )
        finding.work_order = wo
        finding.state = FindingState.WORK_ORDER
        finding.save()
        record_event(
            "inspection.finding_work_order",
            actor=actor,
            request=request,
            target=finding.inspection,
            metadata={"finding_id": finding.pk, "work_order_id": wo.pk},
        )
    return wo


def close_finding(finding: Finding, *, actor, note: str, request=None) -> Finding:
    """The board closes a finding without work, saying why (a decision)."""
    policy.require(actor, "inspection.finding_close", matter=finding.inspection)
    note = (note or "").strip()[:NOTE_MAX]
    if not note:
        raise InspectionError("Say why it is closed without work: it goes in the records.")
    with transaction.atomic():
        finding = Finding.objects.select_for_update().get(pk=finding.pk)
        if finding.state != FindingState.OPEN:
            raise InspectionError("Only an open finding without a work order can be closed.")
        finding.state = FindingState.CLOSED
        finding.resolution = note
        finding.resolved_at = timezone.now()
        finding.resolved_by = actor
        finding.save()
        record_event(
            "inspection.finding_closed",
            actor=actor,
            request=request,
            target=finding.inspection,
            metadata={"finding_id": finding.pk},
        )
    return finding


def set_finding_follow_up(finding: Finding, on, *, actor, request=None) -> Finding:
    policy.require(actor, "inspection.plan_manage")
    with transaction.atomic():
        finding = Finding.objects.select_for_update().get(pk=finding.pk)
        if not finding.is_open:
            raise InspectionError("This finding is already resolved.")
        finding.follow_up_on = on
        finding.save()
        record_event(
            "inspection.finding_follow_up",
            actor=actor,
            request=request,
            target=finding.inspection,
            metadata={"finding_id": finding.pk},
        )
    return finding


def work_order_done(wo, actor) -> None:
    """A work order made from findings was completed: they are fixed."""
    user = None if actor is SYSTEM else actor
    for finding in Finding.objects.select_for_update().filter(
        work_order=wo, state=FindingState.WORK_ORDER
    ):
        finding.state = FindingState.FIXED
        finding.resolution = f"Fixed by work order WO-{wo.pk}."
        finding.resolved_at = timezone.now()
        finding.resolved_by = user
        finding.save()
        record_event(
            "inspection.finding_fixed",
            actor=user,
            target=finding.inspection,
            metadata={"finding_id": finding.pk, "work_order_id": wo.pk},
        )


def work_order_cancelled(wo, actor) -> None:
    """A cancelled work order sends its findings back to open."""
    user = None if actor is SYSTEM else actor
    for finding in Finding.objects.select_for_update().filter(
        work_order=wo, state=FindingState.WORK_ORDER
    ):
        finding.state = FindingState.OPEN
        finding.save()
        record_event(
            "inspection.finding_reopened",
            actor=user,
            target=finding.inspection,
            metadata={"finding_id": finding.pk, "work_order_id": wo.pk},
        )


def findings_of_work_order(wo) -> list[Finding]:
    return list(Finding.objects.filter(work_order=wo).select_related("inspection__plan"))


# --- Money -----------------------------------------------------------------------------------

SPENT_STATES = ("approved", "paid")


def _spent(rows) -> dict:
    from operations.spending import closed_unpaid

    out = {"operating": 0, "reserve": 0, "total": 0, "invoices": []}
    for inv in rows.select_related("vendor", "work_order").order_by("-invoice_date", "-pk"):
        fund = "reserve" if inv.fund == "reserve" else "operating"
        out[fund] += inv.amount_cents
        out["total"] += inv.amount_cents
        out["invoices"].append(inv)
    for fund, less in (
        ("reserve", closed_unpaid(rows.filter(fund="reserve"))),
        ("operating", closed_unpaid(rows.exclude(fund="reserve"))),
    ):
        out[fund] -= less
        out["total"] -= less
    return out


def costs(*, plans=None, year: int | None = None, work_orders=None) -> dict:
    """Approved invoices on the work orders made from these plans' findings
    or done on their places, and under a maintenance plan's contract, by
    fund: {"operating", "reserve", "total", "invoices"} in cents."""
    from operations.models import Invoice, WorkOrder

    if work_orders is None:
        plans = list(plans or [])
        place_ids = {p.pk for plan in plans for p in plan.places.all()}
        wo_ids = set(
            Finding.objects.filter(
                inspection__plan__in=plans, work_order__isnull=False
            ).values_list("work_order_id", flat=True)
        )
        wo_ids |= set(
            WorkOrder.objects.filter(common_area_id__in=place_ids).values_list("pk", flat=True)
        )
        contract_ids = {plan.contract_id for plan in plans if plan.contract_id}
        which = Q(work_order_id__in=wo_ids) | Q(contract_id__in=contract_ids)
    else:
        which = Q(work_order_id__in={w.pk for w in work_orders})
    rows = Invoice.objects.filter(which, state__in=SPENT_STATES)
    if year is not None:
        rows = rows.filter(invoice_date__year=year)
    return _spent(rows)


def costs_by_place(year: int) -> list[dict]:
    """Each common area's spending in the year (approved invoices on its work
    orders and on the contracts of plans that look after it), by fund."""
    from community.models import CommonArea
    from operations.models import Invoice

    out = []
    plans = list(InspectionPlan.objects.filter(contract__isnull=False).prefetch_related("places"))
    for place in CommonArea.objects.order_by("name"):
        contract_ids = {p.contract_id for p in plans if place in p.places.all()}
        rows = Invoice.objects.filter(
            Q(work_order__common_area=place) | Q(contract_id__in=contract_ids),
            state__in=SPENT_STATES,
            invoice_date__year=year,
        )
        spent = _spent(rows)
        if spent["total"]:
            out.append({"place": place, **spent})
    return out


# --- Declaration § 3.3: an owner's cost through the violation process -------------------------


def owner_cost_source() -> str:
    """The section that makes the owner pay (a setting, catch-up #316); "" for none."""
    from community.rules import recorded_blank, rule

    key = "inspection.owner_cost_source"
    return "" if recorded_blank(key) else (rule(key) or "").strip()


def finding_to_violation(finding: Finding, *, lot, actor, request=None):
    """Start the violation process for the home whose alteration or
    obstruction caused this finding (owner 2026-12-18: notice, the owner's
    response, then the charge, all in the violation's own steps)."""
    from compliance import services as compliance
    from compliance.models import ViolationCategory

    policy.require(actor, "violation.manage")
    with transaction.atomic():
        finding = (
            Finding.objects.select_for_update()
            .select_related("inspection__plan")
            .get(pk=finding.pk)
        )
        if finding.violation_id:
            raise InspectionError("A violation was already started for this finding.")
        plan = finding.inspection.plan
        done = finding.inspection.done_on
        source = owner_cost_source()
        said = f"{finding.item_text}: {finding.note}"
        found = (
            f"\n\nFound by the {plan.title.lower()} on "
            f"{done:%B} {done.day}, {done.year}."
            + (f" {plan.citation}." if plan.citation else "")
            + (f" Under {source} the" if source else " The")
            + " owner pays the cost of putting right any "
            "alteration or obstruction of the stormwater facilities."
        )
        # A long note is cut, never the words that say who pays.
        description = (said[: 4000 - len(found)] + found).strip()
        violation = compliance.report(
            lot=lot,
            category=ViolationCategory.STORMWATER,
            description=description,
            observed_on=done,
            actor=actor,
            request=request,
        )
        finding.violation = violation
        finding.save()
        record_event(
            "inspection.finding_violation",
            actor=actor,
            request=request,
            target=finding.inspection,
            metadata={"finding_id": finding.pk, "violation_id": violation.pk},
        )
    return violation


# --- What owners see (owner 2026-12-18: "Short status") -----------------------------------------


def owner_status() -> list[dict]:
    """One line per active plan and the places with the same answer: last
    inspected, its result, how many problems are being fixed, the next due
    date. Each place counts only inspections that looked at it, so one added
    to a plan later never shows another's result (catch-up #321). No notes, photos,
    findings' words or costs (the full records go through a records
    request)."""
    from community.models import CommonArea

    today = timezone.localdate()
    plans = list(InspectionPlan.objects.filter(active=True).prefetch_related("places"))
    if not plans:
        return []
    known = set(CommonArea.objects.values_list("name", flat=True))
    # Every name a place has had: one renamed while another still has its old name is found
    # by it (#574).
    had: dict[int, list] = {}
    added: dict[int, _dt.datetime] = {}
    for pk, name, since, kind in CommonArea.history.order_by(
        "history_date", "history_id"
    ).values_list("id", "name", "history_date", "history_type"):
        if pk not in had and kind == "+":
            added[pk] = since
        had.setdefault(pk, []).append((since, name))
    rows = []

    def names_during(place, inspection) -> set[str]:
        """What the place was called while the inspection was made."""
        end = inspection.filed_at or timezone.now()
        names = {place.name} if place.pk not in had else set()
        for since, name in had.get(place.pk, []):
            if since <= inspection.started_at:
                names = {name}
            elif since <= end:
                names.add(name)
        return names or {place.name}

    def looked_at(inspection, place) -> bool:
        if place.pk in added and added[place.pk] > (inspection.filed_at or timezone.now()):
            return False  # not there yet, whatever it is called now
        if inspection.place_ids is not None:
            return not inspection.place_ids or place.pk in inspection.place_ids
        # A name no place has any more was renamed: which one is not known, so it counts.
        names = places_of(inspection)
        if not names or any(n not in known for n in names):
            return True
        return bool(names_during(place, inspection) & set(names))

    for plan in plans:
        places = list(plan.places.all())
        if not places:
            continue
        filed = list(
            Inspection.objects.filter(plan=plan, state=InspectionState.FILED)
            .select_related("record")
            .order_by("-filed_at", "-pk")
        )
        problems = list(
            Finding.objects.filter(
                inspection__plan=plan, state__in=[FindingState.OPEN, FindingState.WORK_ORDER]
            ).select_related("inspection__record")
        )
        same: dict[tuple, list[str]] = {}
        for place in places:
            last = next((i for i in filed if looked_at(i, place)), None)
            fixing = sum(1 for f in problems if looked_at(f.inspection, place))
            same.setdefault((last, fixing), []).append(place.name)
        nxt = next_round(plan, today)
        for (last, fixing), names in same.items():
            rows.append(
                {
                    "title": plan.title,
                    "places": ", ".join(names),
                    "last": last.done_on if last else None,
                    "rating": last.get_rating_display() if last and last.rating else "",
                    "fixing": fixing,
                    "next": nxt,
                }
            )
    return rows


# --- Lists and reminders ---------------------------------------------------------------------


def open_findings(user):
    return (
        findings_for(user)
        .filter(state__in=[FindingState.OPEN, FindingState.WORK_ORDER])
        .select_related("inspection__plan", "work_order")
    )


def my_items(user, today=None) -> list:
    """My items: inspections due or overdue for this person, and open
    findings without a work order for those who make work orders."""
    from django.urls import reverse

    from core.my_items import Item, short_date

    if not policy.can(user, "inspection.record"):
        return []
    today = today or timezone.localdate()
    every = list(plans_for(user))
    if not every:
        return []  # no plan, no finding: one query on every page's menu
    # A retired plan's open findings stay (catch-up #321).
    plans = [p for p in every if may_record(user, p)]
    if not is_staff(user):
        plans = [p for p in plans if p.committee_id]
    # A facilities volunteer has no Property & vendors menu: their bubble is
    # on My committees, which links the plans.
    nav = "inspections" if policy.can(user, "inspection.menu") else "my_committees"
    out = []
    for due in due_list(plans, today):
        what = "After-storm inspection" if due.reason == Reason.STORM else due.plan.title
        url = (
            reverse("inspection_detail", args=[due.inspection.pk])
            if due.inspection
            else reverse("inspection_plan", args=[due.plan.pk])
        )
        out.append(
            Item(
                "Inspections",
                what,
                f"{'Overdue since' if due.when < today else 'Due'} {short_date(due.when)}",
                url,
                "danger"
                if due.when < today
                else ("warning" if due.when <= today + _dt.timedelta(days=7) else "info"),
                due.when,
                nav=nav,
            )
        )
    if policy.can(user, "workorder.manage"):
        for f in open_findings(user).filter(state=FindingState.OPEN):
            out.append(
                Item(
                    "Inspections",
                    f"Finding: {f.item_text}",
                    "Make a work order or close it" + (" (urgent)" if f.urgent else ""),
                    reverse("inspection_detail", args=[f.inspection_id]) + f"#finding-{f.pk}",
                    "danger" if f.urgent else "warning",
                    f.follow_up_on,
                    nav=nav,
                )
            )
    return out


def reminder_needed(args, user=None) -> bool:
    """Whether the round is still to be filed (``core.reminders``): (plan, reason, day)."""
    pk, reason, day = args
    storm = reason == Reason.STORM  # one without a day of its own is due "today"
    return any(
        d.reason == reason
        and (d.when.isoformat() == day or (storm and d.inspection.round_due is None))
        for d in due_list(InspectionPlan.objects.filter(pk=pk, active=True), window=False)
    )


def send_reminders(on=None) -> int:
    """Email once when a round enters its reminder window and again on the
    due day: to the plan's assignee, else the board; weekly once overdue. A
    day whose email failed is tried again for a few days (catch-up #315)."""
    from django.conf import settings
    from django.urls import reverse

    from community.services import board_emails

    on = on or timezone.localdate()
    sent = 0
    for due in due_list(InspectionPlan.objects.filter(active=True), on):
        day = _reminder_day(due, on)
        if day is None:
            continue
        mark = {"plan": due.plan, "reason": due.reason, "due_on": due.when, "sent_on": day}
        if InspectionReminderMark.objects.filter(**mark, kind=InspectionReminderMark.DONE).exists():
            continue  # already sent for that day (the task's lock keeps runs apart)
        needed = reminders.ref("inspection", due.plan.pk, due.reason, due.when.isoformat())
        if not reminders.still(needed):
            continue  # filed, or its plan retired, since the list was read
        to = set()
        if reminder_email(due.plan):
            to.add(reminder_email(due.plan))
        if not to or due.when < on:
            to |= set(board_emails())
        what = "After-storm inspection" if due.reason == Reason.STORM else due.plan.title
        state = "was due" if due.when < on else "is due"
        url = settings.PORTAL_BASE_URL + reverse("inspections")
        subject = f"{what} {state} {due.when:%B} {due.when.day}"[:200]
        body = (
            f"{what} {state} on {due.when:%B} {due.when.day}, {due.when.year}"
            + (f" ({due.plan.citation})" if due.plan.citation else "")
            + f".\n\nWhat to do: open Inspections & upkeep and start it:\n{url}\n\n"
            f"-- \n{settings.SITE_NAME}"
        )
        sent += _mail_each(mark, to, subject=subject, body=body, due=due.when, reminder=needed)
    return sent


REMINDER_TRIES_DAYS = 3


def _reminder_day(due: Due, on: _dt.date) -> _dt.date | None:
    """The day a reminder belongs to: today, or one up to ``REMINDER_TRIES_DAYS``
    days ago whose email may have failed (its mark says whether it went)."""
    start = due.when - _dt.timedelta(days=due.plan.remind_days)
    days = [due.when + _dt.timedelta(days=7 * max(0, (on - due.when).days // 7))]
    # An after-storm round opens with its own email, often inside the window.
    if due.reason != Reason.STORM or on == start:
        days.append(start)
    for day in days:
        if 0 <= (on - day).days <= REMINDER_TRIES_DAYS:
            return day
    return None


def counts_for_nav(user) -> int:
    """The menu bubble: overdue rounds and open findings without work."""
    if not policy.can(user, "inspection.record"):
        return 0
    today = timezone.localdate()
    plans = [p for p in plans_for(user).filter(active=True) if may_record(user, p)]
    n = sum(1 for d in due_list(plans, today) if d.when <= today)
    if policy.can(user, "workorder.manage"):
        n += open_findings(user).filter(state=FindingState.OPEN).count()
    return n


def history(plan: InspectionPlan):
    return (
        Inspection.objects.filter(plan=plan)
        .exclude(state=InspectionState.DISCARDED)
        .select_related("started_by")
        .order_by("-started_at", "-pk")
    )


def year_rounds(plan: InspectionPlan, year: int) -> list[dict]:
    """Each scheduled date in the year with the inspection that answered it."""
    filed = {
        i.round_due: i
        for i in Inspection.objects.filter(
            plan=plan, state=InspectionState.FILED, round_due__year=year
        ).exclude(reason=Reason.STORM)
    }
    rows = []
    for when in due_dates(plan, _dt.date(year, 1, 1), _dt.date(year, 12, 31)):
        rows.append({"when": when, "inspection": filed.get(when)})
    return rows


def storms(plan: InspectionPlan, year: int) -> list[Inspection]:
    return list(
        Inspection.objects.filter(plan=plan, reason=Reason.STORM, storm_on__year=year)
        .exclude(state=InspectionState.DISCARDED)
        .order_by("storm_on")
    )


def search_q(term: str) -> Q:
    return Q(plan__title__icontains=term) | Q(summary__icontains=term)

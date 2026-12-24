import datetime

from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone

from audit.models import AuditEvent
from core import policy

# Sysadmin activity shows one window of days at a time, newest first (WT-013);
# a week by default, with Older (WT-022: a month was a 7,500 px page).
WINDOW_DAYS = 7


def sysadmin_events():
    """Everything sysadmins did, plus every change to who is a sysadmin and
    every command run on the server (D9). Never narrowed by default beyond
    the date window the page states."""
    return AuditEvent.objects.filter(
        Q(actor_is_sysadmin=True)
        | Q(action__startswith="role.sysadmin")
        | Q(action__in=["role.granted", "role.ended"], metadata__role="sysadmin")
        | Q(action="sysadmin.breakglass")
        | Q(channel="cli")
    ).select_related("actor")


def _day(value: str | None) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _bounds(day: datetime.date) -> datetime.datetime:
    """Midnight at the start of ``day`` in the site's time zone."""
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))


# About 25 compact rows a page (WT-022).
ROWS_PER_PAGE = 25
DETAILS_PER_ROW = 20


def _collapse(events) -> list[dict]:
    """Consecutive events (newest first) with the same actor, channel and
    action on the same day become one row: count, first and last time, and
    the first DETAILS_PER_ROW events' details (WT-028)."""
    rows: list[dict] = []
    for e in events:
        day = timezone.localtime(e.occurred_at).date()
        key = (day, e.actor_id, e.actor_type, e.channel, e.action)
        if rows and rows[-1]["key"] == key:
            row = rows[-1]
            row["count"] += 1
            row["first"] = e
            if len(row["events"]) < DETAILS_PER_ROW:
                row["events"].append(e)
            continue
        rows.append({"key": key, "day": day, "event": e, "first": e, "count": 1, "events": [e]})
    for row in rows:
        row["hidden"] = row["count"] - len(row["events"])
    return rows


@login_required
def sysadmin_activity(request):
    """Sysadmin activity, a window of days at a time (the last 7 by
    default) with Older/Newer, grouped by day, filtered by person and
    action, and an audited CSV export of what is shown (WT-013)."""
    policy.require(request.user, "audit.view_sysadmin_activity")
    today = timezone.localdate()
    end = min(_day(request.GET.get("to")) or today, today)
    start = _day(request.GET.get("from")) or end - datetime.timedelta(days=WINDOW_DAYS - 1)
    if start > end:
        start, end = end, start
    everything = sysadmin_events()
    events = everything.filter(
        occurred_at__gte=_bounds(start),
        occurred_at__lt=_bounds(end + datetime.timedelta(days=1)),
    )
    # Choices come from the whole log, so a filter never offers an empty pick.
    # Listed by community name (0.91 follow-up); a name two logins share adds
    # the login's email, a login with no name its number (audit_name, 0.99.0).
    from django.contrib.auth import get_user_model

    from core.people import audit_name

    User = get_user_model()
    actor_ids = set(
        everything.filter(actor__isnull=False).order_by().values_list("actor_id", flat=True)
    )
    people = {u.pk: audit_name(u) for u in User.objects.filter(pk__in=actor_ids).order_by("pk")}
    actions = sorted(set(everything.order_by().values_list("action", flat=True).distinct()))
    who = request.GET.get("who", "")
    action = request.GET.get("action", "")
    if who.isdigit() and int(who) in people:
        events = events.filter(actor_id=int(who))
    else:
        who = ""
    if action in actions:
        events = events.filter(action=action)
    else:
        action = ""
    events = list(events.order_by("-occurred_at", "-id"))
    # The ordinary log's record-level withholding (CodeRabbit sweep): an
    # event about a record this reader may not open keeps its time and
    # action only, on the page and in the CSV export.
    _withhold(request.user, events)
    if who:  # a person's own rows: never a withheld one
        events = [e for e in events if not getattr(e, "withheld", False)]

    from core.lists import csv_response, wants_csv

    if wants_csv(request):
        return csv_response(
            request,
            "sysadmin-activity",
            ["When", "Who", "Channel", "What", "Details"],
            (
                [
                    timezone.localtime(e.occurred_at).strftime("%Y-%m-%d %H:%M"),
                    RECUSED_WORDS
                    if getattr(e, "withheld", False)
                    else people.get(e.actor_id) or audit_name(e.actor)
                    if e.actor_id
                    else e.get_actor_type_display(),
                    e.get_channel_display(),
                    e.action,
                    " ".join(f"{k}={v}" for k, v in (e.metadata or {}).items()),
                ]
                for e in events
            ),
            audit_kind="sysadmin_activity",
        )
    # Runs of the same thing by the same actor on the same day are one row
    # with a count (WT-028); the CSV export above stays one line per event.
    rows = _collapse(events)
    pages = max(1, -(-len(rows) // ROWS_PER_PAGE))
    page = int(request.GET["page"]) if request.GET.get("page", "").isdigit() else 1
    page = min(max(page, 1), pages)
    shown = rows[(page - 1) * ROWS_PER_PAGE : page * ROWS_PER_PAGE]
    days: dict[datetime.date, list] = {}
    for row in shown:
        days.setdefault(row["day"], []).append(row)

    def page_url(n):
        query = request.GET.copy()
        query.pop("export", None)
        query["page"] = str(n)
        return "?" + query.urlencode()

    def window(new_end):
        query = request.GET.copy()
        query.pop("from", None)
        query.pop("export", None)
        query.pop("page", None)
        query["to"] = new_end.isoformat()
        return "?" + query.urlencode()

    # The page it opens shows WINDOW_DAYS days: a longer step would skip some (#523).
    newer_end = end + datetime.timedelta(days=WINDOW_DAYS)
    export = request.GET.copy()
    export.pop("page", None)
    export["from"], export["to"], export["export"] = start.isoformat(), end.isoformat(), "csv"
    return render(
        request,
        "audit/sysadmin_activity.html",
        {
            "days": days,
            "count": len(events),
            "row_count": len(rows),
            "page": page,
            "pages": pages,
            "prev_page_url": page_url(page - 1) if page > 1 else "",
            "next_page_url": page_url(page + 1) if page < pages else "",
            "start": start,
            "end": end,
            "who": who,
            "action": action,
            "people": sorted(people.items(), key=lambda p: p[1].lower()),
            "actions": actions,
            "older_url": window(start - datetime.timedelta(days=1)),
            "newer_url": window(min(newer_end, today)) if end < today else "",
            "export_url": "?" + export.urlencode(),
            "older_exists": everything.filter(occurred_at__lt=_bounds(start)).exists(),
            **_server_tasks(request.user),
        },
    )


SERVER_TASK_ROWS = 5


def _server_tasks(user) -> dict:
    """Server task history for the board (WT-007): who asked for what, when
    and how it went, with the backups line. The board reads it here; only
    sysadmins start tasks, on Server tasks."""
    if not policy.can(user, "system.view_tasks"):
        return {}
    from core import host_tasks
    from core.models import HostTask
    from core.server_task_views import HistoryRow

    rows = HostTask.objects.select_related("requested_by")[:SERVER_TASK_ROWS]
    return {
        "server_tasks": [HistoryRow(t) for t in rows],
        "server_backups": host_tasks.backups_overview(),
        "server_tasks_more": HostTask.objects.count() > SERVER_TASK_ROWS,
    }


# --- Activity log (0.109.0, D-ACTIVITY, owner 2026-12-14) -------------------------------------
# "there needs to be a full audit log of everything the portal has done,
# including the background tasks". Every audit event, whoever or whatever
# caused it, a window of days at a time; each day also lists the background
# jobs that ran (audit.background). Board and auditor (``audit.view_activity``).

SYSTEM_WHO = "portal"  # the "Who" filter's value for the portal's own work


def area_of(action: str) -> str:
    return (action or "").split(".", 1)[0]


AREA_WORDS = {
    "arc": "ARC",
    "comms": "Email and mail",
    "ledger": "Owner accounts",
    "year_end": "Reserve and year end",
    "reserves": "Reserve and year end",
    "disbursement": "Disbursements",
    "agenda": "Board agenda",
    "auth": "Sign-in",
    "role": "Roles",
    "payments": "Online payments",
}


def area_label(area: str) -> str:
    return AREA_WORDS.get(area, area.replace("_", " ").capitalize())


RECUSED_WORDS = "A matter you are recused from or may not read"


def _meeting_field(model) -> str:
    """The attribute holding a model's meeting id ("meeting_id"), if it belongs to one
    (a foreign key or a one-to-one link)."""
    from governance.models import Meeting

    for f in model._meta.concrete_fields:
        if f.is_relation and (f.many_to_one or f.one_to_one) and f.related_model is Meeting:
            return f.attname
    return ""


def _parent_field(model) -> tuple[str, object]:
    """For a board-agenda record with no meeting of its own (a decision, a vote), the
    attribute and model of the agenda item or decision it belongs to."""
    from governance.models_agenda import AgendaItem, BoardDecision

    for parent in (AgendaItem, BoardDecision):
        for f in model._meta.concrete_fields:
            if f.is_relation and (f.many_to_one or f.one_to_one) and f.related_model is parent:
                return f.attname, parent
    return "", None


def _meeting_of(objs: dict, model, depth: int = 0) -> dict:
    """pk -> (meeting id or None, private): the meeting each record belongs to, through
    its agenda item or decision where it has no meeting link, and whether it is a
    private agenda item (or belongs to one)."""
    from core.scoping import system_access

    field = _meeting_field(model)
    out = {}
    if field:
        for pk, o in objs.items():
            out[pk] = (getattr(o, field), bool(getattr(o, "private", False)))
        return out
    attr, parent = _parent_field(model)
    if not attr or depth > 2:
        return dict.fromkeys(objs, (None, False))
    ids = {getattr(o, attr) for o in objs.values()} - {None}
    with system_access("activity log: which meeting a record belongs to"):
        parents = parent._default_manager.in_bulk(list(ids))
    up = _meeting_of(parents, parent, depth + 1)
    for pk, o in objs.items():
        out[pk] = up.get(getattr(o, attr), (None, False))
    return out


def _items_of(objs: dict, model, depth: int = 0) -> dict:
    """pk -> the agenda item each record is or belongs to (a decision, a vote, an action
    item), or None."""
    from core.scoping import system_access
    from governance.models_agenda import AgendaItem

    if model is AgendaItem:
        return dict(objs)
    attr, parent = _parent_field(model)
    if not attr or depth > 2:
        return dict.fromkeys(objs)
    ids = {getattr(o, attr) for o in objs.values()} - {None}
    with system_access("activity log: which agenda item a record belongs to"):
        parents = parent._default_manager.in_bulk(list(ids))
    up = _items_of(parents, parent, depth + 1)
    return {pk: up.get(getattr(o, attr)) for pk, o in objs.items()}


def _visible_meetings(user, ids: set, seen: dict) -> set:
    """Of these meeting ids, the ones this viewer may read (Meeting.for_user), asked once each."""
    from governance.models import Meeting

    ask = [i for i in ids if i not in seen]
    if ask:
        ok = set(Meeting.objects.for_user(user).filter(pk__in=ask).values_list("pk", flat=True))
        for i in ask:
            seen[i] = i in ok
    return {i for i in ids if seen.get(i)}


def _withhold(user, events) -> None:
    """On the events about to be shown (0.109.0 review BUG-003/SEC-001/
    EXP-001/EXP-002/EXP-006): an event whose record this viewer may not read
    (a private owner request, an executive session), or a matter they are
    recused from (ARC by affected and neighboring homes, D65 own matters),
    keeps its time and action only: no person, record or details. Never
    saved (audit rows are append-only)."""
    from django.apps import apps

    from arc.models import ArcRequest
    from arc.services import is_recused
    from core import conflicts
    from core.scoping import ScopedModel, system_access
    from governance import agenda
    from governance.models import Meeting

    meetings_seen: dict[int, bool] = {}
    items_seen: dict[int, bool] = {}

    def _own_private(item) -> bool:
        """A private item that is this reader's own matter, asked once each (#576)."""
        if item is None or not item.private:
            return False
        if item.pk not in items_seen:
            items_seen[item.pk] = agenda.withheld_from(user, item)
        return items_seen[item.pk]

    wanted: dict[str, set[str]] = {}
    for e in events:
        if e.target_type and e.target_id:
            wanted.setdefault(e.target_type, set()).add(e.target_id)
    hidden: set[tuple[str, str]] = set()
    for label, ids in wanted.items():
        try:
            model = apps.get_model(label)
        except (LookupError, ValueError):
            continue
        pks = [int(i) for i in ids if str(i).isdigit()]
        if not pks:
            continue
        with system_access("activity log: who may read each record"):
            found = model._default_manager.in_bulk(pks)
        readable = set(found)
        if issubclass(model, ScopedModel) or model is Meeting:
            readable = set(
                model.objects.for_user(user).filter(pk__in=pks).values_list("pk", flat=True)
            )
        # Whole-codebase review 2026-12-18 L-3 (and its release review): a record of a
        # meeting (agenda item, decision, vote, minutes, live meeting) follows that
        # meeting's visibility, and a private agenda item is read only with executive
        # access, so the auditor and anyone else without it see no executive-session
        # events.
        if model is not Meeting:
            belongs = _meeting_of(found, model)
            meeting_ids = {m for m, _ in belongs.values()} - {None}
            visible = _visible_meetings(user, meeting_ids, meetings_seen)
            executive = policy.can(user, "meeting.view_executive")
            readable = {
                pk
                for pk in readable
                if belongs.get(pk, (None, False))[0] in visible | {None}
                and (executive or not belongs.get(pk, (None, False))[1])
            }
        items = _items_of(found, model)
        for pk, obj in found.items():
            if pk not in readable or _own_private(items.get(pk)):
                hidden.add((label, str(pk)))
                continue
            try:
                if isinstance(obj, ArcRequest):
                    recused = is_recused(user, obj)
                else:
                    recused = conflicts.own_matter(user, obj)
            except Exception:  # a record own_matter does not know: not a matter
                recused = False
            if recused:
                hidden.add((label, str(pk)))
    # 0.138.0 Aikido: a live-meeting event targets the meeting, but its metadata can name a
    # private agenda item (item_id), a decision, an action item or a phone vote answer of one
    # (decision_id, action_id, answer_id), or an executive phase; without executive access
    # those events are withheld too, even on an ordinary board meeting (only those events:
    # the meeting's others stay). A board member reads them, but never those of a private
    # item that is their own matter: who voted how, and the count.
    meeting_label = Meeting._meta.label_lower
    by_meta: set[int] = set()
    from governance.models_agenda import AgendaItem, BoardDecision
    from governance.models_live import ActionItem, PhoneVoteAnswer

    def _live(e):
        if (e.target_type or "").lower() != meeting_label:
            return None
        return e.metadata if isinstance(e.metadata, dict) else {}

    keys = {"item_id": set(), "decision_id": set(), "action_id": set(), "answer_id": set()}
    for e in events:
        meta = _live(e)
        for key, ids in keys.items():
            if meta is not None and str(meta.get(key, "")).isdigit():
                ids.add(int(meta[key]))
    private = {key: set() for key in keys}
    executive = policy.can(user, "meeting.view_executive")
    if any(keys.values()) and executive:
        with system_access("activity log: private agenda items"):
            named_items = {
                "item_id": AgendaItem._default_manager.filter(pk__in=keys["item_id"]),
                "decision_id": BoardDecision._default_manager.filter(
                    pk__in=keys["decision_id"]
                ).select_related("item"),
                "answer_id": PhoneVoteAnswer._default_manager.filter(
                    pk__in=keys["answer_id"]
                ).select_related("vote__decision__item"),
                "action_id": ActionItem._default_manager.filter(
                    pk__in=keys["action_id"]
                ).select_related("item"),
            }
            item_of = {
                "item_id": lambda o: o,
                "decision_id": lambda o: o.item,
                "answer_id": lambda o: o.vote.decision.item,
                "action_id": lambda o: o.item,
            }
            about = {key: {o.pk: item_of[key](o) for o in qs} for key, qs in named_items.items()}
        private = {
            key: {pk for pk, item in rows.items() if _own_private(item)}
            for key, rows in about.items()
        }
    if not executive and any(keys.values()):
        with system_access("activity log: private agenda items"):
            private["item_id"] = set(
                AgendaItem._default_manager.filter(
                    pk__in=keys["item_id"], private=True
                ).values_list("pk", flat=True)
            )
            private["decision_id"] = set(
                BoardDecision._default_manager.filter(
                    pk__in=keys["decision_id"], item__private=True
                ).values_list("pk", flat=True)
            )
            private["answer_id"] = set(
                PhoneVoteAnswer._default_manager.filter(
                    pk__in=keys["answer_id"], vote__decision__item__private=True
                ).values_list("pk", flat=True)
            )
            private["action_id"] = set(
                ActionItem._default_manager.filter(pk__in=keys["action_id"])
                .filter(Q(private=True) | Q(item__private=True))
                .values_list("pk", flat=True)
            )
    for e in events:
        meta = _live(e)
        if meta is None:
            continue
        named = any(
            str(meta.get(key, "")).isdigit() and int(meta[key]) in private[key] for key in keys
        )
        # Both directions of a phase change (into and out of the executive session).
        phase = getattr(e, "action", "") == "meeting.live_phase"
        if named or (not executive and (meta.get("executive") is True or phase)):
            by_meta.add(id(e))
    for e in events:
        if (e.target_type, e.target_id) in hidden or id(e) in by_meta:
            e.withheld = True
            e.metadata = {}
            e.target_type = e.target_id = ""
            e.actor = None
            e.actor_id = None


@login_required
def activity_log(request):
    """Everything the portal did, newest first: every audit event (people,
    the portal's background tasks and server commands) with Older/Newer,
    filtered by who, area or action, the background jobs of each day, and
    an audited CSV export of what is shown."""
    policy.require(request.user, "audit.view_activity")
    from audit import background

    today = timezone.localdate()
    end = min(_day(request.GET.get("to")) or today, today)
    start = _day(request.GET.get("from")) or end - datetime.timedelta(days=WINDOW_DAYS - 1)
    if start > end:
        start, end = end, start
    window_start, window_end = _bounds(start), _bounds(end + datetime.timedelta(days=1))
    everything = AuditEvent.objects.select_related("actor")
    events = everything.filter(occurred_at__gte=window_start, occurred_at__lt=window_end)
    from core.people import audit_name

    # Withheld first: the Who list names only people behind events this reader may open.
    events = list(events.order_by("-occurred_at", "-id"))
    _withhold(request.user, events)
    actors = {e.actor_id: e.actor for e in events if e.actor_id}
    people = {pk: audit_name(actors[pk]) for pk in sorted(actors)}
    actions = sorted({e.action for e in events})
    areas = sorted({area_of(a) for a in actions}, key=lambda a: area_label(a).lower())
    who = request.GET.get("who", "")
    area = request.GET.get("area", "")
    action = request.GET.get("action", "")
    if who == SYSTEM_WHO:
        events = [e for e in events if not e.actor_id and not getattr(e, "withheld", False)]
    elif who.isdigit() and int(who) in people:
        events = [e for e in events if e.actor_id == int(who)]  # never a withheld one
    else:
        who = ""
    if area in areas:
        events = [e for e in events if e.action.startswith(area + ".")]
    else:
        area = ""
    if action in actions:
        events = [e for e in events if e.action == action]
    else:
        action = ""
    show_jobs = not (who and who != SYSTEM_WHO) and not area and not action
    runs = background.runs_between(window_start, window_end) if show_jobs else []
    job_days = background.days_between(start, end) if show_jobs else {}

    from core.job_health import what
    from core.lists import csv_response, wants_csv

    def by(e):
        if getattr(e, "withheld", False):
            return RECUSED_WORDS
        if e.actor_id:
            return people.get(e.actor_id) or audit_name(e.actor)
        if e.channel == "worker":
            return "The portal (background task)"
        if e.channel == "cli":
            return "Server command"
        return e.get_actor_type_display()

    if wants_csv(request):
        rows = [
            [
                timezone.localtime(e.occurred_at).strftime("%Y-%m-%d %H:%M"),
                by(e),
                e.get_channel_display(),
                e.action,
                e.get_outcome_display(),
                f"{e.target_type}:{e.target_id}" if e.target_type else "",
                " ".join(f"{k}={v}" for k, v in (e.metadata or {}).items()),
            ]
            for e in events
        ]
        rows += [
            [
                timezone.localtime(r.finished_at).strftime("%Y-%m-%d %H:%M"),
                "The portal (background task)",
                "Background worker",
                f"job.{r.task}",
                r.status,
                "",
                f"attempts={r.attempts}",
            ]
            for r in runs
        ]
        return csv_response(
            request,
            "activity-log",
            ["When", "Who", "Channel", "What", "Outcome", "Record", "Details"],
            rows,
            audit_kind="activity_log",
        )
    rows = _collapse(events)
    for row in rows:
        row["by"] = by(row["event"])
    pages = max(1, -(-len(rows) // ROWS_PER_PAGE))
    page = int(request.GET["page"]) if request.GET.get("page", "").isdigit() else 1
    page = min(max(page, 1), pages)
    shown = rows[(page - 1) * ROWS_PER_PAGE : page * ROWS_PER_PAGE]
    days: dict[datetime.date, dict] = {}
    for row in shown:
        days.setdefault(row["day"], {"rows": [], "jobs": [], "scheduled": []})["rows"].append(row)
    if page == 1:
        for r in runs:
            day = timezone.localtime(r.finished_at).date()
            r.words = what(r.task)
            days.setdefault(day, {"rows": [], "jobs": [], "scheduled": []})["jobs"].append(r)
        for day, scheduled in job_days.items():
            for s in scheduled:
                s.words = what(s.task)
            days.setdefault(day, {"rows": [], "jobs": [], "scheduled": []})["scheduled"] = scheduled
    days = dict(sorted(days.items(), reverse=True))

    def page_url(n):
        query = request.GET.copy()
        query.pop("export", None)
        query["page"] = str(n)
        return "?" + query.urlencode()

    def window(new_end):
        query = request.GET.copy()
        for key in ("from", "export", "page"):
            query.pop(key, None)
        query["to"] = new_end.isoformat()
        return "?" + query.urlencode()

    export = request.GET.copy()
    export.pop("page", None)
    export["from"], export["to"], export["export"] = start.isoformat(), end.isoformat(), "csv"
    return render(
        request,
        "audit/activity_log.html",
        {
            "days": days,
            "count": len(events),
            "row_count": len(rows),
            "job_count": len(runs),
            "page": page,
            "pages": pages,
            "prev_page_url": page_url(page - 1) if page > 1 else "",
            "next_page_url": page_url(page + 1) if page < pages else "",
            "start": start,
            "end": end,
            "who": who,
            "area": area,
            "action": action,
            "system_who": SYSTEM_WHO,
            "people": sorted(people.items(), key=lambda p: p[1].lower()),
            "areas": [(a, area_label(a)) for a in areas],
            "actions": actions,
            "older_url": window(start - datetime.timedelta(days=1)),
            # As on System administration activity: never past days nobody saw (#523).
            "newer_url": window(min(end + datetime.timedelta(days=WINDOW_DAYS), today))
            if end < today
            else "",
            "export_url": "?" + export.urlencode(),
            "older_exists": everything.filter(occurred_at__lt=window_start).exists(),
        },
    )

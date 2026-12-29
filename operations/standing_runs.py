"""For the page of automations: when each one last ran and whether it did anything, and
what the ones that mail through PostGrid cost this month (#702). Read from the background
jobs and each automation's own records: nothing is kept for it."""

from __future__ import annotations

import datetime

from django.db import connection
from django.db.models import Count, Sum
from django.utils import timezone

from core.dates import short_date
from core.money import format_cents
from core.scoping import system_access
from operations.standing import SPECS

MAILS = ("statements", "collection_notices", "notices")

_LAST = """
SELECT DISTINCT ON (j.task_name) j.task_name, e.at,
  (SELECT max(s.at) FROM procrastinate_events s WHERE s.job_id = j.id AND s.type = 'started')
FROM procrastinate_jobs j
JOIN procrastinate_events e ON e.job_id = j.id AND e.type = 'succeeded'
WHERE j.task_name = ANY(%s) AND j.status = 'succeeded'
ORDER BY j.task_name, e.at DESC
"""


def last_runs() -> dict[str, tuple[datetime.datetime, datetime.datetime]]:
    """{job: (when its last good run started, when it ended)}, in one query."""
    from core.failed_work import _task_names
    from core.job_health import short_name

    names = _task_names()
    tasks = sorted({names[s.job] for s in SPECS.values() if s.job})
    with connection.cursor() as cur:
        cur.execute(_LAST, [tasks])
        found = cur.fetchall()
    return {short_name(task): (started or ended, ended) for task, ended, started in found}


def words(spec, recent: list, runs: dict) -> str:
    """When this automation last ran and whether it did anything, in one or two sentences."""
    did = recent[0][0] if recent else None
    if not spec.job:
        if did is None:
            return "Works when something for it comes in. Nothing yet."
        return f"Works when something for it comes in. Last did something on {_day(did)}."
    run = runs.get(spec.job)
    if run is None:
        return "Has not run yet." if did is None else f"Last did something on {_day(did)}."
    started, ended = run
    at = timezone.localtime(ended)
    said = f"Last ran on {_day(ended)} at {at:%-I:%M %p}"
    if did is not None and did >= started:
        return f"{said}. What it did is under Lately."
    if did is not None:
        return f"{said}: nothing to do. Last did something on {_day(did)}."
    return f"{said}: nothing to do."


def _day(at: datetime.datetime) -> str:
    return short_date(timezone.localtime(at).date())


def month_mail(on: set[str], today: datetime.date | None = None) -> str:
    """This month's PostGrid cost of the letters the automations mailed by themselves, all
    three together; "" when none of them is on and none mailed any."""
    from comms.models import ProviderMailing, ServiceSend

    today = today or timezone.localdate()
    start = timezone.make_aware(datetime.datetime.combine(today.replace(day=1), datetime.time()))
    with system_access("automations: this month's mail cost"):
        sent = ProviderMailing.objects.filter(
            provider="postgrid",
            live=True,
            sent_at__gte=start,
            mailing__in=ServiceSend.objects.filter(standing__kind__in=MAILS).values("mailing"),
        ).aggregate(cents=Sum("estimated_cents"), batches=Count("pk"), pieces=Sum("pieces_count"))
    if not sent["batches"] and not on.intersection(MAILS):
        return ""
    what = "statements, collection notices and standard notices"
    if not sent["batches"]:
        return f"PostGrid mail this month: nothing sent yet by the automations for {what}."
    n = sent["pieces"] or 0
    return (
        f"PostGrid mail this month, {what} together: about {format_cents(sent['cents'] or 0)} "
        f"for {n} letter{'' if n == 1 else 's'} the portal sent by itself."
    )

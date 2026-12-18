"""One agenda (R1, owner 2026-12-17): a board meeting or executive session
that is still to come (scheduled, not started live) gets its typed agenda's
list lines as agenda items ("procedural": no motion), first and in their
order, after "Call to order"; its typed text keeps only prose that was not a
list. Held and canceled meetings keep their typed agenda as it was (their
minutes and packets were made from it). New meetings do this when they are
made (governance.minutes_item.add_standard_items)."""

import re

from django.db import migrations

LIST_MARK = re.compile(r"^\s*(?:\d{1,3}[.)]|[-*\u2022])\s+")
CALL_TO_ORDER = "Call to order"


def _lines(text):
    rows = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if rows and all(LIST_MARK.match(r) for r in rows):
        return [LIST_MARK.sub("", r, count=1).strip() for r in rows]
    return []


def forwards(apps, schema_editor):
    Meeting = apps.get_model("governance", "Meeting")
    LiveMeeting = apps.get_model("governance", "LiveMeeting")
    AgendaItem = apps.get_model("governance", "AgendaItem")
    started = LiveMeeting.objects.values("meeting_id")
    meetings = (
        Meeting.objects.filter(kind__in=["board", "executive"], status="scheduled")
        .exclude(pk__in=started)
        .exclude(agenda="")
    )
    for meeting in meetings:
        lines = _lines(meeting.agenda)
        if not lines:
            continue
        executive = meeting.kind == "executive"
        titles = [] if any("call to order" in t.lower() for t in lines) else [CALL_TO_ORDER]
        titles += lines
        existing = list(AgendaItem.objects.filter(meeting=meeting).order_by("position", "pk"))
        for offset, item in enumerate(existing, start=len(titles) + 1):
            AgendaItem.objects.filter(pk=item.pk).update(position=offset)
        for position, title in enumerate(titles, start=1):
            AgendaItem.objects.create(
                kind="procedural",
                title=title[:200],
                meeting=meeting,
                position=position,
                needs_decision=False,
                private=executive,
                private_topic="other" if executive else "",
                private_reason="Executive session" if executive else "",
                created_by_id=meeting.created_by_id,
                state="proposed",
            )
        Meeting.objects.filter(pk=meeting.pk).update(agenda="")


class Migration(migrations.Migration):
    dependencies = [
        ("governance", "0050_live_one_agenda"),
    ]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]

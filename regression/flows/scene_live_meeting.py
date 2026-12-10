"""Scene for the live board meeting flow (live_meeting.flow.js, D201).

A board meeting that started five minutes ago (no page can date a meeting in the past), with
an open item that needs the board's decision and a private item about the director's own
home (the director is recused on it). Everything after this goes through the pages: the chair
starts the meeting, members check in and vote on their own devices, owners check in by QR,
the minutes are approved and published.
"""

from __future__ import annotations

import datetime

ITEM = "Schedule the annual owners' meeting (walk)"
OWN = "Fence at the director's home (walk)"


def started_meeting(scene, title: str, items: list[dict]):
    """A scheduled board meeting dated five minutes ago, with ``items``."""
    from django.utils import timezone

    from governance import agenda
    from governance import services as governance
    from governance.models import AgendaItem, Meeting

    president = scene.person("president").user
    meeting = governance.create_meeting(
        title=title,
        kind="board",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=5),
        actor=president,
    )
    Meeting.objects.filter(pk=meeting.pk).update(
        starts_at=timezone.now() - datetime.timedelta(minutes=5)
    )
    meeting.refresh_from_db()
    made = []
    for spec in items:
        lot = spec.pop("subject_lot", None)
        item = agenda.add_item(meeting=meeting, actor=president, kind="other", **spec)
        if lot is not None:
            AgendaItem.objects.filter(pk=item.pk).update(subject_lot=lot)
        made.append(item)
    return meeting, made


def setup(scene) -> dict:
    from community.models import Ownership

    director = scene.person("director")
    own_lot = Ownership.objects.active().filter(person=director).select_related("lot").first()
    if own_lot is None:
        raise LookupError("the director owns no home")
    stamp = datetime.datetime.now().strftime("%H%M%S")
    meeting, (item, own) = started_meeting(
        scene,
        f"December board meeting (walk {stamp})",
        [
            {
                "title": ITEM,
                "needs_decision": True,
                "motion_text": "Moved: hold it on Tuesday, February 16, 2027, at 7 PM.",
            },
            {
                "title": OWN,
                "needs_decision": True,
                "motion_text": "Moved: approve the fence.",
                "private": True,
                "private_topic": "personnel",
                "subject_lot": own_lot.lot,
            },
        ],
    )
    return {
        "meeting": meeting.pk,
        "title": meeting.title,
        "item": ITEM,
        "own": OWN,
        "own_item": own.pk,
        "item_id": item.pk,
    }

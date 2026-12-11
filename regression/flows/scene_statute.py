"""Scene for the Act 115 meeting rules flow (statute.flow.js, 0.98.0): an election with one
seat and two owners standing (nominations open), an owners' meeting that started an hour
ago (for its recording and for a missing quorum), an owners' meeting a month away it is
adjourned to, and a draft vote that amends the Bylaws at that later meeting.

Only the records no page makes in one step are set here; every step of the flow (the ask,
the scheduling, the recording, the reviewer, the no-quorum record) goes through the pages."""

from __future__ import annotations

import datetime


def setup(scene) -> dict:
    from django.utils import timezone

    from governance import elections
    from governance import services as gov
    from governance.models import Election

    president = scene.person("president").user
    n = Election.objects.filter(title__contains="(walk").count() + 1
    tag = f"(walk {n})"
    now = timezone.now()
    e = elections.create_election(
        title=f"Board seat, meet the candidates {tag}",
        seats=1,
        citation="Bylaws (demo)",
        actor=president,
    )
    for key in ("owner3", "owner4"):
        cand = elections.nominate(
            e, person=scene.person(key), statement="Glad to serve (walk).", actor=president
        )
        elections.accept_nomination(cand, actor=president)
    held = gov.create_meeting(
        title=f"Special owners' meeting, recorded {tag}",
        kind="special",
        starts_at=now - datetime.timedelta(hours=1),
        location="Pavilion (fictional)",
        agenda="1. Playground",
        actor=president,
    )
    later = gov.create_meeting(
        title=f"Special owners' meeting, adjourned {tag}",
        kind="special",
        starts_at=now + datetime.timedelta(days=30),
        location="Pavilion (fictional)",
        agenda="1. Playground",
        actor=president,
    )
    vote = gov.create_vote(
        title=f"Amend the Bylaws {tag}",
        kind="formal",
        options=["Yes", "No"],
        meeting=later,
        amends_bylaws=True,
        actor=president,
    )
    reviewer = scene.person("owner2")
    return {
        "election": e.pk,
        "election_title": e.title,
        "candidate": scene.people["owner3"]["name"],
        "held": held.pk,
        "later": later.pk,
        "later_title": later.title,
        "vote": vote.pk,
        "reviewer": reviewer.pk,
        "reviewer_name": reviewer.display_name,
        "session_at": (timezone.localtime(now) + datetime.timedelta(days=10))
        .replace(hour=19, minute=0)
        .strftime("%Y-%m-%dT%H:%M"),
        "link": f"https://video.example.com/walk-{n}",
    }

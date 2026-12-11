"""Scene for the owner vote opened from a meeting (owner_vote.flow.js, D201).

A board meeting that started five minutes ago with an open item the chair sends to an owner
vote, a tenant with a sign-in of their own (who must not vote), and the governing rule that
lets the board close a vote before its deadline (a fictional citation), so the flow can close
it and read the result the same night instead of waiting out the voting period.
"""

from __future__ import annotations

import datetime

from regression.flows.scene_live_meeting import started_meeting

QUESTION = "Repave the walking trail (walk)"


def setup(scene) -> dict:
    from community import services as community
    from community.models import AccountContact

    tenancy = AccountContact.objects.active().filter(kind="tenant").select_related("person").first()
    if tenancy is None:
        raise LookupError("the demo has no tenant")
    scene.login("tenant", tenancy.person)
    community.set_rule(
        key="vote.allow_early_close",
        value="true",
        citation="Bylaws 2.9 (walk, fictional)",
        actor=scene.person("president").user,
    )
    stamp = datetime.datetime.now().strftime("%H%M%S")
    meeting, (item,) = started_meeting(
        scene,
        f"January board meeting (walk {stamp})",
        [
            {
                "title": f"{QUESTION} {stamp}",
                "needs_decision": True,
                "motion_text": "Moved: repave the walking trail this spring for up to $18,000.",
            }
        ],
    )
    return {"meeting": meeting.pk, "title": meeting.title, "question": item.title}

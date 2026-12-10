"""Scene for the board vote flow (regression/flows/board_vote.flow.js): every serving board
member can sign a written consent, so the one serving member without a login (the demo's
Uma Dovetail) gets one ("director2"). The vote itself is made through the pages."""

from __future__ import annotations


def setup(scene) -> dict:
    from governance import agenda

    serving = agenda.serving_people()
    taken = {p.pk for p in scene.persons.values()}
    extra = [p for p in serving if p.pk not in taken]
    for n, person in enumerate(extra, 2):
        scene.login(f"director{n}", person)
    if "director" not in scene.people:
        return {"skip": "no board member without an office to recuse"}
    return {
        "signers": ["president", "vice_president", "treasurer", "secretary"]
        + [f"director{n}" for n in range(2, len(extra) + 2)]
    }

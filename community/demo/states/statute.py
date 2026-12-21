"""The Act 115 of 2022 meeting rules (0.95.0, D-STATUTE-0.95) in the states a tester or
the walk can see (0.98.0, owner 2026-12-11: "yes" to the docs and walk coverage audit):

- § 5308(d): a contested election where a candidate asked for a meet-the-candidates
  session and the board has not scheduled it yet, and one where it is scheduled;
- § 5308(e): an owners' meeting held three weeks ago with the link to its recording;
- § 5306(a)(6)(ii): a draft vote that amends the Bylaws, at the annual owners' meeting,
  with its independent reviewer named;
- § 5309(a)(2): two owners' meetings in a row adjourned for lack of a quorum, and the
  adjourned meeting whose notice will say those who attend are a quorum.

Everything goes through ``governance.statute_rules`` and the other services the pages use;
nothing is sent to owners. Only made-up names and https://video.example.com links."""

from __future__ import annotations

from community.demo.states import owner_of

# Titles the tester's guide points to.
SESSION_ASKED_ELECTION = "Board seat: a candidate asked to meet the owners (demo)"
SESSION_SET_ELECTION = "Pond liaison: meet-the-candidates session set (demo)"
RECORDED_MEETING = "Special owners' meeting: playground (demo)"
RECORDING_URL = "https://video.example.com/oak-creek-playground-demo"
BYLAWS_VOTE = "Amend the Bylaws: staggered board terms (demo)"
NO_QUORUM_FIRST = "Special owners' meeting: entrance sign (demo)"
NO_QUORUM_SECOND = "Special owners' meeting: entrance sign, adjourned (demo)"
NO_QUORUM_NEXT = "Special owners' meeting: entrance sign, second adjournment (demo)"
REVIEWER_LOT = 25


def seed(c) -> None:
    from governance import elections, statute_rules
    from governance import services as gov
    from governance.models import Meeting

    pres, sec = c.u("president"), c.u("secretary")

    # --- § 5308(d) meet the candidates ---------------------------------------------------
    def contested(title, lots):
        e = elections.create_election(title=title, seats=1, citation="Bylaws (demo)", actor=pres)
        cands = []
        for lot in lots:
            cand = elections.nominate(
                e, person=owner_of(lot), statement="Glad to serve (demo).", actor=pres
            )
            elections.accept_nomination(cand, actor=pres)
            cands.append(cand)
        # The candidate's written request, recorded by a board member who is not standing.
        statute_rules.request_session(e, cands[0], actor=sec)
        return e

    contested(SESSION_ASKED_ELECTION, [20, 21, 22])
    e = contested(SESSION_SET_ELECTION, [23, 24])
    statute_rules.schedule_session(
        e, starts_at=c.at(12), location="Community room (fictional)", actor=sec
    )

    # --- § 5308(e) a recording of an owners' meeting -------------------------------------
    held = gov.create_meeting(
        title=RECORDED_MEETING,
        kind="special",
        starts_at=c.at(-21),
        location="Pavilion (fictional)",
        agenda="1. Playground equipment",
        actor=sec,
    )
    gov.set_meeting_status(held, "held", actor=sec)
    # A reseed keeps the board's own settings (D-RESEED): where the Bylaws rule
    # forbids recordings, the meeting is left without one (0.98.0 review BUG-001).
    if statute_rules.may_record(held):
        statute_rules.add_recording(held, url=RECORDING_URL, announced=True, actor=sec)

    # --- § 5306(a)(6)(ii) a vote that amends the Bylaws ------------------------------------
    annual = Meeting.objects.get(title="Annual owners' meeting (demo)")
    vote = gov.create_vote(
        title=BYLAWS_VOTE,
        kind="formal",
        options=["Yes", "No"],
        description="Stagger the five board terms so two or three seats are elected each year.",
        meeting=annual,
        amends_bylaws=True,
        actor=pres,
    )
    statute_rules.name_reviewer(vote, person=owner_of(REVIEWER_LOT), actor=pres)

    # --- § 5309(a)(2) two meetings in a row without a quorum -----------------------------
    first = gov.create_meeting(
        title=NO_QUORUM_FIRST,
        kind="special",
        starts_at=c.at(-30),
        location="Pavilion (fictional)",
        agenda="1. Replace the entrance sign",
        actor=sec,
    )
    second = gov.create_meeting(
        title=NO_QUORUM_SECOND,
        kind="special",
        starts_at=c.at(-9),
        location="Pavilion (fictional)",
        agenda="1. Replace the entrance sign",
        actor=sec,
    )
    nxt = gov.create_meeting(
        title=NO_QUORUM_NEXT,
        kind="special",
        starts_at=c.at(14),
        location="Pavilion (fictional)",
        agenda="1. Replace the entrance sign",
        actor=sec,
    )
    statute_rules.record_no_quorum(first, to_meeting=second, actor=sec)
    statute_rules.record_no_quorum(second, to_meeting=nxt, actor=sec)

"""Pack: a contested election for two vacancies at a special owners' meeting.

Five owners are nominated (one by a neighbour), one withdraws before the
ballot is fixed; owners give proxies for that meeting (one revoked and given
to someone else, one for a different meeting); voting runs twelve days, the
holders vote for the lots they hold; it closes at its deadline, a board
member who is not a candidate certifies, a losing candidate asks for a
recount and the board recounts; the elected take their seats (each approved
by a board member other than the proposer). Probes: a revoked proxy, a proxy
for another meeting, a second ballot for a home that voted by proxy, and a
candidate certifying, must all be refused.

Checks: secret ballots are never readable by name (the choice tables have no
voter, lot or time; no choice waits in the pool after the close; audit rows
of a ballot name no candidate); proxies count only for their own meeting
and only while live; the recount equals the certified count and the
participation; certified by a non-candidate; the elected are seated.
"""

from __future__ import annotations

import datetime

from django.utils import timezone

from core.scoping import system_access
from regression.simulation.scenario.money import SKIP

NAME = "contested_election"
TITLE = "Contested election"
PREFERRED = 10
SPAN = 1
D = datetime.timedelta


def plan(sc, st, day, rng):
    ev = sc.ev
    out = []
    if st.month(sc, day) != 0:
        return out
    d = day.day
    gov = "governance"
    if d == 1:
        out.append(ev("meetings_and_election", day, 19, _create(sc, st), area=gov))
    if d == 2:
        out.append(ev("nominations", day, 19, _nominate(sc, st), area=gov))
    if d == 3:
        out.append(ev("proxies", day, 20, _proxies(sc, st), area=gov))
    if d == 4:
        out.append(ev("candidate_withdraws", day, 19, _withdraw(sc, st), area=gov))
    if d == 5:
        out.append(ev("voting_opened", day, 19, _open(sc, st), area=gov))
    if 6 <= d <= 15:
        out.append(ev("ballots", day, 20, _ballots(sc, st, rng), area=gov))
    if d == 7:
        out.append(ev("proxy_ballots", day, 21, _proxy_ballots(sc, st), area=gov))
    if d == 8:
        out.append(ev("probe_revoked_proxy", day, 21, _probe_revoked(sc, st), probe=True))
        out.append(
            ev("probe_other_meetings_proxy", day, 21, _probe_other(sc, st), minute=5, probe=True)
        )
        out.append(ev("probe_second_ballot", day, 21, _probe_twice(sc, st), minute=10, probe=True))
    if d == 19:
        out.append(ev("probe_candidate_certifies", day, 18, _probe_certify(sc, st), probe=True))
        out.append(ev("certified", day, 19, _certify(sc, st), area=gov))
    if d == 20:
        out.append(ev("recount_requested", day, 20, _recount_request(sc, st), area=gov))
    if d == 22:
        out.append(ev("recount", day, 10, _recount(sc, st), area=gov, audit=False))
        out.append(ev("seats_taken", day, 19, _seat(sc, st), area=gov))
    return out


def _election(st):
    from governance.models import Election

    with system_access("simulation lookup"):
        return Election.objects.get(pk=st.notes["election"])


def _meeting(pk):
    from governance.models import Meeting

    with system_access("simulation lookup"):
        return Meeting.objects.get(pk=pk)


def _create(sc, st):
    def run():
        from governance import elections
        from governance import services as gov

        b = sc.world.board
        now = timezone.now()
        a = gov.create_meeting(
            title="Special owners' meeting: two board vacancies (sim)",
            kind="special",
            starts_at=now + D(days=24),
            location="Community room (fictional)",
            agenda="1. Election to fill two vacancies",
            actor=b[-1],
        )
        gov.send_notice(a, actor=b[-1], approver=list(b))
        other = gov.create_meeting(
            title="Special owners' meeting: the pond (sim)",
            kind="special",
            starts_at=now + D(days=26),
            location="Community room (fictional)",
            agenda="1. Pond dredging",
            actor=b[-1],
        )
        e = elections.create_election(
            title="Election to fill two vacancies (sim)",
            seats=2,
            meeting=a,
            term_years=1,
            citation="Bylaws §4.3, vacancies (simulation)",
            actor=b[0],
        )
        st.notes.update(election=e.pk, meeting=a.pk, other_meeting=other.pk)
        return f"election {e.pk}"

    return run


def _voters(sc, st):
    """Homes outside the pack's people (candidates, proxy grantors, holders)."""
    used = set(st.notes.get("people_lots", []))
    board = set(sc.world.board)
    return [
        h
        for h in sc.world.owner_homes()
        if h.owners and h.number not in used and not board & set(h.owners)
    ]


def _take(sc, st, n):
    homes = _voters(sc, st)[3:]
    picked = homes[:n]
    st.notes.setdefault("people_lots", []).extend(h.number for h in picked)
    return picked


def _nominate(sc, st):
    def run():
        from governance import elections

        e = _election(st)
        homes = _take(sc, st, 6)
        cands = []
        for i, h in enumerate(homes[:5]):
            user = h.owners[0]
            if i == 4:  # nominated by a neighbour, then accepts
                nominator = homes[5].owners[0]
                cand = elections.nominate(
                    e, person=user.person, statement="Nominated by a neighbour.", actor=nominator
                )
                elections.accept_nomination(cand, actor=user, statement="I accept (simulation).")
            else:
                cand = elections.nominate(
                    e, person=user.person, statement="I will serve (simulation).", actor=user
                )
            cands.append(cand.pk)
        st.notes["candidates"] = cands
        st.notes["candidate_users"] = [h.owners[0].pk for h in homes[:5]]
        return f"{len(cands)} candidates"

    return run


def _proxies(sc, st):
    def run():
        from governance import elections

        a, other = _meeting(st.notes["meeting"]), _meeting(st.notes["other_meeting"])
        g1, g2, g3, h1, h2, h3, h4 = _take(sc, st, 7)

        def give(meeting, grantor, holder):
            from community.models import Lot

            with system_access("simulation lookup"):
                lot = Lot.objects.get(pk=grantor.lot_id)
            return elections.grant_proxy(
                meeting, lot=lot, holder=holder.owners[0].person, actor=grantor.owners[0]
            )

        p1 = give(a, g1, h1)
        give(a, g2, h2)
        give(other, g3, h3)
        elections.revoke_proxy(p1, actor=g1.owners[0])
        give(a, g1, h4)
        st.notes["proxy"] = {
            "g1": g1.number,
            "g2": g2.number,
            "g3": g3.number,
            "h1": h1.number,
            "h2": h2.number,
            "h3": h3.number,
            "h4": h4.number,
        }
        return "4 proxies, 1 revoked"

    return run


def _withdraw(sc, st):
    def run():
        from governance import elections
        from governance.models import Candidate

        with system_access("simulation lookup"):
            cand = Candidate.objects.unscoped("test").get(pk=st.notes["candidates"][3])
        user = next(u for h in sc.world.homes.values() for u in h.owners if u.person == cand.person)
        elections.withdraw_candidate(cand, actor=user)
        st.notes["withdrawn"] = cand.pk

    return run


def _open(sc, st):
    def run():
        from governance import elections

        e = _election(st)
        cands = set(st.notes["candidate_users"])
        actor = next(u for u in sc.world.board if u.pk not in cands)
        now = timezone.now()
        elections.open_voting(e, opens_at=now, closes_at=now + D(days=12, hours=2), actor=actor)

    return run


def _cast(st, e, lot_id, ids, user):
    from governance import elections

    elections.cast_election_ballot(e, lot_id=lot_id, candidate_ids=ids, actor=user)
    st.notes["choices"] = st.notes.get("choices", 0) + len(ids)
    st.notes["ballots"] = st.notes.get("ballots", 0) + 1


def _ballots(sc, st, rng):
    homes = _voters(sc, st)
    voters = [h for h in homes if rng.random() < 0.07]

    def run():
        from governance import elections

        e = _election(st)
        cands = list(elections.ballot_candidates(e).order_by("pk"))
        n = 0
        for h in voters:
            user = h.owners[0]
            allowed = {r["lot"].pk for r in elections.lots_actor_may_vote_for(e, user)}
            if h.lot_id not in allowed:
                continue
            # Close race: the first two candidates nearly even, the third behind.
            weights = [0.34, 0.33, 0.2, 0.13][: len(cands)]
            first = _pick(cands, weights, rng.random())
            ids = [first.pk]
            if rng.random() < 0.6:
                second = _pick([c for c in cands if c != first], weights[1:], rng.random())
                ids.append(second.pk)
            _cast(st, e, h.lot_id, ids, user)
            n += 1
        return f"{n} ballot(s)" if n else SKIP

    return run


def _pick(cands, weights, r):
    total = sum(weights[: len(cands)]) or 1
    acc = 0.0
    for c, w in zip(cands, weights, strict=False):
        acc += w / total
        if r < acc:
            return c
    return cands[-1]


def _home(sc, number):
    return sc.world.homes[number]


def _proxy_ballots(sc, st):
    def run():
        from governance import elections

        e = _election(st)
        p = st.notes["proxy"]
        first = elections.ballot_candidates(e).order_by("pk").first()
        for grantor, holder in (("g2", "h2"), ("g1", "h4")):
            _cast(st, e, _home(sc, p[grantor]).lot_id, [first.pk], _home(sc, p[holder]).owners[0])
        return "2 ballots by proxy"

    return run


def _probe_revoked(sc, st):
    def run():
        e = _election(st)
        p = st.notes["proxy"]
        first = e.candidates.unscoped("simulation").filter(withdrawn=False).first()
        _cast(st, e, _home(sc, p["g1"]).lot_id, [first.pk], _home(sc, p["h1"]).owners[0])

    return run


def _probe_other(sc, st):
    def run():
        e = _election(st)
        p = st.notes["proxy"]
        first = e.candidates.unscoped("simulation").filter(withdrawn=False).first()
        _cast(st, e, _home(sc, p["g3"]).lot_id, [first.pk], _home(sc, p["h3"]).owners[0])

    return run


def _probe_twice(sc, st):
    def run():
        e = _election(st)
        p = st.notes["proxy"]
        first = e.candidates.unscoped("simulation").filter(withdrawn=False).first()
        g2 = _home(sc, p["g2"])
        _cast(st, e, g2.lot_id, [first.pk], g2.owners[0])

    return run


def _probe_certify(sc, st):
    def run():
        from governance import elections

        e = _election(st)
        user = next(
            u
            for h in sc.world.homes.values()
            for u in h.owners
            if u.pk == st.notes["candidate_users"][0]
        )
        elections.certify(e, actor=user)

    return run


def _certify(sc, st):
    def run():
        from governance import elections

        e = _election(st)
        cands = set(st.notes["candidate_users"])
        actor = next(u for u in sc.world.board if u.pk not in cands)
        result = elections.certify(e, actor=actor)
        st.notes["elected"] = [r["candidate"].person_id for r in result["rows"] if r["elected"]]
        st.notes["tie"] = result["tie_for_last"]
        st.notes["certified_ballots"] = result["ballots"]
        return f"{result['ballots']} ballots, {len(st.notes['elected'])} elected"

    return run


def _recount_request(sc, st):
    def run():
        from governance import services as gov

        elected = set(st.notes.get("elected", []))
        losers = [
            u
            for h in sc.world.homes.values()
            for u in h.owners
            if u.pk in st.notes["candidate_users"] and u.person.pk not in elected
        ]
        if not losers:
            return SKIP
        req = gov.submit_records_request(
            description=(
                f"Recount request: election #{st.notes['election']} (simulation). Please "
                "recount the ballots and show the count."
            ),
            actor=losers[0],
        )
        st.notes["recount_request"] = req.pk

    return run


def _recount(sc, st):
    """The board recounts from the stored choices (the portal's own count)."""

    def run():
        from governance import elections
        from governance.models import ElectionParticipation, ElectionResult

        e = _election(st)
        again = elections.tally(e)
        with system_access("simulation recount"):
            certified = {r.candidate_id: r.votes for r in ElectionResult.objects.filter(election=e)}
            turnout = ElectionParticipation.objects.unscoped("test").filter(election=e).count()
        st.notes["recount"] = {
            "votes": {str(r["candidate"].pk): r["votes"] for r in again["rows"]},
            "certified": {str(k): v for k, v in certified.items()},
            "ballots": again["ballots"],
            "participation": turnout,
        }
        return "recounted"

    return run


def _seat(sc, st):
    def run():
        from community import services
        from community.models import BoardSeatNomination

        elected = set(st.notes.get("elected", []))
        with system_access("simulation lookup"):
            noms = list(
                BoardSeatNomination.objects.filter(
                    decided_at__isnull=True, person_id__in=list(elected)
                )
            )
        for nom in noms:
            approver = next(
                u
                for u in sc.world.board
                if u.pk != nom.nominated_by_id and u.person.pk != nom.person_id
            )
            services.decide_seat_nomination(nom, approve=True, actor=approver)
        sc.world.refresh()
        return f"{len(noms)} seated" if noms else SKIP

    return run


# --- checks --------------------------------------------------------------------------------


def checks(sc, st, today, final):
    if "election" not in st.notes:
        return {"election_held": ["the election was not created"]} if final else {}
    e = _election(st)
    out = {
        "secret_ballots_unreadable": _secret(st, e),
        "proxies_meeting_specific": _proxies_ok(sc, st, e),
    }
    if e.state == "certified":
        out["certified_by_non_candidate"] = _certifier(e)
    if "recount" in st.notes:
        out["recount_matches_certified"] = _recount_ok(st)
    if final or "recount" in st.notes:
        out["elected_seated"] = _seated(st, e) if e.state == "certified" else ["not certified"]
    return out


def _fields(model) -> set[str]:
    return {f.name for f in model._meta.concrete_fields}


def _secret(st, e) -> list[str]:
    from audit.models import AuditEvent
    from governance import mixing
    from governance.models import Ballot, ElectionChoice, SecretChoice, Vote

    out = []
    extra = _fields(ElectionChoice) - {"id", "election", "candidate"}
    if extra:
        out.append(f"election choices carry {sorted(extra)}")
    extra = _fields(SecretChoice) - {"id", "vote", "option"}
    if extra:
        out.append(f"secret choices carry {sorted(extra)}")
    secret_votes = Vote.objects.filter(secret=True)
    named = (
        Ballot.objects.unscoped("test").filter(vote__in=secret_votes, option__isnull=False).count()
    )
    if named:
        out.append(f"{named} ballot(s) of a secret vote record the option chosen")
    if e.state in ("closed", "certified") and mixing.pending_count(mixing.ELECTION, e.pk):
        out.append(f"election #{e.pk}: choices still pooled after the close")
    for a in AuditEvent.objects.filter(action="election.ballot_cast", target_id=str(e.pk)).only(
        "metadata"
    ):
        keys = set(a.metadata or {}) - {"lot_id", "by_proxy"}
        if keys:
            out.append(f"a ballot's audit row carries {sorted(keys)}")
            break
    if e.state == "certified":
        chosen = ElectionChoice.objects.filter(election=e).count()
        made = st.notes.get("choices", 0)
        if chosen != made:
            out.append(f"{chosen} choices stored, {made} made")
    return out


def _proxies_ok(sc, st, e) -> list[str]:
    from governance.models import ElectionParticipation, Proxy

    out = []
    for p in (
        ElectionParticipation.objects.unscoped("test")
        .filter(election=e, by_proxy=True)
        .select_related("cast_by")
    ):
        person = getattr(p.cast_by, "person", None)
        held = Proxy.objects.unscoped("simulation").filter(
            meeting_id=e.meeting_id, lot_id=p.lot_id, holder=person, created_at__lte=p.cast_at
        )
        live = [x for x in held if x.revoked_at is None or x.revoked_at > p.cast_at]
        if not live:
            out.append(f"participation #{p.pk}: cast by proxy without a live proxy for the meeting")
    proxies = st.notes.get("proxy")
    if proxies:
        g3 = sc.world.homes[proxies["g3"]].lot_id
        if (
            ElectionParticipation.objects.unscoped("test")
            .filter(election=e, lot_id=g3, by_proxy=True)
            .exists()
        ):
            out.append("a proxy for another meeting cast a ballot in this election")
        h1 = sc.world.homes[proxies["h1"]].owners[0]
        g1 = sc.world.homes[proxies["g1"]].lot_id
        if (
            ElectionParticipation.objects.unscoped("test")
            .filter(election=e, lot_id=g1, cast_by=h1)
            .exists()
        ):
            out.append("a revoked proxy cast a ballot")
    return out


def _certifier(e) -> list[str]:
    from governance.models import Candidate

    person = getattr(e.certified_by, "person", None)
    if (
        person is not None
        and Candidate.objects.unscoped("test")
        .filter(election=e, person=person, withdrawn=False)
        .exists()
    ):
        return [f"election #{e.pk} certified by a candidate"]
    return []


def _recount_ok(st) -> list[str]:
    r = st.notes["recount"]
    out = []
    if r["votes"] != r["certified"]:
        out.append("the recount differs from the certified count")
    if not r["ballots"] == r["participation"] == st.notes.get("ballots"):
        out.append(
            f"ballots: recount {r['ballots']}, participation {r['participation']}, "
            f"cast {st.notes.get('ballots')}"
        )
    return out


def _seated(st, e) -> list[str]:
    from community.models import BoardSeat

    out = []
    for person_id in st.notes.get("elected", []):
        if not BoardSeat.objects.unscoped("simulation").active().filter(person_id=person_id):
            out.append(f"elected person #{person_id} holds no seat")
    if not st.notes.get("elected") and not st.notes.get("tie"):
        out.append(f"election #{e.pk}: nobody elected")
    return out

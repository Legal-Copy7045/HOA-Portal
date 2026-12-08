"""D175 (owner 2026-12-07): homes with no current owner "don't count towards
quorum". Every denominator that counts homes leaves them out, fixed when the
existing code fixes eligibility; an opened vote keeps its snapshot; the
pages say how many were not counted, never which. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from governance import elections, window
from governance import services as gov
from governance.models import Election, Vote

# The turnout tests' helpers.
from governance.tests.test_voting_window import _cast, _election, _vote

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    """Four homes with owners (one of them a board member's), quorum 50%."""
    from community import services as community

    board = make_member(board=True, lots=[LotFactory(street_address="1 Board Lane")])
    owners = [
        make_member(lots=[LotFactory(street_address=f"{n} Oak Way")], email=f"o{n}@example.com")
        for n in (10, 20, 30)
    ]
    community.set_rule(key="vote.quorum_percent", value="50", citation="Bylaws §2.6", actor=board)
    community.set_rule(key="vote.pass_percent", value="51", citation="Bylaws §2.7", actor=board)
    return {"board": board, "owners": owners}


def _empty_homes(n=2):
    return [LotFactory(street_address=f"{n + 70} Unbuilt Way") for n in range(n)]


def test_a_formal_vote_leaves_out_homes_without_owners_when_it_opens(w):
    _empty_homes(2)
    vote = _vote(w)
    assert (vote.eligible_lots, vote.homes_not_counted) == (4, 2)
    t = window.turnout(vote)
    assert t["eligible"] == 4 and t["not_counted"] == 2
    assert t["quorum_needed"] == 2
    _cast(vote, w["owners"][0])
    _cast(vote, w["owners"][1])
    assert window.turnout(vote)["quorum_met"] is True


def test_an_open_vote_keeps_its_snapshot(w):
    vote = _vote(w)
    assert (vote.eligible_lots, vote.homes_not_counted) == (4, 0)
    _empty_homes(3)  # added after the vote opened: never recounted
    vote.refresh_from_db()
    assert window.turnout(vote)["eligible"] == 4
    with pytest.raises(IntegrityError), transaction.atomic():
        Vote.objects.filter(pk=vote.pk).update(homes_not_counted=9)


def test_an_election_leaves_out_homes_without_owners_when_voting_opens(w):
    _empty_homes(1)
    election = _election(w)
    assert (election.eligible_lots, election.homes_not_counted) == (4, 1)
    assert window.turnout(election)["not_counted"] == 1


def test_an_open_election_keeps_its_snapshot_in_the_database(w):
    """Release review R-3: like a vote's (D6), an election's homes counted
    and homes not counted are fixed by a database trigger once voting has
    opened; while taking nominations they may still change."""
    election = _election(w)
    assert election.state == "voting"
    assert (election.eligible_lots, election.homes_not_counted) == (4, 0)
    with pytest.raises(IntegrityError), transaction.atomic():
        Election.objects.filter(pk=election.pk).update(homes_not_counted=9)
    with pytest.raises(IntegrityError), transaction.atomic():
        Election.objects.filter(pk=election.pk).update(eligible_lots=40)
    election.refresh_from_db()
    assert (election.eligible_lots, election.homes_not_counted) == (4, 0)
    # Other changes on an open election are not refused by this trigger.
    Election.objects.filter(pk=election.pk).update(title="Board election (renamed)")
    draft = elections.create_election(
        title="Next year", seats=1, citation="Bylaws §3.2", actor=w["board"]
    )
    Election.objects.filter(pk=draft.pk).update(eligible_lots=3, homes_not_counted=1)


def test_meeting_quorum_counts_homes_with_an_owner_on_the_meeting_date(w):
    _empty_homes(2)
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=w["board"],
    )
    q = elections.quorum_status(meeting)
    assert q["eligible"] == 4 and q["not_counted"] == 2 and q["needed"] == 2


def test_the_live_fallback_counts_homes_with_an_owner(w):
    _empty_homes(2)
    assert window._lot_count() == 4


def test_pages_show_how_many_were_not_counted_and_never_which(client, w):
    _empty_homes(2)
    vote = _vote(w)
    client.force_login(w["board"])
    page = client.get(reverse("vote_detail", args=[vote.pk]))
    assert b'data-testid="not-counted"' in page.content
    assert b"2 homes without owners are not counted." in page.content
    assert b"Unbuilt Way" not in page.content
    meeting = gov.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=w["board"],
    )
    page = client.get(reverse("meeting_detail", args=[meeting.pk]))
    assert b"2 homes without owners are not counted." in page.content


def test_votes_opened_before_this_rule_show_no_line(client, w):
    vote = _vote(w)
    with system_access("t"):
        # A vote opened before D175 has no count; its snapshot stands.
        Vote.objects.filter(pk=vote.pk).update(status="draft")
        Vote.objects.filter(pk=vote.pk).update(homes_not_counted=None, status="open")
    vote.refresh_from_db()
    assert window.turnout(vote)["not_counted"] is None


def test_every_denominator_uses_the_helper():
    """A source check: each place that counts homes for quorum or turnout
    reads ``owned_homes`` (so a new one is noticed)."""
    import inspect

    for fn in (gov.open_vote, elections.open_voting, elections.quorum_status, window._lot_count):
        src = inspect.getsource(fn)
        assert "owned_homes" in src and "Lot.objects.count()" not in src, fn.__name__
    assert Election._meta.get_field("homes_not_counted")

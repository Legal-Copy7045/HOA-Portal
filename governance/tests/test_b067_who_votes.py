"""Release 0.67.0 (walkthrough WD-HOME-009, WP-HOME-019, WD-HOME-003): people
who read a formal vote or an election but do not vote on it (account and
view-only contacts) are told so, get no "Next: Owners: vote" line, and the
vote is never counted as waiting for them. Who may vote is unchanged."""

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Account, Person
from community.tests.factories import LotFactory, UserFactory, enroll_totp, make_member
from core import my_items
from core.policy import SYSTEM, can
from core.scoping import system_access
from governance import elections, services
from governance.models import VoteKind
from governance.tests.helpers import window_kw

pytestmark = pytest.mark.django_db

READS_ONLY = 'data-testid="reads-only"'
SENTENCE = "Only the owners on the deed vote on this. You can read it but not vote."


def _contact(lot, kind, name):
    with system_access("test"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    user = UserFactory()
    person = community.record_person(display_name=name, actor=SYSTEM)
    with system_access("test"):
        Person.objects.filter(pk=person.pk).update(user=user)
    enroll_totp(user)
    community.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def w():
    import datetime

    lot = LotFactory()
    board = make_member(board=True, lots=[LotFactory()])
    owner = make_member(lots=[lot])
    community.set_rule(key="vote.quorum_percent", value="20", citation="Bylaws", actor=board)
    community.set_rule(key="vote.pass_percent", value="51", citation="Bylaws", actor=board)
    vote = services.create_vote(
        title="Install speed humps", kind=VoteKind.FORMAL, options=["Yes", "No"], actor=board
    )
    services.open_vote(vote, actor=board, **window_kw())
    meeting = services.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=board,
    )
    election = elections.create_election(title="Special election", seats=1, actor=board)
    elections.nominate(election, person=_person(owner), actor=owner)
    elections.open_voting(election, actor=board, **window_kw())
    # An election held at an owners' meeting, where a proxy can be given.
    at_meeting = elections.create_election(
        title="Annual election", seats=1, meeting=meeting, actor=board
    )
    elections.nominate(at_meeting, person=_person(owner), actor=owner)
    elections.open_voting(at_meeting, actor=board, **window_kw())
    return {
        "board": board,
        "owner": owner,
        "lot": lot,
        "vote": vote,
        "election": election,
        "at_meeting": at_meeting,
        "meeting": meeting,
        "authorized": _contact(lot, "authorized", "Al Authorized"),
        "view_only": _contact(lot, "view_only", "Val Viewonly"),
    }


def _person(user):
    with system_access("test"):
        return Person.objects.get(user=user)


def _pages(w):
    return [
        reverse("vote_detail", args=[w["vote"].pk]),
        reverse("election_detail", args=[w["election"].pk]),
    ]


@pytest.mark.parametrize("who", ["authorized", "view_only"])
def test_contacts_read_a_vote_and_an_election_with_the_reason_and_no_next_line(client, w, who):
    client.force_login(w[who])
    for url in _pages(w):
        html = client.get(url).content.decode()
        assert READS_ONLY in html and SENTENCE in html
        assert "Owners: vote" not in html  # no "Next" line addressed to someone else
        assert 'id="ballot"' not in html


def test_owners_and_the_board_keep_the_ballot_and_the_next_line(client, w):
    for who in ("owner", "board"):
        client.force_login(w[who])
        for url in _pages(w):
            html = client.get(url).content.decode()
            assert READS_ONLY not in html
            assert "Owners: vote" in html
            assert 'id="ballot"' in html


def test_the_manager_follows_the_vote_without_the_reads_only_sentence(client, w):
    from community.models import Role

    manager = make_member(roles=[Role.MANAGER])
    client.force_login(manager)
    for url in _pages(w):
        html = client.get(url).content.decode()
        assert READS_ONLY not in html and "Owners: vote" in html


@pytest.mark.parametrize("who", ["authorized", "view_only"])
def test_who_may_vote_is_unchanged(w, who):
    user = w[who]
    assert not can(user, "vote.cast")
    assert not services.ballot_choices_for(w["vote"], user)["can_vote"]
    assert not elections.lots_actor_may_vote_for(w["election"], user)
    with pytest.raises(Exception):  # noqa: B017 - refused, whatever the error class
        services.cast_ballot(
            w["vote"], option_id=w["vote"].options.first().pk, lot_id=w["lot"].pk, actor=user
        )


@pytest.mark.parametrize("who", ["authorized", "view_only"])
def test_formal_votes_are_never_waiting_for_contacts(client, w, who):
    user = w[who]
    voting = [i for i in my_items.items_for(user) if i.nav == "voting"]
    assert voting == []
    client.force_login(user)
    html = client.get(reverse("voting")).content.decode()
    assert 'data-testid="voting-waiting"' not in html
    assert "Only owners vote: you can read it" in html
    assert "Waiting for your ballot" not in html


def test_owner_counts_agree_badge_dashboard_row_and_voting_page(client, w):
    """WD-HOME-003: the Votes and surveys badge, the dashboard's grouped row
    and the voting page's "waiting for you" are one number; "Open" stays the
    page's count of everything open."""
    import re

    owner = w["owner"]
    client.force_login(owner)
    waiting = [i for i in my_items.items_for(owner) if i.nav == "voting"]
    assert len(waiting) == 3  # the vote and the two elections
    voting = client.get(reverse("voting")).content.decode()
    m = re.search(r'data-testid="voting-waiting">(\d+) of the open ones', voting)
    assert m and int(m.group(1)) == len(waiting)
    assert voting.count("Waiting for your ballot</div>") == len(waiting)  # one per row
    home = client.get(reverse("home")).content.decode()
    assert f"Votes and surveys: {len(waiting)} waiting for you" in home
    assert "Votes and surveys: 3 open" not in home
    sidebar = home.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]
    badge = re.search(r"Votes and surveys</span>\s*<span[^>]*>(\d+)", sidebar)
    assert badge and int(badge.group(1)) == len(waiting)

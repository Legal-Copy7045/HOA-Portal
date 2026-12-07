"""Governance scenarios: formal votes (one ballot per home), ARC requests,
owner requests and committee spaces, for every persona."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

# --- Formal vote: one ballot per home (D61, who_votes_counts_067) ---------------------------

VOTERS = list(P.OWNER_LOGINS)
NON_VOTERS = ["tenant", "authorized", "view_only", "former_owner", "manager", "auditor", "sysadmin"]


@pytest.fixture
def vote(world):
    from governance import services as governance

    president = world.user("president")
    v = governance.create_vote(
        title="Repave the entrance (persona)",
        kind="formal",
        options=["Yes", "No"],
        actor=president,
    )
    return governance.open_vote(
        v,
        opens_at=timezone.now(),
        closes_at=timezone.now() + datetime.timedelta(days=30),
        actor=president,
    )


def _ballots(vote, **filters):
    from core.scoping import system_access
    from governance.models import Ballot

    with system_access("persona ballots"):
        return list(Ballot.objects.filter(vote=vote, **filters))


def _cast(client, vote, lot):
    option = vote.options.order_by("position").first()
    return client.post(
        reverse("vote_action", args=[vote.pk, "cast"]), {"option": option.pk, "lot": lot.pk}
    )


@pytest.mark.scenario("vote.ballots")
@pytest.mark.parametrize("who", VOTERS)
def test_each_owner_casts_one_ballot_per_home_they_own(world, as_, effects, vote, who):
    from governance import services as governance

    choices = governance.ballot_choices_for(vote, world.user(who))
    assert {lot.pk for lot in choices["lots"]} == {lot.pk for lot in world[who].lots}
    for lot in world[who].lots:
        assert _cast(as_(who), vote, lot).status_code == 302
        assert len(_ballots(vote, lot=lot)) == 1, f"{who}: no ballot for {lot}"
    assert len(effects.audit("vote.ballot_cast")) == len(world[who].lots)
    assert governance.ballot_choices_for(vote, world.user(who))["can_vote"] is False


@pytest.mark.scenario("vote.ballots")
@pytest.mark.parametrize(
    ("who", "other", "lot_name"),
    [
        ("joint_a", "joint_b", "joint"),
        ("joint_b", "joint_a", "joint"),
        ("mixed_sole", "mixed_joint", "mixed"),
        ("mixed_joint", "mixed_sole", "mixed"),
    ],
)
def test_a_co_owners_ballot_closes_the_home_and_tells_the_other_owner(
    world, as_, effects, vote, who, other, lot_name
):
    lot = world.lots[lot_name]
    assert _cast(as_(who), vote, lot).status_code == 302
    assert len(_ballots(vote, lot=lot)) == 1
    # The other co-owner is emailed that the home has voted (never the choice).
    told = effects.emailed(other)
    assert told and "has voted" in told[-1].subject, f"{other} was not told"
    assert "Yes" not in told[-1].body
    # And cannot cast a second ballot for the home.
    _cast(as_(other), vote, lot)
    assert len(_ballots(vote, lot=lot)) == 1


@pytest.mark.scenario("vote.ballots")
@pytest.mark.parametrize("who", NON_VOTERS)
def test_people_who_do_not_own_a_home_never_vote(world, as_, vote, who):
    from governance import services as governance

    assert governance.ballot_choices_for(vote, world.user(who))["can_vote"] is False
    lot = world.lots["sole_owner"] if who != "authorized" else world.lots["joint"]
    if who == "former_owner":
        lot = world.lots["sold"]
    response = _cast(as_(who), vote, lot)
    assert response.status_code in (302, 403, 404)
    assert _ballots(vote, lot=lot) == []


# --- ARC request (arc_approval_ack, D65 recusal) ---------------------------------------------


def _arc(world, who="sole_owner"):
    from arc import services as arc

    return arc.create_request(
        lot=world[who].lot,
        title="Rear deck (persona)",
        description="A 12 by 16 foot deck.",
        actor=world.user(who),
    )


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots", "arc_reviewer"])
def test_an_owner_files_an_arc_request_for_their_own_home(world, effects, who):
    from arc.models import ArcRequest

    req = _arc(world, who)
    assert req.lot_id == world[who].lot.pk
    assert (
        effects.audit() and ArcRequest.objects.for_user(world.user(who)).filter(pk=req.pk).exists()
    )


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize(
    "who", ["authorized", "tenant", "view_only", "former_owner", "manager", "sysadmin"]
)
def test_people_without_a_home_to_apply_for_cannot_file_an_arc_request(world, who):
    from django.core.exceptions import PermissionDenied

    from arc import services as arc

    lot = world.lots["sole_owner"] if who != "view_only" else world.lots["joint"]
    if who == "former_owner":
        lot = world.lots["sold"]
    with pytest.raises((PermissionDenied, Exception)):
        arc.create_request(lot=lot, title="X", description="Y", actor=world.user(who))


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize(
    "who",
    [
        "sole_owner",
        "joint_a",
        "tenant",
        "view_only",
        "former_owner",
        "committee_member",
        "sysadmin",
    ],
)
def test_another_homes_arc_request_is_404(world, as_, who):
    req = _arc(world, "two_lots")
    status = as_(who).get(reverse("arc_detail", args=[req.pk])).status_code
    assert status in (403, 404), f"{who}: {status}"


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["arc_reviewer", *P.BOARD])
def test_reviewers_and_the_board_open_the_request(world, as_, who):
    req = _arc(world, "two_lots")
    assert as_(who).get(reverse("arc_detail", args=[req.pk])).status_code == 200


@pytest.mark.scenario("arc.request", persona="arc_reviewer")
def test_the_arc_reviewer_is_recused_from_their_own_homes_request(world):
    """D65/D87: an applicant never takes a staff step on their own request."""
    from core import conflicts

    req = _arc(world, "arc_reviewer")
    assert conflicts.own_matter(world.user("arc_reviewer"), req)


@pytest.mark.scenario("arc.request", persona="manager")
def test_the_manager_never_decides_an_arc_request(world):
    from django.core.exceptions import PermissionDenied

    from arc import services as arc

    req = _arc(world, "two_lots")
    with pytest.raises((PermissionDenied, Exception)):
        arc.decide(req, decision="approved", actor=world.user("manager"))


# --- Owner requests --------------------------------------------------------------------------


def _file(world, who, lot=None):
    from operations import services as operations

    return operations.submit_request(
        lot=lot or world[who].lot,
        request_type="maintenance",
        subject="Streetlight out (persona)",
        description="By the pond.",
        actor=world.user(who),
    )


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize(
    "who", ["sole_owner", "joint_b", "authorized", "tenant", "two_lots", "paper_owner"]
)
def test_owners_contacts_and_tenants_file_a_request_and_the_board_hears(world, as_, effects, who):
    req = _file(world, who)
    assert effects.audit("request.submitted")
    assert as_(who).get(reverse("request_detail", args=[req.pk])).status_code == 200
    # The board hears of it (an email to the board, or the staff thread notice).
    told = [m for m in effects.emails if any(world[b].email in m.to for b in P.BOARD)]
    assert told, f"no board member was told of {who}'s request"
    assert not any(world[who].email in m.to and "[Board]" in m.subject for m in effects.emails)


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize("who", ["view_only", "former_owner", "sysadmin", "manager", "auditor"])
def test_view_only_contacts_former_owners_and_staff_file_no_request_for_a_home(world, who):
    lot = world.lots["joint"] if who == "view_only" else world.lots["sold"]
    with pytest.raises(Exception):  # noqa: B017 - PermissionDenied or OperationsError
        _file(world, who, lot=lot)


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize(
    "who",
    ["sole_owner", "joint_a", "tenant", "view_only", "former_owner", "sysadmin", "committee_chair"],
)
def test_another_homes_request_is_404(world, as_, who):
    req = _file(world, "two_lots")
    status = as_(who).get(reverse("request_detail", args=[req.pk])).status_code
    assert status in (403, 404), f"{who}: {status}"


# --- Committee spaces (D114) -----------------------------------------------------------------


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member", *P.BOARD])
def test_a_committee_space_opens_for_its_members_and_the_board(world, as_, who):
    committee = world.committees["landscaping"]
    status = as_(who).get(reverse("committee_detail", args=[committee.pk])).status_code
    assert status == 200, f"{who}: {status}"


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize(
    "who", ["other_committee", "sole_owner", "tenant", "former_owner", "sysadmin"]
)
def test_another_committees_space_is_closed(world, as_, who):
    committee = world.committees["landscaping"]
    status = as_(who).get(reverse("committee_detail", args=[committee.pk])).status_code
    assert status in (403, 404), f"{who}: {status}"


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize(
    "who", ["committee_chair", "committee_member", "other_committee", "sole_owner"]
)
def test_only_members_run_their_committees_survey(world, who):
    from governance import surveys

    committee = world.committees["landscaping"]
    today = timezone.localdate()
    call = lambda: surveys.create_committee_survey(  # noqa: E731
        committee,
        title="Spring plantings (persona)",
        opens_on=today,
        closes_on=today + datetime.timedelta(days=7),
        actor=world.user(who),
    )
    if who in ("committee_chair", "committee_member"):
        assert call().pk
    else:
        with pytest.raises(Exception):  # noqa: B017 - refusal type differs by layer
            call()

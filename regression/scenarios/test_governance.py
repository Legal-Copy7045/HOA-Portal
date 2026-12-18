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
        return list(Ballot.objects.unscoped("test").filter(vote=vote, **filters))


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


def _arcs(world, **filters):
    from arc.models import ArcRequest
    from core.scoping import system_access

    with system_access("persona arc requests"):
        return list(ArcRequest.objects.filter(**filters))


def _submitted(world, who="two_lots"):
    """A request submitted by the owner and accepted at intake by the manager,
    one reviewer's vote deciding it (arc.approvals_required = 1)."""
    from arc import services as arc
    from community import services as community
    from core.policy import SYSTEM

    community.set_rule(key="arc.approvals_required", value="1", citation="Decl. 9.3", actor=SYSTEM)
    req = _arc(world, who)
    arc.ARC.apply(req, "submit", actor=world.user(who))
    return arc.ARC.apply(req, "accept", actor=world.user("manager"))


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize(
    "who", ["authorized", "tenant", "view_only", "former_owner", "manager", "sysadmin"]
)
def test_people_without_a_home_to_apply_for_cannot_file_an_arc_request(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from arc import services as arc

    lot = world.lots["sole_owner"] if who != "view_only" else world.lots["joint"]
    if who == "authorized":
        lot = world.lots["joint"]
    if who == "former_owner":
        lot = world.lots["sold"]
    before = len(_arcs(world, lot=lot))
    with pytest.raises((PermissionDenied, arc.ArcError)):
        arc.create_request(lot=lot, title="X", description="Y", actor=world.user(who))
    assert len(_arcs(world, lot=lot)) == before
    assert effects.nothing_changed(), effects.changes()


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
def test_another_homes_arc_request_is_404(world, as_, effects, who):
    req = _arc(world, "two_lots")
    effects.mark()
    response = as_(who).get(reverse("arc_detail", args=[req.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert "Rear deck (persona)" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["arc_reviewer", *P.BOARD])
def test_reviewers_and_the_board_open_the_request(world, as_, who):
    req = _arc(world, "two_lots")
    response = as_(who).get(reverse("arc_detail", args=[req.pk]))
    assert response.status_code == 200
    assert "Rear deck (persona)" in response.content.decode()


@pytest.mark.scenario("arc.request", persona="arc_reviewer")
def test_the_arc_reviewer_is_recused_from_their_own_homes_request(world):
    """D65/D87: an applicant never takes a staff step on their own request."""
    from core import conflicts

    req = _arc(world, "arc_reviewer")
    assert conflicts.own_matter(world.user("arc_reviewer"), req)


@pytest.mark.scenario("arc.request", persona="arc_reviewer")
def test_the_arc_reviewer_decides_and_the_owner_is_told(world, effects, run_tasks):
    from arc import services as arc
    from arc.models import ArcState

    req = _submitted(world)
    effects.mark()
    arc.decide(
        req, outcome=ArcState.APPROVED, citation="Decl. 9.3", actor=world.user("arc_reviewer")
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED
    assert effects.audit(), "the decision was not audited"
    assert effects.emailed("two_lots"), "the applicant was not told"


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["manager", "president", "committee_member", "sole_owner"])
def test_only_arc_reviewers_decide_an_arc_request(world, effects, who):
    """The manager never decides (does intake); the board decides appeals only."""
    from django.core.exceptions import PermissionDenied

    from arc import services as arc
    from arc.models import ArcState

    req = _submitted(world)
    state = req.state
    effects.mark()
    with pytest.raises((PermissionDenied, arc.ArcError)):
        arc.decide(req, outcome=ArcState.APPROVED, citation="Decl. 9.3", actor=world.user(who))
    req.refresh_from_db()
    assert req.state == state, f"{who} changed the request's state"
    assert effects.nothing_changed(), effects.changes()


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


def _requests(**filters):
    from core.scoping import system_access
    from operations.models import OwnerRequest

    with system_access("persona owner requests"):
        return OwnerRequest.objects.filter(**filters).count()


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize("who", ["view_only", "former_owner", "sysadmin", "manager", "auditor"])
def test_view_only_contacts_former_owners_and_staff_file_no_request_for_a_home(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from operations.services import OperationsError

    lot = world.lots["joint"] if who == "view_only" else world.lots["sold"]
    before = _requests(lot=lot)
    with pytest.raises((PermissionDenied, OperationsError)):
        _file(world, who, lot=lot)
    assert _requests(lot=lot) == before
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize(
    "who",
    ["sole_owner", "joint_a", "tenant", "view_only", "former_owner", "sysadmin", "committee_chair"],
)
def test_another_homes_request_is_404(world, as_, effects, who):
    req = _file(world, "two_lots")
    effects.mark()
    response = as_(who).get(reverse("request_detail", args=[req.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert "Streetlight out (persona)" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize("who", ["joint_a", "authorized", "view_only", "sole_owner"])
def test_a_private_request_is_404_to_the_rest_of_the_household(world, as_, effects, who):
    """D184: joint_b's request is private unless shared with the household."""
    req = _file(world, "joint_b")
    effects.mark()
    response = as_(who).get(reverse("request_detail", args=[req.pk]))
    assert response.status_code == 404, f"{who}: {response.status_code}"
    assert "Streetlight out (persona)" not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()
    assert as_("joint_b").get(reverse("request_detail", args=[req.pk])).status_code == 200


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize("who", ["joint_a", "authorized", "view_only"])
def test_a_shared_request_is_seen_by_the_household(world, as_, who):
    from operations import services as operations

    req = operations.submit_request(
        lot=world["joint_b"].lot,
        request_type="maintenance",
        subject="Shared streetlight (persona)",
        description="By the pond.",
        share_with_household=True,
        actor=world.user("joint_b"),
    )
    response = as_(who).get(reverse("request_detail", args=[req.pk]))
    assert response.status_code == 200, f"{who}: {response.status_code}"
    text = response.content.decode()
    assert "Shared streetlight (persona)" in text and "Shared with the household" in text


@pytest.mark.scenario("owner_request.submit", persona="joint_b")
def test_the_raiser_shares_and_unshares_after_sending(world, as_, effects):
    """D184 follow-up: from the request's page, the raiser only; audited."""
    req = _file(world, "joint_b")
    url = reverse("request_detail", args=[req.pk])
    assert as_("joint_a").get(url).status_code == 404
    assert (
        as_("joint_a").post(reverse("request_sharing", args=[req.pk]), {"shared": "1"}).status_code
        == 404
    )
    assert (
        as_("joint_b").post(reverse("request_sharing", args=[req.pk]), {"shared": "1"}).status_code
        == 302
    )
    assert as_("joint_a").get(url).status_code == 200
    assert effects.audit("request.sharing_changed")[-1].metadata == {"shared": True}
    as_("joint_b").post(reverse("request_sharing", args=[req.pk]), {"shared": "0"})
    assert as_("joint_a").get(url).status_code == 404


@pytest.mark.scenario("owner_request.submit", persona="director")
def test_the_board_can_hide_a_households_private_requests_from_its_board_member(world, as_):
    """D184 follow-up: with the setting off, the director (who lives at the
    demo_join home) no longer sees a co-owner's private request on the board
    side; the rest of the board does."""
    from community import services as community
    from community.tests.factories import make_member
    from operations import services as operations

    neighbor = make_member(lots=[world.lots["demo_join"]])
    req = operations.submit_request(
        lot=world.lots["demo_join"],
        request_type="maintenance",
        subject="Household private (persona)",
        description="x",
        actor=neighbor,
    )
    url = reverse("request_detail", args=[req.pk])
    assert as_("director").get(url).status_code == 200  # the default, as before
    community.set_rule(
        key="requests.household_staff_see_private", value="false", actor=world.user("president")
    )
    response = as_("director").get(url)
    assert response.status_code == 404
    assert "Household private (persona)" not in response.content.decode()
    assert as_("president").get(url).status_code == 200
    # Nothing about the request changed: still submitted, still private.
    req.refresh_from_db()
    assert req.state == "submitted" and not req.shared_with_household


@pytest.mark.scenario("owner_request.submit")
@pytest.mark.parametrize("who", ["president", "manager"])
def test_a_staff_reply_moves_a_request_to_in_progress_and_resolve_needs_no_note(
    world, as_, effects, who
):
    """Owner 2026-12-08: one place for messages; the first public reply moves
    it to In progress (history and audit); an internal note does not; Mark as
    resolved needs no note and emails the owner."""
    from operations.models import OwnerRequest

    req = _file(world, "sole_owner")
    as_(who).post(
        reverse("thread_post", args=["request", req.pk]),
        {"body": "Internal (persona)", "internal": "on"},
    )
    assert OwnerRequest.objects.unscoped("t").get(pk=req.pk).state == "submitted"
    as_(who).post(reverse("thread_post", args=["request", req.pk]), {"body": "On it (persona)"})
    assert OwnerRequest.objects.unscoped("t").get(pk=req.pk).state == "in_progress"
    assert effects.audit("request.start")[-1].actor_id == world.user(who).pk
    effects.mark()
    assert as_(who).post(reverse("request_action", args=[req.pk, "resolve"])).status_code == 302
    assert OwnerRequest.objects.unscoped("t").get(pk=req.pk).state == "resolved"
    assert [m for m in effects.emailed("sole_owner") if "resolved" in m.subject]


# --- Committee spaces (D114) -----------------------------------------------------------------


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize("who", ["committee_chair", "committee_member", *P.BOARD])
def test_a_committee_space_opens_for_its_members_and_the_board(world, as_, who):
    committee = world.committees["landscaping"]
    response = as_(who).get(reverse("committee_detail", args=[committee.pk]))
    assert response.status_code == 200, f"{who}: {response.status_code}"
    text = response.content.decode()
    assert committee.name in text
    assert world["committee_chair"].person.display_name in text, "the members are not listed"


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize(
    "who", ["other_committee", "sole_owner", "tenant", "former_owner", "sysadmin"]
)
def test_another_committees_space_is_closed(world, as_, effects, who):
    committee = world.committees["landscaping"]
    response = as_(who).get(reverse("committee_detail", args=[committee.pk]))
    assert response.status_code in (403, 404), f"{who}: {response.status_code}"
    assert world["committee_chair"].person.display_name not in response.content.decode()
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario("committee.space")
@pytest.mark.parametrize(
    "who", ["committee_chair", "committee_member", "other_committee", "sole_owner"]
)
def test_only_members_run_their_committees_survey(world, effects, who):
    from django.core.exceptions import PermissionDenied

    from governance import surveys
    from governance.models import Survey
    from governance.services import GovernanceError

    committee = world.committees["landscaping"]
    today = timezone.localdate()

    def call():
        return surveys.create_committee_survey(
            committee,
            title="Spring plantings (persona)",
            opens_on=today,
            closes_on=today + datetime.timedelta(days=7),
            actor=world.user(who),
        )

    if who in ("committee_chair", "committee_member"):
        survey = call()
        assert Survey.objects.filter(pk=survey.pk, committee=committee).exists()
    else:
        with pytest.raises((PermissionDenied, GovernanceError)):
            call()
        assert not Survey.objects.filter(title="Spring plantings (persona)").exists()
        assert effects.nothing_changed(), effects.changes()

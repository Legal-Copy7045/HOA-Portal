"""Thresholds per type of vote (G-02, owner 2026-12-12): each type has its own
share and basis (ballots cast or all homes), defaults matching the
Declaration, Bylaws and the Act; both are frozen when the vote opens with
their citation, the tally measures against the right base, a Bylaws
amendment is always of the Bylaws type. Fictional data only."""

import datetime

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.rules import REGISTRY, rule
from community.tests.factories import LotFactory, make_member
from core import rule_guard
from governance import services, vote_types
from governance.models import Meeting, Vote, VoteKind
from governance.tests.helpers import window_kw
from governance.tests.test_streamline import _window_post

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    lots = [LotFactory() for _ in range(3)]
    owners = [(make_member(lots=[lot]), lot) for lot in lots]
    community.set_rule(key="vote.quorum_percent", value="20", citation="Bylaws § 2.6", actor=board)
    community.set_rule(key="vote.pass_percent", value="51", citation="Bylaws § 2.8", actor=board)
    return {"board": board, "owners": owners}


def _owners_meeting(w):
    """A noticed owners' meeting: an amendment or a removal is voted only at one."""
    meeting = services.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        agenda="1. The question on the ballot",
        starts_at=timezone.now() + datetime.timedelta(days=30),
        actor=w["board"],
    )
    Meeting.objects.filter(pk=meeting.pk).update(notice_sent_at=timezone.now())
    meeting.refresh_from_db()
    return meeting


def _vote(w, vote_type, **kw):
    if vote_type in vote_types.AT_MEETING:
        kw.setdefault("meeting", _owners_meeting(w))
    vote = services.create_vote(
        title="A question",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        vote_type=vote_type,
        actor=w["board"],
        **kw,
    )
    return vote


def _open(w, vote):
    services.open_vote(vote, actor=w["board"], **window_kw())
    vote.refresh_from_db()
    return vote


def _yes(vote, owner):
    user, lot = owner
    yes = vote.options.get(label="Yes")
    services.cast_ballot(vote, option_id=yes.pk, lot_id=lot.pk, actor=user)


def test_defaults_match_the_documents_and_the_act():
    assert rule("vote.declaration_amendment_percent") == 75
    assert rule("vote.declaration_amendment_basis") == "all"
    assert rule("vote.bylaws_amendment_percent") == 51
    assert rule("vote.capital_improvement_percent") == 67
    assert rule("vote.termination_percent") == 80  # the Act's floor (68 Pa.C.S. § 5220)
    assert rule("vote.director_removal_basis") == "cast"
    assert rule("vote.budget_rejection_basis") == "all"


def test_every_type_has_its_rules_and_they_are_governing():
    for key, _label in vote_types.TYPES:
        percent_key, basis_key = vote_types.rule_keys(key)
        assert REGISTRY[percent_key].cited
        if basis_key:
            assert REGISTRY[basis_key].cited
            assert REGISTRY[basis_key].choices


def test_lowering_a_type_threshold_loosens_a_control():
    assert rule_guard.loosens("vote.declaration_amendment_percent", "60")
    assert not rule_guard.loosens("vote.declaration_amendment_percent", "80")


def test_measuring_against_ballots_cast_instead_of_all_homes_loosens_a_control():
    """0.103.0 review BUG-001: one board member could switch a type's basis
    from all homes to ballots cast at once."""
    assert rule_guard.loosens("vote.declaration_amendment_basis", "cast")
    assert rule_guard.loosens("vote.termination_basis", "cast")
    assert not rule_guard.loosens("vote.declaration_amendment_basis", "all")
    assert not rule_guard.loosens("vote.director_removal_basis", "all")  # default is cast


def test_switching_a_basis_to_ballots_cast_waits_for_a_second_board_member(w):
    from community.models import GoverningRule

    waiting = community.set_rule(
        key="vote.termination_basis",
        value="cast",
        citation="Declaration § 13.1",
        actor=w["board"],
    )
    assert waiting is not None
    assert rule("vote.termination_basis") == "all"
    assert not GoverningRule.objects.filter(key="vote.termination_basis", value="cast").exists()


def test_a_general_vote_keeps_the_pass_rule_of_ballots_cast(w):
    vote = _open(w, _vote(w, "general"))
    assert (vote.pass_percent, vote.threshold_basis, vote.vote_type) == (51, "cast", "general")
    assert "Bylaws § 2.8" in vote.rules_citation


def test_the_type_threshold_and_basis_are_frozen_with_the_citation(w):
    community.set_rule(
        key="vote.declaration_amendment_percent",
        value="75",
        citation="Declaration § 13.1",
        actor=w["board"],
    )
    vote = _open(w, _vote(w, "declaration_amendment"))
    assert (vote.pass_percent, vote.threshold_basis) == (75, "all")
    assert "Declaration § 13.1" in vote.rules_citation
    assert "of all homes that can vote" in vote.rules_sentence
    # A later change of the rule does not move an open vote ...
    community.set_rule(
        key="vote.declaration_amendment_percent", value="90", citation="D", actor=w["board"]
    )
    vote.refresh_from_db()
    assert vote.pass_percent == 75
    # ... and the database refuses to change it.
    with pytest.raises(IntegrityError), transaction.atomic():
        Vote.objects.filter(pk=vote.pk).update(threshold_basis="cast")
    with pytest.raises(IntegrityError), transaction.atomic():
        Vote.objects.filter(pk=vote.pk).update(vote_type="general")


def test_all_homes_basis_counts_homes_that_did_not_vote(w):
    # 4 homes; 75% of all homes needs 3 yes. Two yes of two cast is 100% of
    # the ballots, but only 50% of the homes: not passed.
    vote = _open(w, _vote(w, "declaration_amendment"))
    assert vote.eligible_lots == 4
    for owner in w["owners"][:2]:
        _yes(vote, owner)
    out = services.results(vote)["outcome"]
    assert out["quorum_met"] and not out["meets_threshold"]
    _yes(vote, w["owners"][2])
    assert services.results(vote)["outcome"]["meets_threshold"]


def test_cast_basis_counts_only_ballots(w):
    vote = _open(w, _vote(w, "director_removal"))
    for owner in w["owners"][:2]:
        _yes(vote, owner)
    assert services.results(vote)["outcome"]["meets_threshold"]


def test_a_bylaws_amendment_is_the_bylaws_type(w):
    meeting = services.create_meeting(
        title="Annual meeting",
        kind="annual",
        location="Clubhouse",
        starts_at=timezone.now() + datetime.timedelta(days=20),
        actor=w["board"],
    )
    vote = _vote(w, "general", amends_bylaws=True, meeting=meeting)
    assert (vote.vote_type, vote.amends_bylaws) == ("bylaws_amendment", True)
    vote = _vote(w, "bylaws_amendment", meeting=meeting)
    assert vote.amends_bylaws
    with pytest.raises(services.GovernanceError):
        _vote(w, "termination", amends_bylaws=True, meeting=meeting)
    with pytest.raises(services.GovernanceError, match="scheduled owners' meeting"):
        _vote(w, "bylaws_amendment", meeting=None)


def test_an_unknown_type_is_refused(w):
    with pytest.raises(services.GovernanceError):
        _vote(w, "make_me_king")


def test_the_new_vote_form_offers_each_type_with_its_share(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("voting_manage") + "?type=votes&new=vote")
    body = page.content.decode()
    assert 'name="vote_type"' in body
    assert "Amend the Declaration (75% of all homes that can vote)" in body


def test_the_vote_page_names_the_type(client, w):
    vote = _open(w, _vote(w, "capital_improvement"))
    client.force_login(w["board"])
    body = client.get(reverse("vote_detail", args=[vote.pk])).content.decode()
    assert 'data-testid="vote-type"' in body
    assert "Capital improvement" in body


# --- 0.103 review BUG-005 (owner 2026-12-12, 0.104.0) -----------------------------------


@pytest.mark.parametrize(
    ("title", "named"),
    [
        ("Amend the Declaration, section 4.2", "declaration_amendment"),
        ("Bylaws amendment: board terms", "bylaws_amendment"),
        ("Remove director Pat Example", "director_removal"),
        ("Reject the 2027 budget", "budget_rejection"),
        ("Clubhouse roof: capital improvement", "capital_improvement"),
        # Release 0.158 review (#457 BUG-006): over the limit, however it is said.
        ("Pool capital improvement, which isn't under the limit", "capital_improvement"),
        ("Pool capital improvement no longer within our limit", "capital_improvement"),
        ("Pool capital improvement: cannot stay below the cap", "capital_improvement"),
        ("Terminate the planned community", "termination"),
    ],
)
def test_a_typed_matter_cannot_be_filed_as_general(w, title, named):
    import re

    with pytest.raises(services.GovernanceError, match=re.escape(vote_types.LABELS[named])):
        services.create_vote(
            title=title,
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type=vote_types.GENERAL,
            actor=w["board"],
        )
    assert not Vote.objects.exists()


def test_the_wording_in_the_description_counts_too(w):
    with pytest.raises(services.GovernanceError):
        services.create_vote(
            title="Proposal 3",
            description="To amend Article 6 of the Declaration.",
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type=vote_types.GENERAL,
            actor=w["board"],
        )


@pytest.mark.parametrize(
    "title",
    [
        "Special assessment vote under the Declaration § 8.6",
        "Amend the pool rules",
        "Adopt the 2027 budget",
        "Elect two board members",
        # 0.104.0 review BUG-002: ordinary wordings near the typed words.
        "Terminate the association's landscaping contract",
        "Approve the 2027 pool capital improvement (under the Declaration limit)",
        "Pool capital improvement within the annual limit",
        "Pool capital improvement not within the budget but under the Declaration limit",
        "Pool capital improvement, not budgeted but under the Declaration limit",
        "Pool capital improvement of approx. $4,000, under the $5,000 annual limit",
        "Should we reject the late bid and keep the budget as adopted?",
        "Remove the playground; directors recommend it",
        "Amend the parking rules adopted under the Declaration",
    ],
)
def test_ordinary_wording_stays_general(w, title):
    vote = services.create_vote(
        title=title,
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        vote_type=vote_types.GENERAL,
        actor=w["board"],
    )
    assert vote.vote_type == vote_types.GENERAL


def test_the_right_type_is_accepted_for_the_same_wording(w):
    vote = services.create_vote(
        title="Remove director Pat Example",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        vote_type="director_removal",
        meeting=_owners_meeting(w),
        actor=w["board"],
    )
    assert vote.vote_type == "director_removal"


def test_the_form_preselects_no_type_and_requires_one(client, w):
    client.force_login(w["board"])
    body = client.get(reverse("voting_manage") + "?type=votes&new=vote").content.decode()
    assert '<option value="" selected>Choose the type of vote</option>' in body
    response = client.post(
        reverse("votes"),
        {"title": "Paint the gate", "options": "Yes\nNo", **_window_post()},
    )
    assert response.status_code == 200 and "Choose the type of vote." in response.content.decode()
    assert not Vote.objects.exists()
    response = client.post(
        reverse("votes"),
        {"title": "Paint the gate", "options": "Yes\nNo", "vote_type": "general", **_window_post()},
    )
    assert response.status_code == 302
    assert Vote.objects.get().vote_type == "general"


def test_the_page_says_which_type_the_wording_needs(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("votes"),
        {
            "title": "Reject the 2027 budget",
            "options": "Yes\nNo",
            "vote_type": "general",
            **_window_post(),
        },
    )
    assert response.status_code == 200
    assert "Reject the adopted budget" in response.content.decode()
    assert not Vote.objects.exists()


# --- 0.104.0 review EXP-004 (owner 2026-12-13, 0.105.0) ---------------------------------


@pytest.mark.parametrize(
    ("title", "named", "filed"),
    [
        ("Remove director Pat Example", "director_removal", "budget_rejection"),
        ("Reject the 2027 budget", "budget_rejection", "director_removal"),
        ("Amend the Declaration, section 4.2", "declaration_amendment", "capital_improvement"),
        ("Clubhouse roof: capital improvement", "capital_improvement", "director_removal"),
        ("Terminate the planned community", "termination", "declaration_amendment"),
    ],
)
def test_a_typed_matter_cannot_be_filed_under_another_type(w, title, named, filed):
    """Whatever type it is filed under, a vote whose wording names a typed
    matter takes that matter's type, so its own share to pass applies."""
    import re

    with pytest.raises(services.GovernanceError, match=re.escape(vote_types.LABELS[named])):
        services.create_vote(
            title=title,
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type=filed,
            actor=w["board"],
        )
    assert not Vote.objects.exists()


def test_a_typed_matter_in_the_description_under_another_type_is_refused(w):
    with pytest.raises(services.GovernanceError, match="Remove a director"):
        services.create_vote(
            title="Proposal 4",
            description="To remove a director for cause.",
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type="budget_rejection",
            actor=w["board"],
        )
    assert not Vote.objects.exists()


@pytest.mark.parametrize("filed", ["director_removal", "declaration_amendment", "termination"])
def test_wording_naming_two_typed_matters_is_refused_under_every_type(w, filed):
    """0.105.0 review BUG-001: one extra phrase never unlocks a weaker share."""
    with pytest.raises(services.GovernanceError, match="separate vote for each"):
        services.create_vote(
            title="Amend the Declaration and terminate the planned community",
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type=filed,
            actor=w["board"],
        )
    assert not Vote.objects.exists()


@pytest.mark.parametrize("filed", ["budget_rejection", "director_removal"])
def test_a_phrase_in_the_description_never_unlocks_a_weaker_type(w, filed):
    with pytest.raises(services.GovernanceError, match="separate vote for each"):
        services.create_vote(
            title="Remove director Alex Sample",
            description="Note: this is not a vote to reject the 2027 budget.",
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type=filed,
            actor=w["board"],
        )
    assert not Vote.objects.exists()


def test_a_specific_type_with_ordinary_wording_is_kept(w):
    """Wording that names no typed matter may still be filed under a
    specific type (the board chose the stricter share on purpose)."""
    vote = services.create_vote(
        title="Proposal 5: the clubhouse",
        kind=VoteKind.FORMAL,
        options=["Yes", "No"],
        vote_type="capital_improvement",
        actor=w["board"],
    )
    assert vote.vote_type == "capital_improvement"


def test_the_page_names_the_type_when_another_type_was_chosen(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("votes"),
        {
            "title": "Remove director Pat Example",
            "options": "Yes\nNo",
            "vote_type": "budget_rejection",
            **_window_post(),
        },
    )
    assert response.status_code == 200
    assert "Remove a director" in response.content.decode()
    assert not Vote.objects.exists()


def test_a_capital_improvement_over_the_limit_is_named_whatever_follows():
    """CodeRabbit sweep (governance): only an under-the-limit qualifier keeps
    it general; a later "under section 7" does not."""
    from governance import vote_types

    for over in (
        "Capital improvement over the Declaration's limit under section 7",
        "Capital improvement not under the Declaration's spending limit",
    ):
        assert vote_types.named_type(over) == "capital_improvement", over
    for under in (
        "Capital improvement below the spending limit",
        "Pool fence: capital improvement under the Declaration's spending limit",
        "Capital improvement within the $5,000.00 limit",
        "Capital improvement of $4,500.00, under the spending limit",
        "Capital improvement under the $5,000 spending limit",
        "Path: a capital improvement under the Declaration\u2019s spending limit",
    ):
        assert vote_types.named_type(under) is None, under


@pytest.mark.parametrize(
    ("wording", "named"),
    [
        ("Capital improvement that cannot remain within the Declaration limit", True),
        ("Capital improvement that will not fit under the annual cap", True),
        ("Capital improvement that won't come in under the board's cap", True),
        ("Capital improvement over the Declaration limit, under the board cap", True),
        ("Capital improvement exceeding the spending limit but within the annual cap", True),
        ("Capital improvement done without ever exceeding the cost, under the board cap", False),
        ("Capital improvement (under the Declaration limit)", False),
        ("Capital improvement, not over the board cap, within the Declaration limit", False),
        ("Capital improvement that does not exceed the spending limit, under the cap", False),
        ("Capital improvement paid over 5 years, under the annual limit", False),
        ("Capital improvement under the board cap, not to exceed the annual limit", False),
        ("Capital improvement under the cap, can't be done without exceeding the limit", True),
        (
            "Capital improvement under the board cap that cannot be completed without going over "
            "the Declaration limit",
            True,
        ),
        (
            "Capital improvement under the cap, not urgent and done without exceeding the limit",
            False,
        ),
        ("Capital improvement under the board cap and no more than the annual limit", False),
        ("Capital improvement under the board cap without going over the annual limit", False),
    ],
)
def test_a_limit_a_project_passes_names_its_type(wording, named):
    """Catch-up #499: the plain wordings that let one through as a General vote."""
    from governance.vote_types import named_types

    assert named_types(wording) == (["capital_improvement"] if named else [])

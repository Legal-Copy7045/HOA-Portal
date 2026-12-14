"""Owner 2026-12-14 (0.108.0): one committee member's "send back for
changes" or "approve pending township permit" vote returns the request to
the owner at once ("Pending Homeowner Update"); a vote to deny goes to the
full committee (holds it in review) unless the board chose otherwise
(``arc.deny_and_return``). Votes show in words, never the stored value."""

import pytest
from django.urls import reverse

from arc import services
from arc.models import ArcRequest, ArcState, Decision, DecisionVote
from arc.tests.test_two_votes_send_back import _approve, _send_back, in_review, w  # noqa: F401
from community import services as community
from core.policy import SYSTEM
from core.workflow import strip

pytestmark = pytest.mark.django_db


def _one(w):  # noqa: F811
    community.set_rule(
        key="arc.return_votes_required", value="1", citation="Board resolution", actor=SYSTEM
    )


def _deny(req, who):
    return services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=who
    )


def test_one_send_back_vote_returns_it_to_the_owner(w):  # noqa: F811
    _one(w)
    req = in_review(w)
    _approve(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    assert not Decision.objects.filter(request=req).exists()
    labels = [i.label for i in strip(req, w["owner"]).items]
    assert "Pending Homeowner Update" in labels


def test_one_permit_vote_returns_it_for_the_permit(w):  # noqa: F811
    _one(w)
    req = in_review(w)
    _approve(req, w["r1"])
    services.decide(
        req, outcome=ArcState.APPROVED_PENDING_PERMIT, conditions="Building permit", actor=w["r2"]
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert services.permits_requested(req) == "Building permit"
    assert not Decision.objects.filter(request=req).exists()


def test_a_deny_vote_goes_to_the_full_committee_by_default(w):  # noqa: F811
    _one(w)
    req = in_review(w)
    _deny(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW  # waits for the members to agree
    _send_back(req, w["r1"])  # the first member changes their vote
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED


def test_the_board_may_let_a_return_vote_win_over_a_deny(w):  # noqa: F811
    _one(w)
    community.set_rule(
        key="arc.deny_and_return", value="return", citation="Board resolution", actor=SYSTEM
    )
    req = in_review(w)
    _deny(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED


def test_votes_cast_before_the_change_are_settled_by_the_daily_sweep(w):  # noqa: F811
    """A request stuck with one approval and one permit vote (as the owner
    saw on 2026-12-14) goes back to the owner on the next daily run."""
    community.set_rule(
        key="arc.return_votes_required", value="2", citation="Board resolution", actor=SYSTEM
    )
    req = in_review(w)
    _approve(req, w["r1"])
    services.decide(
        req, outcome=ArcState.APPROVED_PENDING_PERMIT, conditions="Building permit", actor=w["r2"]
    )
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    _one(w)
    assert services.settle_returns() == 1
    req = ArcRequest.objects.unscoped("t").get(pk=req.pk)
    assert req.state == ArcState.APPROVED_PENDING_PERMIT


def test_votes_read_in_words(client, w):  # noqa: F811
    community.set_rule(
        key="arc.return_votes_required", value="2", citation="Board resolution", actor=SYSTEM
    )
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.APPROVED_PENDING_PERMIT, conditions="Building permit", actor=w["r1"]
    )
    vote = DecisionVote.objects.get(request=req)
    assert vote.outcome_label == "Approve pending township permit"
    client.force_login(w["r2"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    tally = page.split('data-testid="vote-tally"', 1)[1].split("</ul>", 1)[0]
    assert "Approve pending township permit" in tally and "approved_pending_permit" not in tally


def test_the_rules_are_in_the_setup_wizard(client, w):  # noqa: F811
    client.force_login(w["b1"])
    page = client.get(reverse("setup_step", args=["arc"])).content.decode()
    assert "send an ARC request back to the owner" in page
    assert "one member votes to deny and another to send the request back" in page

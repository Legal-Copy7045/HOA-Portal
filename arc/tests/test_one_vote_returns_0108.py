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


# --- 0.108 release review --------------------------------------------------------------------


def _asked_for_permit(w):  # noqa: F811
    _one(w)
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.APPROVED_PENDING_PERMIT, conditions="Building permit", actor=w["r1"]
    )
    req.refresh_from_db()
    return req


def test_any_member_confirms_the_permit_even_the_one_who_asked(w):  # noqa: F811
    """Owner 2026-12-14 (card, after the 0.108 review's BUG-001): once the
    permit is in, any committee member checks and approves it, also the
    member whose vote asked for it."""
    from arc.tests.test_permit_required import _upload

    req = _asked_for_permit(w)
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["r1"])
    assert final.outcome == ArcState.APPROVED


def test_the_permit_vote_message_says_it_went_to_the_owner(client, w):  # noqa: F811
    """BUG-002: the voter is told it went back to the owner, not "1 of 2"."""
    _one(w)
    req = in_review(w)
    client.force_login(w["r1"])
    response = client.post(
        reverse("arc_decide", args=[req.pk, "decision"]),
        {"outcome": ArcState.APPROVED_PENDING_PERMIT, "permits_needed": "Building permit"},
        follow=True,
    )
    page = response.content.decode()
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert "Returned to the owner to upload the township permit" in page
    assert "Your vote is recorded" not in page


def test_the_permit_email_never_goes_to_a_former_owner(w):  # noqa: F811
    """EXP-002: after the sale the seller is not emailed about the permit."""
    from django.core import mail

    from arc import notify
    from community.models import Ownership
    from core.scoping import system_access

    req = _asked_for_permit(w)
    mail.outbox.clear()
    with system_access("t"):
        ownership = Ownership.objects.get(person__user=w["owner"], lot=w["lot"])
    community.end_ownership(ownership, actor=SYSTEM)
    assert notify.send_permit_requested_email(req.pk) == 0
    assert mail.outbox == []


def test_the_asker_is_offered_confirm_on_the_page(client, w):  # noqa: F811
    """The member who asked for the permit sees Confirm like anyone else."""
    from arc.tests.test_permit_required import _upload

    req = _asked_for_permit(w)
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    client.force_login(w["r1"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Permit confirmed: approve the project" in page


def test_the_owner_sees_submit_all_permits_in_the_permit_box_only(client, w):  # noqa: F811
    """0.108 screenshots: before an upload the owner's Submit all Permits
    waits, disabled with its reason, in the permit box; no recusal note, and
    the badge reads as the owner's step, not an approval."""
    from arc.tests.test_permit_required import _upload

    req = _asked_for_permit(w)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-submit-permits-waiting"' in page
    assert "Upload the township permit first." in page
    assert page.count("Submit all Permits</button>") == 1
    assert 'data-testid="own-home-note"' not in page
    assert "Pending Homeowner Update: township permit</span>" in page
    assert "Approved pending township permit" not in page
    _upload(req, w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="arc-submit-permits"' in page
    assert 'data-testid="arc-submit-permits-waiting"' not in page


def test_a_member_never_approves_the_permit_on_their_own_home(w):  # noqa: F811
    """Owner 2026-12-14: yes to the permit they asked for, never their own ARC
    request: a committee member who owns the home is recused from its permit
    check too."""
    from arc.tests.test_permit_required import _upload
    from community.models import Person, Role
    from community.tests.factories import make_member as _make

    reviewer_owner = _make(lots=[w["lot"]], roles=[Role.ARC_REVIEWER])
    req = _asked_for_permit(w)
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    assert Person.objects.unscoped("t").filter(user=reviewer_owner).exists()
    with pytest.raises(Exception, match=r"recused|own"):
        services.decide_permit(req, outcome=ArcState.APPROVED, actor=reviewer_owner)
    assert req.state == ArcState.PERMIT_REVIEW

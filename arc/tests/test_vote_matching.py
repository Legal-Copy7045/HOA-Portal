"""0.56.0 review fixes: votes match on the outcome AND the conditions
(BUG-001); the owner reads only the send-back comments that prevailed
(BUG-003); "changes requested" is open (BUG-004); a referred request asks the
board, not the reviewers, for a vote (BUG-005)."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from arc import services
from arc.models import ArcRequest, ArcState, Decision, DecisionVote
from arc.tests.test_two_votes_send_back import _send_back, in_review, w  # noqa: F401
from community import services as community
from core.my_items import items_for

pytestmark = pytest.mark.django_db

REVIEW = services.VoteStage.REVIEW


def _conditional(req, who, conditions, **kw):
    kw.setdefault("citation", "Decl §9.3")
    return services.decide(
        req, outcome=ArcState.APPROVED_WITH_CONDITIONS, conditions=conditions, actor=who, **kw
    )


# --- BUG-001: the same decision on the same terms -------------------------------------------


def test_different_conditions_wait_for_another_reviewer(w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    pending = _conditional(req, w["r2"], "Fence no taller than 6 ft")
    assert not pending and pending.conditions_differ and (pending.have, pending.need) == (1, 2)
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and not req.decisions.exists()
    decision = _conditional(req, w["r3"], "  fence NO taller   than 4 ft ")
    assert isinstance(decision, Decision)
    assert sorted(decision.agreed_by) == sorted([w["r1"].pk, w["r3"].pk])
    assert decision.conditions == "Fence no taller than 4 ft"  # the first vote's wording
    # Every vote stays as it was cast.
    assert DecisionVote.objects.filter(request=req).count() == 3


def test_the_decision_carries_every_matching_voters_reasons_once(w):  # noqa: F811
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=w["r1"]
    )
    decision = services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=w["r2"]
    )
    assert decision.reasons == "Too tall" and decision.citation == "Decl §9.3"


def test_both_reasons_and_both_citations_when_they_differ(w):  # noqa: F811
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=w["r1"]
    )
    decision = services.decide(
        req, outcome=ArcState.DENIED, reasons="Wrong color", citation="Rule 4.2", actor=w["r2"]
    )
    assert "Too tall" in decision.reasons and "Wrong color" in decision.reasons
    assert decision.citation == "Decl §9.3; Rule 4.2"


def test_the_reviewer_page_says_why_it_still_waits(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    _conditional(req, w["r2"], "Fence no taller than 6 ft")
    client.force_login(w["r3"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Same decision, different conditions" in page


# --- BUG-003: only the comments that sent it back --------------------------------------------


def test_the_owner_never_reads_a_comment_that_was_replaced(w):  # noqa: F811
    req = in_review(w)
    _send_back(req, w["r1"], comments="Withdrawn comment.")
    services.decide(req, outcome=ArcState.DENIED, reasons="No", citation="x", actor=w["r1"])
    _send_back(req, w["r2"], comments="Add the height.")
    _send_back(req, w["r3"], comments="Show the gate.")
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    comments = services.changes_requested_comments(req)
    assert "Add the height." in comments and "Show the gate." in comments
    assert "Withdrawn comment." not in comments


# --- BUG-004: changes requested is open -------------------------------------------------------


def test_changes_requested_is_in_the_open_list(client, w):  # noqa: F811
    req = in_review(w)
    _send_back(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    for who in (w["owner"], w["manager"]):
        client.force_login(who)
        page = client.get(reverse("arc_list") + "?show=open").content.decode()
        assert reverse("arc_detail", args=[req.pk]) in page
        page = client.get(reverse("arc_list") + "?show=closed").content.decode()
        assert reverse("arc_detail", args=[req.pk]) not in page


def test_conflicts_count_changes_requested_as_open():
    from core import conflicts

    (arc_row,) = [m for m in conflicts._open_matters() if m[0] == "architectural request"]
    assert "changes_requested" in arc_row[2]["state__in"]


# --- BUG-005: referred to the board meeting ---------------------------------------------------


def _vote_items(user, req):
    return [
        i
        for i in items_for(user)
        if f"#{req.pk} " in i.title and "vote is needed" in (i.detail or "")
    ]


def test_a_referred_request_asks_the_board_and_keeps_the_reviewers(w):  # noqa: F811
    from community.tests.factories import make_member

    neighbor_board = make_member(lots=[w["neighbor_lot"]], board=True)
    req = in_review(w)
    assert _vote_items(w["r1"], req)
    community.set_rule(key="arc.approvals_required", value="4", citation="Decl §9.3", actor=w["b1"])
    services.refer_if_short(req, REVIEW)
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    # Owner 2026-12-09 (0.88.0): the committee members keep their vote.
    assert _vote_items(w["r1"], req)
    for b in (w["b1"], w["b2"], w["b3"]):
        assert _vote_items(b, req)
    assert not _vote_items(neighbor_board, req)  # recused: their neighbor's request
    # Once a board member votes, their item goes; a recused one never gets one.
    services.decide(
        req,
        outcome=ArcState.APPROVED,
        citation="Decl §9.3",
        at_meeting="Minutes item 3",
        actor=w["b1"],
    )
    assert not _vote_items(w["b1"], req) and _vote_items(w["b2"], req)


# --- Nobody votes by accident, and matching conditions takes one press (issue 694) -----------


def _post(client, req, who, **data):
    client.force_login(who)
    return client.post(
        reverse("arc_decide", args=[req.pk, "decision"]), data, follow=True
    ).content.decode()


def test_the_vote_starts_on_nothing_and_an_empty_one_records_nothing(client, w):  # noqa: F811
    req = in_review(w)
    client.force_login(w["r1"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert '<option value="" selected>Choose…</option>' in page
    assert "Choose an outcome first. Nothing was recorded." in _post(client, req, w["r1"])
    assert not DecisionVote.objects.filter(request=req).exists()


def test_changing_a_vote_starts_on_the_vote_already_cast(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    client.force_login(w["r1"])
    form = client.get(reverse("arc_detail", args=[req.pk])).context["decision_form"]
    assert form.initial["outcome"] == ArcState.APPROVED_WITH_CONDITIONS
    assert form.initial["conditions"] == "Fence no taller than 4 ft"


def test_a_vote_changed_to_a_denial_never_starts_on_the_review_periods_section(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    assert DecisionVote.objects.get(request=req).citation
    client.force_login(w["r1"])
    page = client.get(reverse("arc_detail", args=[req.pk]))
    for name in ("decision_form", "appeal_form"):
        assert page.context[name].initial["citation"] == ""
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall.", citation="Decl. § 9.5", actor=w["r1"]
    )
    page = client.get(reverse("arc_detail", args=[req.pk]))
    assert page.context["decision_form"].initial["citation"] == "Decl. § 9.5"
    # Back to an approval: the denial's section doesn't go with it.
    _post(client, req, w["r1"], outcome=ArcState.APPROVED, citation="Decl. § 9.5")
    last = services.votes_now(req, REVIEW)[-1]
    assert last.outcome == ArcState.APPROVED and last.citation != "Decl. § 9.5"


def test_one_press_agrees_with_another_reviewers_conditions(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    client.force_login(w["r2"])
    assert (
        "Agree with these conditions"
        in client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    )
    vote = DecisionVote.objects.get(request=req)
    _post(client, req, w["r2"], agree_with=vote.pk)
    decision = req.decisions.get()
    assert decision.conditions == "Fence no taller than 4 ft"
    assert sorted(decision.agreed_by) == sorted([w["r1"].pk, w["r2"].pk])


def test_a_vote_changed_since_cannot_be_agreed_with(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    old = DecisionVote.objects.get(request=req)
    _conditional(req, w["r1"], "Fence no taller than 6 ft")
    assert "That vote has changed" in _post(client, req, w["r2"], agree_with=old.pk)
    assert not DecisionVote.objects.filter(request=req, voter=w["r2"]).exists()


def test_a_vote_from_before_the_request_came_back_cannot_be_agreed_with(w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    vote = DecisionVote.objects.get(request=req)
    # Sent back and handed in again after this reviewer's request was read.
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(review_round=req.review_round + 1)
    with pytest.raises(services.ArcError, match="That vote has changed"):
        services.agree_with_vote(req, vote.pk, actor=w["r2"])
    assert not DecisionVote.objects.filter(voter=w["r2"]).exists()


def test_only_a_reviewer_who_may_decide_can_agree(client, w):  # noqa: F811
    req = in_review(w)
    _conditional(req, w["r1"], "Fence no taller than 4 ft")
    vote = DecisionVote.objects.get(request=req)
    owner = w["owner"]
    with pytest.raises(PermissionDenied):
        services.agree_with_vote(req, vote.pk, actor=owner)
    with pytest.raises(services.ArcError):
        services.agree_with_vote(req, vote.pk, actor=w["r1"])  # one's own vote
    page = _post(client, req, owner, agree_with=vote.pk)
    assert "Fence no taller" not in page and not req.decisions.exists()


def test_different_outcomes_say_what_to_do(client, w):  # noqa: F811
    req = in_review(w)
    services.decide(req, outcome=ArcState.APPROVED, actor=w["r1"])
    services.decide(req, outcome=ArcState.DENIED, reasons="No", citation="x", actor=w["r2"])
    client.force_login(w["r1"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "You two chose different outcomes" in page
    client.force_login(w["owner"])
    assert (
        "chose different" not in client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    )

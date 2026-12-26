"""Owner 2026-12-01: an ARC request is decided by two matching votes of
committee members not recused; appeals by two board members who took no part;
too few eligible sends it to the next board meeting. "Send back for changes"
pauses the clock until the owner resubmits the same request."""

from datetime import timedelta

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from arc import services, signoffs
from arc.models import ArcRequest, ArcState, Decision, DecisionVote, SignoffRequest, SignoffState
from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from core.tests.pdftext import page_total, pdf_text
from core.workflow import WorkflowError
from documents.attachments import attach
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

REVIEW, APPEAL = services.VoteStage.REVIEW, services.VoteStage.APPEAL


@pytest.fixture
def w():
    lot, neighbor_lot = LotFactory(), LotFactory()
    board = make_member(board=True)
    for key, value, cite in (
        ("arc.review_days", "45", "Declaration §9.3"),
        ("arc.appeal_days", "30", "Declaration §9.5"),
        ("arc.deemed_approval", "true", "Declaration §9.4"),
        # These tests cover two matching send-back votes; one vote returning
        # it (the owner's default, 2026-12-14) is in test_one_vote_returns_0108.
        ("arc.return_votes_required", "2", "Board resolution 2026-12"),
    ):
        community.set_rule(key=key, value=value, citation=cite, actor=board)
    return {
        "lot": lot,
        "neighbor_lot": neighbor_lot,
        "owner": make_member(lots=[lot]),
        "r1": make_member(roles=[Role.ARC_REVIEWER]),
        "r2": make_member(roles=[Role.ARC_REVIEWER]),
        "r3": make_member(roles=[Role.ARC_REVIEWER]),
        "neighbor_reviewer": make_member(lots=[neighbor_lot], roles=[Role.ARC_REVIEWER]),
        "b1": board,
        "b2": make_member(board=True),
        "b3": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
    }


def in_review(w, lot=None, owner=None):
    req = services.create_request(
        lot=lot or w["lot"], title="Rear fence", description="4 ft black", actor=owner or w["owner"]
    )
    services.ARC.apply(req, "submit", actor=owner or w["owner"])
    services.set_affected_lots(req, [w["neighbor_lot"]], actor=w["manager"])
    return services.ARC.apply(req, "accept", actor=w["manager"])


def near_deadline(req, days_left=2):
    """Setup: the review started ten days ago and is due in ``days_left``
    days, so a request still short of reviewers is due for the board
    meeting (owner 2026-12-08, 0.88.0: never earlier)."""
    import datetime

    today = timezone.localdate()
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        complete_at=timezone.now() - timedelta(days=10),
        review_due_on=today + datetime.timedelta(days=days_left),
    )
    req.refresh_from_db()
    return req


def _approve(req, who, **kw):
    return services.decide(req, outcome=ArcState.APPROVED, citation="Decl §9.3", actor=who, **kw)


def _send_back(req, who, comments="Show the gate on the plan.", **kw):
    return services.decide(req, outcome=services.SEND_BACK, reasons=comments, actor=who, **kw)


# --- Two matching votes -----------------------------------------------------------------------


def test_two_approvals_decide_one_does_not(w):
    req = in_review(w)
    first = _approve(req, w["r1"])
    assert not first and (first.have, first.need) == (1, 2)
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and not req.decisions.exists()
    decision = _approve(req, w["r2"])
    assert isinstance(decision, Decision) and decision.outcome == ArcState.APPROVED
    assert sorted(decision.agreed_by) == sorted([w["r1"].pk, w["r2"].pk])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED
    # Owner 2026-12-12: the letter never names who decided, and fits one page.
    data = services.decision_letter(req, decision)
    text = pdf_text(data)
    assert "Decided by" not in text
    from community.models import Person
    from core.scoping import system_access

    with system_access("t"):
        names = list(
            Person.objects.filter(user_id__in=decision.agreed_by).values_list(
                "display_name", flat=True
            )
        )
    assert names and not any(name in text for name in names)
    assert page_total(data) == 1


def test_a_disagreement_waits_for_another_reviewer(w):
    req = in_review(w)
    _approve(req, w["r1"])
    pending = services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="x", actor=w["r2"]
    )
    assert not pending
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    decision = _approve(req, w["r3"])
    assert decision.outcome == ArcState.APPROVED
    assert w["r2"].pk not in decision.agreed_by


def test_the_same_reviewer_twice_is_one_vote(w):
    req = in_review(w)
    _approve(req, w["r1"])
    assert not _approve(req, w["r1"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW


def test_votes_are_append_only(w):
    req = in_review(w)
    _approve(req, w["r1"])
    vote = DecisionVote.objects.get(request=req)
    vote.outcome = ArcState.DENIED
    with pytest.raises(AppendOnlyError):
        vote.save()


def test_a_recused_reviewer_is_refused_and_not_counted(w):
    req = in_review(w)
    with pytest.raises(WorkflowError, match="recused"):
        _approve(req, w["neighbor_reviewer"])
    assert not DecisionVote.objects.filter(request=req).exists()
    assert w["neighbor_reviewer"].pk not in services.eligible_ids(req, REVIEW)
    _approve(req, w["r1"])
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW  # still waiting: the neighbor did not count


def test_the_manager_and_owner_never_vote(w):
    req = in_review(w)
    for who in (w["manager"], w["owner"]):
        with pytest.raises(PermissionDenied):
            _approve(req, who)


def test_a_board_member_reviewers_own_request_needs_two_others(w):
    own_lot = LotFactory()
    member = make_member(lots=[own_lot], board=True, roles=[Role.ARC_REVIEWER])
    req = in_review(w, lot=own_lot, owner=member)
    with pytest.raises(WorkflowError, match="recused"):
        _approve(req, member)
    assert member.pk not in services.eligible_ids(req, REVIEW)
    _approve(req, w["r1"])
    decision = _approve(req, w["r2"])
    assert member.pk not in decision.agreed_by and len(decision.agreed_by) == 2


# --- Appeals ----------------------------------------------------------------------------------


def _denied(w, voters):
    req = in_review(w)
    for who in voters:
        services.decide(req, outcome=ArcState.DENIED, reasons="Too tall", citation="x", actor=who)
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    return services.ARC.apply(req, "appeal", actor=w["owner"], note="Lowered it")


def test_an_appeal_is_decided_by_two_board_members_who_took_no_part(w):
    # A board member also on the committee voted on the original decision.
    both = make_member(board=True, roles=[Role.ARC_REVIEWER])
    req = _denied(w, [both, w["r1"]])
    assert services.eligible_ids(req, APPEAL) == {w["b1"].pk, w["b2"].pk, w["b3"].pk}
    with pytest.raises(services.ArcError, match="took part"):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="ok", actor=both)
    first = services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="ok", actor=w["b2"])
    assert not first
    decision = services.decide_appeal(
        req, outcome=ArcState.APPROVED, reasons="Lower now", actor=w["b3"]
    )
    assert decision.is_appeal and sorted(decision.agreed_by) == sorted([w["b2"].pk, w["b3"].pk])


def test_the_applicant_never_decides_their_own_appeal(w):
    own_lot = LotFactory()
    applicant = make_member(lots=[own_lot], board=True)
    req = in_review(w, lot=own_lot, owner=applicant)
    for who in (w["r1"], w["r2"]):
        services.decide(req, outcome=ArcState.DENIED, reasons="No", citation="x", actor=who)
    req.refresh_from_db()
    req = services.ARC.apply(req, "appeal", actor=applicant, note="Please")
    assert applicant.pk not in services.eligible_ids(req, APPEAL)
    with pytest.raises(WorkflowError, match="recused"):
        services.decide_appeal(req, outcome=ArcState.APPROVED, reasons="mine", actor=applicant)


# --- Too few eligible: the next board meeting -------------------------------------------------


def test_too_few_eligible_goes_on_the_board_agenda(w):
    from governance.models_agenda import AgendaItem

    # Four must agree, but only three committee members are not recused.
    community.set_rule(key="arc.approvals_required", value="4", citation="Decl §9.3", actor=w["b1"])
    req = in_review(w)
    assert services.refer_short_requests() == 0  # the board is asked for a reviewer first
    near_deadline(req)
    assert services.refer_short_requests() == 1
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    with system_access("t"):
        assert AgendaItem.objects.filter(title__contains=f"#{req.pk}").count() == 1
    assert services.refer_short_requests() == 0  # once
    assert AuditEvent.objects.filter(action="arc.referred_to_meeting").count() == 1
    # The board members not recused vote at the meeting, with the minutes;
    # the committee members not recused keep their vote, without (owner
    # 2026-12-09, 0.88.0).
    assert w["neighbor_reviewer"].pk not in services.eligible_ids(req, REVIEW)
    with pytest.raises(services.ArcError, match="minutes"):
        _approve(req, w["b1"])
    assert not DecisionVote.objects.filter(request=req).exists()
    # Six may vote now (three committee members, three board members): the rule's four.
    assert services.required_votes(req, REVIEW) == 4
    assert not services.needs_meeting_reference(req, REVIEW, w["r1"])
    assert services.needs_meeting_reference(req, REVIEW, w["b1"])
    assert not _approve(req, w["r1"], at_meeting="ignored for a committee member")
    _approve(req, w["b1"], at_meeting="Minutes 2026-12-10 item 3")
    _approve(req, w["b2"], at_meeting="Minutes 2026-12-10 item 3")
    decision = _approve(req, w["b3"], at_meeting="Minutes 2026-12-10 item 3")
    assert decision and decision.at_board_meeting == "Minutes 2026-12-10 item 3"
    r1_vote = DecisionVote.objects.get(request=req, voter=w["r1"])
    assert r1_vote.at_board_meeting == ""  # a committee vote, not one at the meeting


def test_a_recused_board_member_never_votes_at_the_meeting(w):
    neighbor_board = make_member(lots=[w["neighbor_lot"]], board=True)
    community.set_rule(key="arc.approvals_required", value="4", citation="Decl §9.3", actor=w["b1"])
    req = in_review(w)
    services.refer_if_short(req, REVIEW)
    req.refresh_from_db()
    with pytest.raises(WorkflowError, match="recused"):
        _approve(req, neighbor_board, at_meeting="Minutes")


# --- Send back for changes ---------------------------------------------------------------------


def test_send_back_needs_comments_and_emails_the_owner(w, django_capture_on_commit_callbacks):
    req = in_review(w)
    with pytest.raises(services.ArcError):
        services.decide(req, outcome=services.SEND_BACK, reasons="", actor=w["r1"])
    _send_back(req, w["r1"])
    with django_capture_on_commit_callbacks(execute=True):
        result = _send_back(req, w["r2"], comments="Add the height.")
    assert not result  # not a decision: no letter
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED and not req.decisions.exists()
    assert "Show the gate" in services.changes_requested_comments(req)
    (message,) = [m for m in mail.outbox if "Changes requested" in m.subject]
    assert "Show the gate" not in message.body  # the comments are read signed in


def test_send_back_is_not_appealable(w):
    req = in_review(w)
    _send_back(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "appeal", actor=w["owner"], note="no")


def _sent_back(w, *, days_left=10, **kw):
    req = in_review(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        review_due_on=timezone.localdate() + timedelta(days=days_left)
    )
    req.refresh_from_db()
    _send_back(req, w["r1"], **kw)
    _send_back(req, w["r2"])
    req.refresh_from_db()
    return req


def test_resubmit_restarts_the_clock_by_default(w):
    req = _sent_back(w)
    assert req.paused_days_left == 10
    # The owner revises the same request; every version is kept.
    services.edit_request(req, actor=w["owner"], title="Rear fence, lower", description="3 ft")
    req = services.resubmit(req, actor=w["owner"])
    assert req.state == ArcState.IN_REVIEW and req.review_round == 2
    assert req.review_due_on == timezone.localdate() + timedelta(days=45)
    assert req.revisions.exists()
    # A new round: earlier votes don't count.
    assert services.votes_now(req, REVIEW) == []
    assert not _approve(req, w["r1"])


def test_resubmit_continues_the_clock_when_the_rule_says_so(w):
    community.set_rule(
        key="arc.clock_on_resubmission", value="continue", citation="Decl §9.3", actor=w["b1"]
    )
    req = _sent_back(w, days_left=12)
    req = services.resubmit(req, actor=w["owner"])
    assert req.review_due_on == timezone.localdate() + timedelta(days=12)


def test_only_the_owner_resubmits(w):
    req = _sent_back(w)
    for who in (w["r1"], w["manager"], w["b1"]):
        with pytest.raises((WorkflowError, PermissionDenied)):
            services.resubmit(req, actor=who)


def test_not_resubmitted_in_90_days_is_withdrawn(w):
    req = _sent_back(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        changes_requested_at=timezone.now() - timedelta(days=89)
    )
    assert services.lapse_unresubmitted() == 0
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        # 92: a clock change can put 91 times 24 hours on the last day, which is the owner's.
        changes_requested_at=timezone.now() - timedelta(days=92)
    )
    assert services.lapse_unresubmitted() == 1
    req.refresh_from_db()
    assert req.state == ArcState.WITHDRAWN and not req.decisions.exists()


def test_deemed_approval_respects_the_pause(w):
    req = _sent_back(w, days_left=1)
    today = timezone.localdate()
    assert services.apply_deemed_approvals(today + timedelta(days=60)) == 0
    req.refresh_from_db()
    assert req.state == ArcState.CHANGES_REQUESTED
    req = services.resubmit(req, actor=w["owner"])
    assert services.apply_deemed_approvals(today + timedelta(days=44)) == 0
    assert services.apply_deemed_approvals(today + timedelta(days=46)) == 1


# --- Neighbors asked again only when ticked ----------------------------------------------------


@pytest.fixture
def nw(w):
    left, right = LotFactory(), LotFactory()
    make_member(lots=[left])
    make_member(lots=[right])
    signoffs.set_neighbors(w["lot"], left=left, right=right, actor=w["b1"])
    req = services.create_request(lot=w["lot"], title="Shed", description="8x10", actor=w["owner"])
    attach(req, pdf("plans.pdf"), actor=w["owner"])
    services.ARC.apply(req, "request_acknowledgements", actor=w["owner"])
    _answer_all(req, w)
    req.refresh_from_db()
    assert req.state == ArcState.SUBMITTED
    return services.ARC.apply(req, "accept", actor=w["manager"])


def _answer_all(req, w):
    with system_access("t"):
        pending = list(SignoffRequest.objects.filter(arc_request=req, state=SignoffState.PENDING))
    for s in pending:
        signoffs.respond(
            s,
            position=SignoffState.ACKNOWLEDGED,
            signer_name="Neighbor (test)",
            channel="paper",
            actor=w["manager"],
        )


def _waiting(req):
    with system_access("t"):
        return SignoffRequest.objects.filter(arc_request=req, state=SignoffState.PENDING).count()


def test_neighbors_asked_again_only_when_ticked(w, nw):
    req = nw
    _send_back(req, w["r1"])
    _send_back(req, w["r2"])
    req.refresh_from_db()
    req = services.resubmit(req, actor=w["owner"])
    assert req.state == ArcState.IN_REVIEW and _waiting(req) == 0


def test_neighbors_acknowledge_again_when_ticked(w, nw):
    req = nw
    _send_back(req, w["r1"], affects_neighbors=True)
    _send_back(req, w["r2"])
    req.refresh_from_db()
    assert req.neighbors_again
    req = services.resubmit(req, actor=w["owner"])
    assert req.state == ArcState.NEIGHBORS and _waiting(req) == 2
    _answer_all(req, w)
    req.refresh_from_db()
    assert req.state == ArcState.SUBMITTED


# --- Pages and audit ---------------------------------------------------------------------------


def test_owner_sees_the_comments_and_resubmits_but_not_the_votes(client, w):
    req = _sent_back(w)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Changes requested" in page and "Show the gate" in page
    assert "Send it again" in page
    assert 'data-testid="vote-tally"' not in page
    assert w["r1"].email not in page
    from core.my_items import items_for

    assert any("Revise and send again" in i.title for i in items_for(w["owner"]))
    r = client.post(reverse("arc_action", args=[req.pk, "resubmit"]))
    assert r.status_code == 302
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW


def test_reviewer_page_shows_the_vote_count(client, w):
    req = in_review(w)
    _approve(req, w["r1"])
    client.force_login(w["r2"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="vote-tally"' in page and "Vote on the decision" in page
    r = client.post(
        reverse("arc_decide", args=[req.pk, "decision"]),
        {"outcome": ArcState.APPROVED, "citation": "Decl §9.3"},
    )
    assert r.status_code == 302
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


def test_a_recused_reviewer_has_no_vote_form(client, w):
    req = in_review(w)
    client.force_login(w["neighbor_reviewer"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Vote on the decision" not in page


def test_votes_and_referrals_are_audited(w):
    req = in_review(w)
    _approve(req, w["r1"])
    _approve(req, w["r2"])
    events = AuditEvent.objects.filter(action="arc.decision_vote")
    assert events.count() == 2
    assert {e.metadata["outcome"] for e in events} == {ArcState.APPROVED}
    assert all(e.metadata["round"] == 1 for e in events)

"""Catch-up part 43, ARC denials, votes that agree, and appeals (#684)."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import notify, services, signoffs, tasks
from arc.models import ArcRequest, ArcState, DecisionVote, SignoffRequest
from arc.tests import test_two_votes_send_back as base
from community import services as community
from community.models import BoardSeat, GoverningRule, Role, RoleAssignment
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db
w = base.w
REVIEW, APPEAL = base.REVIEW, base.APPEAL


def _set(w, key, value, citation="Board resolution"):
    community.set_rule(key=key, value=value, citation=citation, actor=w["b1"], _agreed=True)


def _drop_role(user):
    with system_access("t"):
        for r in RoleAssignment.objects.filter(person__user=user, role=Role.ARC_REVIEWER):
            community.end_role(r, actor=SYSTEM)


def _person(user):
    from community.models import Person

    with system_access("t"):
        return Person.objects.get(user=user)


def _deny(req, who, **kw):
    kw.setdefault("citation", "Declaration §6.1")
    return services.decide(req, outcome=ArcState.DENIED, reasons="Too tall", actor=who, **kw)


def _overdue(req):
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        review_due_on=timezone.localdate() - datetime.timedelta(days=1)
    )
    req.refresh_from_db()
    return req


def _run_daily():
    tasks.arc_deemed_approvals(timestamp=0)


def test_a_denial_that_is_enough_after_the_rule_changes_is_not_deemed_approved(w):
    req = base.in_review(w)
    assert not _deny(req, w["r1"])
    _set(w, "arc.approvals_required", "1")
    req.refresh_from_db()
    assert services.required_votes(req, REVIEW) == 1
    _run_daily()
    _overdue(req)
    _run_daily()
    req.refresh_from_db()
    assert req.state == ArcState.DENIED


def test_a_missing_permit_stops_neither_the_daily_job_nor_other_requests(w, monkeypatch):
    """The board asks for a permit after the votes: that request waits for it (SIR-502)."""
    waits, denied = base.in_review(w), base.in_review(w)
    services.decide(waits, outcome=ArcState.APPROVED, actor=w["r1"])
    _deny(denied, w["r1"])
    _set(w, "arc.approvals_required", "1")
    real = services._require_permit_on_file

    def missing(req, outcome, **kw):
        if req.pk == waits.pk and outcome == ArcState.APPROVED:
            raise services.ArcError("Upload the township permit first.")
        return real(req, outcome, **kw)

    monkeypatch.setattr(services, "_require_permit_on_file", missing)
    assert services.settle_decisions() == 1
    waits.refresh_from_db()
    denied.refresh_from_db()
    assert waits.state == ArcState.IN_REVIEW and denied.state == ArcState.DENIED


def _no_review_citation():
    with system_access("t"):
        GoverningRule.objects.filter(key="arc.review_days").update(citation="")


def test_the_board_meeting_can_record_its_denial_without_a_review_rule_citation(w):
    _no_review_citation()
    for who in ("r2", "r3", "neighbor_reviewer"):
        _drop_role(w[who])
    req = base.near_deadline(base.in_review(w))
    services.refer_short_requests()
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    services.record_board_meeting_votes(
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        at_meeting="Minutes item 4",
        voter_ids=[w["b1"].pk, w["b2"].pk, w["b3"].pk],
        actor=w["b1"],
    )
    req.refresh_from_db()
    assert req.state == ArcState.DENIED


def test_a_denial_never_cites_the_review_clock_as_its_ground(w):
    """The form says "Governing section (needed to deny)": left empty it must be asked for."""
    req = base.in_review(w)
    with pytest.raises(services.ArcError, match="Cite the governing section"):
        _deny(req, w["r1"], citation="")
    with system_access("t"):
        assert not DecisionVote.objects.filter(request=req).exists()
    _deny(req, w["r1"])
    text = pdf_text(services.decision_letter(req, _deny(req, w["r2"])))
    assert "Declaration §6.1" in text and "Declaration §9.3" not in text


def test_changes_requested_email_never_goes_to_the_seller_after_the_sale(w):
    req = base.in_review(w)
    for who in (w["r1"], w["r2"]):
        base._send_back(req, who)
    buyer = make_member()
    community.transfer_lot(w["lot"], new_owners=[_person(buyer)], actor=SYSTEM)
    mail.outbox.clear()
    notify.send_changes_requested_email(req.pk)
    assert w["owner"].email not in [a for m in mail.outbox for a in m.to]


def test_the_letter_never_prints_an_answer_to_an_earlier_version(w):
    side = LotFactory()
    neighbor = make_member(lots=[side])
    signoffs.set_neighbors(w["lot"], left=side, right=None, actor=w["b1"])
    req = services.create_request(lot=w["lot"], title="Fence", description="4 ft", actor=w["owner"])
    services.ARC.apply(req, "request_acknowledgements", actor=w["owner"])
    with system_access("t"):
        s = SignoffRequest.objects.get(arc_request=req)
    signoffs.respond(
        s, position="approved", signer_name="Nora Neighbor", channel="portal", actor=neighbor
    )
    req.refresh_from_db()
    assert req.state == ArcState.SUBMITTED, req.state
    services.ARC.apply(req, "accept", actor=w["manager"])
    for who in (w["r1"], w["r2"]):
        base._send_back(req, who, affects_neighbors=True)
    req.refresh_from_db()
    services.edit_request(req, actor=w["owner"], description="8 ft solid wall")
    req.refresh_from_db()
    services.resubmit(req, actor=w["owner"])
    req.refresh_from_db()
    assert req.state == ArcState.NEIGHBORS
    signoffs.run_deadlines(today=timezone.localdate() + datetime.timedelta(days=30))
    req.refresh_from_db()
    s.refresh_from_db()
    assert (req.state, s.state) == (ArcState.SUBMITTED, "no_response")
    services.ARC.apply(req, "accept", actor=w["manager"])
    base._approve(req, w["r1"])
    d = base._approve(req, w["r2"])
    text = pdf_text(services.decision_letter(req, d))
    req.refresh_from_db()
    assert req.description == "8 ft solid wall"
    assert "no objection: Nora" not in " ".join(text.split()), text


def test_no_decision_due_day_while_the_clock_is_paused(w, client):
    req = base.in_review(w)
    for who in (w["r1"], w["r2"]):
        base._send_back(req, who)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Changes requested" in page and "Decision due" not in page


def test_a_request_is_not_closed_before_the_last_day_it_states_ends(w):
    _set(w, "arc.resubmit_days", "90")
    at = datetime.datetime(2027, 3, 1, 9, 8, tzinfo=datetime.UTC)  # 4:08 AM Eastern
    with time_machine.travel(at, tick=False):
        req = base.in_review(w)
        for who in (w["r1"], w["r2"]):
            base._send_back(req, who)
        req.refresh_from_db()
        last = services.resubmit_by(req)
    assert last == datetime.date(2027, 5, 30)
    # 4:07 AM Eastern on the last day (daylight time: 08:07 UTC)
    with time_machine.travel(datetime.datetime(2027, 5, 30, 9, 9, tzinfo=datetime.UTC), tick=False):
        services.lapse_unresubmitted()
        req.refresh_from_db()
        assert timezone.localdate() == last
        assert req.state == ArcState.CHANGES_REQUESTED


def test_an_early_morning_send_back_and_the_real_job_time(w):
    """Sent back 12:30 AM; the job runs 4:07 AM on the stated last day."""
    _set(w, "arc.resubmit_days", "90")
    with time_machine.travel(datetime.datetime(2027, 6, 1, 4, 30, tzinfo=datetime.UTC), tick=False):
        req = base.in_review(w)
        for who in (w["r1"], w["r2"]):
            base._send_back(req, who)
        req.refresh_from_db()
        last = services.resubmit_by(req)
    with time_machine.travel(datetime.datetime(2027, 8, 30, 8, 7, tzinfo=datetime.UTC), tick=False):
        assert timezone.localdate() == last
        services.lapse_unresubmitted()
        req.refresh_from_db()
        assert req.state == ArcState.CHANGES_REQUESTED


def test_an_appeal_with_enough_votes_after_the_rule_changes_is_decided(w):
    req = base._denied(w, [w["r1"], w["r2"]])
    kw = {"reasons": "r", "citation": "x", "outcome": ArcState.DENIED}
    services.decide_appeal(req, actor=w["b2"], **kw)
    _set(w, "arc.appeal_approvals_required", "1")
    _run_daily()
    req.refresh_from_db()
    assert req.state == ArcState.APPEAL_DECIDED


# --- CHECKED (should pass) ---------------------------------------------------------------------


def test_a_reviewer_who_lost_the_role_after_voting_is_not_counted(w):
    req = base.in_review(w)
    base._approve(req, w["r1"])
    _drop_role(w["r1"])
    assert not base._approve(req, w["r2"])
    d = base._approve(req, w["r3"])
    assert sorted(d.agreed_by) == sorted([w["r2"].pk, w["r3"].pk])


def test_a_reviewer_recused_after_voting_is_not_counted(w):
    req = base.in_review(w)
    base._approve(req, w["r1"])
    community.record_ownership(
        person=_person(w["r1"]),
        lot=w["neighbor_lot"],
        start_date=timezone.localdate(),
        actor=SYSTEM,
    )
    assert services.is_recused(w["r1"], req)
    assert not base._approve(req, w["r2"])
    assert w["r1"].pk not in base._approve(req, w["r3"]).agreed_by


def test_not_deemed_on_the_due_day_itself(w):
    req = base.in_review(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(review_due_on=timezone.localdate())
    _run_daily()
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW


def test_staff_cannot_end_an_open_appeal_period_by_marking_it_complete(w):
    req = base.in_review(w)
    d = None
    for who in (w["r1"], w["r2"]):
        d = services.decide(
            req,
            outcome=ArcState.APPROVED_WITH_CONDITIONS,
            conditions="Black only",
            actor=who,
        )
    req.refresh_from_db()
    letter = " ".join(pdf_text(services.decision_letter(req, d)).split())
    due = req.appeal_due_on
    assert f"{due:%B} {due.day}, {due.year}" in letter
    with pytest.raises(WorkflowError, match="can appeal the conditions until"):
        services.ARC.apply(req, "complete", actor=w["manager"])
    assert services.ARC.apply(req, "appeal", actor=w["owner"], note="Why black?").state == APPEAL


def _referred_then_appealed(w):
    from governance.models import AgendaItem

    req = base.in_review(w)
    for who in ("r2", "r3", "neighbor_reviewer"):
        _drop_role(w[who])
    base.near_deadline(req)
    services.refer_short_requests()
    req.refresh_from_db()
    assert req.referred_stage == REVIEW
    kw = {"outcome": ArcState.DENIED, "reasons": "Tall", "citation": "Declaration §6.1"}
    services.decide(req, actor=w["r1"], **kw)
    services.decide(req, actor=w["b1"], at_meeting="Minutes 4", **kw)
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    open_after = (
        AgendaItem.objects.unscoped("t")
        .filter(source_key="arc_referral", source_id=req.pk)
        .values_list("title", "state")
    )
    return req, list(open_after)


def test_a_referral_decided_on_the_request_page_and_its_appeal_get_their_own_item(w):
    """Two eligible board members are left for the appeal, so no second
    referral: the review's item must not still ask the board to decide it."""
    from governance.models import AgendaItem

    req, _items = _referred_then_appealed(w)
    with system_access("t"):
        seat = BoardSeat.objects.get(person__user=w["b2"])
    community.end_board_seat(seat, reason="resigned", actor=SYSTEM)
    services.ARC.apply(req, "appeal", actor=w["owner"], note="x")
    req.refresh_from_db()
    assert req.referred_stage == APPEAL
    titles = list(
        AgendaItem.objects.unscoped("t")
        .filter(source_key="arc_referral", source_id=req.pk)
        .exclude(state__in=["withdrawn", "recorded", "noted"])
        .values_list("title", flat=True)
    )
    assert any(t.startswith("ARC appeal") for t in titles)


def test_an_item_the_board_voted_on_but_never_applied_is_not_reused_for_the_appeal(w):
    from governance import agenda
    from governance.models import AgendaItem
    from governance.models_agenda import AgendaState

    item = agenda.add_item(
        title="ARC request #1: Fence", kind="other", source=("arc_referral", 1), actor=SYSTEM
    )
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(state=AgendaState.ADOPTED)
    agenda.close_source_items("arc_referral", 1, "Decided on the request's page")
    again = agenda.add_item(
        title="ARC appeal #1: Fence", kind="other", source=("arc_referral", 1), actor=SYSTEM
    )
    assert again.pk != item.pk and again.title.startswith("ARC appeal")


def test_one_that_cannot_be_settled_stops_no_other_and_is_not_deemed_approved(w, monkeypatch):
    """0.196.0 review EXP-005: the votes deny both; settling the first raises."""
    first, second = base.in_review(w), base.in_review(w)
    for req in (first, second):
        _deny(req, w["r1"])
        _overdue(req)
    _set(w, "arc.approvals_required", "1")
    real = services._apply_agreed

    def failing(req, *a, **kw):
        if req.pk == first.pk:
            raise RuntimeError("made up")
        return real(req, *a, **kw)

    monkeypatch.setattr(services, "_apply_agreed", failing)
    with pytest.raises(RuntimeError):
        services.settle_decisions()
    services.apply_deemed_approvals()
    first.refresh_from_db()
    second.refresh_from_db()
    assert (first.state, second.state) == (ArcState.IN_REVIEW, ArcState.DENIED)


def test_votes_that_reach_both_answers_do_not_stop_the_clock(w):
    """Both answers reach the lowered number, so the votes decide nothing and the review
    period does."""
    req = base.in_review(w)
    _deny(req, w["r1"])
    services.decide(req, outcome=ArcState.APPROVED, reasons="Fits", actor=w["r2"])
    _set(w, "arc.approvals_required", "1")
    _overdue(req)
    services.settle_decisions()
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW
    services.apply_deemed_approvals()
    req.refresh_from_db()
    assert req.state != ArcState.IN_REVIEW


def test_an_owner_is_asked_for_the_permit_when_the_daily_job_settles_the_votes(w, monkeypatch):
    req = base.in_review(w)
    told = []
    monkeypatch.setattr(notify, "notify_permit_requested", lambda r: told.append(r.pk))
    _set(w, "arc.return_votes_required", "3")
    services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="Upload the township permit.",
        actor=w["r1"],
    )
    req.refresh_from_db()
    assert req.state == ArcState.IN_REVIEW and not told
    _set(w, "arc.approvals_required", "1")
    assert services.settle_decisions() == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT and told == [req.pk]

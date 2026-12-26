"""D-ARC-APPEAL (owner 2026-12-12): "Appeal to the board" only for a decision
that imposes something on the owner (a denial, or an approval with
conditions), never for a plain approval; and the owner's acknowledgment of an
approval sits at the top of the request page, between the summary (the stages)
and the decision and next steps."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from arc import notify, services
from arc.models import ArcRequest, ArcState
from arc.tests import test_approval_acknowledgement as ack
from arc.tests import test_arc
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db

w = test_arc.w
submitted = test_arc.submitted


def _decide(w, outcome, conditions="", reasons=""):
    req = submitted(w)
    decision = services.decide(
        req,
        outcome=outcome,
        conditions=conditions,
        reasons=reasons,
        citation="Declaration § 9.3" if outcome == ArcState.DENIED else "",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    return req, decision


def _page(client, user, req) -> str:
    client.force_login(user)
    response = client.get(reverse("arc_detail", args=[req.pk]))
    assert response.status_code == 200
    return response.content.decode()


# --- Who may appeal ------------------------------------------------------------------------


def test_a_plain_approval_cannot_be_appealed(w):
    req, decision = _decide(w, ArcState.APPROVED)
    assert req.appeal_due_on is None and req.appeal_by is None
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "appeal", actor=w["owner"], note="Why not")
    assert "appeal" not in pdf_text(services.decision_letter(req, decision)).lower()


@pytest.mark.parametrize(
    "outcome,conditions,reasons",
    [
        (ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only", ""),
        (ArcState.DENIED, "", "Too tall"),
    ],
)
def test_a_denial_or_conditions_may_be_appealed(w, outcome, conditions, reasons):
    req, decision = _decide(w, outcome, conditions, reasons)
    assert req.appeal_due_on == timezone.localdate() + datetime.timedelta(days=30)
    assert req.appeal_by == req.appeal_due_on
    # D-APPEAL-CLEAR: a denial has the box, conditions a sentence.
    words = "If you disagree: appeal by" if outcome == ArcState.DENIED else "appeal this decision"
    assert words in " ".join(pdf_text(services.decision_letter(req, decision)).split())
    req = services.ARC.apply(req, "appeal", actor=w["owner"], note="Please reconsider")
    assert req.state == ArcState.APPEAL


def test_a_deemed_approval_cannot_be_appealed(w):
    req = submitted(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        review_due_on=timezone.localdate() - datetime.timedelta(days=1)
    )
    assert services.apply_deemed_approvals() == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED and req.appeal_due_on is None
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "appeal", actor=w["owner"], note="no")


def test_an_approval_decided_before_the_change_hides_its_old_appeal_date(client, w):
    """A plain approval from before D-ARC-APPEAL kept an appeal date: it is
    neither shown nor usable."""
    req, _ = _decide(w, ArcState.APPROVED)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        appeal_due_on=timezone.localdate() + datetime.timedelta(days=20)
    )
    req.refresh_from_db()
    assert req.appeal_by is None
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "appeal", actor=w["owner"], note="no")
    page = _page(client, w["owner"], req)
    assert "Appeal by" not in page and "Appeal to the board" not in page


def test_the_generic_step_address_refuses_an_appeal_of_a_plain_approval(client, w):
    req, _ = _decide(w, ArcState.APPROVED)
    client.force_login(w["owner"])
    client.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": "no"})
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED


def test_the_decision_email_mentions_an_appeal_only_when_one_is_possible(w):
    req, decision = _decide(w, ArcState.APPROVED)
    with system_access("t"):
        _, body = notify.decision_email(decision, req)
    assert "appeal" not in body.lower()
    req2, decision2 = _decide(w, ArcState.APPROVED_WITH_CONDITIONS, "Black only")
    with system_access("t"):
        _, body2 = notify.decision_email(decision2, req2)
    assert "the conditions and how to appeal" in body2


# --- The owner's page ------------------------------------------------------------------------


def test_the_owner_sees_no_appeal_step_on_a_plain_approval(client, w):
    ack._consent(w["owner"])
    req, _ = _decide(w, ArcState.APPROVED)
    page = _page(client, w["owner"], req)
    assert 'data-testid="approval-ack-form"' in page
    assert "Appeal to the board" not in page
    assert 'data-testid="wf-step-appeal"' not in page
    assert "Appeal by" not in page


def test_the_acknowledgment_comes_before_the_appeal_step(client, w):
    """Owner 2026-12-12: front and centre, between the summary (the
    description) and the decisions; Appeal to the board comes after it, on a
    phone too (the page's own order)."""
    ack._consent(w["owner"])
    req, _ = _decide(w, ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only")
    page = _page(client, w["owner"], req)
    stages = page.index('data-testid="stages"')
    main = page.index('data-testid="item-main"')
    summary = page.index('class="card prose"')
    acknowledge = page.index('data-testid="approval-ack-form"')
    appeal = page.index('data-testid="wf-step-appeal"')
    decisions = page.index("<h2>Decisions</h2>")
    assert stages < main < summary < acknowledge < appeal < decisions
    assert page.count('data-testid="wf-step-appeal"') == 1
    assert page.count('data-testid="approval-notice"') == 1
    assert "Appeal by" in page


def test_once_acknowledged_the_card_moves_out_of_the_top(client, w):
    ack._consent(w["owner"])
    req, _ = _decide(w, ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only")
    ack._ack(req, w["owner"])
    page = _page(client, w["owner"], req)
    assert 'data-testid="approval-acknowledged"' in page
    assert page.index('data-testid="wf-step-appeal"') < page.index('id="approval-notice"')


def test_another_owner_never_reaches_the_request(client, w):
    req, _ = _decide(w, ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only")
    other = make_member(lots=[LotFactory()])
    client.force_login(other)
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    client.post(reverse("arc_action", args=[req.pk, "appeal"]), {"note": "x"})
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_WITH_CONDITIONS


def test_a_later_owner_of_the_home_may_not_appeal_a_plain_approval_either(w):
    """Ownership transfer: a plain approval is not appealable by anyone who
    owns the home, then or now."""
    req, _ = _decide(w, ArcState.APPROVED)
    new_owner = make_member(lots=[w["lot"]])
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "appeal", actor=new_owner, note="x")


# --- The approval email (owner 2026-12-12) ------------------------------------------------


@pytest.mark.parametrize(
    "outcome,conditions,wanted",
    [
        (
            ArcState.APPROVED,
            "",
            "What to do: Acknowledge the approval. Once you acknowledge, you may start the work "
            "as approved. Keep the decision letter.",
        ),
        (
            ArcState.APPROVED_WITH_CONDITIONS,
            "Black only",
            "What to do: Acknowledge the approval. Once you acknowledge, you may start the work "
            "as approved, meeting the conditions",
        ),
    ],
)
def test_the_approval_email_asks_for_the_acknowledgment_first(w, outcome, conditions, wanted):
    req, decision = _decide(w, outcome, conditions)
    with system_access("t"):
        _, body = notify.decision_email(decision, req)
    assert wanted in body
    assert "press Acknowledge Approval:" in body
    assert notify.ack_link(req) in body
    if outcome == ArcState.APPROVED_PENDING_PERMIT:
        assert "you may start" not in body


def test_the_sent_email_button_reads_acknowledge_approval(w):
    from django.core import mail

    ack._consent(w["owner"])
    _, decision = _decide(w, ArcState.APPROVED)
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) >= 1
    from core.email_html import render_html

    message = mail.outbox[-1]
    assert message.portal_buttons == {notify.ack_link(decision.request): "Acknowledge Approval"}
    html = render_html(message.subject, message.body, "notice", buttons=message.portal_buttons)
    assert ">Acknowledge Approval</a>" in html
    assert "Open the link" not in html


def test_the_page_button_and_letter_say_acknowledge_approval(client, w):
    ack._consent(w["owner"])
    req, decision = _decide(w, ArcState.APPROVED)
    page = _page(client, w["owner"], req)
    assert ">Acknowledge Approval</button>" in page
    assert "Once you acknowledge, you may start the work" in page
    text = " ".join(pdf_text(services.decision_letter(req, decision)).split())
    assert "Before you start: acknowledge this approval" in text
    assert "press Acknowledge Approval on request" in text


def test_the_reminder_asks_the_same_way(w):
    from arc import approval_notice as an

    assert notify.ACK_BUTTON == an.ACK_BUTTON == "Acknowledge Approval"
    ack._consent(w["owner"])
    req, decision = _decide(w, ArcState.APPROVED)
    with system_access("t"):
        _, body = an._reminder_email(req, decision, an.notice_for(decision), attached=True)
    assert "Once you acknowledge, you may start the work as the approval allows." in body
    assert "press Acknowledge Approval:" in body

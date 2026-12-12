"""D119: approved pending township permit. The owner uploads the permit
through the normal (scanned) upload path, the committee confirms it and
gives the full approval, returns it or denies; deemed approval never
touches the conditional states; letters for both steps; the stage strip
shows the permit stages; recusal and own matters unchanged; notifications
and audit."""

from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from arc import services
from arc.models import ArcRequest, ArcState, Decision
from arc.tests import test_arc
from audit.models import AuditEvent
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db

w = test_arc.w  # the ARC tests' fixture: a home, its owner, reviewers, a manager
submitted = test_arc.submitted


def _pending(w):
    req = submitted(w)
    decision = services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="Township building permit",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    return req, decision


def _upload(req, owner, name="permit.pdf"):
    from django.test import RequestFactory

    request = RequestFactory().post("/")
    request.user = owner
    with mock.patch("django.contrib.messages.api.add_message"):
        return services.add_permit_files(req, [pdf(name)], actor=owner, request=request)


def test_conditional_approval_then_permit_then_full_approval(w):
    req, conditional = _pending(w)
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert req.appeal_due_on is None  # not a final decision: nothing to appeal yet
    text = pdf_text(services.decision_letter(req, conditional))
    assert "Approved pending township permit" in text and "Township building permit" in text
    assert "appeal" not in text.lower()
    with pytest.raises(WorkflowError, match="Upload the township permit"):
        services.ARC.apply(req, "submit_permit", actor=w["owner"])
    assert _upload(req, w["owner"]) == 1
    assert [f.label for f in services.permit_files(req)] == [services.PERMIT_LABEL]
    with mock.patch("arc.notify.notify_permit_submitted") as told:
        req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    told.assert_called_once()
    assert req.state == ArcState.PERMIT_REVIEW
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED and final.outcome == ArcState.APPROVED
    # D-ARC-APPEAL (owner 2026-12-12): a plain full approval has nothing to appeal.
    assert req.appeal_due_on is None
    assert "Decision: Approved" in pdf_text(services.decision_letter(req, final))
    assert [d.outcome for d in req.decisions.all()] == [
        ArcState.APPROVED_PENDING_PERMIT,
        ArcState.APPROVED,
    ]
    actions = set(AuditEvent.objects.filter(target_id=str(req.pk)).values_list("action", flat=True))
    assert {"arc.approve_pending_permit", "arc.submit_permit", "arc.confirm_permit"} <= actions


def test_a_permit_that_does_not_match_is_returned_and_must_be_uploaded_again(w):
    req, _ = _pending(w)
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    with pytest.raises(services.ArcError, match="reasons"):
        services.decide_permit(req, outcome="returned", actor=w["reviewer"])
    with mock.patch("arc.notify.notify_permit_returned") as told:
        assert (
            services.decide_permit(
                req, outcome="returned", reasons="Permit is for a shed", actor=w["reviewer"]
            )
            is None
        )
    told.assert_called_once()
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    assert services.permit_files(req) == []  # the returned permit does not count again
    with pytest.raises(WorkflowError):
        services.ARC.apply(req, "submit_permit", actor=w["owner"])


def test_deny_after_the_permit_is_appealable(w):
    req, _ = _pending(w)
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    services.decide_permit(req, outcome=ArcState.DENIED, reasons="Setback", actor=w["reviewer"])
    req.refresh_from_db()
    assert req.state == ArcState.DENIED and req.appeal_due_on is not None


def test_deemed_approval_never_touches_the_permit_states(w):
    req, _ = _pending(w)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(
        review_due_on=timezone.localdate() - timedelta(days=10)
    )
    assert services.apply_deemed_approvals() == 0
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=400)) == 0
    req.refresh_from_db()
    assert req.state == ArcState.PERMIT_REVIEW
    assert not Decision.objects.filter(request=req, deemed=True).exists()


def test_only_the_owner_uploads_and_only_reviewers_confirm(w):
    req, _ = _pending(w)
    with pytest.raises(services.ArcError, match="owner"):
        _upload(req, w["stranger"])
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    for who in ("manager", "board"):
        with pytest.raises(PermissionDenied):
            services.decide_permit(req, outcome=ArcState.APPROVED, actor=w[who])
    with pytest.raises(WorkflowError, match="recused"):
        services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["neighbor_reviewer"])


def test_the_generic_action_url_cannot_confirm_a_permit(client, w):
    req, _ = _pending(w)
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    client.force_login(w["reviewer"])
    client.post(reverse("arc_action", args=[req.pk, "confirm_permit"]))
    req.refresh_from_db()
    assert req.state == ArcState.PERMIT_REVIEW


def test_pages_stage_strip_and_my_items(client, w):
    from core import my_items

    req, _ = _pending(w)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'id="permit"' in page and "Upload the permit" in page
    assert "Township permit" in page  # the stage strip's extra stage
    assert any("Upload the township permit" in i.title for i in my_items.items_for(w["owner"]))
    response = client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf("p.pdf")})
    assert response.status_code == 302 and len(services.permit_files(req)) == 1
    client.post(reverse("arc_action", args=[req.pk, "submit_permit"]))
    req.refresh_from_db()
    assert req.state == ArcState.PERMIT_REVIEW
    assert any("Check the township permit" in i.detail for i in my_items.items_for(w["reviewer"]))
    client.force_login(w["stranger"])
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    assert client.post(reverse("arc_permit", args=[req.pk]), {"file": pdf()}).status_code == 404
    client.force_login(w["reviewer"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert "Check the permit" in page
    client.post(reverse("arc_permit_decide", args=[req.pk]), {"outcome": ArcState.APPROVED})
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED

"""0.75.0 integration: the board's township permit rules (D172) together with
the approval wording and acknowledgment (D-ARC-ACK).

- Waiting for a required permit is not an approval (owner 2026-12-14): no
  decision or letter; the owner uploads and submits the permits; one
  reviewer confirms (no citation) or returns them with comments; the full
  approval then waits for the owner's acknowledgment.
- A deemed approval with a required permit missing stands pending the
  permit, and gets the wording, the email and the reminders like any other.
- On the request page the card that is the viewer's next step sits in the
  item-top; otherwise it is with the details beside the conversation. An
  acknowledgment to do (and the steps after it) sits in the main column after
  the description (owner 2026-12-12, D-ARC-APPEAL)."""

from datetime import timedelta

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from arc import approval_notice as an
from arc import notify, services
from arc.models import ArcState, Decision, DecisionNotice
from arc.tests import test_arc
from arc.tests.test_approval_acknowledgement import (
    _ack,
    _consent,
    _ids,
    _later,
    _pdf_attachments,
    _titles,
)
from arc.tests.test_permit_required import _req, _upload, kinds  # noqa: F401 (fixture)
from core.scoping import system_access

pytestmark = pytest.mark.django_db

w = test_arc.w


def _pending(w):
    """A Fence request (the board says: always needs a permit), approved
    pending the permit by the committee."""
    _consent(w["owner"])
    req = _req(w, ["Fence"])
    decision = services.decide(
        req,
        outcome=ArcState.APPROVED_PENDING_PERMIT,
        conditions="Township fence permit",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    return req, decision


def _confirm_permit(w, req):
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    req.refresh_from_db()
    return req, final


def _sections(page: str) -> dict:
    """The page split at the layout's three regions (DOM order)."""
    top = page.index('data-testid="item-top"')
    main = page.index('class="item-main"')
    side = page.index('class="item-side"')
    assert top < main < side
    return {"top": page[top:main], "main": page[main:side], "side": page[side:]}


def test_a_full_approval_is_refused_while_the_required_permit_is_missing(w, kinds):  # noqa: F811
    req = _req(w, ["Fence"])
    with pytest.raises(services.ArcError, match="requires a township permit for Fence"):
        services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert not DecisionNotice.objects.exists()


def test_waiting_for_a_permit_is_not_an_approval(w, kinds):  # noqa: F811
    """Owner 2026-12-14: no approval until the permit is provided and
    checked: no decision, letter or wording; the owner is emailed that the
    committee needs the permit."""
    mail.outbox.clear()
    req, returned = _pending(w)
    assert req.state == ArcState.APPROVED_PENDING_PERMIT and not returned
    assert not Decision.objects.filter(request=req).exists()
    assert not DecisionNotice.objects.exists()
    assert notify.send_permit_requested_email(req.pk) == 1
    message = mail.outbox[-1]
    assert "Township permit needed" in message.subject
    assert "Nothing has been approved yet" in message.body and "Submit all Permits" in message.body
    with system_access("t"):
        assert an.waiting(req) is None


def test_the_full_approval_after_the_permit_asks_for_the_acknowledgment(w, kinds):  # noqa: F811
    from core.workflow import strip

    req, _ = _pending(w)
    req, final = _confirm_permit(w, req)
    assert final.outcome == ArcState.APPROVED
    assert DecisionNotice.objects.filter(decision=final).exists()
    with system_access("t"):
        assert an.waiting(req) is not None
    s = strip(req, w["owner"])
    assert s.current.detail == "Approved pending Homeowner Acknowledgment"
    ack = _ack(req, w["owner"])
    assert ack.decision_id == final.pk
    with system_access("t"):
        assert an.waiting(req) is None
    assert strip(req, w["owner"]).current.detail != "Approved pending Homeowner Acknowledgment"


def test_a_deemed_approval_with_the_permit_missing_is_pending_and_gets_the_notice(w, kinds):  # noqa: F811
    _consent(w["owner"])
    req = _req(w, ["Fence"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    decision = Decision.objects.get(request=req)
    assert decision.deemed and decision.outcome == ArcState.APPROVED_PENDING_PERMIT
    assert DecisionNotice.objects.filter(decision=decision).exists()
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) == 1
    assert "About this approval" in mail.outbox[0].body
    assert len(_pdf_attachments(mail.outbox[0])) == 1
    with system_access("t"):
        assert an.waiting(req) is not None
    # The acknowledgment then covers the full approval once the permit is confirmed.
    _ack(req, w["owner"])
    req, final = _confirm_permit(w, req)
    assert an.acknowledgement_for(final) is not None


def test_the_owner_only_uploads_and_submits_the_permits(w, kinds, client):  # noqa: F811
    """Owner 2026-12-14: the owner's view asks only for the permit upload,
    with no words about a conditional approval; "Submit all Permits" is in
    the permit box once a permit is uploaded."""
    req, _ = _pending(w)
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    parts = _sections(page)
    # Owner 2026-12-14 (screenshots): the permit is the owner's next step in the
    # main column, after the description and above the neighbors' acknowledgments.
    assert 'data-testid="arc-permit-section"' in parts["main"]
    assert 'data-testid="arc-permit-ask"' in parts["main"]
    main = parts["main"]
    assert main.index("arc-permit-section") < main.index('data-testid="fold-neighbors"')
    assert 'data-testid="fold-neighbors" open' not in main
    assert "approval-ack-form" not in page and "approved this project pending" not in page
    assert 'data-testid="arc-submit-permits"' not in page  # nothing uploaded yet
    _upload(req, w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    box = page.split('data-testid="arc-permit-section"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="arc-submit-permits"' in box and "Submit all Permits" in box
    assert 'data-testid="wf-step-submit_permit"' not in page


def test_a_reviewer_sees_the_details_beside_and_checks_the_permit_on_top(w, kinds, client):  # noqa: F811
    req, _ = _pending(w)
    client.force_login(w["reviewer"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    assert 'data-testid="arc-permit-section"' in parts["side"]
    assert "approval-ack-form" not in parts["top"] + parts["side"]
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    assert (
        'data-testid="arc-permit-section"' in parts["main"] and "Check the permit" in parts["main"]
    )
    assert "arc-permit-section" not in parts["side"] + parts["top"]


def test_a_permit_is_confirmed_without_a_citation_and_returned_with_comments(w, kinds):  # noqa: F811
    """Owner 2026-12-14: one reviewer checks the permit; no citation to
    confirm it; returning it needs comments and shows no tick on the strip."""
    from core import workflow

    req, _ = _pending(w)
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    with pytest.raises(services.ArcError):
        services.decide_permit(req, outcome="returned", actor=w["reviewer"])
    services.decide_permit(
        req, outcome="returned", reasons="That is the shed permit.", actor=w["reviewer"]
    )
    req.refresh_from_db()
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    check = next(i for i in workflow.strip(req, w["owner"]).items if i.label == "Permit check")
    assert check.status == "future"
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, citation="", actor=w["reviewer"])
    assert final.outcome == ArcState.APPROVED


def _deemed_pending(w):
    """A pending-permit decision from before 0.108.0 or a deemed approval:
    still a decision, with the wording and the acknowledgment."""
    _consent(w["owner"])
    req = _req(w, ["Fence"])
    assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    req.refresh_from_db()
    return req, Decision.objects.get(request=req)


def test_m1_a_stale_or_replayed_form_is_refused(w, kinds, client):  # noqa: F811
    from arc.models import ApprovalAcknowledgement

    req, first = _deemed_pending(w)
    old = _ids(req)
    an.save(text="{association} approves the look.", citation="Res. 7", actor=w["board"])
    req, _final = _confirm_permit(w, req)
    client.force_login(w["owner"])
    client.post(reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on", **old})
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()
    with pytest.raises(an.NoticeError, match="changed"):
        an.acknowledge(req, read=True, actor=w["owner"], **old)
    with pytest.raises(an.NoticeError, match="changed"):
        an.acknowledge(req, read=True, actor=w["owner"])  # no ids at all
    _ack(req, w["owner"])
    assert ApprovalAcknowledgement.objects.unscoped("test").get().decision_id != first.pk


def test_l1_a_stop_carries_over_to_the_full_approval_with_the_same_wording(w, kinds):  # noqa: F811
    req, _ = _deemed_pending(w)
    with _later(30):
        an.stop_reminders(req, actor=w["board"])
        req, final = _confirm_permit(w, req)
        assert an.stopped(final) is not None
    with _later(34):
        assert an.run_reminders()["reminded"] == 0
    with _later(70):
        assert f"Approval not acknowledged: {req.lot.label}" not in _titles(w["board"])


def test_the_owner_hears_also_when_the_portal_settles_the_vote(
    w,
    kinds,  # noqa: F811
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    """#406: only a deemed approval has its own letter; a vote the portal counts has not."""
    from core.policy import SYSTEM

    sent = []
    monkeypatch.setattr(notify, "notify_permit_requested", lambda obj: sent.append(obj.pk))
    req = _req(w, ["Fence"])
    with django_capture_on_commit_callbacks(execute=True):
        services.ARC.apply(req, "approve_pending_permit", actor=SYSTEM)
    assert len(sent) == 1
    sent.clear()
    _req(w, ["Fence"])
    with django_capture_on_commit_callbacks(execute=True):
        assert services.apply_deemed_approvals(timezone.localdate() + timedelta(days=60)) == 1
    assert not sent

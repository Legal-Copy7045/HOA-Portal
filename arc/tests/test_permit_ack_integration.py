"""0.75.0 integration: the board's township permit rules (D172) together with
the approval wording and acknowledgment (D-ARC-ACK).

- An approval pending a required permit carries "About this approval", is
  emailed with the letter, and asks for the acknowledgment.
- The full approval after the permit is covered by the earlier
  acknowledgment only when it was sent with exactly the same wording.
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
from arc.tests.test_approval_acknowledgement import _ack, _consent, _pdf_attachments
from arc.tests.test_permit_required import _req, _upload, kinds  # noqa: F401 (fixture)
from core.scoping import system_access
from core.tests.pdftext import pdf_text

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


def test_an_approval_pending_a_required_permit_gets_the_notice_and_the_email(w, kinds):  # noqa: F811
    req, decision = _pending(w)
    assert req.state == ArcState.APPROVED_PENDING_PERMIT
    notice = DecisionNotice.objects.get(decision=decision)
    assert "This approval is not a building permit." in notice.text
    text = " ".join(pdf_text(services.decision_letter(req, decision)).split())
    assert "About this approval" in text and "This approval is conditional." in text
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) == 1
    (message,) = mail.outbox
    assert "About this approval" in message.body and an.CHECKBOX in message.body
    assert len(_pdf_attachments(message)) == 1
    with system_access("t"):
        assert an.waiting(req) is not None


def test_the_same_wording_covers_the_full_approval_after_the_permit(w, kinds):  # noqa: F811
    req, pending = _pending(w)
    _ack(req, w["owner"])
    req, final = _confirm_permit(w, req)
    assert final.outcome == ArcState.APPROVED
    assert DecisionNotice.objects.get(decision=final).text == (
        DecisionNotice.objects.get(decision=pending).text
    )
    ack = an.acknowledgement_for(final)
    assert ack is not None and ack.decision_id == pending.pk
    with system_access("t"):
        assert an.waiting(req) is None


def test_changed_wording_needs_a_new_acknowledgment_of_the_full_approval(w, kinds):  # noqa: F811
    req, pending = _pending(w)
    _ack(req, w["owner"])
    an.save(
        text="{association} approves this project. Keep to the approved plans.",
        citation="Declaration §9.3",
        actor=w["board"],
    )
    req, final = _confirm_permit(w, req)
    assert DecisionNotice.objects.get(decision=final).text != (
        DecisionNotice.objects.get(decision=pending).text
    )
    assert an.acknowledgement_for(final) is None
    with system_access("t"):
        assert an.waiting(req) is not None
    # The owner acknowledges the new wording on the full approval.
    ack = _ack(req, w["owner"])
    assert ack.decision_id == final.pk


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


def test_the_owners_next_steps_sit_front_and_centre(w, kinds, client):  # noqa: F811
    """Owner 2026-12-12 (D-ARC-APPEAL): while the acknowledgment is to do, it
    and the permit upload sit in the main column after the description."""
    req, _ = _pending(w)
    client.force_login(w["owner"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    # Acknowledge, and upload the permit: both the owner's to do.
    assert 'data-testid="approval-ack-form"' in parts["main"]
    assert 'data-testid="arc-permit-section"' in parts["main"]
    assert "approval-notice" not in parts["top"] + parts["side"]
    assert "arc-permit-section" not in parts["top"] + parts["side"]
    # In reading order: the description, the acknowledgment, the permit upload.
    main = parts["main"]
    assert main.index('class="card prose"') < main.index("approval-notice")
    assert main.index("approval-notice") < main.index("arc-permit-section")


def test_after_acknowledging_the_wording_moves_to_the_details(w, kinds, client):  # noqa: F811
    req, _ = _pending(w)
    _ack(req, w["owner"])
    client.force_login(w["owner"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    assert 'data-testid="approval-acknowledged"' in parts["side"]
    assert "approval-notice" not in parts["top"]
    # The permit upload is still the owner's next step.
    assert 'data-testid="arc-permit-section"' in parts["top"]


def test_a_reviewer_sees_the_details_beside_and_checks_the_permit_on_top(w, kinds, client):  # noqa: F811
    req, _ = _pending(w)
    client.force_login(w["reviewer"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    assert 'data-testid="approval-notice"' in parts["side"]
    assert 'data-testid="arc-permit-section"' in parts["side"]
    assert "approval-ack-form" not in parts["top"] + parts["side"]
    _upload(req, w["owner"])
    services.ARC.apply(req, "submit_permit", actor=w["owner"])
    parts = _sections(client.get(reverse("arc_detail", args=[req.pk])).content.decode())
    assert 'data-testid="arc-permit-section"' in parts["top"] and "Check the permit" in parts["top"]
    assert "arc-permit-section" not in parts["side"]

"""D-ARC-ACK (owner 2026-12-04): every ARC approval carries "About this
approval"; the approval email attaches the decision letter (PDF) with the
wording in it; a signed-in owner of the home acknowledges it on the request
page (nobody else); reminders every few days until then, stopping on
acknowledgment, withdrawal or sale; the board's 30-day My items entry and
Stop reminders; the wording is board-editable and versioned, each approval
keeping its own; testers-only mail on a test system (D163)."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from arc import approval_notice as an
from arc import notify, services
from arc.models import (
    ApprovalAcknowledgement,
    ApprovalNoticeVersion,
    ApprovalReminder,
    ArcState,
    DecisionNotice,
)
from arc.tests import test_arc
from audit.models import AuditEvent
from community import services as community
from community.models import CommunityProfile, ContactKind
from community.tests.factories import make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db

w = test_arc.w
submitted = test_arc.submitted


def _approve(w, outcome=ArcState.APPROVED, conditions=""):
    req = submitted(w)
    decision = services.decide(req, outcome=outcome, conditions=conditions, actor=w["reviewer"])
    req.refresh_from_db()
    return req, decision


def _pdf_attachments(message):
    out = []
    for a in message.attachments:
        if isinstance(a, tuple):
            if a[2] == "application/pdf":
                out.append(a)
        elif a.get_content_type() == "application/pdf":
            out.append((a.get_filename(), a.get_payload(decode=True), "application/pdf"))
    return out


def _later(days: int):
    return time_machine.travel(timezone.now() + datetime.timedelta(days=days), tick=False)


# --- The wording on every approval ---------------------------------------------------------


@pytest.mark.parametrize(
    "outcome,conditions",
    [
        (ArcState.APPROVED, ""),
        (ArcState.APPROVED_WITH_CONDITIONS, "Black aluminum only"),
        (ArcState.APPROVED_PENDING_PERMIT, "Township building permit"),
    ],
)
def test_every_approval_keeps_the_wording_and_prints_it(w, outcome, conditions):
    req, decision = _approve(w, outcome, conditions)
    notice = DecisionNotice.objects.get(decision=decision)
    legal = CommunityProfile.get().legal_name
    assert notice.text.startswith(f"The {legal}, through its Architectural Review Committee")
    assert "{association}" not in notice.text
    text = " ".join(pdf_text(services.decision_letter(req, decision)).split())
    assert "About this approval" in text
    assert "This approval is not a building permit." in text
    assert "correct or remove it at your own expense" in text


def test_a_denial_has_no_approval_wording(w):
    req = submitted(w)
    decision = services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", actor=w["reviewer"]
    )
    assert not DecisionNotice.objects.filter(decision=decision).exists()
    assert "About this approval" not in pdf_text(services.decision_letter(req, decision))


def test_the_full_approval_after_a_permit_and_a_deemed_approval_carry_it(w):
    from arc.tests.test_permit_approval import _upload

    req, _ = _approve(w, ArcState.APPROVED_PENDING_PERMIT, "Township permit")
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert DecisionNotice.objects.filter(decision=final).exists()
    other = submitted(w)
    from arc.models import ArcRequest, Decision

    ArcRequest.objects.unscoped("t").filter(pk=other.pk).update(
        review_due_on=timezone.localdate() - datetime.timedelta(days=1)
    )
    assert services.apply_deemed_approvals() == 1
    deemed = Decision.objects.get(request=other, deemed=True)
    assert DecisionNotice.objects.filter(decision=deemed).exists()


def test_the_records_are_append_only(w):
    _req, decision = _approve(w)
    notice = DecisionNotice.objects.get(decision=decision)
    with pytest.raises(AppendOnlyError):
        notice.delete()
    notice.text = "changed"
    with pytest.raises(AppendOnlyError):
        notice.save()
    version = ApprovalNoticeVersion.objects.get()
    with pytest.raises(AppendOnlyError):
        version.delete()


# --- The board edits the wording; earlier approvals keep theirs ----------------------------


def test_edited_wording_is_versioned_and_earlier_letters_keep_theirs(w, client):
    first_req, first = _approve(w)
    client.force_login(w["board"])
    response = client.post(
        reverse("arc_approval_wording"),
        {"text": "{association} approves the look only.\n\nPermits are yours.", "citation": ""},
    )
    assert ApprovalNoticeVersion.objects.count() == 1  # a citation is required
    response = client.post(
        reverse("arc_approval_wording"),
        {
            "text": "{association} approves the look only.\n\nPermits are yours.",
            "citation": "Board resolution 2026-12",
        },
    )
    assert response.status_code == 302
    newest = ApprovalNoticeVersion.objects.order_by("-saved_at", "-id").first()
    assert newest.citation == "Board resolution 2026-12" and newest.saved_by_id == w["board"].pk
    event = AuditEvent.objects.get(action="arc.approval_notice_saved")
    assert event.metadata == {"version_id": newest.pk}
    second_req, second = _approve(w)
    legal = CommunityProfile.get().legal_name
    assert DecisionNotice.objects.get(decision=second).text.startswith(f"{legal} approves")
    old_letter = " ".join(pdf_text(services.decision_letter(first_req, first)).split())
    new_letter = " ".join(pdf_text(services.decision_letter(second_req, second)).split())
    assert "This approval is not a building permit." in old_letter
    assert "approves the look only" not in old_letter
    assert "approves the look only" in new_letter and "Permits are yours." in new_letter
    # The page shows the wording each decision was sent with.
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[first_req.pk])).content.decode()
    assert "This approval is not a building permit." in page


def test_only_the_board_edits_the_wording(w, client):
    for who in ("owner", "manager", "reviewer"):
        client.force_login(w[who])
        assert client.get(reverse("arc_approval_wording")).status_code == 403
        assert (
            client.post(reverse("arc_approval_wording"), {"text": "x", "citation": "y"}).status_code
            == 403
        )
    with pytest.raises(PermissionDenied):
        an.save(text="x", citation="y", actor=w["manager"])
    with pytest.raises(an.NoticeError, match="placeholders"):
        an.save(text="{owner} is approved", citation="y", actor=w["board"])
    with pytest.raises(an.NoticeError, match="characters"):
        an.save(text="x" * (an.MAX_LENGTH + 1), citation="y", actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("arc_approval_wording")).content.decode()
    assert "This approval is not a building permit." in page


# --- The approval email: the letter attached, the wording, the link ------------------------


def test_the_approval_email_attaches_the_letter_with_the_wording(w):
    co_owner = make_member(lots=[w["lot"]])
    req, decision = _approve(w)
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) == 2
    to = {m.to[0] for m in mail.outbox}
    assert to == {w["owner"].email, co_owner.email}
    for message in mail.outbox:
        assert "About this approval" in message.body
        assert "This approval is not a building permit." in message.body
        assert reverse("arc_detail", args=[req.pk]) + "#approval-notice" in message.body
        assert "I have read and understand this" in message.body
        (attachment,) = _pdf_attachments(message)
        name, data, _type = attachment
        assert name == f"arc-decision-{req.pk}-{decision.pk}.pdf"
        text = " ".join(pdf_text(data).split())
        assert "Decision: Approved" in text and "About this approval" in text
        assert "This approval is not a building permit." in text


def test_a_denial_email_stays_link_only(w):
    req = submitted(w)
    decision = services.decide(req, outcome=ArcState.DENIED, reasons="Setback", actor=w["reviewer"])
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    assert mail.outbox and not any(_pdf_attachments(m) for m in mail.outbox)
    assert "About this approval" not in mail.outbox[0].body


def test_on_a_test_system_the_approval_email_reaches_testers_only(w, settings):
    """D163: every path through the normal backend; nobody but a tester."""
    from comms import testmail
    from comms.models import Tester

    settings.SEED_DEMO_ALLOWED = True
    settings.DEPLOYMENT_STAGE = "poc"
    settings.EMAIL_BACKEND = testmail.BACKEND
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    co_owner = make_member(lots=[w["lot"]])
    Tester.objects.create(email=w["owner"].email, label="Owner tester")
    _req, decision = _approve(w)
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    recipients = {a.lower() for m in mail.outbox for a in m.recipients()}
    assert recipients == {w["owner"].email.lower()}
    assert co_owner.email.lower() not in recipients
    assert all(_pdf_attachments(m) for m in mail.outbox)  # attachments are kept
    with _later(3):
        mail.outbox.clear()
        an.run_reminders()
    assert {a.lower() for m in mail.outbox for a in m.recipients()} <= {w["owner"].email.lower()}


# --- Acknowledging: a signed-in owner of the home only --------------------------------------


def test_an_owner_acknowledges_and_both_sides_see_it(w, client):
    co_owner = make_member(lots=[w["lot"]])
    req, decision = _approve(w)
    client.force_login(co_owner)
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="approval-ack-form"' in page and "I have read and understand this" in page
    # The box must be ticked.
    client.post(reverse("arc_approval_acknowledge", args=[req.pk]), {})
    assert not ApprovalAcknowledgement.objects.exists()
    response = client.post(reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on"})
    assert response.status_code == 302
    ack = ApprovalAcknowledgement.objects.get()
    assert ack.decision_id == decision.pk and ack.user_id == co_owner.pk
    assert ack.notice.decision_id == decision.pk and ack.lot_id == req.lot_id
    event = AuditEvent.objects.get(action="arc.approval_acknowledged")
    assert event.metadata == {
        "decision_id": decision.pk,
        "version_id": ack.notice.version_id,
        "lot_id": req.lot_id,
    }
    name = co_owner.person.display_name
    # One owner's acknowledgment covers the home.
    client.force_login(w["owner"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert f"Acknowledged by {name} on" in page and "approval-ack-form" not in page
    with pytest.raises(an.NoticeError, match="already"):
        an.acknowledge(req, read=True, actor=w["owner"])
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert f"Acknowledged by {name} on" in page


@pytest.mark.parametrize("who", ["board", "manager", "reviewer"])
def test_the_board_and_staff_cannot_acknowledge_for_the_owner(w, client, who):
    req, _ = _approve(w)
    client.force_login(w[who])
    assert client.post(
        reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on"}
    ).status_code in (403, 404)
    assert not ApprovalAcknowledgement.objects.exists()


def test_another_homes_owner_gets_404(w, client):
    req, _ = _approve(w)
    client.force_login(w["stranger"])
    assert (
        client.post(reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on"}).status_code
        == 404
    )
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    assert not ApprovalAcknowledgement.objects.exists()


def test_a_tenant_cannot_acknowledge(w):
    req, _ = _approve(w)
    tenant = make_member()
    from community.models import Account

    with system_access("t"):
        account = Account.objects.active().get(lot=w["lot"])
    community.add_account_contact(
        account, person=tenant.person, kind=ContactKind.TENANT, actor=SYSTEM
    )
    with pytest.raises(PermissionDenied):
        an.acknowledge(req, read=True, actor=tenant)
    assert not ApprovalAcknowledgement.objects.exists()


def test_a_former_owner_cannot_acknowledge_and_the_new_owner_is_never_reminded(w):
    req, decision = _approve(w)
    buyer = make_member()
    with _later(1):
        community.transfer_lot(
            w["lot"], new_owners=[buyer.person], transfer_date=timezone.localdate(), actor=SYSTEM
        )
    with _later(2):
        with pytest.raises(PermissionDenied):
            an.acknowledge(req, read=True, actor=w["owner"])
        assert an.sold(req, decision)
        with system_access("t"):
            assert an.waiting(req) is None
    with _later(3):
        mail.outbox.clear()
        assert an.run_reminders() == {"reminded": 0, "emailed": 0}
    assert not mail.outbox
    assert not ApprovalReminder.objects.exists()


# --- Reminders --------------------------------------------------------------------------------


def test_reminder_cadence_and_stop_on_acknowledgment(w):
    req, decision = _approve(w)
    with _later(2):
        mail.outbox.clear()
        assert an.run_reminders()["reminded"] == 0  # not due yet
        assert not mail.outbox
    with _later(3):
        mail.outbox.clear()
        assert an.run_reminders() == {"reminded": 1, "emailed": 1}
        (message,) = mail.outbox
        assert message.to == [w["owner"].email]
        assert "Reminder: please acknowledge" in message.subject
        assert "This approval is not a building permit." in message.body
        assert reverse("arc_detail", args=[req.pk]) + "#approval-notice" in message.body
        (attachment,) = _pdf_attachments(message)
        assert "About this approval" in pdf_text(attachment[1])
        assert an.run_reminders()["reminded"] == 0  # once per due day
    with _later(5):
        assert an.run_reminders()["reminded"] == 0  # 3 days after the last one
    with _later(6):
        assert an.run_reminders()["reminded"] == 1
    assert [r.number for r in ApprovalReminder.objects.filter(decision=decision)] == [1, 2]
    metas = [e.metadata for e in AuditEvent.objects.filter(action="arc.approval_reminded")]
    assert {"decision_id": decision.pk, "number": 2, "emailed": 1} in metas
    an.acknowledge(req, read=True, actor=w["owner"])
    with _later(12):
        assert an.run_reminders()["reminded"] == 0


def test_the_cadence_is_a_setting(w):
    community.set_rule(key="arc.approval_reminder_days", value="5", citation="", actor=SYSTEM)
    _approve(w)
    with _later(4):
        assert an.run_reminders()["reminded"] == 0
    with _later(5):
        assert an.run_reminders()["reminded"] == 1


def test_reminders_stop_on_withdrawal(w):
    req, _ = _approve(w)
    from arc.models import ArcRequest

    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state=ArcState.WITHDRAWN)
    with _later(3):
        assert an.run_reminders()["reminded"] == 0


def test_reminders_stop_when_the_request_is_completed(w):
    req, _ = _approve(w)
    from arc.models import ArcRequest

    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state=ArcState.COMPLETED)
    with _later(3):
        assert an.run_reminders()["reminded"] == 0


def test_the_reminder_job_is_paused_on_the_test_box(w, settings):
    from arc.tasks import arc_approval_reminders
    from core import environment

    _approve(w)
    settings.ENVIRONMENT = "test"
    with _later(3):
        assert arc_approval_reminders(timestamp=0) == {"reminded": 0, "emailed": 0}
        assert "arc_approval_reminders" in environment.JOBS_BY_NAME
        with environment.by_hand("arc_approval_reminders"):
            assert arc_approval_reminders(timestamp=0)["reminded"] == 1


# --- The board: 30 days, Stop reminders; no email ---------------------------------------------


def _titles(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


def test_the_owner_has_a_my_items_entry_until_acknowledged(w):
    req, _ = _approve(w)
    assert f"Acknowledge the approval of request #{req.pk}" in _titles(w["owner"])
    an.acknowledge(req, read=True, actor=w["owner"])
    assert f"Acknowledge the approval of request #{req.pk}" not in _titles(w["owner"])


def test_after_30_days_the_board_is_asked_and_may_stop_reminders(w, client):
    req, decision = _approve(w)
    title = f"Approval not acknowledged: {req.lot.label}"
    assert title not in _titles(w["board"])
    with pytest.raises(an.NoticeError, match="once the board is asked"):
        an.stop_reminders(req, actor=w["board"])
    with _later(30):
        assert title in _titles(w["board"])
        assert title not in _titles(w["manager"])  # the board's, never the manager's
        assert title not in _titles(w["owner"])
        client.force_login(w["manager"])
        assert client.post(reverse("arc_approval_stop", args=[req.pk])).status_code == 403
        client.force_login(w["board"])
        page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
        assert "Stop reminders" in page
        response = client.post(reverse("arc_approval_stop", args=[req.pk]))
        assert response.status_code == 302
        assert title not in _titles(w["board"])
        event = AuditEvent.objects.get(action="arc.approval_reminders_stopped")
        assert event.metadata == {"decision_id": decision.pk}
        assert event.actor_id == w["board"].pk
    with _later(33):
        assert an.run_reminders()["reminded"] == 0
    # Still not acknowledged: the owner can still acknowledge it.
    an.acknowledge(req, read=True, actor=w["owner"])


def test_reminders_go_on_after_30_days_until_stopped(w):
    _approve(w)
    with _later(30):
        assert an.run_reminders()["reminded"] == 1


def test_a_board_member_of_the_home_cannot_stop_its_reminders(w):
    owner_board = make_member(board=True, lots=[w["lot"]])
    req, _ = _approve(w)
    with _later(30):
        assert f"Approval not acknowledged: {req.lot.label}" not in _titles(owner_board)
        with pytest.raises(an.NoticeError):
            an.stop_reminders(req, actor=owner_board)


def test_owners_without_email_get_one_paper_letter_and_the_board_item_at_once(w):
    from accounts.models import User
    from community.models import Person

    User.objects.filter(pk=w["owner"].pk).update(email="")
    with system_access("t"):
        Person.objects.filter(user=w["owner"]).update(email="")
    req, decision = _approve(w)
    board = _titles(w["board"])
    assert f"Approval not acknowledged: {req.lot.label}" in board
    assert f"Mail the approval letter: {req.lot.label}" in board
    assert f"Mail the approval letter: {req.lot.label}" in _titles(w["manager"])
    with _later(3):
        assert an.run_reminders()["reminded"] == 0  # never emailed, never repeated
    from comms import document_send

    result = document_send.send(
        "arc_decision", str(decision.pk), channel=document_send.MAIL, actor=w["board"]
    )
    assert result["letters"] == 1
    assert an.paper_letter_sent(decision)
    assert f"Mail the approval letter: {req.lot.label}" not in _titles(w["board"])
    assert f"Approval not acknowledged: {req.lot.label}" in _titles(w["board"])


def test_the_acknowledgment_blocks_nothing_else(w):
    """The permit step goes on without it (owner 2026-12-04 asked only for the
    acknowledgment)."""
    from arc.tests.test_permit_approval import _upload

    req, _ = _approve(w, ArcState.APPROVED_PENDING_PERMIT, "Township permit")
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    assert req.state == ArcState.PERMIT_REVIEW
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert final.outcome == ArcState.APPROVED


def test_one_acknowledgment_covers_the_full_approval_with_the_same_wording(w):
    from arc.tests.test_permit_approval import _upload

    req, _ = _approve(w, ArcState.APPROVED_PENDING_PERMIT, "Township permit")
    an.acknowledge(req, read=True, actor=w["owner"])
    _upload(req, w["owner"])
    req = services.ARC.apply(req, "submit_permit", actor=w["owner"])
    final = services.decide_permit(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    assert an.acknowledgement_for(final) is not None
    with system_access("t"):
        assert an.waiting(req) is None


def test_the_setting_steps_are_in_the_setup_wizard(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["arc"])).content.decode()
    assert reverse("arc_approval_wording") in page
    assert "Remind owners to acknowledge an ARC approval every" in page
    assert "still not acknowledged after" in page


def test_a_neighbor_lot_is_unchanged(w):
    """The affected neighbor is never asked to acknowledge another home's approval."""
    req, _ = _approve(w)
    neighbor = make_member(lots=[w["neighbor_lot"]])
    assert f"Acknowledge the approval of request #{req.pk}" not in _titles(neighbor)
    with pytest.raises(PermissionDenied):
        an.acknowledge(req, read=True, actor=neighbor)

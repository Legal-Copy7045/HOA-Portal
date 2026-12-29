"""D-ARC-ACK (owner 2026-12-04): every ARC approval carries "About this
approval"; the approval email attaches the decision letter (PDF) with the
wording in it; a signed-in owner of the home acknowledges it on the request
page (nobody else); reminders every few days until then, stopping on
acknowledgment, withdrawal or sale; the board's 30-day My items entry and
Stop reminders; the wording is board-editable and versioned, each approval
keeping its own; testers-only mail on a test system (D163)."""

from __future__ import annotations

import datetime
import smtplib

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
from community.models import CommunityProfile, ContactKind, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text

pytestmark = pytest.mark.django_db

w = test_arc.w
submitted = test_arc.submitted


def _consent(*users):
    """The owner chose official notices by email (D44)."""
    from community.models import ContactProfile

    with system_access("t"):
        for u in users:
            ContactProfile.objects.update_or_create(
                person=u.person, defaults={"electronic_notice_consent": True}
            )


def _ids(req) -> dict:
    with system_access("t"):
        decision = an.current_approval(req)
        return {"decision_id": decision.pk, "notice_id": an.notice_for(decision).pk}


def _ack(req, user):
    return an.acknowledge(req, read=True, actor=user, **_ids(req))


def _approve(w, outcome=ArcState.APPROVED, conditions="", consent=True):
    if consent:
        _consent(w["owner"])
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
        # Owner 2026-12-14: waiting for a permit is not an approval (no
        # decision): see test_permit_ack_integration.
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
        req,
        outcome=ArcState.DENIED,
        reasons="Too tall",
        actor=w["reviewer"],
        citation="Declaration § 9.3",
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
    _consent(co_owner)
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
    decision = services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Setback",
        actor=w["reviewer"],
        citation="Declaration § 9.3",
    )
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
    _consent(co_owner)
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
    client.post(reverse("arc_approval_acknowledge", args=[req.pk]), _ids(req))
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()
    response = client.post(
        reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on", **_ids(req)}
    )
    assert response.status_code == 302
    ack = ApprovalAcknowledgement.objects.unscoped("test").get()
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
        _ack(req, w["owner"])
    client.force_login(w["board"])
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert f"Acknowledged by {name} on" in page


@pytest.mark.parametrize("who", ["board", "manager", "reviewer"])
def test_the_board_and_staff_cannot_acknowledge_for_the_owner(w, client, who):
    req, _ = _approve(w)
    client.force_login(w[who])
    assert client.post(
        reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on", **_ids(req)}
    ).status_code in (403, 404)
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()


def test_another_homes_owner_gets_404(w, client):
    req, _ = _approve(w)
    client.force_login(w["stranger"])
    assert (
        client.post(reverse("arc_approval_acknowledge", args=[req.pk]), {"read": "on"}).status_code
        == 404
    )
    assert client.get(reverse("arc_detail", args=[req.pk])).status_code == 404
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()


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
        _ack(req, tenant)
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()


def test_a_former_owner_cannot_acknowledge_and_the_new_owner_is_never_reminded(w):
    req, decision = _approve(w)
    buyer = make_member()
    with _later(1):
        community.transfer_lot(
            w["lot"], new_owners=[buyer.person], transfer_date=timezone.localdate(), actor=SYSTEM
        )
    with _later(2):
        with pytest.raises(PermissionDenied):
            _ack(req, w["owner"])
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
    _ack(req, w["owner"])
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
        assert arc_approval_reminders(timestamp=0) == 0
        assert "arc_approval_reminders" in environment.JOBS_BY_NAME
        with environment.by_hand("arc_approval_reminders"):
            assert arc_approval_reminders(timestamp=0) == 1


# --- The board: 30 days, Stop reminders; no email ---------------------------------------------


def _titles(user):
    from core.my_items import items_for

    return [i.title for i in items_for(user)]


def test_the_owner_has_a_my_items_entry_until_acknowledged(w):
    req, _ = _approve(w)
    assert f"Acknowledge the approval of request #{req.pk}" in _titles(w["owner"])
    _ack(req, w["owner"])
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
    _ack(req, w["owner"])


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
        _ack(req, neighbor)


# --- Review fixes (regression/reviews/arc-approval-ack.md) ----------------------------------


def test_h1_an_owner_who_chose_paper_gets_no_email_and_the_letter_goes_by_mail(w):
    """Owner 2026-12-04: the approval is an official notice and follows D44."""
    co_owner = make_member(lots=[w["lot"]])  # never chose email: paper
    req, decision = _approve(w)
    mail.outbox.clear()
    notify.send_decision_email(decision.pk)
    assert {m.to[0] for m in mail.outbox} == {w["owner"].email}
    with _later(3):
        mail.outbox.clear()
        an.run_reminders()
        assert {m.to[0] for m in mail.outbox} == {w["owner"].email}
    assert co_owner.email not in {m.to[0] for m in mail.outbox}
    # The paper owner gets the letter once by Paper mail.
    title = f"Mail the approval letter: {req.lot.label}"
    assert title in _titles(w["board"])
    # Somebody chose email: the board is asked only after 30 days.
    assert f"Approval not acknowledged: {req.lot.label}" not in _titles(w["board"])


def test_h1_no_consent_inactive_login_or_no_email_means_paper(w):
    from accounts.models import User

    req, decision = _approve(w, consent=False)
    mail.outbox.clear()
    assert notify.send_decision_email(decision.pk) == 0
    _consent(w["owner"])
    User.objects.filter(pk=w["owner"].pk).update(is_active=False)
    with system_access("t"):
        assert an.email_targets([w["owner"].person.pk]) == {}
        w_ = an.waiting_for(req)
    assert not w_.has_email and w_.needs_paper and w_.board_item_due()
    no_login = make_member(lots=[LotFactory()])
    with system_access("t"):
        from community.models import Person

        Person.objects.filter(pk=no_login.person.pk).update(user=None, email="")
        assert an.email_targets([no_login.person.pk]) == {}
        # D-NOLOGIN (owner 2026-12-17): with no login, the email on record.
        Person.objects.filter(pk=no_login.person.pk).update(email="no.login@example.com")
        _consent(no_login)
        assert an.email_targets([no_login.person.pk]) == {
            no_login.person.pk: ["no.login@example.com"]
        }


def test_m2_my_items_reads_a_fixed_number_of_queries(w, django_assert_max_num_queries):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from core.my_items import items_for

    _approve(w)

    def count(user):
        with CaptureQueriesContext(connection) as ctx:
            items_for(user)
        return len(ctx.captured_queries)

    one = {who: count(w[who]) for who in ("owner", "board")}
    _approve(w)
    _approve(w)
    three = {who: count(w[who]) for who in ("owner", "board")}
    # Three waiting approvals cost what one does (nothing is due yet).
    assert three["owner"] - one["owner"] <= 2
    assert three["board"] - one["board"] <= 2


def test_m3_a_bounced_address_gets_no_reminders_and_paper_is_offered(w):
    from comms import bounces
    from comms.models import EmailBounce

    req, _decision = _approve(w)
    with system_access("t"):
        EmailBounce.objects.create(
            person=w["owner"].person,
            address_hash=bounces.address_hash(w["owner"].email),
            kind="hard",
            mail_kind="notice",
        )
        found = an.waiting_for(req)
    assert not found.has_email and found.needs_paper
    with _later(3):
        mail.outbox.clear()
        assert an.run_reminders()["reminded"] == 0
        assert not mail.outbox
    assert f"Mail the approval letter: {req.lot.label}" in _titles(w["board"])
    assert f"Approval not acknowledged: {req.lot.label}" in _titles(w["board"])


def test_m4_reminders_every_few_days_then_weekly(w):
    _approve(w)
    with _later(30):
        assert an.run_reminders()["reminded"] == 1
    with _later(33):
        assert an.run_reminders()["reminded"] == 0  # weekly now
    with _later(37):
        assert an.run_reminders()["reminded"] == 1


def test_l2_reminders_pause_while_an_appeal_is_open(w):
    req, _ = _approve(w, ArcState.APPROVED_WITH_CONDITIONS, "Black only")
    services.ARC.apply(req, "appeal", actor=w["owner"], note="The color rule")
    with _later(3):
        assert an.run_reminders()["reminded"] == 0
    with _later(31):
        assert f"Approval not acknowledged: {req.lot.label}" not in _titles(w["board"])


def test_l3_no_acknowledgment_on_a_closed_request(w):
    from arc.models import ArcRequest

    req, _ = _approve(w)
    ids = _ids(req)
    ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state=ArcState.WITHDRAWN)
    req.refresh_from_db()
    with pytest.raises(an.NoticeError, match="closed"):
        an.acknowledge(req, read=True, actor=w["owner"], **ids)
    assert not ApprovalAcknowledgement.objects.unscoped("test").exists()


def test_l4_the_board_is_emailed_the_old_and_new_wording(w, django_capture_on_commit_callbacks):
    other = make_member(board=True)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        an.save(text="{association} approves the look only.", citation="Res. 9", actor=w["board"])
    told = [m for m in mail.outbox if "ARC approval wording changed" in m.subject]
    assert {m.to[0] for m in told} >= {other.email, w["board"].email}
    assert "This approval is not a building permit." in told[0].body  # before
    assert "approves the look only." in told[0].body  # now
    with pytest.raises(an.NoticeError, match=r"\*\*"):
        an.save(text="**Bold** words", citation="x", actor=w["board"])


def test_l5_the_applicant_gets_their_own_copy_and_co_owners_the_homes(w):
    from unittest import mock

    co_owner = make_member(lots=[w["lot"]])
    _consent(co_owner)
    _req, decision = _approve(w)
    calls = []

    def fake(req_, decision_, *, private_address=False):
        calls.append(private_address)
        return b"%PDF-private" if private_address else b"%PDF-home"

    with mock.patch("arc.approval_notice.letter_pdf", side_effect=fake):
        mail.outbox.clear()
        notify.send_decision_email(decision.pk)
    by_to = {m.to[0]: _pdf_attachments(m)[0][1] for m in mail.outbox}
    assert by_to[w["owner"].email] == b"%PDF-private"
    assert by_to[co_owner.email] == b"%PDF-home"
    assert sorted(calls) == [False, True]  # one render each


def test_l6_a_relay_outage_does_not_use_up_a_reminder(w):
    from unittest import mock

    _approve(w)
    with (
        _later(3),
        mock.patch("django.core.mail.EmailMessage.send", side_effect=OSError("relay down")),
        pytest.raises(RuntimeError),  # the job failed, so it runs again the same day
    ):
        an.run_reminders()
    for_good = smtplib.SMTPRecipientsRefused({"x": (550, b"no such user")})
    with _later(3), mock.patch("django.core.mail.EmailMessage.send", side_effect=for_good):
        assert an.run_reminders()["reminded"] == 0  # another try today would not help
    assert not ApprovalReminder.objects.exists()
    with _later(4):
        assert an.run_reminders() == {"reminded": 1, "emailed": 1}
    assert ApprovalReminder.objects.get().recipients == 1


def test_l7_a_letter_that_cannot_be_made_still_sends_the_email_and_alerts(w):
    from unittest import mock

    sysadmin = make_member(roles=[Role.SYSADMIN])
    _req, decision = _approve(w)
    mail.outbox.clear()
    with mock.patch("arc.approval_notice.letter_pdf", side_effect=ValueError("bad")):
        assert notify.send_decision_email(decision.pk) == 1
    owner_mail = [m for m in mail.outbox if m.to == [w["owner"].email]]
    assert owner_mail and not _pdf_attachments(owner_mail[0])
    assert "on the request's page" in owner_mail[0].body
    alerts = [m for m in mail.outbox if "could not be made" in m.subject]
    assert alerts and alerts[0].to == [sysadmin.email]


# --- The reminders end (#655, D-PRACTICE-YEAR) ------------------------------------------------


def _until_ended(w, days=60):
    """Run the daily job for ``days`` days; the emails and the day the last one went."""
    mail.outbox.clear()
    last = 0
    for day in range(1, days + 1):
        with _later(day):
            if an.run_reminders()["reminded"]:
                last = day
    return list(mail.outbox), last


def test_the_reminders_end_after_a_set_number_and_the_last_one_says_so(w):
    _approve(w)
    sent, last = _until_ended(w, 70)
    assert len(sent) == an.MAX_REMINDERS and 45 <= last <= 50
    assert "This is our last reminder" in sent[-1].body
    assert all("This is our last reminder" not in m.body for m in sent[:-1])
    assert all("We will remind you again" in m.body for m in sent[:-1])


def test_the_page_says_the_reminders_ended_and_the_owner_can_still_acknowledge(w, client):
    req, _decision = _approve(w)
    client.force_login(w["owner"])
    url = reverse("arc_detail", args=[req.pk])
    _until_ended(w, 40)
    assert 'data-testid="approval-ended"' not in client.get(url).content.decode()
    _until_ended(w)
    with _later(61):
        client.force_login(w["owner"])
        page = client.get(url).content.decode()
        assert 'data-testid="approval-ended"' in page and "acknowledge it here at any time" in page
        client.force_login(w["board"])
        page = client.get(url).content.decode()
        assert "The email reminders have ended: 12 were sent" in page
        assert "Take off the board" in page
        title = f"Approval not acknowledged: {req.lot.label}"
        assert title in _titles(w["board"])  # still the board's to look at
        assert f"Acknowledge the approval of request #{req.pk}" in _titles(w["owner"])
        _ack(req, w["owner"])
        assert title not in _titles(w["board"])


def test_the_board_can_take_an_ended_one_off_its_list(w):
    req, _ = _approve(w)
    _until_ended(w)
    with _later(61):
        an.stop_reminders(req, actor=w["board"])
        assert f"Approval not acknowledged: {req.lot.label}" not in _titles(w["board"])


def test_the_board_hears_as_soon_as_the_reminders_end(w):
    community.set_rule(key="arc.approval_reminder_days", value="1", citation="", actor=SYSTEM)
    req, _ = _approve(w)
    sent, last = _until_ended(w, 20)
    assert len(sent) == an.MAX_REMINDERS and last == 12
    with _later(13):
        assert f"Approval not acknowledged: {req.lot.label}" in _titles(w["board"])


def test_an_acknowledged_approval_is_not_reminded_about_by_a_run_under_way(w, monkeypatch):
    """D-STILL-NEEDED: acknowledged after the run read its list."""
    from core import reminders

    req, decision = _approve(w)
    assert reminders.needed(reminders.ref("arc_ack", decision.pk))
    with _later(3):
        stale = an.collect()
        assert stale and stale[0].reminder_due()
        _ack(req, w["owner"])
        real = an.collect
        monkeypatch.setattr(
            an, "collect", lambda **kw: real(**kw) if "request_ids" in kw else stale
        )
        mail.outbox.clear()
        assert an.run_reminders() == {"reminded": 0, "emailed": 0}
    assert not mail.outbox and not ApprovalReminder.objects.exists()

"""Sends and deliveries (0.109.0, D-SENDS, owner 2026-12-14: "I sent neighbor
acknowledgements on an ARC, but I've no idea if that actually happened. if
someone else does it, I would want a way to reconcile the send on the portal
with the third party."): who caused each email, the relay's reference,
whether the relay confirmed it, refused emails recorded one by one, the page
for the board, manager and auditor only, the neighbor acknowledgment rows on
the ARC request, and the daily reconciliation in the audit log."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.core import mail
from django.core.mail import send_mail
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms import bounces, delivery, sends, smtp2go
from comms.models import EmailDelivery, EmailSendFailure, OutgoingEmail
from comms.tests.test_smtp2go import KEY, FakeSmtp2go
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import email as portal_email
from core import sole_board
from core.scoping import system_access

pytestmark = pytest.mark.django_db
TO = "neighbor@example.com"


@pytest.fixture
def fake(settings, monkeypatch):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "smtp2go"
    settings.SMTP2GO_API_KEY = KEY
    settings.SMTP2GO_REGION = "global"
    settings.EMAIL_REDIRECT_ALL_TO = ""
    fake = FakeSmtp2go()
    monkeypatch.setattr(smtp2go, "transport", fake)
    mail.outbox = []
    return fake


def _as(user):
    request = RequestFactory().get("/")
    request.user = user
    return sole_board.serving(request)


def _rows():
    today = timezone.localdate()
    return sends.all_sends(today - datetime.timedelta(days=6), today)


def test_who_sent_it_and_the_relays_reference_are_recorded(fake):
    board = make_member(board=True)
    with _as(board), portal_email.mail_about("arc_signoff", 5):
        send_mail("S", "B", None, [TO])
    with system_access("t"):
        row = OutgoingEmail.objects.get()
    assert row.sent_by == board and row.provider_message_id == "1abcDE-000001-zz"
    (send,) = _rows()
    assert send.reference == "1abcDE-000001-zz" and send.service == "SMTP2Go"
    assert send.about == "Neighbor acknowledgment request #5"
    assert send.state == sends.WAITING and "waiting" in send.label


def test_the_portals_own_sends_say_so(fake):
    send_mail("S", "B", None, [TO])
    (send,) = _rows()
    assert send.by == "The portal (background task)"


def test_a_delivery_report_confirms_it(fake):
    send_mail("S", "B", None, [TO])
    with system_access("t"):
        row = OutgoingEmail.objects.get()
        EmailDelivery.objects.create(
            outgoing=row,
            provider_message_id=row.provider_message_id,
            address_hash=bounces.address_hash(TO),
            kind="delivered",
            occurred_at=timezone.now(),
            dedupe="d1",
        )
    (send,) = _rows()
    assert send.state == sends.CONFIRMED and send.label == "Delivered" and send.reported_at


@pytest.mark.parametrize(
    "kind,state,words",
    [
        ("hard", sends.FAILED, "Not delivered"),
        ("soft", sends.WAITING, "Bounced for now"),
    ],
    ids=["hard", "soft"],
)
def test_a_bounce_is_never_shown_as_confirmed(fake, kind, state, words):
    send_mail("S", "B", None, [TO])
    with system_access("t"):
        row = OutgoingEmail.objects.get()
        EmailDelivery.objects.create(
            outgoing=row,
            provider_message_id=row.provider_message_id,
            address_hash=bounces.address_hash(TO),
            kind=kind,
            occurred_at=timezone.now(),
            dedupe="b1",
        )
    (send,) = _rows()
    assert send.state == state and words in send.label
    assert send.flagged == (kind == "hard")


def test_no_report_after_a_day_is_flagged(fake):
    send_mail("S", "B", None, [TO])
    later = timezone.now() + datetime.timedelta(hours=sends.EMAIL_CONFIRM_HOURS + 1)
    with time_machine.travel(later, tick=False):
        (send,) = _rows()
    assert send.state == sends.UNCONFIRMED and send.flagged
    assert send.label == "Not confirmed by SMTP2Go"


def test_plain_smtp_gives_no_reports_and_is_not_flagged(settings):
    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    send_mail("S", "B", None, [TO])
    later = timezone.now() + datetime.timedelta(days=2)
    with time_machine.travel(later, tick=False):
        (send,) = _rows()
    assert send.state == sends.UNTRACKED and not send.flagged


def test_a_refused_send_is_recorded_one_by_one(fake):
    board = make_member(board=True)
    fake.status["email/send"] = 503
    with _as(board), portal_email.mail_about("arc_signoff", 9):
        assert send_mail("S", "B", None, [TO], fail_silently=True) == 0
    with system_access("t"):
        failure = EmailSendFailure.objects.get()
        assert not OutgoingEmail.objects.exists()
    assert failure.reason == "server" and failure.sent_by == board
    assert failure.about == "arc_signoff:9"
    assert TO not in failure.address_hashes and failure.address_hashes
    (send,) = _rows()
    assert send.state == sends.FAILED and send.flagged and "refused" in send.label


def test_the_failure_record_is_append_only(fake):
    from core.append_only import AppendOnlyError

    fake.status["email/send"] = 503
    send_mail("S", "B", None, [TO], fail_silently=True)
    with system_access("t"):
        row = EmailSendFailure.objects.get()
        with pytest.raises(AppendOnlyError):
            row.delete()


def test_the_page_is_for_the_board_manager_and_auditor(client, fake):
    board = make_member(board=True)
    with _as(board):
        send_mail("S", "B", None, [TO])
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse("sends")).status_code in (403, 404)
    for who in (board, make_member(roles=[Role.MANAGER]), make_member(roles=[Role.AUDITOR])):
        client.force_login(who)
        page = client.get(reverse("sends")).content.decode()
        assert 'data-testid="send-row"' in page and "1abcDE-000001-zz" in page
        assert TO not in page  # addresses are never kept or shown
    client.force_login(board)
    response = client.get(reverse("sends") + "?export=csv")
    assert response.status_code == 200 and b"1abcDE-000001-zz" in response.content
    assert AuditEvent.objects.filter(action="list.exported", metadata__list="sends").exists()


def test_the_daily_reconciliation_is_audited(fake):
    fake.status["email/send"] = 503
    send_mail("S", "B", None, [TO], fail_silently=True)
    counts = sends.reconcile()
    assert counts["failed"] == 1 and counts["emails"] == 1
    event = AuditEvent.objects.get(action="comms.sends_reconciled")
    assert event.metadata == counts


def test_neighbor_asks_show_who_sent_them_on_the_arc_request(
    client, fake, settings, django_capture_on_commit_callbacks
):
    from arc import services as arc
    from arc import signoffs
    from community.tests.factories import days_ago
    from documents.attachments import attach
    from documents.tests.helpers import pdf

    settings.PORTAL_BASE_URL = "https://portal.example.com"
    applicant_lot, neighbor_lot = LotFactory(), LotFactory()
    board = make_member(board=True)
    applicant = make_member(lots=[applicant_lot], since=days_ago(400))
    make_member(lots=[neighbor_lot], email=TO)
    signoffs.set_neighbors(applicant_lot, left=neighbor_lot, actor=board)
    req = arc.create_request(
        lot=applicant_lot, title="Rear fence", description="4 ft aluminum", actor=applicant
    )
    attach(req, pdf("plans.pdf"), actor=applicant)
    signoffs.prepare_signoffs(req, actor=applicant)
    arc.ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    with _as(board), django_capture_on_commit_callbacks(execute=True):
        sent = signoffs.send_signoffs(req, actor=board)
    assert sent["portal"] == 1
    with system_access("t"):
        row = OutgoingEmail.objects.get()
    assert row.about.startswith("arc_signoff:") and row.sent_by == board
    client.force_login(board)
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="signoff-sends"' in page and "1abcDE-000001-zz" in page
    client.force_login(applicant)
    page = client.get(reverse("arc_detail", args=[req.pk])).content.decode()
    assert 'data-testid="signoff-sends"' not in page  # never the homeowner's side


def test_delivery_status_for_one_record_keeps_working(fake):
    with portal_email.mail_about("arc_decision", 3):
        send_mail("S", "B", None, [TO])
    (row,) = delivery.status_for("arc_decision:3")
    assert row["status"] == delivery.PENDING
    assert [s.about_key for s in sends.for_about("arc_decision:3")] == ["arc_decision:3"]


def test_sends_about_a_matter_you_are_recused_from_are_masked(
    fake, settings, django_capture_on_commit_callbacks
):
    """0.109.0 review EXP-005: the applicant on the board sees a neighbor ask
    about their own request only as a send; another member sees it whole."""
    from arc import services as arc
    from arc import signoffs
    from community.tests.factories import days_ago
    from documents.attachments import attach
    from documents.tests.helpers import pdf

    settings.PORTAL_BASE_URL = "https://portal.example.com"
    lot, neighbor_lot = LotFactory(), LotFactory()
    applicant = make_member(board=True, lots=[lot], since=days_ago(400))
    other = make_member(board=True)
    make_member(lots=[neighbor_lot], email=TO)
    signoffs.set_neighbors(lot, left=neighbor_lot, actor=other)
    req = arc.create_request(lot=lot, title="Shed", description="8x10", actor=applicant)
    attach(req, pdf("plans.pdf"), actor=applicant)
    signoffs.prepare_signoffs(req, actor=applicant)
    arc.ArcRequest.objects.unscoped("t").filter(pk=req.pk).update(state="neighbors")
    req.refresh_from_db()
    with _as(other), django_capture_on_commit_callbacks(execute=True):
        signoffs.send_signoffs(req, actor=other)
    (mine,) = sends.withhold_recused(applicant, _rows())
    (theirs,) = sends.withhold_recused(other, _rows())
    assert theirs.reference == "1abcDE-000001-zz" and theirs.about_key
    assert mine.about == "A matter you are recused from"
    assert not mine.reference and not mine.by and not mine.about_key


def test_a_plain_smtp_batch_that_stopped_part_way_is_not_called_refused(settings, monkeypatch):
    """0.109.0 review BUG-004: which of the batch went is not known."""
    from django.core.mail import EmailMessage, get_connection

    settings.EMAIL_BACKEND = "core.email.RedirectingBackend"
    settings.EMAIL_PROVIDER = "smtp"
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    from django.core.mail.backends import locmem

    def boom(self, messages):
        raise OSError("connection dropped")

    monkeypatch.setattr(locmem.EmailBackend, "send_messages", boom)
    msgs = [EmailMessage("S", "B", None, [f"n{i}@example.com"]) for i in range(2)]
    get_connection(fail_silently=True).send_messages(msgs)
    rows = [r for r in _rows() if r.state == sends.FAILED]
    assert rows and all(r.label == sends.SMTP_PARTIAL_WORDS for r in rows)


def test_owner_notices_and_their_letters_about_your_home_are_masked():
    """Aikido #55: an owner notice to only some homes, and the paper mailing
    that carries it, are a board member's own matter when their home is one
    of them; a member of another home sees them whole."""
    from comms.models import (
        CommunicationKind,
        CommunicationRelease,
        Mailing,
        MailingAudience,
        MailingKind,
        OwnerCommunication,
    )
    from community.tests.factories import days_ago

    lot = LotFactory()
    mine = make_member(board=True, lots=[lot], since=days_ago(400))
    other = make_member(board=True)
    with system_access("t"):
        comm = OwnerCommunication.objects.create(
            kind=CommunicationKind.ANNOUNCEMENT,
            subject="Notice",
            body="b",
            notice_date=timezone.localdate(),
            matter_lot_ids=[lot.pk],
        )
        mailing = Mailing.objects.create(
            kind=MailingKind.values[0],
            subject="Notice",
            body="b",
            audience=MailingAudience.values[0],
            groups=[{"lot": lot.pk, "people": []}],
            homes_count=1,
            letters_count=1,
            letter_date=timezone.localdate(),
        )
        CommunicationRelease.objects.create(communication=comm, mailing=mailing)

    def rows():
        now = timezone.now()
        return [
            sends.Send(
                channel=ch,
                at=now,
                what="x",
                about="x",
                to="Home",
                by="B",
                service="s",
                reference="ref",
                state=sends.CONFIRMED,
                label="",
                about_key=key,
            )
            for ch, key in (("email", f"owner_comm:{comm.pk}"), ("mail", f"mailing:{mailing.pk}"))
        ]

    for row in sends.withhold_recused(mine, rows()):
        assert row.about == "A matter you are recused from" and not row.reference
    for row in sends.withhold_recused(other, rows()):
        assert row.reference == "ref" and row.about_key

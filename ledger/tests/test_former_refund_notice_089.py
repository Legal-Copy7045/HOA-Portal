"""0.89.0: a refund check for the credit left on a dormant account tells its
former owners: an email to those who chose email for notices (D183); the
others get no separate letter (owner 2026-12-09): the check is mailed to them
and its memo and stub say "Refund of your account credit, <home>". Never a
card, bank or account number; the buyer hears nothing.
Dates are frozen."""

import datetime
import logging
from unittest import mock

import pytest
import time_machine
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from comms.models import Mailing
from community import services as community
from community.models import Account, ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import disbursements as disb
from ledger import services
from ledger.models import DisbursementLine

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 18, 15, 0, tzinfo=datetime.UTC)
FORWARD = "9 Elsewhere Road\nSomewhere, PA 17000"


@pytest.fixture(autouse=True)
def frozen():
    with time_machine.travel(NOW, tick=False):
        yield


def _consent(person, yes=True):
    with system_access("test"):
        ContactProfile.objects.update_or_create(
            person=person,
            defaults={"electronic_notice_consent": yes, "consent_changed_at": timezone.now()},
        )


@pytest.fixture
def w():
    today = timezone.localdate()
    lot = LotFactory(street_address="14 Juniper Court")
    seller = make_member(email="seller089@example.com", lots=[lot])
    board = make_member(board=True)
    services.record_payment(
        lot=lot,
        amount_cents=12345,
        received_on=today - datetime.timedelta(days=10),
        reference="77",
        actor=board,
    )
    buyer = make_member(email="buyer089@example.com")
    with system_access("test"):
        seller_person = Person.objects.get(user=seller)
        buyer_person = Person.objects.get(user=buyer)
    with mock.patch("community.tasks.notify_board.defer"):
        community.transfer_lot(
            lot,
            new_owners=[buyer_person],
            transfer_date=today - datetime.timedelta(days=2),
            actor=SYSTEM,
        )
    with system_access("test"):
        closed = Account.objects.get(lot=lot, closed_on__isnull=False)
    manager = make_member(roles=[Role.MANAGER])
    batch = disb.propose_refund(
        account=closed, amount_cents=12345, forwarding_address=FORWARD, actor=manager
    )
    disb.approve(batch, actor=board)
    return {
        "lot": lot,
        "seller": seller,
        "seller_person": seller_person,
        "buyer": buyer,
        "closed": closed,
        "batch": batch,
        "board": board,
        "manager": manager,
        "owner": make_member(lots=[LotFactory()]),
    }


def _issue(w, captured, number="2201"):
    with captured(execute=True):
        (check,) = disb.issue_checks(
            w["batch"], first_number=number, issued_on=timezone.localdate(), actor=w["manager"]
        )
    return check


def _refund_mail():
    return [m for m in mail.outbox if "Your refund for your former home" in m.subject]


def test_a_former_owner_who_chose_email_is_emailed(w, django_capture_on_commit_callbacks, caplog):
    _consent(w["seller_person"])
    mail.outbox = []
    with caplog.at_level(logging.INFO):
        check = _issue(w, django_capture_on_commit_callbacks)
    (message,) = _refund_mail()
    assert message.to == ["seller089@example.com"]
    assert "14 Juniper Court" in message.subject
    assert "$123.45" in message.body and "check #2201" in message.body
    assert "November 18, 2026" in message.body
    # Never a card or bank number, never the address it was mailed to.
    for words in ("routing", "account number", "card", "Elsewhere Road"):
        assert words not in message.body
    # The buyer hears nothing; no paper letter (the check is mailed anyway).
    assert all("buyer089@example.com" not in m.to for m in mail.outbox)
    with system_access("test"):
        assert not Mailing.objects.exists()
    event = AuditEvent.objects.get(action="ledger.former_owner_refund_told")
    assert event.metadata == {
        "account_id": w["closed"].pk,
        "check_id": check.pk,
        "emailed": 1,
        "by_check_only": 0,
    }
    assert "seller089" not in caplog.text and "Juniper" not in str(event.metadata)


def test_without_email_consent_the_check_itself_says_what_it_is(
    w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"], yes=False)
    mail.outbox = []
    check = _issue(w, django_capture_on_commit_callbacks)
    assert _refund_mail() == []
    with system_access("test"):
        assert not Mailing.objects.exists()  # no separate letter
        (line,) = DisbursementLine.objects.filter(batch=w["batch"]).select_related(
            "batch", "lot", "account"
        )
    memo = disb.memo_for(line)
    assert memo == "Refund of your account credit, 14 Juniper Court"
    assert w["closed"].number not in memo
    assert "Elsewhere Road" in check.mail_to  # the check goes where the refund said
    event = AuditEvent.objects.get(action="ledger.former_owner_refund_told")
    assert event.metadata["emailed"] == 0 and event.metadata["by_check_only"] == 1


def test_the_printed_refund_check_carries_the_memo_and_no_account_number(w):
    with system_access("test"):
        (line,) = DisbursementLine.objects.filter(batch=w["batch"]).select_related(
            "batch", "lot", "account"
        )
    captured = {}

    def fake_page(settings, **kw):
        captured.update(kw)
        return []

    with (
        mock.patch.object(disb, "check_page", fake_page),
        mock.patch("core.pdf.render_positioned", return_value=b"%PDF"),
    ):
        disb.checks_pdf(w["batch"], on=timezone.localdate(), actor=w["manager"])
    assert captured["memo"] == "Refund of your account credit, 14 Juniper Court"
    assert w["closed"].number not in captured["stub"]
    assert line.lot.label in captured["stub"]


def test_a_refund_to_a_current_owner_tells_no_former_owner(django_capture_on_commit_callbacks):
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    lot = LotFactory(street_address="15 Juniper Court")
    make_member(lots=[lot])
    services.record_payment(
        lot=lot, amount_cents=5000, received_on=timezone.localdate(), reference="1", actor=board
    )
    with system_access("test"):
        account = Account.objects.active().get(lot=lot)
    batch = disb.propose_refund(account=account, amount_cents=5000, actor=manager)
    disb.approve(batch, actor=board)
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        disb.issue_checks(batch, first_number="2301", issued_on=timezone.localdate(), actor=manager)
    assert _refund_mail() == []
    assert not AuditEvent.objects.filter(action="ledger.former_owner_refund_told").exists()


def test_only_those_allowed_issue_the_check_and_a_refusal_tells_nobody(
    w, django_capture_on_commit_callbacks
):
    _consent(w["seller_person"])
    mail.outbox = []
    with django_capture_on_commit_callbacks(execute=True):
        for who in ("owner", "seller", "buyer"):
            with pytest.raises((PermissionDenied, disb.DisbursementError)):
                disb.issue_checks(
                    w["batch"],
                    first_number="2401",
                    issued_on=timezone.localdate(),
                    actor=w[who],
                )
    assert _refund_mail() == []


def test_the_dormant_account_stays_out_of_reach_of_other_owners(w, client):
    client.force_login(w["owner"])
    response = client.get(reverse("lot_detail", args=[w["lot"].pk]))
    assert response.status_code == 404

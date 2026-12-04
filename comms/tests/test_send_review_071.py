"""Security review of 0.71.0 part A2 (send owner PDFs; the print-and-mail
send on the background worker). Fictional data.

* A printed invitation's one-time code is made when the letter is printed
  for mailing. Once that letter has gone (sent through the service, marked
  mailed or closed) or while the worker is sending it, opening the letters
  PDF again (a GET) must not replace the code: the code in the envelope
  would stop working.
* A collection case or payment plan that stayed with the former owners'
  account after a sale is never sent to the buyers: the arrears are the
  former owners'."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import papermail, sendable
from comms.tests.test_document_send import _mailing, letters_on, service, w  # noqa: F401
from community import services as community
from community.tests.factories import PersonFactory
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _invitation(person):
    from accounts.models import Invitation

    with system_access("t"):
        return Invitation.objects.get(person=person)


# --- Printed invitations: the mailed code stays the one that works --------------------------


def test_reopening_the_letters_after_the_service_sent_them_keeps_the_code(
    w,  # noqa: F811
    letters_on,  # noqa: F811
    service,  # noqa: F811
):
    from accounts import rollout

    rollout.mail_letters([w["nora"].pk], actor=w["board"])
    mailed = _invitation(w["nora"]).token_hash
    assert mailed
    mailing = _mailing()
    papermail.letters_pdf(mailing, duplex=False)
    assert _invitation(w["nora"]).token_hash == mailed


def test_reopening_the_letters_after_marking_them_mailed_keeps_the_code(
    w,  # noqa: F811
    letters_on,  # noqa: F811
    client,
):
    client.force_login(w["board"])
    client.post(reverse("rollout_letters_mail"), {"person": [w["nora"].pk]})
    mailing = _mailing()
    papermail.letters_pdf(mailing, duplex=False)  # printed: the code is made
    printed = _invitation(w["nora"]).token_hash
    assert printed
    papermail.record_mailed(mailing, actor=w["board"], mailed_on=timezone.localdate())
    data, _n = papermail.letters_pdf(mailing, duplex=False)
    assert data
    assert _invitation(w["nora"]).token_hash == printed


def test_the_letters_pdf_while_the_worker_sends_keeps_the_code(
    w,  # noqa: F811
    letters_on,  # noqa: F811
    service,  # noqa: F811
    monkeypatch,
):
    from accounts import rollout
    from comms import service_send

    # Nothing goes to the worker yet: the send stays pending.
    monkeypatch.setattr(service_send, "defer", lambda send_id: None)
    monkeypatch.setattr(papermail, "receipt_wanted", lambda m: False)
    with system_access("t"):
        from accounts import services as account_services
        from accounts.models import InvitationChannel

        inv = account_services.create_invitation(
            person=w["nora"],
            actor=w["board"],
            send_email=False,
            channel=InvitationChannel.PAPER,
        )
    from comms import document_send

    document_send.send(
        "invitation",
        str(inv.pk),
        channel=document_send.MAIL,
        actor=w["board"],
        prepared=True,
        background=True,
    )
    mailing = _mailing()
    assert service_send.pending(mailing) is not None
    before = _invitation(w["nora"]).token_hash
    papermail.letters_pdf(mailing, duplex=False)
    assert _invitation(w["nora"]).token_hash == before
    assert rollout


# --- After a sale: the former owners' arrears never go to the buyers ------------------------


def _case_before_sale(w):  # noqa: F811
    from ledger import services as ledger
    from ledger.models import CollectionCase

    ledger.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=30000,
        description="Arrears",
        posted_on=timezone.localdate() - datetime.timedelta(days=90),
        actor=SYSTEM,
    )
    case = ledger.open_case(lot=w["lot"], actor=w["board"])
    with system_access("t"):
        CollectionCase.objects.filter(pk=case.pk).update(
            opened_at=timezone.now() - datetime.timedelta(days=30)
        )
        case.refresh_from_db()
    return case


def _sell(w):  # noqa: F811
    buyer = PersonFactory(display_name="Bo Buyer")
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer], transfer_date=timezone.localdate(), actor=SYSTEM
    )


def test_a_collection_notice_of_a_case_from_before_the_sale_is_not_sent(w):  # noqa: F811
    case = _case_before_sale(w)
    assert sendable.collection_notice(f"{case.pk}-first", w["board"]) is not None
    _sell(w)
    assert sendable.collection_notice(f"{case.pk}-first", w["board"]) is None


def test_a_payment_plan_from_before_the_sale_is_not_sent(w):  # noqa: F811
    from ledger import payment_plans

    case = _case_before_sale(w)
    first = timezone.localdate() + datetime.timedelta(days=5)
    plan = payment_plans.prepare(
        case,
        installments=[(first, 10000), (first + datetime.timedelta(days=30), 20000)],
        start_on=timezone.localdate(),
        actor=w["manager"],
    )
    assert sendable.payment_plan(str(plan.pk), w["board"]) is not None
    _sell(w)
    assert sendable.payment_plan(str(plan.pk), w["board"]) is None

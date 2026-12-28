"""Full review 12-28 (reviewer 1): the co-owner who set up automatic payments leaves the
deed; the other owner stays. Fictional data only."""

import datetime

import pytest
from django.core import mail

from community import services as community
from community.models import Account, Person
from community.tests.factories import make_member
from core.scoping import system_access
from ledger import services as ledger
from payments import autopay
from payments.models import AlertKind, PaymentAlert
from payments.tests import test_autopay as ta

pytestmark = pytest.mark.django_db


def test_the_owner_who_stays_is_told_when_the_payers_autopay_ends(
    client, aw, django_capture_on_commit_callbacks
):
    lot, payer = aw["lot"], aw["owner"]
    stays = make_member(email="robin.stays@example.org")
    with system_access("t"):
        payer_person = Person.objects.get(user=payer)
        stays_person = Person.objects.get(user=stays)
    ta._enrol(client, aw)  # the payer's card
    # The deed gains Robin, then the payer leaves it (a divorce): the household carries on.
    community.transfer_lot(lot, new_owners=[payer_person, stays_person], actor=aw["board"])
    community.transfer_lot(lot, new_owners=[stays_person], actor=aw["board"])
    with system_access("t"):
        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    print(
        "accounts:",
        list(Account.objects.unscoped("t").filter(lot=lot).values_list("number", "closed_on")),
    )
    print("state before the due day:", autopay.state(account.pk).status)
    print("statement line:", autopay.statement_line(account))
    client.force_login(stays)
    page = client.get("/my-account/", follow=True).content.decode()
    print(
        "My account says on:",
        "auto-pay is on" in page.lower() or "automatic payment" in page.lower(),
    )
    ta._post_dues(aw)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        n = autopay.charge_due(aw["due"])
    print("charged:", n, "intents:", len(ta._intent_posts(aw["fake"])))
    print(
        "state after:", autopay.state(account.pk).status, [e.code for e in ta._events("cancelled")]
    )
    print("mail:", [(m.to, m.subject) for m in mail.outbox])
    with system_access("t"):
        alerts = (
            list(PaymentAlert.objects.values_list("kind", "detail"))
            if hasattr(PaymentAlert, "detail")
            else list(PaymentAlert.objects.values_list("kind", flat=True))
        )
    print("alerts:", alerts)
    told = [m for m in mail.outbox if "robin.stays@example.org" in m.to]
    assert told or alerts, (
        "automatic payments ended without a word to the owner who stays or the board"
    )

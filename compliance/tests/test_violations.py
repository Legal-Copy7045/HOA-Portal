from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from compliance import services
from compliance.models import Violation, ViolationState
from core.tests.pdftext import pdf_text
from core.workflow import WorkflowError

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    board = make_member(board=True)
    community.set_rule(
        key="violation.cure_days", value="14", citation="Declaration §11.2", actor=board
    )
    manager = make_member(roles=[Role.MANAGER])
    return {
        "board": board,
        "manager": manager,
        "lot": lot,
        "owner": make_member(lots=[lot]),
        "other": make_member(lots=[LotFactory()]),
        "v": services.report(lot=lot, category="trash", description="Bins at curb", actor=manager),
    }


def test_notice_sets_cure_date_and_letter_cites_rule(w):
    v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    assert v.cure_by == timezone.localdate() + timedelta(days=14)
    letter = services.notice_letter(v)
    assert letter.startswith(b"%PDF") and b"No fine has been assessed" in letter


def test_owner_responds_others_cannot(w):
    services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    with pytest.raises(WorkflowError):
        services.respond(w["v"], text="Not mine", actor=w["other"])
    services.respond(w["v"], text="Moved them today", actor=w["owner"])
    w["v"].refresh_from_db()
    assert w["v"].state == ViolationState.RESPONDED


def test_only_board_decides_and_needs_a_note(w):
    services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    with pytest.raises(PermissionDenied):
        services.VIOLATION.apply(w["v"], "dismiss", actor=w["manager"], note="x")
    with pytest.raises(WorkflowError, match="note"):
        services.VIOLATION.apply(w["v"], "dismiss", actor=w["board"])
    services.VIOLATION.apply(w["v"], "dismiss", actor=w["board"], note="Collected same day")


def test_owners_see_only_their_lot(client, w):
    # Not before notice is sent: a reported violation is internal (review A7).
    assert not Violation.objects.for_user(w["owner"]).exists()
    services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    assert list(Violation.objects.for_user(w["owner"])) == [w["v"]]
    assert not Violation.objects.for_user(w["other"]).exists()
    client.force_login(w["other"])
    assert client.get(reverse("violation_detail", args=[w["v"].pk])).status_code == 404


def test_owners_cannot_report():
    with pytest.raises(PermissionDenied):
        services.report(
            lot=LotFactory(),
            category="trash",
            description="x",
            actor=make_member(lots=[LotFactory()]),
        )


def test_notice_letter_names_the_address_with_the_lot_number(w):
    v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    lot = w["lot"]
    assert f"{lot.street_address} (Lot {lot.number})" in pdf_text(services.notice_letter(v))


def test_a_former_owners_notice_never_names_the_buyers_or_their_address(client, w):
    """SEC-001 (0.58.0 review): the notice is addressed to the owners of
    record when it was sent, so a former owner downloading their era's notice
    again after the sale sees no buyer name or mailing address."""
    import datetime

    from community.models import ContactProfile, Person
    from community.tests.factories import PersonFactory, days_ago
    from core.policy import SYSTEM
    from core.scoping import system_access

    v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    with system_access("test"):
        ten = timezone.now() - datetime.timedelta(days=10)
        Violation.objects.filter(pk=v.pk).update(noticed_at=ten, created_at=ten)
        seller = Person.objects.get(user=w["owner"])
        buyer = PersonFactory(display_name="Quinn Buyer")
        ContactProfile.objects.create(
            person=buyer,
            mail_to_home=False,
            mail_street="88 Faraway Road",
            mail_city="Elsewhere",
            mail_state="PA",
            mail_zip="19999",
        )
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer], transfer_date=days_ago(1), actor=SYSTEM
    )
    client.force_login(w["owner"])
    r = client.get(reverse("violation_letter", args=[v.pk]))
    assert r.status_code == 200
    text = pdf_text(b"".join(r.streaming_content) if r.streaming else r.content)
    assert "Quinn Buyer" not in text and "Faraway" not in text
    assert seller.display_name in text and w["lot"].street_address in text


def test_a_notice_sent_after_the_sale_is_the_buyers_not_the_sellers(client, w):
    """CodeRabbit sweep (scoping): a violation reported before a sale and
    noticed after it belongs to the buyer's era; the seller can't open it
    (its letter would name the buyer and their mailing address)."""
    import datetime

    from community.models import Person
    from community.tests.factories import days_ago
    from core.policy import SYSTEM
    from core.scoping import system_access

    with system_access("test"):
        Violation.objects.filter(pk=w["v"].pk).update(
            created_at=timezone.now() - datetime.timedelta(days=10)
        )
    buyer = make_member()
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer_person], transfer_date=days_ago(3), actor=SYSTEM
    )
    v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    services.VIOLATION.apply(v, "dismiss", actor=w["board"], note="Fixed at once")
    assert not Violation.objects.for_user(w["owner"]).filter(pk=v.pk).exists()
    assert Violation.objects.for_user(buyer).filter(pk=v.pk).exists()
    # Listed among the buyer's home documents too (0.157.0 review).
    from documents import home_documents

    letter = reverse("violation_letter", args=[v.pk])
    lists = {}
    for who in (buyer, w["owner"]):
        lists[who] = [
            d.url for d in home_documents._violations(home_documents.View(who, w["lot"], False))
        ]
    assert letter in lists[buyer] and letter not in lists[w["owner"]]
    client.force_login(w["owner"])
    assert client.get(reverse("violation_letter", args=[v.pk])).status_code == 404


def test_a_buyer_does_not_read_the_sellers_earlier_messages_on_a_carried_notice(w):
    """CodeRabbit sweep (templates-3): an unresolved notice sent again to the
    buyer never shows them the seller's messages from before the sale; the
    board still reads the whole thread."""
    import datetime

    from comms import threads
    from comms.models import ThreadMessage
    from community.models import Person
    from community.tests.factories import days_ago
    from core.policy import SYSTEM
    from core.scoping import system_access

    v = services.VIOLATION.apply(w["v"], "send_notice", actor=w["manager"])
    earlier = timezone.now() - datetime.timedelta(days=10)
    # The row is append-only, so post it with an earlier time instead of moving it.
    field = ThreadMessage._meta.get_field("created_at")
    with mock.patch.object(field, "get_default", lambda: earlier):
        threads.post("violation", v, body="The bins are the tenant's", actor=w["owner"])
    with system_access("test"):
        Violation.objects.filter(pk=v.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=12),
            noticed_at=timezone.now() - datetime.timedelta(days=11),
        )
    buyer = make_member()
    with system_access("test"):
        buyer_person = Person.objects.get(user=buyer)
    community.transfer_lot(
        lot=w["lot"], new_owners=[buyer_person], transfer_date=days_ago(3), actor=SYSTEM
    )
    # Review 12-25 (#706): the notice was the seller's, so the buyer sees
    # nothing until the board sends them a notice of their own.
    assert not Violation.objects.for_user(buyer).filter(pk=v.pk).exists()
    # The seller keeps their own message meanwhile (SIR-001).
    as_seller = Violation.objects.for_user(w["owner"]).get(pk=v.pk)
    seller_bodies = [m.body for m in threads.messages_for("violation", as_seller, w["owner"])]
    assert seller_bodies == ["The bins are the tenant's"]
    with system_access("test"):
        again = Violation.objects.get(pk=v.pk)
    assert again.state == ViolationState.OPEN and again.cure_by is None
    services.VIOLATION.apply(again, "send_notice", actor=w["manager"])
    seen = Violation.objects.for_user(buyer).get(pk=v.pk)
    assert threads.messages_for("violation", seen, buyer) == []
    threads.post("violation", seen, body="Moved them today", actor=buyer)
    bodies = [m.body for m in threads.messages_for("violation", seen, buyer)]
    assert bodies == ["Moved them today"]
    board_bodies = {m.body for m in threads.messages_for("violation", v, w["board"])}
    assert board_bodies == {"The bins are the tenant's", "Moved them today"}

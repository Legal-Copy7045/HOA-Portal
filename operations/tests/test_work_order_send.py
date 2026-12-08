"""Send Work Order to Vendor (owner 2026-11-30): the work order as a PDF,
emailed to the vendor with the PDF attached; each send recorded append-only;
no homeowner contact unless asked; a typed address when the vendor has none
(saved on the vendor's record when ticked, the default)."""

import pytest
from django.core import mail
from django.db import connection
from django.urls import reverse

from audit.models import AuditEvent
from community.models import ContactMethod, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from operations import services
from operations import work_order_send as wos
from operations.models import Vendor, WorkOrderSend

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    lot = LotFactory()
    owner = make_member(lots=[lot])
    board = make_member(board=True)
    vendor = services.save_vendor(
        name="Example Plumbing (demo)", email="jobs@plumbing.example", actor=board
    )
    bare = services.save_vendor(name="No Email Roofing (demo)", actor=board)
    req = services.submit_request(
        lot=lot,
        request_type="maintenance",
        subject="Leaking curb valve",
        description="Water at the curb.",
        actor=owner,
    )
    wo = services.request_to_work_order(req, actor=board)
    services.set_work_order_vendor(wo, vendor, actor=board)
    with system_access("test"):
        ContactMethod.objects.create(person=owner.person, kind="phone", value="555-0100")
    return {"lot": lot, "owner": owner, "board": board, "vendor": vendor, "bare": bare, "wo": wo}


def _audit(action):
    with system_access("test"):
        return list(AuditEvent.objects.filter(action=action))


def test_pdf_names_the_work_and_never_the_owner_by_default(w):
    data = wos.work_order_pdf(w["wo"])
    assert data.startswith(b"%PDF")
    text = pdf_text(data)
    assert f"WO-{w['wo'].pk}" in text and "Leaking curb valve" in text
    assert w["lot"].label in text  # where: the home's address
    assert w["owner"].person.display_name not in text and "555-0100" not in text


def test_owner_contact_only_when_asked(w):
    text = pdf_text(wos.work_order_pdf(w["wo"], include_owner_contact=True))
    assert w["owner"].person.display_name in text and "555-0100" in text


def test_send_emails_the_vendor_with_the_pdf_and_records_it(client, w):
    client.force_login(w["board"])
    response = client.post(reverse("work_order_send", args=[w["wo"].pk]))
    assert response.status_code == 302
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == ["jobs@plumbing.example"]
    (name, data, kind) = message.attachments[0]
    # No approved estimate: a request for quote (0.60).
    assert name == f"request-for-quote-WO-{w['wo'].pk}.pdf" and kind == "application/pdf"
    assert data.startswith(b"%PDF")
    sent = WorkOrderSend.objects.get()
    assert sent.vendor == w["vendor"] and not sent.included_owner_contact
    assert sent.sent_by_role == "board member"
    events = _audit("work_order.sent_to_vendor")
    assert len(events) == 1
    blob = str(events[0].metadata)
    assert "@" not in blob and "555" not in blob
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert "Request for quote sent to Example Plumbing (demo)" in page
    assert "Send the request for quote again" in page


def test_send_again_is_a_new_record(w):
    wos.send_to_vendor(w["wo"], actor=w["board"])
    wos.send_to_vendor(w["wo"], actor=w["board"], include_owner_contact=True)
    assert WorkOrderSend.objects.count() == 2
    assert WorkOrderSend.objects.filter(included_owner_contact=True).count() == 1


def test_send_records_are_append_only(w):
    sent = wos.send_to_vendor(w["wo"], actor=w["board"])
    with pytest.raises(AppendOnlyError):
        sent.delete()
    with pytest.raises(Exception), connection.cursor() as cur:  # noqa: B017 - the DB trigger
        cur.execute("UPDATE operations_workordersend SET message_id = 'x'")


def test_no_email_shows_and_a_typed_address_sends_without_saving(client, w):
    services.set_work_order_vendor(w["wo"], w["bare"], actor=w["board"])
    client.force_login(w["board"])
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert "No email on record for No Email Roofing (demo)" in page
    # The save box is shown, ticked by default (owner 2026-11-30).
    assert 'name="save_email" value="1" checked' in page
    client.post(
        reverse("work_order_send", args=[w["wo"].pk]), {"to_address": "roof@roofing.example"}
    )
    assert mail.outbox[-1].to == ["roof@roofing.example"]
    sent = WorkOrderSend.objects.get()
    assert sent.typed_address and not sent.saved_to_vendor
    # EXP-002 (0.55.0 full check): where it went can be checked later, by the
    # address's keyed hash, never the address itself.
    from audit.models import AuditEvent
    from comms.bounces import address_hash

    assert sent.address_hash == address_hash("roof@roofing.example")
    event = AuditEvent.objects.get(action="work_order.sent_to_vendor")
    assert event.metadata["address_hash"] == sent.address_hash
    assert "roof@roofing" not in str(event.metadata)
    w["bare"].refresh_from_db()
    assert w["bare"].email == ""


def test_save_ticked_stores_the_email_on_the_vendor_audited(client, w):
    services.set_work_order_vendor(w["wo"], w["bare"], actor=w["board"])
    client.force_login(w["board"])
    client.post(
        reverse("work_order_send", args=[w["wo"].pk]),
        {"to_address": "roof@roofing.example", "save_email": "1"},
    )
    w["bare"].refresh_from_db()
    assert w["bare"].email == "roof@roofing.example"
    assert WorkOrderSend.objects.get().saved_to_vendor
    assert _audit("vendor.saved")


def test_save_refused_without_vendor_permission(w, monkeypatch):
    services.set_work_order_vendor(w["wo"], w["bare"], actor=w["board"])
    from core import policy

    real = policy.require

    def require(actor, permission, *a, **k):
        if permission == "vendor.manage":
            raise policy.PermissionDenied("no")
        return real(actor, permission, *a, **k)

    monkeypatch.setattr(wos, "require", require)
    monkeypatch.setattr(policy, "can", lambda actor, perm, *a, **k: perm != "vendor.manage")
    assert not wos.may_save_email(w["board"], w["bare"])
    with pytest.raises(policy.PermissionDenied):
        wos.send_to_vendor(
            w["wo"], actor=w["board"], to_address="roof@roofing.example", save_to_vendor=True
        )
    assert not mail.outbox and not WorkOrderSend.objects.exists()
    w["bare"].refresh_from_db()
    assert w["bare"].email == ""


def test_invalid_email_rejected_and_nothing_sent(w):
    services.set_work_order_vendor(w["wo"], w["bare"], actor=w["board"])
    with pytest.raises(wos.SendError, match="valid email"):
        wos.send_to_vendor(w["wo"], actor=w["board"], to_address="not an email")
    with pytest.raises(wos.SendError, match="No email on record"):
        wos.send_to_vendor(w["wo"], actor=w["board"])
    assert not mail.outbox and not WorkOrderSend.objects.exists()


def test_an_email_on_record_is_never_overwritten(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert "Send to a different address" in page and 'name="save_email"' not in page
    client.post(
        reverse("work_order_send", args=[w["wo"].pk]),
        {"to_address": "other@plumbing.example", "save_email": "1"},
    )
    assert not mail.outbox  # refused: the email on record changes only on the vendor's page
    wos.send_to_vendor(w["wo"], actor=w["board"], to_address="other@plumbing.example")
    assert mail.outbox[-1].to == ["other@plumbing.example"]
    vendor = Vendor.objects.get(pk=w["vendor"].pk)
    assert vendor.email == "jobs@plumbing.example"


def test_own_matter_refused(w):
    board_owner = make_member(board=True, lots=[w["lot"]])
    with pytest.raises(wos.SendError):
        wos.send_to_vendor(w["wo"], actor=board_owner)
    assert not mail.outbox and not WorkOrderSend.objects.exists()


@pytest.mark.parametrize("who", ["owner", "auditor", "sysadmin"])
def test_others_cannot_send_or_see_the_pdf(client, w, who):
    user = {
        "owner": w["owner"],
        "auditor": make_member(roles=[Role.AUDITOR]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }[who]
    client.force_login(user)
    response = client.post(reverse("work_order_send", args=[w["wo"].pk]))
    assert response.status_code in (302, 403, 404)
    assert not mail.outbox and not WorkOrderSend.objects.exists()
    assert client.get(reverse("work_order_pdf", args=[w["wo"].pk])).status_code in (403, 404)


def test_assign_and_send_opens_the_send_form(client, w):
    client.force_login(w["board"])
    response = client.post(
        reverse("work_order_detail", args=[w["wo"].pk]),
        {"vendor": w["vendor"].pk, "then": "send"},
    )
    assert response.url.endswith("#send")
    page = client.get(reverse("work_order_detail", args=[w["wo"].pk])).content.decode()
    assert "Assign and send to vendor" in page and "Send Work Order to Vendor" in page


def test_manager_may_send(w):
    manager = make_member(roles=[Role.MANAGER])
    wos.send_to_vendor(w["wo"], actor=manager)
    assert WorkOrderSend.objects.get().sent_by_role == "manager"


def test_with_work_orders_switched_off_the_send_pdf_and_files_answer_404(client, w):
    """Persona suite (B084): a switched-off feature's pages answer 404 for
    everyone; the send, its PDF preview and the files were outside the gate."""
    from core import features
    from core.policy import SYSTEM

    features.set_feature("work_orders", False, actor=SYSTEM)
    client.force_login(w["board"])
    assert client.post(reverse("work_order_send", args=[w["wo"].pk])).status_code == 404
    assert client.get(reverse("work_order_pdf", args=[w["wo"].pk])).status_code == 404
    assert client.get(reverse("work_order_file", args=[w["wo"].pk, 1])).status_code == 404
    assert not mail.outbox and not WorkOrderSend.objects.exists()
    features.set_feature("work_orders", True, actor=SYSTEM)
    assert client.get(reverse("work_order_pdf", args=[w["wo"].pk])).status_code == 200

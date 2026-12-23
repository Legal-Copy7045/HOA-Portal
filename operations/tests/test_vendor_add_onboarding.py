"""Add vendor sends the onboarding form (item 4, D79) and the vendor pages wear
the sign-in page's branding (item 5). Fictional data only."""

from __future__ import annotations

import io

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from community import branding
from community.models import Role
from community.tests.factories import LotFactory, make_member
from operations import vendor_onboarding as vo
from operations.models import OnboardingLink, OnboardingRound, RoundStatus, Vendor
from operations.tests.vendor_helpers import enable, send_open_link

pytestmark = pytest.mark.django_db

NEW = {
    "name": "Pond Pros (demo)",
    "email": "vendor@example.test",
    "services": "Pond care",
    "contact_name": "Pat Demo",
    "phone": "",
}


@pytest.fixture
def w(settings):
    enable(settings)
    return {
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
    }


def _post(client, **extra):
    return client.post(reverse("vendors"), {**NEW, **extra})


def test_add_vendor_offers_the_onboarding_form_ticked_by_default(w):
    client = Client()
    client.force_login(w["manager"])
    page = client.get(reverse("vendors")).content.decode()
    assert 'name="send_onboarding_form"' in page and "checked" in page
    assert 'name="vendor_type"' in page


def test_adding_with_the_form_creates_an_inactive_vendor_and_sends_the_link(w):
    client = Client()
    client.force_login(w["manager"])
    response = _post(client, send_onboarding_form="on", vendor_type="contractor")
    vendor = Vendor.objects.get(name=NEW["name"])
    assert response.status_code == 302 and response["Location"] == reverse(
        "vendor_detail", args=[vendor.pk]
    )
    assert vendor.active is False and vendor.contact_name == "Pat Demo"
    rnd = vendor.onboarding_rounds.get()
    assert rnd.status == RoundStatus.DRAFT
    send_open_link(rnd)  # the worker's step: the email goes to the vendor
    assert mail.outbox[-1].to == ["vendor@example.test"]
    assert "/vendor-form/start/" in mail.outbox[-1].body


def test_adding_without_the_box_ticked_waits_for_the_board(w):
    """D-VENDOR-APPROVAL: no way to add a vendor that is active unapproved."""
    client = Client()
    client.force_login(w["manager"])
    _post(client)
    vendor = Vendor.objects.get(name=NEW["name"])
    assert vendor.active is False and not vendor.onboarding_rounds.exists()
    assert vo.invoice_block_reason(vendor)
    page = client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Not approved yet" in page and "Continue without the form" in page
    assert any(f"Finish adding {vendor.name}" == i.title for i in vo.my_items(w["manager"]))
    assert "No W-9 on file" not in page  # nowhere to record one before approval
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    vo.cancel_round(rnd, actor=w["manager"])
    assert "Not approved yet" in vo.status_text(vendor)
    assert any(f"Finish adding {vendor.name}" == i.title for i in vo.my_items(w["manager"]))
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    assert not any(i.title.startswith("Finish adding") for i in vo.my_items(w["manager"]))
    vo.approve(rnd, actor=make_member(board=True))
    if vo.approvals_needed() > 1:
        vo.approve(rnd, actor=make_member(board=True))
    vendor.refresh_from_db()
    assert vo.is_active(vendor)


def test_a_contractor_added_without_the_box_ticked_waits_too(w):
    client = Client()
    client.force_login(w["manager"])
    _post(client, vendor_type="contractor")
    vendor = Vendor.objects.get(name=NEW["name"])
    assert vendor.active is False and vo.profile_of(vendor).vendor_type == "contractor"
    with pytest.raises(vo.OnboardingError, match="needs documents"):
        vo.submit_without_form(vendor, vendor_type="contractor", actor=w["manager"])


def test_vendors_already_active_stay_active(w):
    vendor = Vendor.objects.create(name="Long-standing Vendor (demo)")
    assert vo.is_active(vendor) and vo.invoice_block_reason(vendor) is None


def test_with_the_feature_off_adding_works_as_before(w):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": False})
    client = Client()
    client.force_login(w["manager"])
    _post(client)
    assert Vendor.objects.get(name=NEW["name"]).active is True


def test_the_form_needs_an_email_and_a_kind_of_work(w):
    client = Client()
    client.force_login(w["manager"])
    response = _post(client, send_onboarding_form="on", email="", vendor_type="")
    assert response.status_code == 200
    assert not Vendor.objects.filter(name=NEW["name"]).exists()
    body = response.content.decode()
    assert (
        "Add the vendor&#x27;s email so the form can be sent" in body
        or "so the form can be sent" in body
    )
    assert "Choose the type of work" in body


def test_without_the_server_key_the_vendor_is_not_half_added(w, settings):
    settings.VENDOR_DOCUMENT_KEY = ""
    client = Client()
    client.force_login(w["manager"])
    response = _post(client, send_onboarding_form="on", vendor_type="contractor")
    assert response.status_code == 200
    assert not Vendor.objects.filter(name=NEW["name"]).exists()
    assert b"Keys and connections" in response.content


def test_the_vendor_page_shows_status_with_resend_and_expire(w):
    client = Client()
    client.force_login(w["manager"])
    _post(client, send_onboarding_form="on", vendor_type="contractor")
    vendor = Vendor.objects.get(name=NEW["name"])
    rnd = vendor.onboarding_rounds.get()
    send_open_link(rnd)
    page = client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Onboarding" in page and "Link emailed" in page and "not opened yet" in page
    assert reverse("vendor_onboarding_action", args=[rnd.pk, "resend"]) in page
    assert reverse("vendor_onboarding_action", args=[rnd.pk, "cancel"]) in page
    client.post(reverse("vendor_onboarding_action", args=[rnd.pk, "resend"]))
    assert OnboardingLink.objects.filter(round=rnd).count() == 2
    client.post(reverse("vendor_onboarding_action", args=[rnd.pk, "cancel"]))
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.CANCELLED
    assert not OnboardingLink.objects.filter(round=rnd, ended_at__isnull=True).exists()


def test_an_existing_vendor_can_be_sent_the_form_later(w):
    client = Client()
    client.force_login(w["manager"])
    _post(client)  # added without the form
    vendor = Vendor.objects.get(name=NEW["name"])
    page = client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Send the onboarding form" in page
    client.post(
        reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "complete"]),
        {"vendor_type": "contractor"},
    )
    rnd = OnboardingRound.objects.get(vendor=vendor)
    send_open_link(rnd)
    assert mail.outbox[-1].to == ["vendor@example.test"]


def test_owners_get_no_onboarding_card_or_options(w):
    client = Client()
    client.force_login(w["owner"])
    assert client.get(reverse("vendors")).status_code in (403, 404)
    assert client.post(reverse("vendors"), {**NEW}).status_code in (403, 404)


def test_onboarding_options_hidden_while_the_feature_is_off(w):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": False})
    client = Client()
    client.force_login(w["manager"])
    assert b"send_onboarding_form" not in client.get(reverse("vendors")).content


# --- Item 5: the public pages use the sign-in page's branding ----------------------------


def test_the_public_vendor_form_shows_the_branding_background(w, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    out = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 120, 70)).save(out, "JPEG")
    upload = SimpleUploadedFile("bg.jpg", out.getvalue(), content_type="image/jpeg")
    board = make_member(board=True)
    image = branding.set_login_background(upload, actor=board)
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="",
        vendor_type="contractor",
        actor=w["manager"],
    )
    token = send_open_link(vendor.onboarding_rounds.get())
    client = Client()
    client.get(reverse("vendor_onboarding_start", args=[token]))
    page = client.get(reverse("vendor_onboarding_form"))
    body = page.content.decode()
    assert reverse("login_background_image", args=[image.pk]) in body
    assert "auth-bg" in body and "has-bg" in body
    assert "img-src 'self'" in page["Content-Security-Policy"]
    # Still nothing of the portal beyond the picture: no menu, no script.
    assert "<script" not in body and 'class="sidebar"' not in body


def test_the_onboarding_card_is_wide_on_a_desktop_and_full_width_on_a_phone():
    """A layout contract (no browser in the suite; the walkthrough measures it
    live): the card's max width is at least 700 px at a 1280 px viewport, two
    columns from 760 px, and it is not capped under 700 px."""
    import re
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    card = re.search(r"\.vendor-form \.auth-card \{ max-width: (\d+)px; \}", css)
    assert card and 700 <= int(card.group(1)) <= 900
    assert re.search(r"min-width: 760px\) \{ \.vf-grid \{ grid-template-columns: repeat\(2", css)
    assert re.search(r"max-width: 700px\) \{ \.vendor-form \.auth-card \{ max-width: none; \}", css)


@pytest.mark.parametrize("way", ["form", "online", "contractor"])
def test_no_tax_or_account_number_however_a_vendor_is_added(w, way):
    """Catch-up #548 (items 13 and 14)."""
    extra = {
        "form": {"send_onboarding_form": "on", "vendor_type": "contractor"},
        "online": {"vendor_type": "online"},
        "contractor": {"vendor_type": "contractor"},
    }[way]
    client = Client()
    client.force_login(w["manager"])
    for field in ("name", "address", "contact_name", "services"):
        for typed, words in (("12-3456789", "tax ID"), ("1234 5678 9012", "account numbers")):
            page = _post(client, **{**extra, field: f"Pond {typed}"})
            assert page.status_code == 200 and words in page.content.decode(), field
    assert not Vendor.objects.exists()


def test_an_older_vendors_name_is_checked_before_it_is_copied(w):
    vendor = Vendor.objects.create(name="Pond 12-3456789", active=True)
    with pytest.raises(vo.OnboardingError, match="tax ID"):
        vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])


def test_no_tax_number_when_a_vendors_details_are_changed(w):
    """0.172.2 review SIR-606: only what changes is checked."""
    vendor = Vendor.objects.create(name="Pond Care", services="Account 1234 5678 9012")
    client = Client()
    client.force_login(w["manager"])
    url = reverse("vendor_detail", args=[vendor.pk])
    kept = {"email": "", "phone": "", "services": vendor.services}
    page = client.post(url, {**kept, "name": "Pond 12-3456789"})
    assert page.status_code == 200 and "tax ID" in page.content.decode()
    assert client.post(url, {**kept, "name": "Pond Keepers"}).status_code == 302
    vendor.refresh_from_db()
    assert vendor.name == "Pond Keepers"


def _finish_items(w):
    return [i.title for i in vo.my_items(w["manager"]) if i.title.startswith("Finish adding")]


def test_a_canceled_invitation_leaves_nothing_to_finish(w):
    """0.172.2 review SIR-808."""
    client = Client()
    client.force_login(w["manager"])
    _post(client, send_onboarding_form="on", vendor_type="contractor")
    vo.cancel_round(Vendor.objects.get().onboarding_rounds.get(), actor=w["manager"])
    assert not _finish_items(w)


def test_a_vendor_the_board_returned_can_still_be_finished_once_withdrawn(w):
    """0.172.2 review SIR-809."""
    client = Client()
    client.force_login(w["manager"])
    _post(client)
    vendor = Vendor.objects.get()
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    vo.return_to_vendor(rnd, reason="We need the form", actor=make_member(board=True))
    vo.cancel_round(rnd, actor=w["manager"])
    vendor.refresh_from_db()
    assert "Not approved yet" in vo.status_text(vendor) and len(_finish_items(w)) == 1

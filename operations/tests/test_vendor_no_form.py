"""Vendors whose kind of work needs no documents (an online service, a utility)
go to the board without the vendor form (D-VENDOR-NO-FORM). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import approval_rules
from operations import vendor_onboarding as vo
from operations.models import (
    OnboardingLink,
    ProfileStatus,
    RoundStatus,
    Vendor,
    VendorProfile,
    VendorType,
)
from operations.tests.vendor_helpers import enable, fresh_request, send_open_link

pytestmark = pytest.mark.django_db

NEW = {"name": "Postcard Cloud (demo)", "email": "", "services": "Mails our letters"}


@pytest.fixture
def w(settings):
    enable(settings)
    return {
        "manager": make_member(roles=[Role.MANAGER]),
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "b3": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
    }


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _add(w, **extra):
    fields = {"name": NEW["name"], "email": "", "services": NEW["services"], **extra}
    return vo.add_vendor_without_form(
        fields=fields, vendor_type=VendorType.ONLINE, actor=w["manager"]
    )


def _approve(rnd, w):
    for member in (w["b1"], w["b2"])[: max(1, vo.approvals_needed())]:
        vo.approve(rnd, actor=member, request=fresh_request(member))


def _stuck(w):
    """What the owner met: added as another kind of work, so waiting on the form."""
    return vo.invite_vendor(
        name=NEW["name"],
        email="vendor@example.test",
        services="Mails our letters",
        vendor_type=VendorType.OTHER,
        actor=w["manager"],
    )


def test_only_kinds_of_work_that_need_nothing_skip_the_form(w):
    assert {value for value, _ in vo.no_form_types()} == {VendorType.ONLINE, VendorType.UTILITY}
    for kind in (VendorType.CONTRACTOR, VendorType.LANDSCAPING, VendorType.HOME_IMPROVEMENT):
        assert {"w9", "coi_gl"} <= set(vo.required_items(kind))
        assert not vo.needs_no_documents(kind)
    assert not vo.needs_no_documents("") and not vo.needs_no_documents("made-up")


def test_the_boards_own_requirement_brings_the_form_back(w):
    vo.set_requirement(
        vendor_type=VendorType.ONLINE,
        item="w9",
        required=True,
        citation="Resolution 1 (demo)",
        actor=w["b1"],
    )
    with pytest.raises(vo.OnboardingError, match="needs documents"):
        _add(w)
    assert not Vendor.objects.filter(name=NEW["name"]).exists()


def test_adding_an_online_service_sends_nothing_to_the_vendor(w):
    """The box is ticked by default and there is no email: neither matters."""
    response = _client(w["manager"]).post(
        reverse("vendors"),
        {**NEW, "email": "vendor@example.test", "send_onboarding_form": "on"}
        | {"vendor_type": VendorType.ONLINE, "without_form": "1"},
    )
    vendor = Vendor.objects.get(name=NEW["name"])
    rnd = vendor.onboarding_rounds.get()
    assert response["Location"] == reverse("vendor_onboarding_review", args=[rnd.pk])
    assert rnd.status == RoundStatus.SUBMITTED
    assert not OnboardingLink.objects.filter(round=rnd).exists()
    assert all("vendor@example.test" not in m.to for m in mail.outbox)
    assert vendor.active is False and vo.invoice_block_reason(vendor)


def test_it_works_without_an_email_or_the_document_key(w, settings):
    settings.VENDOR_DOCUMENT_KEY = ""
    response = _client(w["manager"]).post(
        reverse("vendors"), {**NEW, "vendor_type": VendorType.ONLINE}
    )
    assert response.status_code == 302
    assert Vendor.objects.get(name=NEW["name"]).onboarding_rounds.get().status == "submitted"


def test_the_invite_box_on_vendor_onboarding_does_the_same(w):
    _client(w["manager"]).post(
        reverse("vendor_onboarding_invite"),
        {**NEW, "email": "vendor@example.test", "vendor_type": VendorType.ONLINE},
    )
    rnd = Vendor.objects.get(name=NEW["name"]).onboarding_rounds.get()
    assert rnd.status == RoundStatus.SUBMITTED and not rnd.links.exists()


def test_the_board_approves_and_the_vendor_can_be_paid(w):
    vendor = _add(w, email="vendor@example.test")
    rnd = vendor.onboarding_rounds.get()
    mail.outbox.clear()
    _approve(rnd, w)
    vendor.refresh_from_db()
    assert vendor.active and vo.is_active(vendor) and vo.invoice_block_reason(vendor) is None
    assert VendorProfile.objects.get(vendor=vendor).status == ProfileStatus.ACTIVE
    # It never filled in a form, so it isn't told that its form was approved.
    assert all("vendor@example.test" not in m.to for m in mail.outbox)


def test_who_adds_it_does_not_approve_it(w):
    """The same approval rule as a submitted form (D181): never weaker."""
    assert approval_rules.needs_second(vo.RULE)
    vendor = vo.add_vendor_without_form(
        fields={"name": NEW["name"]}, vendor_type=VendorType.ONLINE, actor=w["b1"]
    )
    rnd = vendor.onboarding_rounds.get()
    assert "You sent this vendor for approval" in vo.approval_refusal(rnd, w["b1"])
    with pytest.raises((vo.OnboardingError, PermissionError)):
        vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))
    vendor.refresh_from_db()
    assert not vo.is_active(vendor)


def test_a_vendor_waiting_on_the_form_moves_on_without_it(w):
    vendor = _stuck(w)
    first = vendor.onboarding_rounds.get()
    token = send_open_link(first)
    client = _client(w["manager"])
    page = client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Continue without the form" in page
    review = client.get(reverse("vendor_onboarding_review", args=[first.pk])).content.decode()
    assert "Continue without the form" in review
    client.post(
        reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "complete"]),
        {"vendor_type": VendorType.ONLINE, "without_form": "1"},
    )
    first.refresh_from_db()
    assert first.status == RoundStatus.CANCELLED and vo.find_open_link(token) is None
    rnd = vendor.onboarding_rounds.exclude(pk=first.pk).get()
    assert rnd.status == RoundStatus.SUBMITTED
    page = _client(w["b1"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    assert 'data-testid="without-form"' in page.content.decode()
    _approve(rnd, w)
    vendor.refresh_from_db()
    assert vo.is_active(vendor)
    assert vo.profile_of(vendor).vendor_type == VendorType.ONLINE


def test_a_contractor_cannot_skip_the_form(w):
    vendor = _stuck(w)
    response = _client(w["manager"]).post(
        reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "complete"]),
        {"vendor_type": VendorType.CONTRACTOR, "without_form": "1"},
    )
    assert response.status_code == 400 and b"needs documents" in response.content
    assert vendor.onboarding_rounds.get().status == RoundStatus.DRAFT


def test_nothing_changes_once_the_board_is_reviewing_or_has_approved(w):
    vendor = _add(w)
    with pytest.raises(vo.OnboardingError, match="already waiting"):
        vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    _approve(vendor.onboarding_rounds.get(), w)
    with pytest.raises(vo.OnboardingError, match="already approved"):
        vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])


def test_a_vendor_added_without_onboarding_stays_active_meanwhile(w):
    vendor = Vendor.objects.create(name="Older Web Host (demo)")
    rnd = vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    assert vo.is_active(vendor)
    _approve(rnd, w)
    titles = [i.title for i in vo.my_items(w["manager"])]
    assert not any("Older Web Host" in t for t in titles)


def test_the_board_can_still_ask_for_the_form(w):
    vendor = _add(w)
    rnd = vendor.onboarding_rounds.get()
    with pytest.raises(vo.OnboardingError, match="email address"):
        vo.return_to_vendor(rnd, reason="Please fill it in", actor=w["b1"])
    Vendor.objects.filter(pk=vendor.pk).update(email="vendor@example.test")
    vo.return_to_vendor(rnd, reason="Please fill it in", actor=w["b1"])
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.RETURNED and rnd.links.count() == 1


def test_no_w9_reminders_but_the_1099_list_still_counts_it(w):
    from ledger.books import tax

    vendor = _add(w)
    _approve(vendor.onboarding_rounds.get(), w)
    assert vo.needs_w9(vendor) is False
    assert vo.eligible_for_1099(vendor) is None and tax.needs_1099(vendor) is True
    # Known to be taxed as a person: it needs the W-9 like anyone else.
    VendorProfile.objects.filter(vendor=vendor).update(entity_type="individual")
    assert vo.needs_w9(vendor) is True


def test_the_vendor_list_says_not_needed(w):
    _add(w)
    Vendor.objects.create(name="Plain Vendor (demo)", insurance_expires_on=None)
    html = _client(w["manager"]).get(reverse("vendors")).content.decode()
    assert html.count("Not needed") == 2  # insurance and W-9, on the one row
    assert "Not recorded" in html


def test_owners_cannot_skip_the_form_or_see_it(w):
    vendor = _stuck(w)
    url = reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "complete"])
    response = _client(w["owner"]).post(
        url, {"vendor_type": VendorType.ONLINE, "without_form": "1"}
    )
    assert response.status_code in (403, 404)
    assert (
        Client().post(url, {"vendor_type": VendorType.ONLINE, "without_form": "1"}).status_code
        == 302
    )
    assert vendor.onboarding_rounds.get().status == RoundStatus.DRAFT


def test_the_audit_log_names_the_step_without_personal_data(w):
    from audit.models import AuditEvent

    vendor = _add(w)
    event = AuditEvent.objects.filter(action="vendor.onboarding_without_form").latest("id")
    assert event.metadata["vendor_type"] == VendorType.ONLINE
    assert vendor.name not in str(event.metadata)
    assert event.occurred_at.date() >= datetime.date(2026, 1, 1)

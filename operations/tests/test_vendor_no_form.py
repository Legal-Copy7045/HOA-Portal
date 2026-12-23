"""Vendors whose kind of work needs no documents (an online service, a utility)
go to the board without the vendor form (D-VENDOR-NO-FORM). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from community.models import Person, Role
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
from operations.tests.vendor_helpers import enable, fill_and_submit, fresh_request, send_open_link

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


def test_what_the_vendor_already_disclosed_is_never_dropped(w):
    vendor = _stuck(w)
    rnd = vendor.onboarding_rounds.get()
    vo.save_answers(rnd, {"conflict": "yes", "conflict_details": "Related to a neighbor (demo)"})
    with pytest.raises(vo.OnboardingError, match="conflict of interest"):
        vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    # Taxed as a person: the 1099 needs a W-9, whatever the kind of work asks.
    vo.save_answers(rnd, {"conflict": "no", "entity_type": "individual"})
    with pytest.raises(vo.OnboardingError, match="W-9"):
        vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.DRAFT  # refused: nothing was canceled
    vo.save_answers(rnd, {"entity_type": "c_corp"})
    new = vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    _approve(new, w)
    assert vo.eligible_for_1099(vendor) is False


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
    # Until the board approves nothing about it changes: still active, still asked for a W-9.
    assert vo.is_active(vendor) and vo.profile_of(vendor) is None and vo.needs_w9(vendor)
    vo.decline(rnd, reason="Wrong type of work", actor=w["b1"])
    assert vo.is_active(vendor) and vo.profile_of(vendor) is None
    rnd = vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    page = _client(w["b1"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    assert b"Online or software service" in page.content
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
    page = _client(w["b1"]).get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Expire the link" in page and "Withdraw from review" not in page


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


def test_approval_keeps_corrections_made_while_it_waited(w):
    vendor = _add(w)
    Vendor.objects.filter(pk=vendor.pk).update(services="Corrected", phone="6105550123")
    _approve(vendor.onboarding_rounds.get(), w)
    vendor.refresh_from_db()
    assert (vendor.services, vendor.phone) == ("Corrected", "6105550123")


def test_the_mailing_address_for_checks_is_approved_with_the_vendor(w):
    vendor = _stuck(w)
    rnd = vo.submit_without_form(
        vendor, vendor_type=VendorType.ONLINE, address="1 Demo Lane", actor=w["manager"]
    )
    vendor.refresh_from_db()
    assert vendor.address == ""
    _approve(rnd, w)
    vendor.refresh_from_db()
    assert vendor.address == "1 Demo Lane"


def test_a_document_required_meanwhile_stops_the_approval(w):
    rnd = _add(w).onboarding_rounds.get()
    vo.set_requirement(
        vendor_type=VendorType.ONLINE,
        item="w9",
        required=True,
        citation="Resolution 1 (demo)",
        actor=w["b1"],
    )
    with pytest.raises(vo.OnboardingError, match="needs documents"):
        vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))


def test_withdrawing_it_and_the_w9_page(w):
    vendor = _add(w)
    client = _client(w["manager"])
    page = client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    assert "Withdraw from review" in page and "No link yet" not in page
    _approve(vendor.onboarding_rounds.get(), w)
    # The January 1099 list's "Request" link lands on this section.
    page = client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk])).content.decode()
    assert 'id="w9"' in page and "Record it" in page
    other = vo.add_vendor_without_form(
        fields={"name": "Text Cloud (demo)"}, vendor_type=VendorType.ONLINE, actor=w["manager"]
    )
    vo.cancel_round(other.onboarding_rounds.get(), actor=w["manager"])
    assert vo.profile_of(other).status == ProfileStatus.INVITED


@pytest.mark.parametrize("decision", ["return", "decline"])
def test_a_form_the_board_refused_before_is_said_to_whoever_approves(
    w, decision, django_capture_on_commit_callbacks
):
    vendor = _stuck(w)
    first = vendor.onboarding_rounds.get()
    fill_and_submit(first, {"entity_type": "c_corp"})
    decide = vo.return_to_vendor if decision == "return" else vo.decline
    decide(first, reason="Prices look wrong", actor=w["b1"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        rnd = vo.submit_without_form(vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    told = [m.body for m in mail.outbox if "waiting for approval" in m.subject]
    assert told and all("returned or declined" in body for body in told)
    page = _client(w["b1"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    assert "Prices look wrong" in page.content.decode()


def test_a_first_time_vendor_carries_no_such_warning(w, django_capture_on_commit_callbacks):
    rnd = _add(w).onboarding_rounds.get()
    page = _client(w["b1"]).get(reverse("vendor_onboarding_review", args=[rnd.pk]))
    assert "already said no" not in page.content.decode()
    vo.cancel_round(rnd, actor=w["manager"])  # withdrawn, and sent once more
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        vo.submit_without_form(rnd.vendor, vendor_type=VendorType.ONLINE, actor=w["manager"])
    assert mail.outbox and all("form before" not in m.body for m in mail.outbox)


def test_the_check_address_can_be_corrected_only_when_no_form_was_sent(w):
    from audit.models import AuditEvent

    vendor = _add(w)
    url = reverse("vendor_detail", args=[vendor.pk])
    client = _client(w["b1"])
    assert "address" not in client.get(url).context["form"].fields  # not approved yet
    _approve(vendor.onboarding_rounds.get(), w)
    assert "address" in client.get(url).context["form"].fields
    assert client.post(url, {"name": NEW["name"], "address": "9 Demo Lane"}).status_code == 302
    vendor.refresh_from_db()
    assert vendor.address == "9 Demo Lane"
    assert AuditEvent.objects.filter(action="vendor.saved").latest("id").metadata["payee_changed"]
    record = client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk]))
    assert "9 Demo Lane" in record.content.decode()
    # A page opened before the approval sends no address: nothing is erased.
    again = client.post(url, {"name": ""})  # refused: the box still holds it
    assert "9 Demo Lane" in str(again.context["form"]["address"])
    client.post(url, {"name": NEW["name"]})
    vendor.refresh_from_db()
    assert vendor.address == "9 Demo Lane"
    # Nobody named in the vendor's conflict disclosure moves its checks (D65).
    vo.link_conflict(vendor, Person.objects.unscoped("t").get(user=w["b1"]), actor=w["b2"])
    refused = client.post(url, {"name": NEW["name"], "address": "13 Demo Lane"})
    assert "conflict-of-interest" in refused.content.decode()
    vendor.refresh_from_db()
    assert vendor.address == "9 Demo Lane"
    # A vendor that filled in the form keeps the address the board approved with it.
    other = _stuck(w)
    rnd = other.onboarding_rounds.get()
    fill_and_submit(rnd)
    rnd.refresh_from_db()
    _approve(rnd, w)
    other.refresh_from_db()
    url = reverse("vendor_detail", args=[other.pk])
    client.post(url, {"name": other.name, "address": "9 Demo Lane"})
    before = other.address
    other.refresh_from_db()
    assert before and other.address == before


def test_adding_a_vendor_with_its_address_is_not_a_payee_change(w):
    from audit.models import AuditEvent

    vendor = vo.add_vendor_and_invite(
        fields={
            "name": NEW["name"],
            "email": "vendor@example.test",
            "services": "",
            "address": "1 Demo Lane",
        },
        vendor_type=VendorType.OTHER,
        actor=w["manager"],
    )
    vendor.refresh_from_db()
    assert vendor.address == "1 Demo Lane"
    saved = AuditEvent.objects.filter(action="vendor.saved")
    assert saved and not any(e.metadata.get("payee_changed") for e in saved)


def test_a_tax_number_typed_for_the_vendor_is_refused(w):
    with pytest.raises(vo.OnboardingError, match="tax ID"):
        _add(w, address="EIN 00-0000000")
    assert not Vendor.objects.filter(name=NEW["name"]).exists()


def _asked_by(board, w, *, age):
    """An online service one board member added, and their client, whose last
    passkey or app check was ``age`` seconds ago."""
    from core.tests.test_fresh_resume import _sign_in

    vendor = vo.add_vendor_without_form(
        fields={"name": NEW["name"], "email": "", "services": NEW["services"]},
        vendor_type=VendorType.ONLINE,
        actor=board,
    )
    client = Client()
    _sign_in(client, board, age=age)
    return vendor.onboarding_rounds.get(), client


@pytest.mark.parametrize("age", [None, 3600])
def test_in_setup_mode_approve_shows_and_asks_for_the_check_itself(w, age):
    """The owner's PostGrid (2026-12-23): the page said to confirm it's you and
    try again, with no button to do either (D-CHECK-ASKED)."""
    from core import setup_mode
    from core.tests.test_fresh_resume import _pass_check, _resubmit, _resume_url

    setup_mode.start(reason="fresh install")
    rnd, client = _asked_by(w["b1"], w, age=age)
    page = reverse("vendor_onboarding_review", args=[rnd.pk])
    assert any(page in i.url for i in vo.my_items(w["b1"]))  # the only one who can act
    html = client.get(page).content.decode()
    assert "Approve for the board" in html and 'data-testid="approve-alone"' in html
    assert "then try again" not in html

    action = reverse("vendor_onboarding_action", args=[rnd.pk, "approve"])
    url = _resume_url(
        client.post(action, {"note": "Ours"}, HTTP_REFERER=f"http://testserver{page}")
    )
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED  # nothing happens without the check
    _pass_check(client)
    _resubmit(client, client.get(url).content.decode())
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    rnd.vendor.refresh_from_db()
    assert rnd.vendor.active


def test_outside_setup_mode_whoever_added_it_still_cannot_approve(w):
    rnd, client = _asked_by(w["b1"], w, age=0)
    page = client.get(reverse("vendor_onboarding_review", args=[rnd.pk])).content.decode()
    assert "Approve for the board" not in page and "approve-alone" not in page
    client.post(reverse("vendor_onboarding_action", args=[rnd.pk, "approve"]))
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.SUBMITTED


def test_after_the_rules_days_approve_asks_whoever_added_it_for_the_check(w):
    """0.172.2 review SIR-603: the button is not a dead end once the rule lets them finish."""
    from unittest import mock

    from core.tests.test_fresh_resume import _resume_url

    rnd, client = _asked_by(w["b1"], w, age=3600)
    page = reverse("vendor_onboarding_review", args=[rnd.pk])
    action = reverse("vendor_onboarding_action", args=[rnd.pk, "approve"])
    with mock.patch("core.approval_rules._escalated", return_value=True):
        assert "Approve for the board" in client.get(page).content.decode()
        assert _resume_url(client.post(action, HTTP_REFERER=f"http://testserver{page}"))

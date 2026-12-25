"""Vendor tax forms (0.55): the W-9 with the onboarding form and on the
board's vendor page, only the TIN's kind and last four digits stored, W-9s
opened with a fresh second factor, and the missing-W-9 warning and My item.
Fictional data only."""

from __future__ import annotations

import re
from unittest import mock

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from core.my_items import items_for
from core.tests.approval_before import before_0870
from operations import vendor_onboarding as vo
from operations.models import (
    ExpenseCategory,
    Invoice,
    OnboardingRound,
    RoundMode,
    RoundStatus,
    Vendor,
    VendorFile,
    VendorProfile,
)
from operations.tests.vendor_helpers import (
    FAKE_W9,
    enable,
    fill_and_submit,
    fresh_request,
    make_fresh,
    pdf,
    send_open_link,
)

pytestmark = pytest.mark.django_db
NINE_DIGITS = re.compile(r"\d{3}-?\d{2}-?\d{4}|\d{2}-?\d{7}")


@pytest.fixture
def w(settings):
    enable(settings)
    return {
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "b1": make_member(board=True),
        "b2": make_member(board=True),
        "b3": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
    }


def _onboarded(w, **answers):
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=w["manager"],
    )
    rnd = vendor.onboarding_rounds.get()
    fill_and_submit(rnd, answers)
    _approve(w, rnd)
    return Vendor.objects.get(pk=vendor.pk), rnd


def _approve(w, rnd):
    """As many board approvals as the security level needs (D111)."""
    for who in ("b1", "b2", "b3"):
        rnd.refresh_from_db()
        if rnd.status != RoundStatus.SUBMITTED:
            return
        vo.approve(rnd, actor=w[who])


def _older_vendor(name="Hedge Helpers (demo)"):
    """A vendor from before onboarding, without a W-9."""
    return Vendor.objects.create(
        name=name, email="hedge@example.test", active=True, w9_on_file=False
    )


def _invoice(w, vendor, state="approved", cents=50000):
    cat, _ = ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Grounds"})
    return Invoice.objects.create(
        vendor=vendor,
        number=f"T-{Invoice.objects.count() + 1}",
        invoice_date=timezone.localdate(),
        amount_cents=cents,
        category=cat,
        entered_by=w["manager"],
        state=state,
    )


def _w9_post(**extra):
    data = {
        "legal_name": "Hedge Helpers LLC (demo)",
        "dba": "",
        "entity_type": "smllc",
        "tin_type": "ssn",
        "tin_last4": "0002",
        "w9_revision_confirmed": "on",
        "file": pdf("paper-w9.pdf"),
    }
    data.update(extra)
    return data


# --- What is stored: the kind and last four digits only -------------------------------------


def test_the_w9_round_keeps_only_the_tin_kind_and_last_four(w):
    vendor, _rnd = _onboarded(w)
    profile = VendorProfile.objects.get(vendor=vendor)
    assert (profile.tin_type, profile.tin_last4) == ("ein", "0001")
    assert vo.masked_tin(profile.tin_type, profile.tin_last4) == "EIN ••-•••0001"
    assert vo.masked_tin("ssn", "0001") == "SSN •••-••-0001"
    # No column, answer or audit row holds a whole taxpayer number.
    texts = [v for k, v in profile.approved_answers.items() if isinstance(v, str)]
    for value in (*texts, profile.legal_name, profile.remit_address):
        if value.startswith("+1"):
            continue  # the contact phone
        assert not NINE_DIGITS.search(value)
    for event in AuditEvent.objects.all():
        assert "0001" not in str(event.metadata)


@pytest.mark.parametrize("typed", ["123456789", "12-3456789", "123-45-6789", "12345", "abcd"])
def test_a_whole_number_is_refused_and_never_kept(w, typed):
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=w["manager"],
    )
    rnd = vendor.onboarding_rounds.get()
    with pytest.raises(vo.OnboardingError, match="last 4"):
        vo.save_answers(rnd, {"tin_last4": typed})
    rnd.refresh_from_db()
    assert "tin_last4" not in rnd.answers
    assert vo.save_answers(rnd, {"tin_last4": "0001"}).answers["tin_last4"] == "0001"


def test_submitting_a_w9_needs_the_kind_and_last_four(w):
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=w["manager"],
    )
    rnd = vendor.onboarding_rounds.get()
    with pytest.raises(vo.OnboardingError, match="SSN or an EIN"):
        fill_and_submit(rnd, {"tin_type": "", "tin_last4": ""})


def test_the_masked_number_is_shown_to_the_board_only(w, client):
    vendor, rnd = _onboarded(w)
    for name in ("vendor_onboarding_vendor", "vendor_onboarding_review"):
        url = reverse(name, args=[vendor.pk if name.endswith("vendor") else rnd.pk])
        client.force_login(w["b1"])
        assert "EIN ••-•••0001" in client.get(url).content.decode()
        client.force_login(w["manager"])
        page = client.get(url).content.decode()
        assert "tin-masked" not in page and "•••0001" not in page
        client.force_login(w["owner"])
        assert client.get(url).status_code == 403


# --- Opening a W-9: board, fresh second factor, audited by name -----------------------------


def test_a_w9_opens_for_the_board_without_a_fresh_check_and_is_audited(w, client):
    vendor, rnd = _onboarded(w)
    w9 = VendorFile.objects.get(round=rnd, kind="w9")
    with pytest.raises(PermissionDenied):
        vo.open_file(w9, actor=w["manager"], request=fresh_request(w["manager"]))
    assert vo.open_file(w9, actor=w["b1"], request=fresh_request(w["b1"])) == FAKE_W9
    event = AuditEvent.objects.get(action="vendor.w9_viewed")
    assert event.actor_id == w["b1"].pk and "0001" not in str(event.metadata)
    # The vendor's access history names who opened it.
    client.force_login(w["b2"])
    page = client.get(reverse("vendor_onboarding_vendor", args=[vendor.pk])).content.decode()
    assert "W-9 opened by" in page
    url = reverse("vendor_onboarding_file", args=[rnd.pk, w9.pk])
    assert client.get(url).content == FAKE_W9  # D168: no fresh check
    # Fresh or not, the manager and the auditor never open a W-9.
    for who in ("manager", "auditor"):
        client.force_login(w[who])
        make_fresh(client)
        assert client.get(url).status_code == 403


# --- A W-9 received by the association --------------------------------------------------------


def test_the_board_or_manager_records_a_received_w9_for_the_board_to_approve(w, client):
    vendor = _older_vendor()
    url = reverse("vendor_onboarding_w9", args=[vendor.pk])
    client.force_login(w["manager"])
    response = client.post(url, _w9_post())
    rnd = OnboardingRound.objects.get(vendor=vendor)
    assert response.status_code == 302
    assert (rnd.mode, rnd.items, rnd.status) == (RoundMode.UPDATE, ["w9"], RoundStatus.SUBMITTED)
    vf = VendorFile.objects.get(round=rnd, kind="w9")
    with vf.file.open("rb") as fh:
        assert FAKE_W9 not in fh.read()  # stored encrypted
    assert vf.scans.exists() or vf.scan_result  # checked by the scanner
    assert AuditEvent.objects.filter(action="vendor.w9_recorded", actor=w["manager"]).exists()
    assert not vo.w9_on_file(vendor)  # not until the board approves
    _approve(w, rnd)
    profile = VendorProfile.objects.get(vendor=vendor)
    assert vo.w9_on_file(vendor)
    assert (profile.legal_name, profile.entity_type, profile.tin_type, profile.tin_last4) == (
        "Hedge Helpers LLC (demo)",
        "smllc",
        "ssn",
        "0002",
    )


def test_a_w9_with_another_name_counts_as_a_changed_payee(w):
    from operations.bills import typed_warnings

    def recorded(vendor_name, name):
        vendor = _older_vendor(vendor_name)
        answers = {
            "legal_name": name, "entity_type": "smllc", "tin_type": "ssn", "tin_last4": "0002",
            "w9_revision_confirmed": True,
        }  # fmt: skip
        rnd = vo.record_w9(vendor, uploaded=pdf(), answers=answers, actor=w["manager"])
        _approve(w, rnd)
        done = AuditEvent.objects.filter(action="vendor.onboarding_activated").latest("id")
        asked = typed_warnings(
            vendor=vendor, number="N-1", amount_cents=100, invoice_date=timezone.localdate(),
            user=w["manager"],
        )  # fmt: skip
        return done.metadata["payee_changed"], [c.key for c in asked]

    assert recorded("Hedge Helpers (demo)", "Hedge Helpers LLC (demo)") == (False, [])
    changed = recorded("Pretend Hedges (demo)", "Somebody Else Inc (demo)")
    assert changed == (True, ["vendor_changed"])


def test_whoever_records_a_w9_does_not_approve_it(w, monkeypatch):
    before_0870(monkeypatch, "vendor.activate")
    vendor = _older_vendor()
    rnd = vo.record_w9(
        vendor,
        uploaded=pdf(),
        answers={
            "legal_name": "Hedge Helpers LLC (demo)",
            "entity_type": "smllc",
            "tin_type": "ssn",
            "tin_last4": "0002",
            "w9_revision_confirmed": True,
        },
        actor=w["b1"],
    )
    assert vo.approval_refusal(rnd, w["b1"]) is not None


def test_recording_refuses_a_whole_number_an_infected_file_and_owners(w, client):
    from documents.models import ScanResult
    from documents.scanning import ScanOutcome

    vendor = _older_vendor()
    url = reverse("vendor_onboarding_w9", args=[vendor.pk])
    client.force_login(w["b1"])
    assert client.post(url, _w9_post(tin_last4="123456789")).status_code == 400
    with mock.patch(
        "documents.scanning.scan", return_value=ScanOutcome(ScanResult.INFECTED, "clamd")
    ):
        response = client.post(url, _w9_post())
    assert response.status_code == 400 and b"malware" in response.content
    assert not OnboardingRound.objects.filter(vendor=vendor).exists()
    assert not VendorFile.objects.exists()
    for who in ("owner", "auditor"):
        client.force_login(w[who])
        assert client.post(url, _w9_post()).status_code == 403
    assert Client().post(url, _w9_post()).status_code == 302  # anonymous: sign in


# --- A missing W-9: warning on the invoice and a My item ------------------------------------


def test_an_approved_invoice_without_a_w9_warns_and_asks_for_one(w, client):
    vendor = _older_vendor()
    inv = _invoice(w, vendor, state="approved")
    assert "no W-9 on file" in vo.invoice_w9_warning(inv)
    client.force_login(w["manager"])
    page = client.get(reverse("invoice_detail", args=[inv.pk])).content.decode()
    assert "invoice-w9-warning" in page and "Request W-9" in page
    titles = [i.title for i in items_for(w["manager"])]
    assert f"Request W-9 from {vendor.name}" in titles
    assert f"Request W-9 from {vendor.name}" in [i.title for i in items_for(w["b1"])]
    assert f"Request W-9 from {vendor.name}" not in [i.title for i in items_for(w["owner"])]
    # One click emails the vendor a W-9-only link to the onboarding form.
    response = client.post(
        reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "request_w9"])
    )
    assert response.status_code == 302
    rnd = OnboardingRound.objects.get(vendor=vendor)
    assert rnd.items == ["w9"]
    token = send_open_link(rnd)
    vendor_client = Client()
    vendor_client.get(reverse("vendor_onboarding_start", args=[token]))
    form = vendor_client.get(reverse("vendor_onboarding_form")).content.decode()
    assert "Last 4 digits" in form and "Legal name" in form
    # Requested: the item goes, the warning says so.
    assert f"Request W-9 from {vendor.name}" not in [i.title for i in items_for(w["manager"])]
    assert "was requested" in vo.invoice_w9_warning(inv)
    # The owner never sees the invoice.
    client.force_login(w["owner"])
    assert client.get(reverse("invoice_detail", args=[inv.pk])).status_code == 403


@pytest.mark.usefixtures("fixed_day")
def test_no_warning_for_a_draft_a_corporation_a_held_w9_or_reimbursements(w):
    older = _older_vendor()
    assert vo.invoice_w9_warning(_invoice(w, older, state="draft")) == ""
    corp, _ = _onboarded(w, entity_type="c_corp")
    VendorProfile.objects.filter(vendor=corp).update(w9_file=None, w9_received_on=None)
    Vendor.objects.filter(pk=corp.pk).update(w9_on_file=False)
    assert vo.invoice_w9_warning(_invoice(w, corp)) == ""
    held = Vendor.objects.create(name="Held (demo)", active=True, w9_on_file=True)
    assert vo.invoice_w9_warning(_invoice(w, held)) == ""
    from operations.reimbursements import PAYEE_NAME

    payee = Vendor.objects.create(name=PAYEE_NAME, services="reimbursements", active=True)
    assert vo.invoice_w9_warning(_invoice(w, payee)) == ""
    assert vo.vendors_missing_w9() == []


def test_with_onboarding_off_the_item_opens_the_vendor_record(w):
    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": False})
    vendor = _older_vendor()
    _invoice(w, vendor, state="approved")
    item = next(i for i in items_for(w["b1"]) if i.title.startswith("Request W-9"))
    assert item.url == reverse("vendor_detail", args=[vendor.pk])


def test_the_vendor_form_stays_the_one_anonymous_page(w):
    """D79 unchanged: the public form opens by its link without signing in;
    the new board pages do not."""
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=w["manager"],
    )
    token = send_open_link(vendor.onboarding_rounds.get())
    anon = Client()
    assert anon.get(reverse("vendor_onboarding_start", args=[token])).status_code == 302
    assert anon.get(reverse("vendor_onboarding_form")).status_code == 200
    for url in (
        reverse("vendor_onboarding_vendor", args=[vendor.pk]),
        reverse("tax_worksheet"),
    ):
        assert "/accounts/" in Client().get(url)["Location"]

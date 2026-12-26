"""What is left of adding a vendor (D-VENDOR-APPROVAL, second part): who counts as having
started it, setting one aside, and switching Vendor onboarding off. Fictional data only."""

from __future__ import annotations

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features, setup_mode
from core.models import FeatureSetting
from core.tests.approval_before import before_0870
from operations import vendor_onboarding as vo
from operations.models import ProfileStatus, RoundStatus, Vendor, VendorProfile
from operations.tests.vendor_helpers import enable, fresh_request

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(settings, monkeypatch):
    before_0870(monkeypatch, "vendor.activate")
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


def _added(by, vendor_type="online"):
    return vo.add_vendor_unapproved(
        fields={"name": "Postcard Cloud (demo)", "email": "vendor@example.test"},
        vendor_type=vendor_type,
        actor=by,
    )


def _finish(user):
    return [i.title for i in vo.my_items(user) if i.title.startswith("Finish adding")]


# --- Inviting checks what is typed, like every other way ----------------------------------


@pytest.mark.parametrize(
    ("name", "services"),
    [("Pond Pros 12-3456789", "Pond care"), ("Pond Pros", "Account 1234 5678 9012")],
)
def test_an_invitation_with_a_tax_or_account_number_is_refused(w, name, services):
    typed = {"name": name, "email": "vendor@example.test", "services": services}
    with pytest.raises(vo.OnboardingError, match=r"tax ID|account numbers"):
        vo.invite_vendor(**typed, vendor_type="contractor", actor=w["manager"])
    page = _client(w["manager"]).post(
        reverse("vendor_onboarding_invite"), {**typed, "vendor_type": "contractor"}
    )
    assert "please don" in page.content.decode()  # the reason, with the form
    assert not Vendor.objects.exists() and not VendorProfile.objects.exists()


# --- Whoever added the vendor started it, whoever sent it on ------------------------------


def test_whoever_added_a_vendor_does_not_approve_it_when_someone_else_sent_it(w):
    vendor = _added(w["b1"])
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["b2"])
    for shown in (True, False):
        assert "You added this vendor" in vo.approval_refusal(rnd, w["b1"], shown=shown)
        assert "You sent this vendor" in vo.approval_refusal(rnd, w["b2"], shown=shown)
        assert vo.approval_refusal(rnd, w["b3"], shown=shown) is None
    with pytest.raises((vo.OnboardingError, PermissionError)):
        vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))
    review = reverse("vendor_onboarding_review", args=[rnd.pk])
    assert "Approve for the board" not in _client(w["b1"]).get(review).content.decode()
    assert not any(review in i.url for i in vo.my_items(w["b1"]))
    assert any(review in i.url for i in vo.my_items(w["b3"]))


def test_on_a_small_board_the_one_who_added_it_can_still_approve(w):
    """Review SIR-3607: with nobody else left, the vendor would be stuck for good."""
    from community.models import BoardSeat
    from core.scoping import system_access

    assert vo.approvals_needed() == 1
    rnd = vo.submit_without_form(_added(w["b1"]), vendor_type="online", actor=w["b2"])
    assert vo.approval_refusal(rnd, w["b1"])
    with system_access("test: one board member less"):
        BoardSeat.objects.filter(person__user=w["b3"]).delete()
    assert vo.approval_refusal(rnd, w["b2"])  # the sender never does
    assert any(f"/{rnd.pk}/" in i.url for i in vo.my_items(w["b1"]))
    vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    assert not AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()


def test_a_conflict_only_the_adder_recorded_does_not_let_them_approve(w):
    """#558: they could rule out every other board member and then approve alone."""
    from community.models import Person

    vendor = _added(w["b1"])
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["b2"])
    b3 = Person.objects.unscoped("t").get(user=w["b3"])
    vo.link_conflict(vendor, b3, note="Says the adder", actor=w["b1"])
    said = vo.approval_refusal(rnd, w["b1"])
    assert "You added this vendor" in said and "A conflict only you recorded" in said
    with pytest.raises((vo.OnboardingError, PermissionError)):
        vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))
    assert "named in this vendor" in vo.approval_refusal(rnd, w["b3"])  # it counts for them
    # The one it names records it too: nobody else is left, so the adder may approve.
    vo.link_conflict(vendor, b3, note="My brother owns it", actor=w["b3"])
    assert vo.approval_refusal(rnd, w["b1"], request=fresh_request(w["b1"])) is None


def test_a_member_whose_login_is_off_is_not_counted_as_able_to_approve(w):
    rnd = vo.submit_without_form(_added(w["b1"]), vendor_type="online", actor=w["b2"])
    assert vo.approval_refusal(rnd, w["b1"])  # b3 can
    type(w["b3"]).objects.filter(pk=w["b3"].pk).update(is_active=False)
    assert vo.approval_refusal(rnd, w["b1"]) is None
    assert vo.approval_refusal(rnd, w["b2"])  # the sender still never does


def test_a_member_only_the_adder_suspended_still_counts_as_able(w):
    """#560 (SIR-902): the adder could suspend the others and then approve alone."""
    from accounts import suspension

    rnd = vo.submit_without_form(_added(w["b1"]), vendor_type="online", actor=w["b2"])
    event = suspension.suspend(
        w["b3"], actor=w["b1"], reason="misuse", request=fresh_request(w["b1"])
    )
    w["b3"].refresh_from_db()
    assert not w["b3"].is_active
    assert "You added this vendor" in vo.approval_refusal(rnd, w["b1"])
    suspension.confirm(event, actor=w["b2"], request=fresh_request(w["b2"]))
    assert vo.approval_refusal(rnd, w["b1"]) is None  # a second member agreed


def test_in_setup_mode_the_one_who_added_it_approves_alone_and_it_is_recorded(w):
    setup_mode.start(reason="fresh install")
    rnd = vo.submit_without_form(_added(w["b1"]), vendor_type="online", actor=w["manager"])
    review = reverse("vendor_onboarding_review", args=[rnd.pk])
    item = next(i for i in vo.my_items(w["b1"]) if review in i.url)
    assert "You added this one: you would approve it alone" in item.detail
    assert 'data-testid="approve-alone"' in _client(w["b1"]).get(review).content.decode()
    vo.approve(rnd, actor=w["b1"], request=fresh_request(w["b1"]))
    rnd.refresh_from_db()
    assert rnd.status == RoundStatus.APPROVED
    assert AuditEvent.objects.filter(action="setup_mode.approved_alone").exists()


def test_an_update_of_an_approved_vendor_is_not_the_adders_own(w):
    vendor = _added(w["b1"])
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    for member in (w["b2"], w["b3"])[: max(1, vo.approvals_needed())]:
        vo.approve(rnd, actor=member, request=fresh_request(member))
    later = vo.request_update(vendor, items=["w9"], actor=w["manager"])
    assert not vo.started_by(later, w["b1"]) and vo.started_by(later, w["manager"])


# --- Not adding it after all --------------------------------------------------------------


def test_a_vendor_can_be_set_aside_and_taken_up_again(w):
    vendor = _added(w["manager"])
    client, page = _client(w["manager"]), reverse("vendor_detail", args=[vendor.pk])
    assert _finish(w["manager"])
    assert 'data-testid="vendor-drop"' in client.get(page).content.decode()
    client.post(reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "drop"]))
    assert not _finish(w["manager"]) and not _finish(w["b1"])
    vendor.refresh_from_db()
    assert not vendor.active and vo.invoice_block_reason(vendor)
    assert vo.status_text(vendor) == "Not being added"
    html = client.get(page).content.decode()
    assert "Not being added" in html and 'data-testid="vendor-drop"' not in html
    event = AuditEvent.objects.get(action="vendor.onboarding_dropped")
    assert event.actor_id == w["manager"].pk and event.metadata == {}

    rnd = vo.complete_onboarding(vendor, vendor_type="contractor", actor=w["manager"])
    assert vo.profile_of(vendor).status == ProfileStatus.INVITED
    vo.cancel_round(rnd, actor=w["manager"])
    vo.drop_vendor(vendor, actor=w["manager"])
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    assert vo.profile_of(vendor).status == ProfileStatus.SUBMITTED
    vo.decline(rnd, reason="Not needed", actor=w["b1"])
    assert vo.status_text(vendor) == "Declined"  # the board's word, not a vendor set aside


def test_nothing_waiting_or_approved_is_set_aside(w):
    vendor = _added(w["manager"])
    rnd = vo.submit_without_form(vendor, vendor_type="online", actor=w["manager"])
    drop = reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "drop"])
    with pytest.raises(vo.OnboardingError, match="set aside"):
        vo.drop_vendor(vendor, actor=w["manager"])
    assert _client(w["manager"]).post(drop).status_code == 400
    for member in (w["b1"], w["b2"])[: max(1, vo.approvals_needed())]:
        vo.approve(rnd, actor=member, request=fresh_request(member))
    with pytest.raises(vo.OnboardingError, match="set aside"):
        vo.drop_vendor(vendor, actor=w["manager"])
    older = Vendor.objects.create(name="Older Vendor (demo)", active=True)
    with pytest.raises(vo.OnboardingError, match="set aside"):
        vo.drop_vendor(older, actor=w["manager"])


def test_owners_cannot_set_a_vendor_aside(w):
    vendor = _added(w["manager"])
    drop = reverse("vendor_onboarding_vendor_action", args=[vendor.pk, "drop"])
    assert _client(w["owner"]).post(drop).status_code in (403, 404)
    with pytest.raises(PermissionDenied):
        vo.drop_vendor(vendor, actor=w["owner"])
    assert _finish(w["manager"])


# --- Vendor onboarding switched off -------------------------------------------------------


def _switch(on):
    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": on})


def test_with_onboarding_off_the_page_says_why_a_vendor_cannot_be_paid(w):
    waiting = _added(w["manager"])
    aside = _added(w["manager"])
    vo.drop_vendor(aside, actor=w["manager"])
    older = Vendor.objects.create(name="Older Vendor (demo)", active=True)
    _switch(False)
    page = reverse("vendor_detail", args=[waiting.pk])
    html = _client(w["b1"]).get(page).content.decode()
    assert 'data-testid="vendor-onboarding-off"' in html and "Switch it on under Features" in html
    html = _client(w["manager"]).get(page).content.decode()
    assert 'data-testid="vendor-onboarding-off"' in html and "Switch it on" not in html
    for vendor in (aside, older):
        page = reverse("vendor_detail", args=[vendor.pk])
        assert "vendor-onboarding-off" not in _client(w["b1"]).get(page).content.decode()
    waiting.refresh_from_db()
    assert not waiting.active  # never made active by the switch


def test_switching_onboarding_off_says_how_many_vendors_wait(w):
    from community.setup_views import _switch_off_warnings

    off = {"vendor_onboarding": False}
    assert "not approved yet" not in _switch_off_warnings(off)[0]
    _added(w["manager"])
    assert "1 vendor is not approved yet" in _switch_off_warnings(off)[0]
    vo.drop_vendor(_added(w["manager"]), actor=w["manager"])
    _added(w["manager"])
    assert "2 vendors are not approved yet" in _switch_off_warnings(off)[0]
    # Declined and invited again before 0.173: its form is out, so it still waits (SIR-3608).
    again = _added(w["manager"])
    vo.complete_onboarding(again, vendor_type="contractor", actor=w["manager"])
    VendorProfile.objects.filter(vendor=again).update(status=ProfileStatus.DECLINED)
    assert "Not being added" not in vo.status_text(again)
    assert "3 vendors are not approved yet" in _switch_off_warnings(off)[0]
    FeatureSetting.objects.update_or_create(key="vendor_onboarding", defaults={"enabled": False})
    page = _client(w["manager"]).get(reverse("vendor_detail", args=[again.pk])).content.decode()
    assert "can't be paid" in page.replace("&#x27;", "'")
    assert "vendor_onboarding" in features.BY_KEY

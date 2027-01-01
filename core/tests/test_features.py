"""Milestone 4: the board switches optional features on and off."""

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    return {
        "board": make_member(board=True),
        "owner": make_member(lots=[LotFactory()]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


OFF_BY_DEFAULT = {
    "petty_cash",  # finance extras (0.55): off until the board keeps a petty cash box
    "reservations",
    "vendor_reviews",
    "volunteering",  # D-VOLUNTEER (2026-12-18): off until the board turns it on
    "push",
    "sms",
    "bank_feeds",
    "online_payments",
    "autopay",
    "usps_tracking",
    "print_mail_service",
    "bounce_tracking",
    "inbox",  # the association inbox (0.70.0): off until connected
    "help_assistant",  # D-ASSISTANT (2026-12-17): off until two board members turn it on
    "sms_helper",  # D-SMS-HELPER (2026-12-31): off until a board member turns it on
    "claude_connector",  # D-CONNECTOR (2026-12-21): off until a board member turns it on
    "vendor_onboarding",
    # Finance options (D80-D85)
    "overdue_interest",
    "cashflow_forecast",
    "collections_legal",
    "capital_projects",
    "owner_finance_dashboard",
    "insurance_claims",
    # Roll-out (0.55): printed invitation letters, pending the owner.
    "paper_invitations",
    # D-PAY-CODE: pay codes on paper statements, off until the board turns them on.
    "statement_pay_codes",
    # D164: sign-in codes by phone for homeowners, off until the board opts in.
    "phone_signin",
    # Encourage stronger sign-in (owner 2026-12-07), off like phone codes.
    "stronger_signin",
}


def test_defaults_reservations_alerts_off_everything_else_on():
    states = features.states()
    assert {k for k, v in states.items() if not v} == OFF_BY_DEFAULT


def test_switched_off_feature_leaves_menu_and_pages_404(client, w):
    client.force_login(w["owner"])
    # The FAQ is a Help tile since 0.54.0 (owner, 2026-11-30: Help is the one
    # guidance entry), no longer on About the community.
    assert b'href="/faq/"' in client.get(reverse("help")).content
    features.set_feature("faq", False, actor=w["board"])
    assert client.get(reverse("faq")).status_code == 404
    assert b'href="/faq/"' not in client.get(reverse("help")).content
    features.set_feature("faq", True, actor=w["board"])
    assert client.get(reverse("faq")).status_code == 200


def test_every_gated_url_name_exists():
    from django.urls import get_resolver

    names = {n for n in get_resolver().reverse_dict if isinstance(n, str)}
    missing = {n for f in features.FEATURES for n in f.url_names} - names
    assert not missing, missing


def test_only_the_board_switches_and_it_is_audited(client, w):
    for user in (w["owner"], w["sysadmin"]):
        with pytest.raises(PermissionDenied):
            features.set_feature("faq", False, actor=user)
        client.force_login(user)
        assert client.post(reverse("feature_settings"), {"feature": "faq"}).status_code == 403
    client.force_login(w["board"])
    page = client.get(reverse("feature_settings"), follow=True).content
    assert b"Common area reservations" in page
    client.post(reverse("feature_settings"), {"feature": "calendar"})
    assert features.enabled("calendar") is False
    assert AuditEvent.objects.filter(action="feature.switched").exists()


def test_my_items_hide_switched_off_features(w):
    from core.my_items import Item, items_for

    features.set_feature("votes", False, actor=w["board"])
    assert all("/votes/" not in i.url for i in items_for(w["owner"]))
    assert Item  # the queue still builds


def test_shared_endpoints_close_with_their_feature(client, w):
    features.set_feature("violations", False, actor=w["board"])
    client.force_login(w["board"])
    url = reverse("thread_post", kwargs={"kind": "violation", "pk": 1})
    assert client.post(url, {"text": "x"}).status_code == 404
    url = reverse("follow_up_set", kwargs={"kind": "violation", "pk": 1})
    assert client.post(url, {"on": "2027-01-01"}).status_code == 404


# --- Sign-in features need a fresh check and tell the board (EXP-004, 0.57.0 review) --------


def _fresh(client):
    import time

    session = client.session
    session["account_authentication_methods"] = [
        {"method": "mfa", "type": "totp", "at": time.time()}
    ]
    session.save()


def _people_step(client, *, on: bool, **extra):
    data = {"action": "save"}
    if on:
        data["feature__phone_signin"] = "on"
    if features.enabled("paper_invitations"):
        data["feature__paper_invitations"] = "on"
    return client.post(reverse("setup_step", args=["people"]), {**data, **extra})


def test_switching_phone_codes_needs_a_fresh_second_factor(client, w):
    client.force_login(w["board"])
    response = _people_step(client, on=True)
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert features.enabled("phone_signin") is False
    assert AuditEvent.objects.filter(action="feature.switch_refused").exists() is False
    # The service refuses too, whatever page asks.
    from django.test import RequestFactory

    request = RequestFactory().post("/x/")
    request.user = w["board"]
    request.session = client.session
    with pytest.raises(features.FreshCheckNeeded):
        features.set_feature("phone_signin", True, actor=w["board"], request=request)
    assert AuditEvent.objects.filter(
        action="feature.switch_refused", metadata__feature="phone_signin"
    ).exists()
    with pytest.raises(features.FreshCheckNeeded):
        features.set_feature("phone_signin", True, actor=w["board"])
    # The single-switch address never switches it.
    client.post(reverse("feature_settings"), {"feature": "phone_signin", "enabled": "on"})
    assert features.enabled("phone_signin") is False


def test_switching_phone_codes_on_tells_the_board_by_count_and_is_audited(
    client, w, django_capture_on_commit_callbacks
):
    from django.core import mail

    other = make_member(board=True)
    client.force_login(w["board"])
    _fresh(client)
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        response = _people_step(client, on=True)
    assert response.status_code == 302
    assert features.enabled("phone_signin") is True
    event = AuditEvent.objects.filter(action="feature.switched").latest("pk")
    assert event.metadata == {"feature": "phone_signin", "enabled": True, "people": 0}
    told = [m for m in mail.outbox if other.email in m.to]
    assert told and "switched on" in told[0].subject
    assert "Nobody uses it" in told[0].body


def test_switching_phone_codes_off_shows_who_needs_recovery_and_asks_first(
    client, w, django_capture_on_commit_callbacks
):
    import datetime

    from django.core import mail
    from django.utils import timezone

    from accounts.models import PhoneSignIn
    from core.models import FeatureSetting
    from core.scoping import system_access

    FeatureSetting.objects.create(key="phone_signin", enabled=True)
    for _ in range(2):
        owner = make_member(lots=[LotFactory()], mfa=False)
        with system_access("t"):
            PhoneSignIn.objects.create(
                user=owner,
                number="+12155550142",
                usable_from=timezone.now() - datetime.timedelta(hours=1),
            )
    client.force_login(w["board"])
    _fresh(client)
    response = _people_step(client, on=False)
    assert response.status_code == 200
    page = response.content.decode()
    assert "2 people sign in with codes by phone and will need" in page
    assert features.enabled("phone_signin") is True
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        _people_step(client, on=False, confirm="yes")
    assert features.enabled("phone_signin") is False
    event = AuditEvent.objects.filter(action="feature.switched").latest("pk")
    assert event.metadata["people"] == 2 and event.metadata["enabled"] is False
    told = [m for m in mail.outbox if "switched off" in m.subject]
    assert told and "2 people use it" in told[0].body
    assert "+1215" not in told[0].body

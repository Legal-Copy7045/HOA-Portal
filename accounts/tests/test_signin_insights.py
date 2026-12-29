"""Sign-in insights and removing passwords (D-SIGNIN-EASY, owner 2026-12-21:
"I'd also like to get some insights into failed logins to see if it's
friction or attacks"; "can we also see who has passwords set (not what they
are) and have a purge button?"). Counts only: no homeowner name, address or
whole IP on the page; a password goes only where another way in remains."""

from __future__ import annotations

import datetime
import time

import pytest
from allauth.mfa.models import Authenticator
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts import password_purge, signin_insights
from accounts.models import User
from audit.models import AuditEvent, AuditEventNetwork, Outcome
from audit.services import hash_identifier, record_event
from community.models import Role
from community.tests.factories import LotFactory, enroll_totp, make_member
from core import sysadmin

pytestmark = pytest.mark.django_db

FRESH = {"method": "mfa", "type": "totp"}


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def _client(user, *, fresh=True):
    c = Client()
    c.force_login(user)
    if fresh:
        s = c.session
        s["account_authentication_methods"] = [{**FRESH, "at": time.time()}]
        s.save()
    return c


def _fail(action, *, user=None, ip="", minutes_ago=30, metadata=None, subject=""):
    e = record_event(
        action,
        target=user,
        outcome=Outcome.FAILURE,
        subject_hash=subject,
        metadata=metadata or {},
        occurred_at=timezone.now() - datetime.timedelta(minutes=minutes_ago),
    )
    if ip:
        AuditEventNetwork.objects.create(event=e, ip_address=ip)
    return e


def _login(user, minutes_ago):
    record_event(
        "auth.login",
        actor=user,
        target=user,
        metadata={"method": "code", "factor": "totp"},
        occurred_at=timezone.now() - datetime.timedelta(minutes=minutes_ago),
    )


# --- classification ------------------------------------------------------------------------


def test_each_failure_gets_its_reason():
    owner = make_member(lots=[LotFactory()])
    _fail("auth.login_failed", user=owner)
    _fail("auth.login_failed", subject=hash_identifier("nobody@example.com"))
    _fail("auth.code_rejected", user=owner, metadata={"last_attempt": False})
    _fail("auth.code_unknown_email", subject=hash_identifier("x@example.com"))
    _fail("auth.mfa_failed", user=owner, metadata={"type": "totp"})
    _fail("auth.mfa_failed", user=owner, metadata={"type": "webauthn"})
    _fail("auth.mfa_failed", user=owner, metadata={"type": "recovery_codes"})
    _fail("auth.passkey_canceled")
    _fail("auth.lockout", subject=hash_identifier("y@example.com"))
    data = signin_insights.insights(7)
    got = {r["key"]: r["count"] for r in data["reasons"]}
    assert got == {
        "password": 1,  # nosec B105 (a count)
        "unknown": 2,
        "code": 1,
        "app": 2,  # an app code and a recovery code share one box
        "passkey": 1,
        "canceled": 1,
        "lockout": 1,
    }
    assert data["unknown_addresses"] == 2


def test_a_failure_then_a_sign_in_is_friction():
    owner = make_member(lots=[LotFactory()])
    _fail("auth.code_rejected", user=owner, minutes_ago=40)
    _login(owner, minutes_ago=35)
    data = signin_insights.insights(7)
    assert data["verdict"] == "Likely friction"
    assert (data["friction"], data["stuck"]) == (1, 0)
    assert not data["signals"]


def test_one_network_on_many_accounts_is_an_attack():
    for _ in range(signin_insights.SPREAD_ACCOUNTS):
        _fail("auth.login_failed", user=make_member(), ip="203.0.113.7")
    data = signin_insights.insights(7)
    assert data["verdict"] == "Likely attack"
    assert data["networks"][0]["network"] == "203.0.113.0/24"
    assert data["networks"][0]["spread"]


def test_many_unknown_addresses_is_an_attack():
    for i in range(signin_insights.UNKNOWN_EMAILS):
        _fail("auth.code_unknown_email", subject=hash_identifier(f"n{i}@example.com"))
    assert signin_insights.insights(7)["verdict"] == "Likely attack"


def test_a_lockout_that_never_gets_in_is_an_attack():
    from django.test import RequestFactory

    from accounts.signals import connect_optional_signals  # noqa: F401  (connected at start)

    owner = make_member(lots=[LotFactory()])
    from axes.signals import user_locked_out

    user_locked_out.send(
        sender="axes", request=RequestFactory().post("/"), username=owner.email, ip_address=""
    )
    e = AuditEvent.objects.get(action="auth.lockout")
    assert e.target_id == str(owner.pk)  # SIR-803 (design): the real record names the account
    data = signin_insights.insights(7)
    assert data["verdict"] == "Likely attack"


def test_a_failed_re_check_is_not_a_failed_sign_in():
    """SIR-805 (logic): allauth's reauthentication failures are left out."""
    from allauth.mfa.models import Authenticator as A
    from allauth.mfa.signals import authentication_failed
    from django.test import RequestFactory

    owner = make_member(lots=[LotFactory()])
    auth = A.objects.filter(user=owner).first()
    authentication_failed.send(
        sender=A,
        request=RequestFactory().post("/"),
        user=owner,
        authenticator=auth,
        reauthentication=True,
    )
    assert not AuditEvent.objects.filter(action="auth.mfa_failed").exists()


def test_the_first_bar_holds_only_its_own_time():
    """SIR-805 (design): a failure just before the chart starts is not drawn."""
    now = timezone.now()
    rows = [
        signin_insights._Row(now - datetime.timedelta(hours=24, minutes=30), "code", "", "", "")
    ]
    trend = signin_insights._trend(rows, {}, now, 1)
    assert sum(t["failed"] for t in trend) == 0


def test_older_failures_fall_outside_the_period():
    _fail("auth.login_failed", user=make_member(), minutes_ago=60 * 24 * 3)
    assert signin_insights.insights(1)["total"] == 0
    assert signin_insights.insights(7)["total"] == 1


def test_networks_are_cut_never_whole_addresses():
    assert signin_insights.network_of("198.51.100.23") == "198.51.100.0/24"
    assert signin_insights.network_of("2001:db8:1:2:3:4:5:6") == "2001:db8:1:2::/64"
    assert signin_insights.network_of("bad") == ""


def test_country_comes_from_cloudflare():
    from django.test import RequestFactory

    from accounts.signals import country

    req = RequestFactory().get("/", HTTP_CF_IPCOUNTRY="de")
    assert country(req) == {"country": "DE"}
    assert country(RequestFactory().get("/", HTTP_CF_IPCOUNTRY="XX1")) == {}
    assert country(None) == {}


# --- the page --------------------------------------------------------------------------------


def test_only_a_sysadmin_opens_the_page(admin):
    board = make_member(board=True, lots=[LotFactory()])
    owner = make_member(lots=[LotFactory()])
    url = reverse("signin_insights")
    assert _client(admin).get(url).status_code == 200
    assert _client(board).get(url).status_code == 403
    assert _client(owner).get(url).status_code == 403
    assert Client().get(url).status_code == 302


def test_the_page_shows_counts_never_whole_addresses_or_owner_names(admin):
    owner = make_member(lots=[LotFactory()])
    owner.set_password("Old-passw0rd-kept!")
    owner.save()
    with_name = owner.person.display_name if hasattr(owner, "person") else ""
    _fail("auth.login_failed", user=owner, ip="198.51.100.23", metadata={"country": "US"})
    html = _client(admin).get(reverse("signin_insights") + "?days=30").content.decode()
    assert "198.51.100.0/24" in html and "198.51.100.23" not in html
    assert owner.email not in html
    if with_name:
        assert with_name not in html
    assert 'data-testid="si-password-owners"' in html


def test_a_bad_period_falls_back(admin):
    assert _client(admin).get(reverse("signin_insights") + "?days=abc").status_code == 200
    assert _client(admin).get(reverse("signin_insights") + "?days=999").status_code == 200


def test_system_administration_has_the_card(admin):
    assert sysadmin.url("signins") == reverse("signin_insights")
    html = _client(admin).get(reverse("sysadmin_home")).content.decode()
    assert "Sign-in insights" in html and "No failed sign-ins" in html


# --- passkey canceled ----------------------------------------------------------------------


def test_a_canceled_passkey_is_counted_with_the_country_only(settings):
    settings.TRUSTED_PROXY_CIDRS = ["127.0.0.0/8"]
    c = Client(enforce_csrf_checks=False)
    r = c.post(reverse("passkey_canceled"), HTTP_CF_IPCOUNTRY="GB")
    assert r.status_code == 204
    e = AuditEvent.objects.get(action="auth.passkey_canceled")
    assert e.metadata == {"country": "GB"} and e.actor_id is None and not e.target_id
    assert Client().get(reverse("passkey_canceled")).status_code == 405


def test_passkey_canceled_needs_the_csrf_token():
    c = Client(enforce_csrf_checks=True)
    assert c.post(reverse("passkey_canceled")).status_code == 403


def test_passkey_canceled_is_rate_limited():
    c = Client()
    codes = [c.post(reverse("passkey_canceled")).status_code for _ in range(21)]
    assert codes[-1] == 429
    assert AuditEvent.objects.filter(action="auth.passkey_canceled").count() == 20


def test_passkey_canceled_has_a_limit_for_everyone_together():
    """Catch-up #431 (EXP-001): each report is an audit row that is never removed."""
    from django.conf import settings

    assert "/d/key" in settings.ACCOUNT_RATE_LIMITS["passkey_canceled"]


def test_the_sign_in_page_loads_the_cancel_counter():
    html = Client().get(reverse("account_login")).content.decode()
    if "passkey_login" in html:
        assert "passkey-cancel.js" in html and reverse("passkey_canceled") in html


# --- D-PASSKEY-FIRST: the browser offers a passkey it holds ----------------------------------


def test_the_browser_may_offer_a_saved_passkey_under_the_email_box():
    html = Client().get(reverse("account_login")).content.decode()
    box = html[html.index('name="login"') - 60 : html.index('name="login"') + 200]
    # "email" stays first, so saved email addresses are still offered to everyone else.
    assert 'autocomplete="email webauthn"' in box
    # The button's own script first: the offer listens for what it reports.
    assert html.index("passkey-cancel.js") < html.index("js/passkey-offer.js")


def test_without_passkey_sign_in_the_email_box_is_as_before(settings):
    settings.MFA_PASSKEY_LOGIN_ENABLED = False
    html = Client().get(reverse("account_login")).content.decode()
    assert 'autocomplete="email"' in html
    assert "webauthn" not in html and "passkey-offer.js" not in html


def test_the_offer_says_nothing_about_who_has_an_account():
    """The page asks the browser for any passkey of this site: no list of logins or keys."""
    owner = make_member(lots=[LotFactory()], email="has@example.com")
    assert owner.pk
    r = Client().get(reverse("mfa_login_webauthn"), HTTP_ACCEPT="application/json")
    asked = r.json()["request_options"]["publicKey"]
    assert r.status_code == 200 and not asked.get("allowCredentials")
    assert "has@example.com" not in r.content.decode()


# --- who has a password and removing them ---------------------------------------------------


def _with_password(user):
    user.set_password("Old-passw0rd-kept!")
    user.save()
    return user


def _passkey(user):
    Authenticator.objects.create(user=user, type=Authenticator.Type.WEBAUTHN, data={})


def test_the_list_names_board_and_staff_and_counts_homeowners(admin):
    board = _with_password(make_member(board=True, lots=[LotFactory()]))
    owner = _with_password(make_member(lots=[LotFactory()], mfa=False))
    found = password_purge.overview(admin)
    assert [r["pk"] for r in found.staff] == [board.pk]
    assert found.staff[0]["removable"]  # make_member enrolls an app; every login has an email
    assert found.owners == 1 and found.owners_removable == 0
    assert owner.pk not in [r["pk"] for r in found.staff]


def test_a_held_emailed_code_is_no_way_in(admin):
    """Catch-up #431 (EXP-003): during the pre-launch hold a homeowner gets no code."""
    from unittest import mock

    owner = make_member(lots=[LotFactory()])
    with_key = make_member(lots=[LotFactory()], mfa=False)
    _passkey(with_key)
    ids = [owner.pk, with_key.pk]
    assert password_purge.other_way_in(ids) == set(ids)
    with (
        mock.patch("comms.mailhold.active", return_value=True),
        mock.patch("comms.mailhold.allowed_user_ids", return_value={admin.pk}),
        mock.patch("comms.mailhold.signups_open", return_value=False),
    ):
        assert password_purge.other_way_in(ids) == {with_key.pk}


def test_removing_needs_a_fresh_check(admin):
    board = _with_password(make_member(board=True, lots=[LotFactory()]))
    r = _client(admin, fresh=False).post(reverse("password_purge"), {"who": board.pk})
    assert r.status_code == 302 and "reauthenticate" in r["Location"]
    assert User.objects.get(pk=board.pk).has_usable_password()


def test_remove_one_password_is_audited_and_emailed(admin, django_capture_on_commit_callbacks):
    board = _with_password(make_member(board=True, lots=[LotFactory()]))
    _passkey(board)
    mail.outbox.clear()
    c = _client(admin)
    with django_capture_on_commit_callbacks(execute=True):
        r = c.post(reverse("password_purge"), {"who": board.pk})
    assert r.status_code == 302
    assert not User.objects.get(pk=board.pk).has_usable_password()
    e = AuditEvent.objects.get(action="password.removed")
    assert e.target_id == str(board.pk) and e.actor_id == admin.pk
    assert e.metadata == {"bulk": False}
    assert any("Your password was removed" in m.subject for m in mail.outbox)
    body = next(m.body for m in mail.outbox if "password was removed" in m.subject)
    assert "Old-passw0rd" not in body


def test_remove_all_skips_anyone_who_would_be_locked_out(admin, django_capture_on_commit_callbacks):
    kept = _with_password(make_member(lots=[LotFactory()], mfa=False))
    going = _with_password(make_member(lots=[LotFactory()]))
    _with_password(admin)
    with django_capture_on_commit_callbacks(execute=True):
        r = _client(admin).post(reverse("password_purge"), {"who": "all"}, follow=True)
    assert User.objects.get(pk=kept.pk).has_usable_password()
    assert not User.objects.get(pk=going.pk).has_usable_password()
    assert not User.objects.get(pk=admin.pk).has_usable_password()
    text = r.content.decode()
    assert "1 homeowner" in text and "Kept" in text
    removed = AuditEvent.objects.filter(action="password.removed")
    assert removed.count() == 2
    assert all(e.metadata == {"bulk": True} for e in removed)


def test_removing_my_own_password_keeps_me_signed_in(admin, django_capture_on_commit_callbacks):
    _with_password(admin)
    c = _client(admin)
    with django_capture_on_commit_callbacks(execute=True):
        c.post(reverse("password_purge"), {"who": admin.pk})
    assert not User.objects.get(pk=admin.pk).has_usable_password()
    assert c.get(reverse("signin_insights")).status_code == 200


def test_my_last_way_in_is_never_removed(django_capture_on_commit_callbacks):
    me = make_member(roles=[Role.SYSADMIN], mfa=False)
    _with_password(me)
    passkey_free = password_purge.other_way_in([me.pk])
    assert me.pk not in passkey_free
    with django_capture_on_commit_callbacks(execute=True):
        _client(me).post(reverse("password_purge"), {"who": me.pk})
    assert User.objects.get(pk=me.pk).has_usable_password()


def test_a_method_still_waiting_is_not_another_way_in():
    """SIR-804 (design): a passkey in its 24-hour wait doesn't count."""
    from accounts import new_methods

    owner = make_member(lots=[LotFactory()], mfa=False)
    _passkey(owner)
    assert owner.pk in password_purge.other_way_in([owner.pk])
    pk = Authenticator.objects.get(user=owner).pk
    import unittest.mock as m

    with m.patch.object(new_methods, "waiting_ids", lambda user, now=None: frozenset({pk})):
        assert owner.pk not in password_purge.other_way_in([owner.pk])


def test_an_app_alone_counts_after_the_emailed_code():
    owner = make_member(lots=[LotFactory()], mfa=False)
    enroll_totp(owner)
    assert owner.pk in password_purge.other_way_in([owner.pk])


def test_only_a_sysadmin_removes_passwords(admin):
    board = make_member(board=True, lots=[LotFactory()])
    target = _with_password(make_member(lots=[LotFactory()]))
    assert _client(board).post(reverse("password_purge"), {"who": target.pk}).status_code == 403
    assert User.objects.get(pk=target.pk).has_usable_password()


def test_an_unknown_choice_changes_nothing(admin):
    target = _with_password(make_member(lots=[LotFactory()]))
    _client(admin).post(reverse("password_purge"), {"who": "x"})
    _client(admin).post(reverse("password_purge"), {"who": "99999"})
    assert User.objects.get(pk=target.pk).has_usable_password()
    assert not AuditEvent.objects.filter(action="password.removed").exists()


@pytest.mark.parametrize(("proxy", "kept"), [("127.0.0.1", True), ("203.0.113.9", False)])
def test_the_country_is_read_only_behind_the_trusted_proxy(settings, proxy, kept):
    """#446 SEC-004: a visitor reaching the portal another way can't choose it."""
    from django.test import RequestFactory

    from accounts.signals import country
    from core.net import TrustedProxyMiddleware

    settings.TRUSTED_PROXY_CIDRS = ["127.0.0.0/8"]
    request = RequestFactory().get("/", HTTP_CF_IPCOUNTRY="US", REMOTE_ADDR=proxy)
    TrustedProxyMiddleware(lambda r: None)(request)
    assert country(request) == ({"country": "US"} if kept else {})

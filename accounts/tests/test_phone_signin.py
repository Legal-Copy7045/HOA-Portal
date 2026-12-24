"""Sign-in codes by phone for homeowners (D164, owner 2026-12-01).

Owner-only, off by default, opt-in; limits per person and per client
address; Twilio's line check; a 24-hour wait on new numbers; notices when
contact or payment details change; the elevation guard (an appointed person
holds no privileged power until a passkey or app is set up and used in the
session, setup mode included); the audit names the method, never a number;
the masked copy masks the numbers; one owner never reaches another's phone;
the keys live on Keys and connections. No test touches the network: Twilio
is a fake (``FakeVerify``)."""

from __future__ import annotations

import datetime
import html
import json
import time

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import enrollment, phone_signin, twilio_verify
from accounts.models import PhoneCodeEvent, PhoneSignIn
from accounts.tests.helpers import PASSWORD
from accounts.twilio_verify import LineCheck
from audit.models import AuditEvent
from community.models import Role, SeatType
from community.tests.factories import LotFactory, days_ago, enroll_totp, make_member
from core import policy
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

# Fictional numbers only (555 exchange).
NUMBER = "+12155550142"
NUMBER_TYPED = "(215) 555-0142"
OTHER = "+12155550143"
CODE = "482913"


class FakeVerify:
    """Twilio Verify without the network: any 6 digits ``CODE`` pass."""

    name = "fake"
    available = True

    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.checked: list[str] = []
        self.line = LineCheck(True)

    def start(self, to, channel):
        self.sent.append((to, channel))

    def check(self, to, code):
        self.checked.append(to)
        return code == CODE

    def lookup(self, number, *, last_verified=None):
        return self.line

    def check_service(self):
        return True


@pytest.fixture
def fake(monkeypatch):
    double = FakeVerify()
    monkeypatch.setattr(phone_signin, "provider", lambda: double)
    return double


@pytest.fixture
def feature_on():
    return FeatureSetting.objects.create(key="phone_signin", enabled=True)


def _owner(**kwargs):
    user = make_member(lots=[LotFactory()], mfa=False, **kwargs)
    user.set_password(PASSWORD)
    user.save()
    return user


def _plant(user, number=NUMBER, *, usable=True):
    with system_access("test"):
        return PhoneSignIn.objects.create(
            user=user,
            number=number,
            usable_from=timezone.now() - datetime.timedelta(hours=0 if usable else -24),
        )


def _window(client):
    session = client.session
    session[enrollment.SESSION_KEY] = 2**40
    session.save()


def _cool_down():
    """Move earlier sends out of the 60-second wait (time passing)."""
    PhoneCodeEvent.objects.unscoped("t").update(at=timezone.now() - datetime.timedelta(minutes=2))


def _sign_in(client, user, *, channel="sms", code=CODE):
    response = client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_phone_authenticate")
    client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": channel})
    return client.post(reverse("mfa_phone_authenticate"), {"action": "verify", "code": code})


def _reconfirmed(client):
    """EXP-003: a new code to the current number was typed back just now."""
    session = client.session
    session[phone_signin.RECONFIRM_KEY] = time.time()
    session.save()


def _signed_in(client):
    return client.session.get("_auth_user_id")


def _all_audit_text() -> str:
    rows = AuditEvent.objects.all()
    return json.dumps([[r.action, r.metadata] for r in rows], default=str)


# --- Off by default; owners only ------------------------------------------------------------


def test_off_by_default(client, fake):
    from core import features

    owner = _owner()
    assert features.enabled("phone_signin") is False
    assert phone_signin.enrol_refusal(owner) == "off"
    client.force_login(owner)
    _window(client)
    assert client.get(reverse("mfa_phone_setup")).status_code == 404
    assert b"phone-signin-option" not in client.get(reverse("mfa_index")).content
    # A number planted while off is never used: the sign-in step stops.
    _plant(owner)
    client.logout()
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("account_login")
    assert _signed_in(client) is None and fake.sent == []


@pytest.mark.parametrize(
    "who", ["board_owner", "board", "arc_reviewer", "auditor", "sysadmin", "manager", "officer"]
)
def test_board_and_staff_can_never_enrol(client, fake, feature_on, who):
    from community import services
    from community.models import Office

    if who == "board_owner":
        user = make_member(board=True, lots=[LotFactory()], mfa=False)
    elif who in ("board", "officer"):
        user = make_member(board=True, mfa=False)
        if who == "officer":
            services.record_office(
                person=user.person, office=Office.TREASURER, start_date=days_ago(5), actor=SYSTEM
            )
    else:
        user = make_member(lots=[LotFactory()], roles=[who], mfa=False)
    assert phone_signin.eligible(user) is False
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.start_enrolment(user, NUMBER_TYPED, "sms", request=_request(user))
    assert exc.value.code == "not_eligible"
    client.force_login(user)
    _window(client)
    assert client.get(reverse("mfa_phone_setup")).status_code == 404
    client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    assert fake.sent == [] and not PhoneSignIn.objects.unscoped("t").exists()


def test_a_board_member_who_left_recently_cannot_enrol_yet(feature_on, fake):
    from community import services
    from community.models import BoardSeat

    user = make_member(board=True, lots=[LotFactory()], mfa=False)
    seat = BoardSeat.objects.unscoped("t").get(person=user.person)
    services.end_board_seat(seat=seat, ended_on=days_ago(3), reason="resigned", actor=SYSTEM)
    policy.invalidate_roles()
    assert policy.held_roles(user).groups == {policy.OWNER}
    assert phone_signin.eligible(user) is False  # within 30 days of a seat


def test_contacts_are_eligible(feature_on):
    owner = _owner()
    assert phone_signin.eligible(owner)
    staff = _owner()
    staff.is_staff = True
    assert phone_signin.eligible(staff) is False


def test_a_board_member_with_a_planted_number_is_asked_for_the_app(client, fake, feature_on):
    """Even with a phone row, a board member with an app is asked for the app;
    the phone step never runs and no code is sent."""
    user = make_member(board=True, lots=[LotFactory()])
    user.set_password(PASSWORD)
    user.save()
    _plant(user)
    response = client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_authenticate")
    assert client.get(reverse("mfa_phone_authenticate"))["Location"] == reverse("account_login")
    assert fake.sent == []


# --- Setting up and signing in --------------------------------------------------------------


def _request(user, ip="198.51.100.7"):
    from django.contrib.sessions.backends.db import SessionStore
    from django.test import RequestFactory

    request = RequestFactory().post("/", REMOTE_ADDR=ip)
    request.user = user
    request.session = SessionStore()
    return request


def test_owner_sets_up_in_the_setup_window_and_signs_in_with_a_text(client, fake, feature_on):
    owner = _owner()
    client.force_login(owner)
    _window(client)
    page = client.get(reverse("mfa_index")).content.decode()
    # Passkey first, the app second, phone codes as the simpler option.
    assert (
        page.index(reverse("mfa_add_webauthn"))
        < page.index(reverse("mfa_activate_totp"))
        < page.index("phone-signin-option")
    )
    response = client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    assert response["Location"] == reverse("mfa_phone_confirm")
    assert fake.sent == [(NUMBER, "sms")]
    response = client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    # Phone codes have no recovery codes, so setup ends here (owner 2026-12-08:
    # this used to land on the POST-only "I've saved them" URL, a 405).
    assert response["Location"] != reverse("account_setup_done")
    assert client.get(response["Location"], follow=True).status_code == 200
    row = PhoneSignIn.objects.unscoped("t").get(user=owner)
    assert row.number == NUMBER and row.usable_from <= timezone.now()  # first, in the window
    client.logout()

    # Password alone never signs in.
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_phone_authenticate")
    assert _signed_in(client) is None
    page = client.get(reverse("mfa_phone_authenticate")).content.decode()
    assert "0142" not in page and "555" not in page  # no number shown
    client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": "sms"})
    client.post(reverse("mfa_phone_authenticate"), {"action": "verify", "code": "000000"})
    assert _signed_in(client) is None
    client.post(reverse("mfa_phone_authenticate"), {"action": "verify", "code": CODE})
    assert _signed_in(client) == str(owner.pk)
    assert client.get(reverse("home")).status_code in (200, 302)
    assert client.get(reverse("home")).get("Location") != reverse("mfa_index")
    event = AuditEvent.objects.filter(action="auth.login").latest("id")
    assert event.metadata == {"method": "password", "factor": "phone_sms"}


def test_voice_call_is_recorded_as_a_call(client, fake, feature_on):
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner, channel="call")
    assert _signed_in(client) == str(owner.pk)
    assert fake.sent == [(NUMBER, "call")]
    assert AuditEvent.objects.filter(action="auth.login").latest("id").metadata["factor"] == (
        "phone_call"
    )


def test_the_audit_never_carries_a_number_or_code(client, fake, feature_on):
    owner = _owner()
    client.force_login(owner)
    _window(client)
    client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    client.logout()
    _cool_down()
    _sign_in(client, owner)
    text = _all_audit_text()
    for value in (NUMBER, "2155550142", "555-0142", CODE):
        assert value not in text
    actions = set(AuditEvent.objects.values_list("action", flat=True))
    assert {"phone_signin.code_sent", "phone_signin.number_set", "auth.login"} <= actions


def test_the_sign_in_step_is_only_open_during_a_sign_in(client, fake, feature_on):
    assert client.get(reverse("mfa_phone_authenticate"))["Location"] == reverse("account_login")
    response = client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": "sms"})
    assert response["Location"] == reverse("account_login") and fake.sent == []


def test_an_app_replaces_the_phone_at_sign_in(client, fake, feature_on):
    owner = _owner()
    _plant(owner)
    enroll_totp(owner)
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_authenticate")
    assert phone_signin.signin_refusal(owner) == "has_strong"


# --- The 24-hour wait ----------------------------------------------------------------------


def test_a_number_added_by_someone_who_can_sign_in_waits_24_hours(client, fake, feature_on):
    owner = _owner()
    enroll_totp(owner)
    client.force_login(owner)
    _strong_session(client, owner)  # EXP-003: a fresh check with the app
    client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    row = PhoneSignIn.objects.unscoped("t").get(user=owner)
    assert row.usable_from > timezone.now() + datetime.timedelta(hours=23)
    assert row.usable_number() == ""


def test_a_changed_number_waits_and_the_old_one_keeps_working(client, fake, feature_on):
    owner = _owner()
    _plant(owner, NUMBER)
    session_user = _sign_in(client, owner)
    assert _signed_in(client) == str(owner.pk), session_user
    _reconfirmed(client)
    _cool_down()
    client.post(reverse("mfa_phone_setup"), {"number": "215-555-0143", "channel": "sms"})
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    row = PhoneSignIn.objects.unscoped("t").get(user=owner)
    assert row.number == OTHER and row.previous_number == NUMBER
    assert row.usable_number() == NUMBER
    # The old number gets the next sign-in code...
    client.logout()
    _cool_down()
    fake.sent.clear()
    _sign_in(client, owner)
    assert fake.sent == [(NUMBER, "sms")] and _signed_in(client) == str(owner.pk)
    # ... and once the wait is over, the new one.
    PhoneSignIn.objects.unscoped("t").update(usable_from=timezone.now())
    client.logout()
    PhoneCodeEvent.objects.unscoped("t").update(at=timezone.now() - datetime.timedelta(hours=2))
    fake.sent.clear()
    _sign_in(client, owner)
    assert fake.sent == [(OTHER, "sms")]


# --- Limits --------------------------------------------------------------------------------


def test_a_repeated_tap_within_a_minute_sends_nothing(feature_on, fake):
    owner = _owner()
    _plant(owner)
    phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    assert exc.value.code == "cooldown" and len(fake.sent) == 1


def test_sends_per_person_are_limited(feature_on, fake):
    owner = _owner()
    _plant(owner)
    for _ in range(3):
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
        _cool_down()
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.send_signin_code(owner, "sms", request=_request(owner, ip="198.51.100.8"))
    assert exc.value.code == "limit" and len(fake.sent) == 3
    assert AuditEvent.objects.filter(
        action="phone_signin.refused", metadata__reason="limit"
    ).exists()


def test_sends_per_address_are_limited_across_people(feature_on, fake):
    owners = [_owner() for _ in range(11)]
    for owner in owners:
        _plant(owner)
    for owner in owners[:10]:
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.send_signin_code(owners[10], "sms", request=_request(owners[10]))
    assert exc.value.code == "limit" and len(fake.sent) == 10
    # Another address is not held up by it.
    phone_signin.send_signin_code(owners[10], "sms", request=_request(owners[10], ip="192.0.2.9"))
    assert len(fake.sent) == 11


def test_wrong_codes_are_limited_and_then_nothing_is_sent_or_checked(feature_on, fake):
    owner = _owner()
    _plant(owner)
    phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    for _ in range(5):
        assert not phone_signin.check_signin_code(owner, "111111", request=_request(owner))
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.check_signin_code(owner, CODE, request=_request(owner))
    assert exc.value.code == "check_limit" and len(fake.checked) == 5
    _cool_down()
    with pytest.raises(phone_signin.PhoneSignInError):
        phone_signin.send_signin_code(owner, "sms", request=_request(owner, ip="192.0.2.10"))
    assert len(fake.sent) == 1


def test_codes_that_are_not_digits_never_reach_twilio(feature_on, fake):
    owner = _owner()
    _plant(owner)
    assert not phone_signin.check_signin_code(owner, "<script>", request=_request(owner))
    assert fake.checked == []


# --- The line check (Lookup) ---------------------------------------------------------------


@pytest.mark.parametrize("code", ["voip", "sim_swap", "reassigned", "unavailable"])
def test_the_line_check_refuses_before_any_code(feature_on, fake, code):
    owner = _owner()
    _plant(owner)
    fake.line = LineCheck(False, code)
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    assert exc.value.code == code and fake.sent == []


def test_a_landline_gets_calls_only(feature_on, fake):
    owner = _owner()
    _plant(owner)
    fake.line = LineCheck(True, landline=True)
    with pytest.raises(phone_signin.PhoneSignInError):
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    _cool_down()
    phone_signin.send_signin_code(owner, "call", request=_request(owner))
    assert fake.sent == [(NUMBER, "call")]


def test_lookup_answers_are_read():
    read = twilio_verify.read_lookup
    assert read({"line_type_intelligence": {"type": "nonFixedVoip"}}).code == "voip"
    assert read({"line_type_intelligence": {"type": "fixedVoip"}}).code == "voip"
    ok_swap = {"last_sim_swap": {"swapped_in_period": False}, "error_code": None}
    mobile = {"type": "mobile", "error_code": None}
    swapped = {"last_sim_swap": {"swapped_in_period": True}}
    assert read({"line_type_intelligence": mobile, "sim_swap": swapped}).code == "sim_swap"
    assert (
        read(
            {
                "line_type_intelligence": mobile,
                "sim_swap": ok_swap,
                "reassigned_number": {"is_number_reassigned": "yes"},
            },
            reassigned_asked=True,
        ).code
        == "reassigned"
    )
    assert read({"valid": False}).code == "invalid"
    assert read({"line_type_intelligence": mobile, "sim_swap": ok_swap}).ok
    # Aikido #1 (owner 2026-12-16): a check that gives no answer refuses.
    for data in (
        {"sim_swap": {"error_code": 60607}, "line_type_intelligence": mobile},
        {"sim_swap": {"error_code": 60620}, "line_type_intelligence": mobile},
        {"line_type_intelligence": mobile},
        {"line_type_intelligence": {"error_code": 60600}, "sim_swap": ok_swap},
        {},
        # Aikido PR comment (0.118): an answer without a known line type.
        {"line_type_intelligence": {"carrier_name": "X", "error_code": None}, "sim_swap": ok_swap},
        {"line_type_intelligence": {"type": "unknown"}, "sim_swap": ok_swap},
    ):
        assert read(data).code == "checks_missing", data
    landline = {"type": "landline", "error_code": None}
    assert read({"line_type_intelligence": landline, "sim_swap": {"error_code": 60606}}).landline
    asked = {"line_type_intelligence": mobile, "sim_swap": ok_swap}
    assert read(asked, reassigned_asked=True).code == "checks_missing"
    assert (
        read({**asked, "reassigned_number": {"error_code": 60600}}, reassigned_asked=True).code
        == "checks_missing"
    )
    assert read(
        {**asked, "reassigned_number": {"is_number_reassigned": "no", "error_code": None}},
        reassigned_asked=True,
    ).ok
    # Twilio holds no disconnect data for the number: a documented answer.
    no_data = {"is_number_reassigned": "no_data_available", "error_code": None}
    assert read({**asked, "reassigned_number": no_data}, reassigned_asked=True).ok
    # CodeRabbit sweep: a blank or unknown answer refuses.
    for unknown in (None, "", "unknown"):
        data = {**asked, "reassigned_number": {"is_number_reassigned": unknown, "carrier": "X"}}
        assert read(data, reassigned_asked=True).code == "checks_missing", unknown
        # The Keys and connections test says the same.
        state = twilio_verify._state(data["reassigned_number"], "reassigned_number")
        assert state == twilio_verify.NO_ANSWER, unknown


def test_the_keys_test_names_each_line_check(monkeypatch, settings):
    from accounts import twilio_verify as tv
    from core import credential_checks

    class Client:
        available = True
        checks = None

        def check_service(self):
            return True

        def lookup_checks(self):
            return self.checks

    monkeypatch.setattr(tv, "TwilioVerify", Client)
    assert credential_checks._twilio_verify().ok
    on, none = tv.ANSWERS, tv.NO_ANSWER
    Client.checks = {"line_type_intelligence": on, "sim_swap": on, "reassigned_number": on}
    result = credential_checks._twilio_verify()
    assert result.ok and "off" not in result.words
    Client.checks = {**Client.checks, "sim_swap": none}
    result = credential_checks._twilio_verify()
    assert not result.ok and "Recent SIM card change: NO ANSWER" in result.words


def test_the_keys_test_passes_and_names_checks_twilio_has_not_turned_on(monkeypatch):
    """D164 addendum (owner 2026-12-22): the owner's test phone showed the
    line type answering and the other two off; codes now work, and the test
    says which checks are off and what that leaves uncaught."""
    from accounts import twilio_verify as tv
    from core import credential_checks

    class Client:
        available = True
        checks = {
            "line_type_intelligence": tv.ANSWERS,
            "sim_swap": tv.OFF,
            "reassigned_number": tv.OFF,
        }

        def check_service(self):
            return True

        def lookup_checks(self):
            return self.checks

    monkeypatch.setattr(tv, "TwilioVerify", Client)
    result = credential_checks._twilio_verify()
    assert result.ok
    assert "Recent SIM card change: off (not approved" in result.words
    assert "Number given to someone else: off (not approved" in result.words
    assert "Line type (internet phone numbers): answers" in result.words
    assert "SIM swap" in result.words and "uses it by itself" in result.words
    # With one check off, only its own risk is named as not caught.
    Client.checks = {**Client.checks, "sim_swap": tv.ANSWERS}
    words = credential_checks._twilio_verify().words
    assert "so a number given to someone else is not caught" in words
    assert "a SIM swap" not in words
    # The line type check is never optional: off or silent, the test fails.
    for state in (tv.OFF, tv.NO_ANSWER):
        Client.checks = {**Client.checks, "line_type_intelligence": state}
        assert not credential_checks._twilio_verify().ok


def test_checks_twilio_has_not_approved_are_skipped_and_named():
    """D164 addendum (owner 2026-12-22): error 60606 (Lookup Package is Not
    Enabled) in the SIM change or reassigned number field skips that check;
    the line type check still decides, so internet numbers are refused."""
    read = twilio_verify.read_lookup
    mobile = {"type": "mobile", "error_code": None}
    not_enabled = {"error_code": 60606, "last_sim_swap": None}
    owners_phone = {"line_type_intelligence": mobile, "sim_swap": not_enabled}
    check = read(owners_phone)
    assert check.ok and check.off == ("sim_swap",)
    both = {**owners_phone, "reassigned_number": {"error_code": "60606"}}
    check = read(both, reassigned_asked=True)
    assert check.ok and check.off == ("sim_swap", "reassigned_number")
    # Still refused: an internet number, an unknown line, the line type
    # package itself "not enabled", and a swap Twilio does report.
    assert read({**both, "line_type_intelligence": {"type": "nonFixedVoip"}}).code == "voip"
    assert read({**both, "line_type_intelligence": {"type": "unknown"}}).code == "checks_missing"
    assert read({**both, "line_type_intelligence": {"error_code": 60606}}).code == "checks_missing"
    swapped = {"last_sim_swap": {"swapped_in_period": True}, "error_code": None}
    assert read({**both, "sim_swap": swapped}, reassigned_asked=True).code == "sim_swap"
    reassigned = {"is_number_reassigned": "yes", "error_code": None}
    assert read({**both, "reassigned_number": reassigned}, reassigned_asked=True).code == (
        "reassigned"
    )
    # Once Twilio approves a check it is used again, with no change here.
    ok_swap = {"last_sim_swap": {"swapped_in_period": False}, "error_code": None}
    check = read({"line_type_intelligence": mobile, "sim_swap": ok_swap})
    assert check.ok and check.off == ()


def _lookup_client(monkeypatch, settings, answers):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    monkeypatch.setattr(twilio_verify, "WHOLE_REFUSED_KEY", f"t-{time.monotonic_ns()}")
    asked = []

    def request(self, url, data=None):
        asked.append(url)
        return answers.pop(0)

    monkeypatch.setattr(twilio_verify.TwilioVerify, "_request", request)
    client = twilio_verify.TwilioVerify()
    client.account, client.token, client.service, client.available = "AC1", "t", "VA1", True
    return client, asked


def test_a_whole_lookup_refused_for_an_unapproved_package_asks_for_the_line_type_alone(
    monkeypatch, settings
):
    mobile = {"line_type_intelligence": {"type": "mobile", "error_code": None}}
    refused = (403, {"code": 60606})
    client, asked = _lookup_client(
        monkeypatch, settings, [refused, refused, refused, (200, mobile)]
    )
    check = client.lookup(NUMBER, last_verified=datetime.date(2026, 12, 1))
    assert check.ok and check.off == ("sim_swap", "reassigned_number")
    assert "sim_swap" in asked[0] and "reassigned_number" in asked[0]
    assert "sim_swap" in asked[1] and "reassigned_number" not in asked[1]
    assert "reassigned_number" in asked[2] and "LastVerifiedDate" in asked[2]
    assert asked[3].endswith("Fields=line_type_intelligence")
    # SIR-501: an approved SIM check is still used when only the reassigned
    # number check is not approved: a swapped SIM is refused.
    swapped = {
        **mobile,
        "sim_swap": {"last_sim_swap": {"swapped_in_period": True}, "error_code": None},
    }
    client, asked = _lookup_client(monkeypatch, settings, [refused, (200, swapped), refused])
    check = client.lookup(NUMBER, last_verified=datetime.date(2026, 12, 1))
    assert check.code == "sim_swap" and len(asked) == 3
    calm = {**swapped, "sim_swap": {"last_sim_swap": {"swapped_in_period": False}}}
    client, asked = _lookup_client(monkeypatch, settings, [refused, (200, calm), refused])
    check = client.lookup(NUMBER, last_verified=datetime.date(2026, 12, 1))
    assert check.ok and check.off == ("reassigned_number",)
    # Twilio's real answers list the packages not asked for as null: the
    # second answer's null never erases the first check's answer.
    good = {
        "line_type_intelligence": mobile["line_type_intelligence"],
        "sim_swap": {"last_sim_swap": {"swapped_in_period": False}},
        "reassigned_number": None,
    }
    other = {**good, "sim_swap": None, "reassigned_number": {"is_number_reassigned": "no"}}
    client, _ = _lookup_client(monkeypatch, settings, [refused, (200, good), (200, other)])
    check = client.lookup(NUMBER, last_verified=datetime.date(2026, 12, 1))
    assert check.ok and check.off == ()
    # A check asked alone that fails for another reason still refuses.
    client, _ = _lookup_client(monkeypatch, settings, [refused, (503, {"code": 60607})])
    assert client.lookup(NUMBER).code == "unavailable"
    # The line type still decides: an internet number is refused.
    voip = {"line_type_intelligence": {"type": "nonFixedVoip", "error_code": None}}
    client, _ = _lookup_client(
        monkeypatch, settings, [(400, {"code": 60606}), (400, {"code": 60606}), (200, voip)]
    )
    assert client.lookup(NUMBER).code == "voip"
    # Any other refusal of the whole request still refuses, with no retry.
    client, asked = _lookup_client(monkeypatch, settings, [(403, {"code": 20003})])
    assert client.lookup(NUMBER).code == "checks_missing" and len(asked) == 1


def test_a_lookup_refused_as_a_whole_is_not_asked_again_for_a_few_minutes(
    monkeypatch, settings, django_capture_on_commit_callbacks
):
    """Catch-up #444: one call fewer inside the person's row lock. Each check is still
    asked on its own, so one Twilio approves meanwhile is used at once."""
    mobile = {"line_type_intelligence": {"type": "mobile", "error_code": None}}
    refused = (403, {"code": 60606})
    client, asked = _lookup_client(monkeypatch, settings, [refused, refused, (200, mobile)])
    with django_capture_on_commit_callbacks(execute=True):
        assert client.lookup(NUMBER).off == ("sim_swap",) and len(asked) == 3
    swapped = {
        **mobile,
        "sim_swap": {"last_sim_swap": {"swapped_in_period": True}, "error_code": None},
    }
    answers = [(200, swapped)]
    monkeypatch.setattr(
        twilio_verify.TwilioVerify, "_request", lambda self, url, data=None: answers.pop(0)
    )
    assert client.lookup(NUMBER).code == "sim_swap" and answers == []
    # Once the few minutes are over it is asked as a whole again; the kept row never
    # expires by itself (reading an expired one deletes and locks it, BUG-001).
    from django.core.cache import cache

    assert cache.get(twilio_verify.WHOLE_REFUSED_KEY) > time.time()
    cache.set(twilio_verify.WHOLE_REFUSED_KEY, time.time() - 1, timeout=None)
    key = twilio_verify.WHOLE_REFUSED_KEY
    client, asked = _lookup_client(monkeypatch, settings, [(200, mobile)])
    monkeypatch.setattr(twilio_verify, "WHOLE_REFUSED_KEY", key)  # the one that ran out
    client.lookup(NUMBER, last_verified=datetime.date(2026, 12, 1))
    assert len(asked) == 1 and "sim_swap" in asked[0]


def test_the_keys_test_reads_each_check_from_twilio(monkeypatch, settings):
    from comms import testphone

    monkeypatch.setattr(testphone, "number", lambda: NUMBER)
    answer = {
        "line_type_intelligence": {"type": "mobile", "error_code": None},
        "sim_swap": {"error_code": 60606},
        "reassigned_number": {"error_code": 60607},
    }
    client, _ = _lookup_client(monkeypatch, settings, [(200, answer)])
    assert client.lookup_checks() == {
        "line_type_intelligence": twilio_verify.ANSWERS,
        "sim_swap": twilio_verify.OFF,
        "reassigned_number": twilio_verify.NO_ANSWER,
    }
    mobile = {"line_type_intelligence": {"type": "mobile", "error_code": None}}
    refused = (403, {"code": 60606})
    sim = {**mobile, "sim_swap": {"last_sim_swap": {"swapped_in_period": False}}}
    client, _ = _lookup_client(monkeypatch, settings, [refused, (200, sim), refused])
    assert client.lookup_checks() == {
        "line_type_intelligence": twilio_verify.ANSWERS,
        "sim_swap": twilio_verify.ANSWERS,
        "reassigned_number": twilio_verify.OFF,
    }
    client, _ = _lookup_client(monkeypatch, settings, [refused, refused, refused, (200, mobile)])
    assert client.lookup_checks() == {
        "line_type_intelligence": twilio_verify.ANSWERS,
        "sim_swap": twilio_verify.OFF,
        "reassigned_number": twilio_verify.OFF,
    }


def test_a_code_sent_with_a_check_off_names_it_in_the_audit(feature_on, fake):
    owner = _owner()
    _plant(owner)
    fake.line = LineCheck(True, off=("sim_swap",))
    phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    event = AuditEvent.objects.filter(action="phone_signin.code_sent").latest("id")
    assert event.metadata["checks_off"] == "sim_swap"
    assert NUMBER not in json.dumps(event.metadata)


# --- Notices when details change -----------------------------------------------------------


def test_a_changed_number_tells_the_owner_by_email(client, fake, feature_on):
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner)
    _reconfirmed(client)
    _cool_down()
    mail.outbox.clear()
    client.post(reverse("mfa_phone_setup"), {"number": "215-555-0143", "channel": "sms"})
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("django.db.transaction.on_commit", lambda fn, *a, **k: fn())
        client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    sent = [m for m in mail.outbox if owner.email in m.to]
    assert sent and "phone number your sign-in codes go to was changed" in sent[-1].body
    assert "0143" not in sent[-1].body and "0142" not in sent[-1].body


def test_contact_changes_tell_phone_code_users_only(feature_on, django_capture_on_commit_callbacks):
    from community import services
    from community.models import ContactMethodKind

    phone_user, other = _owner(), _owner()
    _plant(phone_user)
    for user in (phone_user, other):
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            services.add_contact_method(
                user.person,
                kind=ContactMethodKind.EMAIL,
                value=f"extra{user.pk}@example.com",
                actor=user,
            )
        got = [m for m in mail.outbox if "account details changed" in m.subject]
        assert bool(got) is (user == phone_user)
    assert (
        AuditEvent.objects.filter(
            action="phone_signin.change_notice", metadata__what="email"
        ).count()
        == 1
    )


def test_a_payment_change_tells_phone_code_users(feature_on, django_capture_on_commit_callbacks):
    from accounts.services import notify_contact_change

    owner = _owner()
    _plant(owner)
    with django_capture_on_commit_callbacks(execute=True):
        assert notify_contact_change(owner, "payment") is True
    assert any("automatic payments was changed" in m.body for m in mail.outbox)
    assert notify_contact_change(_owner(), "payment") is False


# --- Removing, resets and recovery ---------------------------------------------------------


def test_the_only_way_in_cannot_be_removed(client, fake, feature_on):
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner)
    client.post(reverse("mfa_phone_remove"))
    assert PhoneSignIn.objects.unscoped("t").filter(user=owner).exists()
    enroll_totp(owner)
    _strong_session(client, owner)  # EXP-003: a fresh check with the app
    client.post(reverse("mfa_phone_remove"))
    assert not PhoneSignIn.objects.unscoped("t").filter(user=owner).exists()


def test_an_assisted_reset_removes_phone_codes(feature_on):
    owner = _owner()
    _plant(owner)
    assert phone_signin.remove_for_reset(owner, reason="assisted_reset")
    assert not PhoneSignIn.objects.unscoped("t").exists()


def test_phone_code_owners_may_recover_even_while_codes_are_off():
    from accounts import recovery

    owner = _owner()
    assert recovery.eligible(owner) is False
    _plant(owner)
    assert recovery.eligible(owner) is True


# --- The elevation guard -------------------------------------------------------------------


def _appoint_board(user):
    from community import services

    services.record_board_seat(
        person=user.person, seat_type=SeatType.OWNER_ELECTED, term_start=days_ago(1), actor=SYSTEM
    )
    policy.invalidate_roles()


def _strong_session(client, user, kind="totp"):
    session = client.session
    records = list(session.get("account_authentication_methods") or [])
    records.append({"method": "mfa", "type": kind, "at": time.time()})
    session["account_authentication_methods"] = records
    session.save()


def test_an_appointed_phone_user_has_no_power_until_an_app_is_set_up_and_used(
    client, fake, feature_on
):
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner)
    _appoint_board(owner)
    # The appointment is recorded, but the powers stay off.
    assert policy.held_roles(owner).has(policy.BOARD)
    assert client.get(reverse("rollout")).status_code == 403
    page = client.get(reverse("home")).content.decode()
    assert "Set up a passkey or authenticator app for your new role" in page
    # Setting up an app alone is not enough: it must be used in this session.
    enroll_totp(owner)
    assert client.get(reverse("rollout")).status_code == 403
    assert "Confirm it's you with your passkey or app" in html.unescape(
        client.get(reverse("home")).content.decode()
    )
    _strong_session(client, owner)
    assert client.get(reverse("rollout")).status_code == 200
    assert "for your new role" not in client.get(reverse("home")).content.decode()
    # From now on the phone no longer counts for them at sign-in.
    assert phone_signin.signin_refusal(owner) == "has_strong"


@pytest.mark.parametrize("role", ["sysadmin", "manager", "arc_reviewer", "auditor"])
def test_every_privileged_role_is_held_back(client, fake, feature_on, role):
    from community import services
    from community.models import AppointedBy, RoleAssignment

    owner = _owner()
    _plant(owner)
    if role == Role.SYSADMIN:
        with system_access("t"):
            RoleAssignment.objects.create(person=owner.person, role=role, start_date=days_ago(1))
    else:
        services.grant_role(
            person=owner.person,
            role=role,
            start_date=days_ago(1),
            appointed_by=AppointedBy.BOARD,
            actor=SYSTEM,
        )
    policy.invalidate_roles()
    client.force_login(owner)
    response = client.get(reverse("home"))
    assert response.status_code == 200
    roles = response.wsgi_request.user._roles_cache[1]
    assert roles.groups & policy.PRIVILEGED_GROUPS == frozenset()
    assert roles.has(policy.OWNER) and not roles.offices


def test_outside_a_request_only_a_used_passkey_or_app_lifts_the_guard(feature_on):
    owner = _owner()
    _plant(owner)
    _appoint_board(owner)
    assert policy.can(owner, "seat.manage") is False
    enroll_totp(owner)
    policy.invalidate_roles()
    assert policy.can(owner, "seat.manage") is False  # set up, never used
    from allauth.mfa.models import Authenticator

    Authenticator.objects.get(user=owner, type=Authenticator.Type.TOTP).record_usage()
    policy.invalidate_roles()
    assert policy.can(owner, "seat.manage") is True


def test_people_who_never_used_phone_codes_are_untouched(client):
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    assert client.get(reverse("rollout")).status_code == 200


def test_setup_mode_does_not_bypass_the_guard(client, fake, feature_on):
    from core import setup_mode

    setup_mode.start(reason="test")
    assert setup_mode.on()
    owner = _owner()
    _plant(owner)
    _sign_in(client, owner)
    _appoint_board(owner)
    response = client.get(reverse("rollout"))
    assert response.status_code == 403
    request = response.wsgi_request
    from core import elevation

    token = elevation._session.set((owner.pk, elevation.strong_used(client.session)))
    try:
        assert setup_mode.may_act_alone(owner, request) is False
        assert policy.can(owner, "seat.manage") is False
    finally:
        elevation._session.reset(token)


def test_no_self_grant_through_the_guard(feature_on, fake):
    """The guard reads only the person's own authenticators and session: a
    phone code never lifts it, whatever the session says."""
    from core import elevation

    owner = _owner()
    _plant(owner)
    _appoint_board(owner)
    token = elevation._session.set(
        (
            owner.pk,
            elevation.strong_used(
                {"account_authentication_methods": [{"method": "phone", "at": time.time()}]}
            ),
        )
    )
    try:
        assert elevation.held_back(owner) is True
        assert policy.can(owner, "seat.manage") is False
    finally:
        elevation._session.reset(token)


# --- One owner never reaches another's phone ------------------------------------------------


def test_one_owner_cannot_see_or_change_another_owners_phone(client, fake, feature_on):
    a, b = _owner(), _owner()
    _plant(b, OTHER)
    _plant(a, NUMBER)
    _sign_in(client, a)
    _reconfirmed(client)
    for name in ("mfa_index", "mfa_phone_setup"):
        page = client.get(reverse(name)).content.decode()
        assert "0143" not in page and "0142" not in page
    _cool_down()
    client.post(reverse("mfa_phone_setup"), {"number": "215-555-0144", "channel": "sms"})
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    with system_access("t"):
        assert PhoneSignIn.objects.get(user=b).number == OTHER
        assert PhoneSignIn.objects.get(user=a).number == "+12155550144"
    # Scoped reads: A sees only A's row.
    assert list(PhoneSignIn.objects.for_user(a).values_list("user_id", flat=True)) == [a.pk]


def test_the_board_sees_only_a_count(client, feature_on):
    owner = _owner()
    _plant(owner)
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    page = client.get(reverse("setup_step", args=["people"])).content.decode()
    assert 'data-testid="phone-signin-count">1 person' in page
    assert "0142" not in page
    assert 'name="feature__phone_signin"' in page


def test_each_number_keeps_its_own_verified_date(client, fake, feature_on, monkeypatch):
    """Aikido #0: a code to the old number during the 24-hour wait moves only
    the old number's date; the new number's reassignment check still asks
    "since it was confirmed"."""
    owner = _owner()
    _plant(owner, NUMBER)
    _sign_in(client, owner)
    _reconfirmed(client)
    _cool_down()
    client.post(reverse("mfa_phone_setup"), {"number": "215-555-0143", "channel": "sms"})
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    confirmed = PhoneSignIn.objects.unscoped("t").get(user=owner).last_verified_at
    PhoneSignIn.objects.unscoped("t").update(
        last_verified_at=confirmed - datetime.timedelta(days=3)
    )
    client.logout()
    _cool_down()
    _sign_in(client, owner)  # to the old number, during the wait
    row = PhoneSignIn.objects.unscoped("t").get(user=owner)
    assert row.last_verified_at == confirmed - datetime.timedelta(days=3)
    assert row.previous_verified_at and row.previous_verified_at > confirmed
    asked = []
    monkeypatch.setattr(
        fake,
        "lookup",
        lambda number, *, last_verified=None: asked.append((number, last_verified)) or fake.line,
    )
    PhoneSignIn.objects.unscoped("t").update(usable_from=timezone.now())
    client.logout()
    PhoneCodeEvent.objects.unscoped("t").update(at=timezone.now() - datetime.timedelta(hours=2))
    _sign_in(client, owner)
    assert asked == [(OTHER, timezone.localdate(confirmed - datetime.timedelta(days=3)))]


# --- The masked copy -----------------------------------------------------------------------


def test_the_masked_copy_masks_sign_in_numbers(monkeypatch, settings):
    from core import maskcopy

    monkeypatch.setattr(maskcopy, "FICTIONAL_EXCHANGE", "556")
    owner = _owner()
    row = _plant(owner, NUMBER)
    with system_access("t"):
        PhoneSignIn.objects.filter(pk=row.pk).update(previous_number=OTHER)
        PhoneCodeEvent.objects.create(user=owner, kind="sent", ip_hash="x" * 64)
    report = maskcopy.mask("default")
    with system_access("t"):
        row.refresh_from_db()
    assert "2155550142" not in row.number.replace("-", "")
    assert "-556-01" in row.number and "-556-01" in row.previous_number
    assert report.dropped["accounts.PhoneCodeEvent"] == 1


# --- Keys and connections ------------------------------------------------------------------


def test_the_keys_live_on_keys_and_connections_with_the_text_rules():
    from core import credentials

    svc = credentials.BY_KEY["twilio_verify"]
    assert svc.approval is credentials.BY_KEY["sms"].approval is True
    assert svc.feature == "phone_signin"
    assert svc.field("TWILIO_VERIFY_AUTH_TOKEN").secret
    # No server fallback: nothing in settings.
    from django.conf import settings

    for name in svc.names:
        assert not getattr(settings, name, "")


def test_key_shapes_are_checked():
    from core import credential_checks

    problems = credential_checks.validate(
        "twilio_verify",
        {"TWILIO_VERIFY_ACCOUNT_SID": "XY1", "TWILIO_VERIFY_SERVICE_SID": "AB1"},
        merged={},
    )
    assert len(problems) == 2


def test_the_key_test_asks_for_the_service_and_sends_nothing(monkeypatch):
    from core import credential_checks

    calls = []

    def fake_request(self, url, data=None):
        calls.append((url, data))
        return 200, {"sid": "VA" + "0" * 32}

    monkeypatch.setattr(twilio_verify.TwilioVerify, "_request", fake_request)
    values = {
        "TWILIO_VERIFY_ACCOUNT_SID": "AC" + "0" * 32,
        "TWILIO_VERIFY_AUTH_TOKEN": "testonly-not-a-real-token",  # nosec B105
        "TWILIO_VERIFY_SERVICE_SID": "VA" + "0" * 32,
    }
    result = credential_checks.run("twilio_verify", values)
    assert result.ok
    assert calls == [(f"https://verify.twilio.com/v2/Services/VA{'0' * 32}", None)]


def test_a_saved_key_is_audited_by_name_only(feature_on, monkeypatch):
    from core import credential_checks, credentials

    admin = make_member(roles=[Role.SYSADMIN])
    monkeypatch.setattr(
        twilio_verify.TwilioVerify, "_request", lambda self, url, data=None: (200, {"sid": "VA1"})
    )
    token = "testonly-secret-value-1234"  # nosec B105
    values = {
        "TWILIO_VERIFY_ACCOUNT_SID": "AC" + "1" * 32,
        "TWILIO_VERIFY_AUTH_TOKEN": token,
        "TWILIO_VERIFY_SERVICE_SID": "VA" + "1" * 32,
    }
    result = credential_checks.run("twilio_verify", values)
    credentials.save(admin, "twilio_verify", values, test=result)
    assert token not in _all_audit_text()


def test_off_the_live_portal_codes_go_to_the_test_phone_only(settings):
    settings.ENVIRONMENT = "production"
    settings.DEPLOYMENT_STAGE = "poc"
    settings.TEST_SMS_NUMBER = ""
    assert twilio_verify.target(NUMBER) == ""
    settings.TEST_SMS_NUMBER = OTHER
    assert twilio_verify.target(NUMBER) == OTHER
    settings.DEPLOYMENT_STAGE = "production"
    assert twilio_verify.target(NUMBER) == NUMBER
    settings.ENVIRONMENT = "test"
    assert twilio_verify.target(NUMBER) == OTHER


def test_the_client_posts_to_verify_with_a_timeout_and_no_redirects(monkeypatch, settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    # The live portal after a board member opened mail (D173's hold would
    # hold a code for a login that is not on the board).
    from comms.models import MailHold

    MailHold.objects.filter(pk=1).update(on=False)
    seen = {}

    class Response:
        status = 201

        def read(self, n):
            return b'{"status": "approved", "valid": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Opener:
        def __init__(self, handlers):
            seen["handlers"] = handlers

        def open(self, request, timeout):
            seen["url"], seen["data"], seen["timeout"] = request.full_url, request.data, timeout
            return Response()

    monkeypatch.setattr(twilio_verify.urllib.request, "build_opener", lambda *h: Opener(h))
    client = twilio_verify.TwilioVerify()
    client.account, client.token, client.service, client.available = "AC1", "t", "VA1", True
    client.start(NUMBER, "call")
    assert seen["url"] == "https://verify.twilio.com/v2/Services/VA1/Verifications"
    assert b"Channel=call" in seen["data"] and seen["timeout"] == twilio_verify.TIMEOUT_SECONDS
    assert seen["handlers"] == (twilio_verify._NoRedirect,)
    assert client.check(NUMBER, CODE) is True


# --- 0.57.0 review: line-check failures and landline refusals (BUG-003, BUG-004) ------------


def test_an_unreachable_line_check_is_the_try_again_path_audited_and_counted(
    client, feature_on, fake
):
    """BUG-003: a network failure of Twilio Lookup is the usual "try again"
    words (no server error), audited and counted like any refusal."""

    def boom(number, *, last_verified=None):
        raise twilio_verify.VerifyError("unreachable")

    owner = _owner()
    _plant(owner)
    fake.lookup = boom
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    assert exc.value.code == "unreachable" and fake.sent == []
    assert "try again" in str(exc.value)
    assert AuditEvent.objects.filter(
        action="phone_signin.refused", metadata__reason="unreachable"
    ).exists()
    assert PhoneCodeEvent.objects.unscoped("t").filter(user=owner, kind="refused").count() == 1
    # Through the sign-in page: the words, never a server error.
    response = client.post(reverse("account_login"), {"login": owner.email, "password": PASSWORD})
    assert response["Location"] == reverse("mfa_phone_authenticate")
    page = client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": "sms"})
    assert page.status_code == 200 and b"could not be reached" in page.content


def test_the_twilio_client_reads_a_lookup_network_failure_as_a_refusal(monkeypatch, settings):
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"

    def unreachable(self, url, data=None):
        raise twilio_verify.VerifyError("unreachable")

    monkeypatch.setattr(twilio_verify.TwilioVerify, "_request", unreachable)
    client = twilio_verify.TwilioVerify()
    client.account, client.token, client.service, client.available = "AC1", "t", "VA1", True
    check = client.lookup(NUMBER)
    assert check.ok is False and check.code == "unreachable"


def test_each_code_check_holds_the_persons_and_the_addresss_lock(feature_on, fake, monkeypatch):
    """Aikido #63: checks are serialized per person and per address, so
    parallel guesses cannot all pass the count before any is noted."""
    from core import locks

    owner = _owner()
    _plant(owner)
    phone_signin.send_signin_code(owner, "sms", request=_request(owner))
    rows, addresses = [], []
    real_lock, real_row = locks.lock, phone_signin._lock
    monkeypatch.setattr(
        locks, "lock", lambda table, *k, **kw: (addresses.append(table), real_lock(table, *k, **kw))
    )
    monkeypatch.setattr(phone_signin, "_lock", lambda u: (rows.append(u.pk), real_row(u))[1])
    assert phone_signin.check_signin_code(owner, CODE, request=_request(owner))
    assert rows == [owner.pk] and "accounts_phone_check_ip" in addresses


def test_landline_refusals_count_toward_the_line_check_limit(feature_on, fake):
    """BUG-004: each refused landline text is counted, so the paid Lookup
    stops after the per-person limit instead of repeating without end."""
    owner = _owner()
    _plant(owner)
    fake.line = LineCheck(True, landline=True)
    looked = []
    real = fake.lookup

    def counting(number, *, last_verified=None):
        looked.append(number)
        return real(number, last_verified=last_verified)

    fake.lookup = counting
    codes = []
    for _ in range(8):
        with pytest.raises(phone_signin.PhoneSignInError) as exc:
            phone_signin.send_signin_code(owner, "sms", request=_request(owner))
        codes.append(exc.value.code)
    assert codes[:5] == ["landline"] * 5 and set(codes[5:]) == {"limit"}
    assert len(looked) == 5 and fake.sent == []


def test_the_number_starts_from_the_persons_own_phone_record(client, fake, feature_on):
    """Owner 2026-12-02: "Get your sign-in code" starts from the phone on the
    person's own record; another person's phone never shows."""
    from community.models import ContactMethod, ContactMethodKind, Person

    owner = _owner()
    other = _owner()
    with system_access("test"):
        ContactMethod.objects.create(
            person=Person.objects.get(user=owner), kind=ContactMethodKind.PHONE, value=NUMBER_TYPED
        )
        ContactMethod.objects.create(
            person=Person.objects.get(user=other),
            kind=ContactMethodKind.PHONE,
            value="+12155550199",
        )
    client.force_login(owner)
    _window(client)
    page = client.get(reverse("mfa_phone_setup")).content.decode()
    assert 'name="number"' in page and "From your contact details" in page
    assert "555-0199" not in page
    client.force_login(other)
    _window(client)
    page = client.get(reverse("mfa_phone_setup")).content.decode()
    assert "555-0199" in page


def test_on_a_test_system_a_testers_own_number_gets_the_code(settings, monkeypatch):
    """Owner 2026-12-02: on the dev site a code went nowhere (no test phone
    set). A person on the Testers list gets it at the number they typed;
    anyone else still only reaches the test phone, or nothing."""
    from accounts import twilio_verify
    from comms import testmail

    tester, other = _owner(), _owner()
    monkeypatch.setattr(twilio_verify, "live_portal", lambda: False)
    monkeypatch.setattr(testmail, "active", lambda: True)
    monkeypatch.setattr(testmail, "tester_user_ids", lambda listed=None: {tester.pk})
    settings.TEST_SMS_NUMBER = ""
    with twilio_verify.for_user(tester):
        assert twilio_verify.target(NUMBER) == NUMBER
    with twilio_verify.for_user(other):
        assert twilio_verify.target(NUMBER) == ""
    assert twilio_verify.target(NUMBER) == ""
    settings.TEST_SMS_NUMBER = "+12155550142"
    with twilio_verify.for_user(other):
        assert twilio_verify.target(NUMBER) == "+12155550142"
    monkeypatch.setattr(twilio_verify, "live_portal", lambda: True)
    with twilio_verify.for_user(other):
        assert twilio_verify.target(NUMBER) == NUMBER


def test_a_first_sign_in_phone_needs_no_fresh_check_but_a_change_does(client, fake, feature_on):
    """Owner 2026-12-02: saving a FIRST phone for codes doesn't ask for the
    passkey or app again (the code to that phone, the 24-hour wait and the
    notices protect it); changing an existing number still asks."""
    owner = _owner()
    client.force_login(owner)  # signed in, no fresh check in this session
    _window(client)
    r = client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    assert r.status_code == 302 and r["Location"] == reverse("mfa_phone_confirm")
    assert fake.sent  # the code went to the phone being added
    other = _owner()
    _plant(other)
    client.logout()
    _sign_in(client, other)  # signed in with a phone code: not a fresh check
    fake.sent.clear()
    r = client.post(reverse("mfa_phone_setup"), {"number": "+12155550177", "channel": "sms"})
    assert r.status_code == 302 and r["Location"] != reverse("mfa_phone_confirm")
    assert "+12155550177" not in [to for to, _ in fake.sent]  # nothing to the new number


def test_a_removed_passkey_no_longer_lifts_the_guard():
    """0.108 review EXP-003: a session entry for a passkey or app that has
    since been removed does not count as a strong sign-in (the same rule as
    the fresh check, core.fresh_mfa)."""
    from allauth.mfa.models import Authenticator

    from community.tests.factories import make_member
    from core import elevation

    user = make_member()
    key = Authenticator.objects.filter(user=user).first() or Authenticator.objects.create(
        user=user,
        type=Authenticator.Type.TOTP,
        data={"secret": "fictional"},  # nosec B105 - test-only
    )
    session = {
        "account_authentication_methods": [
            {"method": "mfa", "type": key.type, "id": key.pk, "at": time.time()}
        ]
    }
    assert elevation.strong_used(session, user) is True
    Authenticator.objects.filter(pk=key.pk).delete()
    assert elevation.strong_used(session, user) is False


def test_checks_twilio_refused_count_toward_the_limit_but_an_outage_does_not(
    feature_on, fake, monkeypatch
):
    """0.118 review EXP-002: a refused check counts like a wrong code; a
    Twilio outage never does."""
    owner = _owner()
    _plant(owner)
    phone_signin.send_signin_code(owner, "sms", request=_request(owner))

    def down(to, code):
        raise phone_signin.VerifyError("unreachable")

    monkeypatch.setattr(fake, "check", down)
    for _ in range(6):
        with pytest.raises(phone_signin.PhoneSignInError) as exc:
            phone_signin.check_signin_code(owner, CODE, request=_request(owner))
        assert exc.value.code != "check_limit"

    def refused(to, code):
        raise phone_signin.VerifyError("refused")

    monkeypatch.setattr(fake, "check", refused)
    for _ in range(5):
        with pytest.raises(phone_signin.PhoneSignInError) as exc:
            phone_signin.check_signin_code(owner, CODE, request=_request(owner))
        assert exc.value.code == "refused"
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.check_signin_code(owner, CODE, request=_request(owner))
    assert exc.value.code == "check_limit"

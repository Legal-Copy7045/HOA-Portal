"""Sign-in codes by phone for anyone without an elevated role (D164
addendum, owner 2026-12-08): "yes, it should appear for anyone without a
elevated role - such as a person with no home assigned."

A login with no home or role yet is offered phone codes and can enrol; every
elevated role (board seat, office, manager, ARC reviewer, auditor, sysadmin,
the staff flags), now or within 30 days, is refused; the elevation guard
still holds back a role given later; the board sees why codes are not
offered (never the number); on production with the pre-launch message hold on,
the option reads "available once owner accounts open" and nothing is sent. No test
touches the network: Twilio is a fake."""

from __future__ import annotations

import json

import pytest
from django.urls import reverse

from accounts import enrollment, phone_signin
from accounts.models import PhoneSignIn
from accounts.tests.helpers import PASSWORD
from accounts.twilio_verify import LineCheck
from audit.models import AuditEvent
from comms.models import MailHold
from community.models import BoardSeat, OfficeHolding, Role, RoleAssignment, SeatType
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy
from core.models import FeatureSetting
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

# Fictional numbers only (555 exchange), as in test_phone_signin.
NUMBER = "+12155550142"
NUMBER_TYPED = "(215) 555-0142"
CODE = "482913"
GOLIVE = "Codes by text or phone call: available once owner accounts open."


class FakeVerify:
    name = "fake"
    available = True

    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.line = LineCheck(True)

    def start(self, to, channel):
        self.sent.append((to, channel))

    def check(self, to, code):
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


@pytest.fixture
def production(settings):
    """The production stage of the live portal: where the message hold applies."""
    settings.DEPLOYMENT_STAGE = "production"
    settings.ENVIRONMENT = "production"
    settings.SEED_DEMO_ALLOWED = False
    settings.EMAIL_REDIRECT_ALL_TO = ""
    return settings


def _no_home(**kwargs):
    user = make_member(mfa=False, **kwargs)
    user.set_password(PASSWORD)
    user.save()
    return user


def _window(client):
    session = client.session
    session[enrollment.SESSION_KEY] = 2**40
    session.save()


def _hold(on: bool):
    MailHold.objects.update_or_create(pk=1, defaults={"on": on})


def _enrol(client, user):
    client.force_login(user)
    _window(client)
    return client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})


def _audit_text() -> str:
    rows = AuditEvent.objects.all()
    return json.dumps([[r.action, r.metadata] for r in rows], default=str)


# --- Eligibility ---------------------------------------------------------------------------


def test_elevated_is_defined_once_in_the_policy():
    assert (
        frozenset(
            {policy.BOARD, policy.ARC_REVIEWER, policy.AUDITOR, policy.SYSADMIN, policy.MANAGER}
        )
        == policy.ELEVATED
    )
    assert not policy.ELEVATED & (policy.SELF_SERVICE | {policy.COMMITTEE_MEMBER})


def test_a_login_with_no_home_is_offered_codes_and_can_enrol(client, fake, feature_on):
    user = _no_home()
    assert policy.held_roles(user).groups == frozenset()
    assert phone_signin.eligible(user) and phone_signin.enrol_refusal(user) == ""
    client.force_login(user)
    _window(client)
    page = client.get(reverse("mfa_index")).content.decode()
    assert "phone-signin-option" in page and GOLIVE not in page
    response = _enrol(client, user)
    assert response["Location"] == reverse("mfa_phone_confirm")
    assert fake.sent == [(NUMBER, "sms")]
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    assert PhoneSignIn.objects.unscoped("t").filter(user=user).exists()
    text = _audit_text()
    assert "0142" not in text and CODE not in text and "555" not in text


def test_a_login_with_no_person_record_and_no_flags_is_eligible():
    from community.tests.factories import UserFactory

    assert phone_signin.eligible(UserFactory()) is True


@pytest.mark.parametrize(
    "who",
    ["board", "officer", "arc_reviewer", "auditor", "sysadmin", "manager", "staff", "superuser"],
)
def test_every_elevated_role_is_refused(client, fake, feature_on, who):
    from community import services
    from community.models import Office

    if who in ("board", "officer"):
        user = _no_home(board=True)
        if who == "officer":
            services.record_office(
                person=user.person, office=Office.TREASURER, start_date=days_ago(5), actor=SYSTEM
            )
    elif who in ("staff", "superuser"):
        user = _no_home()
        setattr(user, "is_staff" if who == "staff" else "is_superuser", True)
        user.save()
    else:
        user = _no_home(roles=[who])
    assert phone_signin.eligible(user) is False
    assert phone_signin.enrol_refusal(user) == "not_eligible"
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.start_enrolment(user, NUMBER_TYPED, "sms", request=_request(user))
    assert exc.value.code == "not_eligible"
    _enrol(client, user)
    assert client.get(reverse("mfa_phone_setup")).status_code == 404
    assert fake.sent == [] and not PhoneSignIn.objects.unscoped("t").exists()


def _request(user):
    from django.contrib.sessions.backends.db import SessionStore
    from django.test import RequestFactory

    request = RequestFactory().post("/", REMOTE_ADDR="198.51.100.7")
    request.user = user
    request.session = SessionStore()
    return request


def _end(user, kind: str, days: int):
    with system_access("t"):
        if kind == "board":
            BoardSeat.objects.filter(person__user=user).update(
                ended_on=days_ago(days), end_reason="resigned"
            )
        elif kind == "office":
            BoardSeat.objects.filter(person__user=user).update(
                ended_on=days_ago(60), end_reason="resigned"
            )
            OfficeHolding.objects.filter(person__user=user).update(
                start_date=days_ago(200), end_date=days_ago(days)
            )
        else:
            RoleAssignment.objects.filter(person__user=user).update(
                start_date=days_ago(200), end_date=days_ago(days)
            )
    policy.invalidate_roles()


@pytest.mark.parametrize(
    "kind", ["board", "office", "arc_reviewer", "auditor", "sysadmin", "manager"]
)
def test_each_elevated_role_within_30_days_is_refused_and_later_allowed(feature_on, kind):
    from community import services
    from community.models import Office

    if kind in ("board", "office"):
        user = _no_home(board=True)
        if kind == "office":
            services.record_office(
                person=user.person, office=Office.SECRETARY, start_date=days_ago(90), actor=SYSTEM
            )
    else:
        user = _no_home(roles=[kind])
    _end(user, kind, 10)
    assert policy.held_roles(user).groups & policy.ELEVATED == frozenset()
    assert phone_signin.eligible(user) is False  # within 30 days
    _end(user, kind, 31)
    assert phone_signin.eligible(user) is True  # a person with no home, long gone


# --- The elevation guard still holds -------------------------------------------------------


def _strong_session(client):
    import time

    session = client.session
    records = list(session.get("account_authentication_methods") or [])
    records.append({"method": "mfa", "type": "totp", "at": time.time()})
    session["account_authentication_methods"] = records
    session.save()


def _plant(user):
    from django.utils import timezone

    with system_access("t"):
        PhoneSignIn.objects.create(user=user, number=NUMBER, usable_from=timezone.now())


@pytest.mark.parametrize("given", ["board", "manager", "sysadmin"])
def test_a_no_home_phone_user_later_given_a_role_holds_no_power(client, feature_on, given):
    from community import services
    from community.models import AppointedBy
    from community.tests.factories import enroll_totp

    user = _no_home()
    _plant(user)
    if given == "board":
        services.record_board_seat(
            person=user.person,
            seat_type=SeatType.OWNER_ELECTED,
            term_start=days_ago(1),
            actor=SYSTEM,
        )
    elif given == "sysadmin":
        with system_access("t"):
            RoleAssignment.objects.create(person=user.person, role=given, start_date=days_ago(1))
    else:
        services.grant_role(
            person=user.person,
            role=given,
            start_date=days_ago(1),
            appointed_by=AppointedBy.BOARD,
            actor=SYSTEM,
        )
    policy.invalidate_roles()
    assert policy.held_roles(user).groups & policy.ELEVATED
    client.force_login(user)
    response = client.get(reverse("home"))
    roles = response.wsgi_request.user._roles_cache[1]
    assert roles.groups & policy.PRIVILEGED_GROUPS == frozenset() and not roles.offices
    if given == "board":
        assert client.get(reverse("rollout")).status_code == 403
        enroll_totp(user)
        assert client.get(reverse("rollout")).status_code == 403  # set up, not used yet
        _strong_session(client)
        assert client.get(reverse("rollout")).status_code == 200


# --- The board's "why not" note ------------------------------------------------------------


def _board_client(client):
    board = make_member(board=True)
    client.force_login(board)
    return board


def test_the_person_page_shows_no_note_when_codes_would_be_offered(client, fake, feature_on):
    _hold(False)
    person = _no_home().person
    _board_client(client)
    page = client.get(reverse("person_detail", args=[person.pk])).content.decode()
    assert "person-phone-note" not in page
    assert phone_signin.board_reasons(person) == []


@pytest.mark.parametrize("reason", ["off", "not_configured", "elevated", "golive"])
def test_the_board_note_shows_each_reason_and_never_the_number(
    client, monkeypatch, production, reason
):
    double = FakeVerify()
    double.available = reason != "not_configured"
    monkeypatch.setattr(phone_signin, "provider", lambda: double)
    if reason != "off":
        FeatureSetting.objects.create(key="phone_signin", enabled=True)
    _hold(reason == "golive")
    if reason == "elevated":
        subject = _no_home(roles=[Role.MANAGER])
    else:
        subject = _no_home(lots=[LotFactory()])
    _plant(subject)  # a number on file must never appear
    _board_client(client)
    assert phone_signin.board_reasons(subject.person) == [reason]
    words = phone_signin.BOARD_REASONS[reason]
    page = client.get(reverse("person_detail", args=[subject.person.pk])).content.decode()
    assert "person-phone-note" in page
    import html

    assert words in html.unescape(page)
    assert "0142" not in page and NUMBER not in page
    for banned in ("manage.py", "scripts/", "sudo", ".sh"):
        assert banned not in words
    if reason != "elevated":
        # Invitations: the community-wide reasons once at the top.
        page = html.unescape(client.get(reverse("rollout")).content.decode())
        assert "rollout-phone-note" in page and words in page
        assert "0142" not in page and NUMBER not in page


def test_invitations_marks_an_elevated_owner_on_their_row(client, fake, feature_on):
    _hold(False)
    owner = make_member(lots=[LotFactory()], roles=[Role.ARC_REVIEWER], mfa=False)
    plain = make_member(lots=[LotFactory()], mfa=False)
    _board_client(client)
    page = client.get(reverse("rollout")).content.decode()
    assert "rollout-phone-note" not in page  # nothing community-wide
    row = page[page.index(f'data-person="{owner.person.pk}"') :]
    row = row[: row.index("</tr>")]
    assert "rollout-phone-elevated" in row
    row = page[page.index(f'data-person="{plain.person.pk}"') :]
    row = row[: row.index("</tr>")]
    assert "rollout-phone-elevated" not in row


def test_the_note_is_for_the_board_only(client, fake, feature_on):
    owner = make_member(lots=[LotFactory()])
    other = _no_home()
    client.force_login(owner)
    assert client.get(reverse("person_detail", args=[other.person.pk])).status_code in (403, 404)
    assert client.get(reverse("rollout")).status_code == 403


# --- The pre-launch message hold --------------------------------------------------------------


def test_with_the_hold_on_the_option_reads_available_after_golive(
    client, fake, feature_on, production
):
    _hold(True)
    user = _no_home()
    assert phone_signin.enrol_refusal(user) == "golive"
    client.force_login(user)
    _window(client)
    page = client.get(reverse("mfa_index")).content.decode()
    assert GOLIVE in page and "phone-signin-option" not in page
    assert reverse("mfa_phone_setup") not in page
    response = client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    assert response.status_code == 200 and GOLIVE in response.content.decode()
    with pytest.raises(phone_signin.PhoneSignInError) as exc:
        phone_signin.start_enrolment(user, NUMBER_TYPED, "sms", request=_request(user))
    assert str(exc.value) == GOLIVE
    assert fake.sent == [] and not PhoneSignIn.objects.unscoped("t").exists()
    # Sign-in and security (after setup) says the same, not a link.
    from community.tests.factories import enroll_totp

    enroll_totp(user)
    session = client.session
    session.pop(enrollment.SESSION_KEY, None)  # the setup window is over
    session.save()
    page = client.get(reverse("mfa_index")).content.decode()
    assert "Sign-in and security" in page and 'data-testid="phone-signin-golive"' in page
    assert GOLIVE in page and reverse("mfa_phone_setup") not in page


def test_with_the_hold_off_it_sends(client, fake, feature_on, production):
    _hold(False)
    user = _no_home()
    assert phone_signin.enrol_refusal(user) == ""
    response = _enrol(client, user)
    assert response["Location"] == reverse("mfa_phone_confirm")
    assert fake.sent == [(NUMBER, "sms")]


def test_the_hold_only_applies_on_production(client, fake, feature_on):
    _hold(True)  # the setting is on, but this is not the production stage
    user = _no_home()
    assert phone_signin.enrol_refusal(user) == ""
    _enrol(client, user)
    assert fake.sent == [(NUMBER, "sms")]

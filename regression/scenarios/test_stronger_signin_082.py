"""Encourage stronger sign-in (0.82.0, owner 2026-12-07; the mfa_debug
handback's scenarios 13-20), walked as the personas: a board member switches
it on (audited, no fresh check), the homeowner who signs in with text codes
only sees the dashboard note and a My items entry (never the number), may hide
the note for 30 days, and loses both once a passkey or app is added; nobody
else is ever nudged, and People shows counts only."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

NOTICE = "Make your sign-in safer"
ITEM = "Add a passkey or authenticator app"
FEATURE = "stronger_signin"


def _switch(as_, who="president", on=True):
    data = {"feature": FEATURE}
    if on:
        data["enabled"] = "on"
    return as_(who).post(reverse("feature_settings"), data)


def _items(world, who) -> list[str]:
    from core import my_items, request_cache

    request_cache.forget()
    return [i.title for i in my_items.items_for(world.user(who))]


@pytest.mark.scenario("signin.stronger")
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_switches_it_on_without_a_fresh_check(world, as_, effects, who):
    from core import features

    assert features.enabled(FEATURE) is False
    response = _switch(as_, who)
    assert response.status_code == 302, response.status_code
    assert features.enabled(FEATURE) is True
    events = effects.audit("feature.switched")
    assert events and events[-1].metadata == {"feature": FEATURE, "enabled": True}
    assert events[-1].actor_id == world.user(who).pk


@pytest.mark.scenario("signin.stronger")
@pytest.mark.parametrize("who", ["sole_owner", "phone_only", "manager", "sysadmin", "auditor"])
def test_nobody_off_the_board_switches_it(world, as_, effects, who):
    from core import features

    assert _switch(as_, who).status_code == 403
    assert features.enabled(FEATURE) is False
    assert not effects.audit("feature.switched")


@pytest.mark.scenario("signin.stronger", persona="phone_only")
def test_the_text_code_homeowner_is_nudged_then_hides_it_then_adds_an_app(world, as_, effects):
    """Scenarios 15-17, through the dashboard and the Not now button."""
    from allauth.mfa.models import Authenticator

    from accounts import reminders
    from accounts.models import PhoneSignIn, ReminderDismissal
    from core.scoping import system_access

    _switch(as_)
    client = as_("phone_only")
    home = client.get(reverse("home")).content.decode()
    assert NOTICE in home
    assert P.PHONE_NUMBER not in home and "555-0199" not in home
    assert ITEM in _items(world, "phone_only")
    # Not now: the note goes for 30 days; My items keeps the reminder.
    effects.mark()
    response = client.post(
        reverse("mfa_reminder_dismiss", args=[reminders.STRONGER_SIGNIN]),
        {"next": reverse("home")},
    )
    assert response.status_code == 302
    assert NOTICE not in client.get(reverse("home")).content.decode()
    assert ITEM in _items(world, "phone_only")
    hidden = effects.audit("mfa.reminder_dismissed")
    assert len(hidden) == 1 and hidden[0].metadata == {"key": reminders.STRONGER_SIGNIN}
    # 30 days on, it is back.
    with system_access("persona: time passes"):
        ReminderDismissal.objects.filter(user=world.user("phone_only")).update(
            dismissed_at=timezone.now() - datetime.timedelta(days=30, minutes=1)
        )
    assert NOTICE in client.get(reverse("home")).content.decode()
    # An authenticator app added: both go at once; the phone codes stay.
    Authenticator.objects.create(
        user=world.user("phone_only"), type=Authenticator.Type.TOTP, data={}
    )
    assert NOTICE not in client.get(reverse("home")).content.decode()
    assert ITEM not in _items(world, "phone_only")
    with system_access("persona: phone kept"):
        assert PhoneSignIn.objects.filter(user=world.user("phone_only")).exists()


@pytest.mark.scenario("signin.stronger")
@pytest.mark.parametrize(
    "who", [*P.BOARD, "manager", "auditor", "sysadmin", "sole_owner", "tenant", "authorized"]
)
def test_everyone_with_a_passkey_or_app_is_never_nudged(world, as_, who):
    """Scenario 18: app users, every board member and staff login."""
    _switch(as_)
    assert NOTICE not in as_(who).get(reverse("home")).content.decode()
    assert ITEM not in _items(world, who)


@pytest.mark.scenario("signin.stronger", persona="phone_only")
def test_with_the_nudge_off_nobody_sees_it(world, as_):
    """Scenario 19."""
    assert NOTICE not in as_("phone_only").get(reverse("home")).content.decode()
    assert ITEM not in _items(world, "phone_only")


@pytest.mark.scenario("signin.stronger", persona="secretary")
def test_people_counts_text_code_only_logins_without_naming_them(world, as_):
    """Scenario 20: counts only."""
    client = as_("secretary")
    page = client.get(reverse("people")).content.decode()
    assert "1 person signs in with text-message codes only." in page
    _switch(as_)
    page = client.get(reverse("people")).content.decode()
    assert "Encourage stronger sign-in is on" in page
    assert "0 people have added a passkey or authenticator app since then." in page
    assert P.PHONE_NUMBER not in page

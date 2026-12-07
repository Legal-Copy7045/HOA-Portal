"""Encourage stronger sign-in (owner 2026-12-07): a switchable nudge for
homeowners who sign in with phone codes only."""

from __future__ import annotations

import datetime

import pytest
from allauth.mfa.models import Authenticator
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from accounts import reminders, stronger_signin
from accounts.models import PhoneSignIn, ReminderDismissal
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db

NOTICE = "Make your sign-in safer"
ITEM = "Add a passkey or authenticator app"


def _phone(user, number="+15555550142"):
    with system_access("test setup"):
        PhoneSignIn.objects.create(user=user, number=number, usable_from=timezone.now())
    return user


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    # Phone codes work only while the board has them on (D164).
    features.set_feature("phone_signin", True, actor=SYSTEM)
    return {
        "board": board,
        # Phone codes only (D164): the person the feature is for.
        "sms": _phone(make_member(lots=[LotFactory()], mfa=False)),
        # Phone codes and an authenticator app: nothing to encourage.
        "both": _phone(make_member(lots=[LotFactory()]), "+15555550143"),
        # An authenticator app only.
        "app": make_member(lots=[LotFactory()]),
    }


def _on(w):
    features.set_feature(stronger_signin.FEATURE, True, actor=w["board"])


def _home(client, user) -> str:
    client.force_login(user)
    return client.get(reverse("home")).content.decode()


def _my_items(client, user) -> list[str]:
    """My items' titles (homeowners see them on the dashboard)."""
    from core import my_items, request_cache

    request_cache.forget()
    return [i.title for i in my_items.items_for(user)]


def test_off_by_default_and_shows_nothing(client, w):
    assert features.enabled(stronger_signin.FEATURE) is False
    assert NOTICE not in _home(client, w["sms"])
    assert ITEM not in _my_items(client, w["sms"])


def test_on_shows_the_notice_and_my_item_to_phone_only_homeowners(client, w):
    _on(w)
    html = _home(client, w["sms"])
    assert NOTICE in html
    assert reverse("mfa_index") in html
    assert reverse("mfa_reminder_dismiss", args=[reminders.STRONGER_SIGNIN]) in html
    assert "+1555" not in html  # never the number
    assert ITEM in _my_items(client, w["sms"])
    for who in ("both", "app", "board"):
        assert NOTICE not in _home(client, w[who]), who
        assert ITEM not in _my_items(client, w[who]), who


def test_board_and_staff_never_see_it_even_with_a_phone_row(client, w):
    """Board members cannot use phone codes (D164); a leftover row under the
    elevation guard is not a reason to nudge them here."""
    _on(w)
    board = _phone(make_member(board=True, lots=[LotFactory()], mfa=False), "+15555550144")
    assert stronger_signin.applies(board) is False
    assert NOTICE not in _home(client, board)


def test_dismiss_hides_the_notice_for_30_days_then_it_returns(client, w):
    _on(w)
    client.force_login(w["sms"])
    url = reverse("mfa_reminder_dismiss", args=[reminders.STRONGER_SIGNIN])
    response = client.post(url, {"next": reverse("home")})
    assert response.status_code == 302
    assert NOTICE not in _home(client, w["sms"])
    # My items keeps the entry while it applies.
    assert ITEM in _my_items(client, w["sms"])
    event = AuditEvent.objects.get(action="mfa.reminder_dismissed")
    assert event.metadata == {"key": reminders.STRONGER_SIGNIN}
    # 30 days later it is back, and hiding it again starts a new 30 days.
    ReminderDismissal.objects.filter(user=w["sms"]).update(
        dismissed_at=timezone.now() - datetime.timedelta(days=30, minutes=1)
    )
    assert NOTICE in _home(client, w["sms"])
    client.post(url, {"next": reverse("home")})
    assert NOTICE not in _home(client, w["sms"])
    assert ReminderDismissal.objects.filter(user=w["sms"]).count() == 1
    assert AuditEvent.objects.filter(action="mfa.reminder_dismissed").count() == 2


def test_the_backup_reminder_still_never_lapses(w):
    reminders.dismiss(w["app"], reminders.BACKUP_SIGNIN)
    later = timezone.now() + datetime.timedelta(days=400)
    assert reminders.dismissed(w["app"], reminders.BACKUP_SIGNIN, now=later)


@pytest.mark.parametrize("kind", [Authenticator.Type.WEBAUTHN, Authenticator.Type.TOTP])
def test_adding_a_passkey_or_app_clears_it_at_once_and_keeps_the_phone(client, w, kind):
    _on(w)
    assert NOTICE in _home(client, w["sms"])
    Authenticator.objects.create(user=w["sms"], type=kind, data={})
    assert NOTICE not in _home(client, w["sms"])
    assert ITEM not in _my_items(client, w["sms"])
    with system_access("test check"):
        assert PhoneSignIn.objects.filter(user=w["sms"]).exists()


def test_only_the_board_may_switch_it_and_it_is_audited(client, w):
    with pytest.raises(PermissionDenied):
        features.set_feature(stronger_signin.FEATURE, True, actor=w["sms"])
    client.force_login(w["sms"])
    response = client.post(
        reverse("feature_settings"), {"feature": stronger_signin.FEATURE, "enabled": "on"}
    )
    assert response.status_code == 403
    assert features.enabled(stronger_signin.FEATURE) is False
    # One board member, no fresh check: it only asks people to do more.
    client.force_login(w["board"])
    client.post(reverse("feature_settings"), {"feature": stronger_signin.FEATURE, "enabled": "on"})
    assert features.enabled(stronger_signin.FEATURE) is True
    event = AuditEvent.objects.filter(action="feature.switched").latest("pk")
    assert event.metadata == {"feature": stronger_signin.FEATURE, "enabled": True}
    assert stronger_signin.FEATURE not in features.SECURITY_FEATURES


def test_people_shows_counts_of_phone_only_and_moved(client, w):
    features.set_feature("phone_signin", True, actor=SYSTEM)
    client.force_login(w["board"])
    html = client.get(reverse("people")).content.decode()
    assert "1 person signs in with text-message codes only." in html
    assert "Encourage stronger sign-in</a> is off." in html
    _on(w)
    counts = stronger_signin.counts(w["board"])
    assert (counts["phone_only"], counts["moved"]) == (1, 0)
    # "both" had an app before the switch: not counted as moved. "sms" adds one now.
    Authenticator.objects.create(user=w["sms"], type=Authenticator.Type.WEBAUTHN, data={})
    counts = stronger_signin.counts(w["board"])
    assert (counts["phone_only"], counts["moved"]) == (0, 1)
    html = client.get(reverse("people")).content.decode()
    assert "1 person has added a passkey or authenticator app since then." in html


def test_the_switch_is_on_the_people_and_access_setup_step(client, w):
    client.force_login(w["board"])
    html = client.get(reverse("setup_step", args=["people"])).content.decode()
    assert "Encourage stronger sign-in" in html


def test_moved_counts_people_who_then_removed_phone_codes_from_the_audited_switch_on(w):
    """0.82.0 review R-5: the switch-on time comes from the audit trail (a
    re-save or a touched settings row does not move it), and someone who
    added a passkey and then removed their phone codes still counts."""
    from accounts import phone_signin
    from core.models import FeatureSetting

    _on(w)
    since = stronger_signin.switched_on_at()
    switched = AuditEvent.objects.filter(
        action="feature.switched", metadata__feature=stronger_signin.FEATURE
    ).latest("pk")
    assert since == switched.occurred_at
    features.set_feature(stronger_signin.FEATURE, True, actor=w["board"])
    FeatureSetting.objects.filter(key=stronger_signin.FEATURE).update(
        updated_at=timezone.now() + datetime.timedelta(days=1)
    )
    assert stronger_signin.switched_on_at() == since
    Authenticator.objects.create(user=w["sms"], type=Authenticator.Type.TOTP, data={})
    assert phone_signin.remove_for_reset(w["sms"], reason="test")
    counts = stronger_signin.counts(w["board"])
    assert (counts["phone_only"], counts["moved"], counts["since"]) == (0, 1, since)
    # Off and on again: a new start, and the app came before it.
    features.set_feature(stronger_signin.FEATURE, False, actor=w["board"])
    assert stronger_signin.switched_on_at() is None
    features.set_feature(stronger_signin.FEATURE, True, actor=w["board"])
    assert stronger_signin.switched_on_at() > since
    assert stronger_signin.counts(w["board"])["moved"] == 0

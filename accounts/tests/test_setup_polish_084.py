"""Owner 2026-12-08, sign-up on the POC: the logo and background were broken
mid-setup, the phone confirm landed on a 405, and the wording named the wrong
things."""

from __future__ import annotations

import pytest
from django.urls import reverse

from accounts.tests.test_phone_signin import (  # noqa: F401
    CODE,
    NUMBER_TYPED,
    _owner,
    _window,
    fake,
    feature_on,
)

pytestmark = pytest.mark.django_db


def test_the_logo_and_icons_load_for_someone_half_way_through_setup(client):
    owner = _owner()
    client.force_login(owner)
    _window(client)
    logo = client.get(reverse("branding_logo"))
    assert logo.status_code == 200, "the logo must not redirect to the setup page"
    icon = client.get(reverse("branding_icon", args=[192]))
    assert icon.status_code == 200
    # No stray "Set up a passkey" message queued by a picture.
    page = client.get(reverse("mfa_index")).content.decode()
    assert "Choose how you'll sign in to continue" not in page


def test_step_two_is_named_for_every_kind_of_second_check(client):
    owner = _owner()
    client.force_login(owner)
    _window(client)
    page = client.get(reverse("mfa_index")).content.decode()
    # Passwordless sign-up (D-OWNER-SETUP): "Choose how you sign in".
    assert 'aria-current="step">Choose how you sign in' in page
    assert "Add a passkey or app" not in page
    assert "this phone's fingerprint" not in page  # wrong on a computer


def test_setting_up_with_a_phone_finishes_without_a_405(client, fake, feature_on):  # noqa: F811
    owner = _owner()
    client.force_login(owner)
    _window(client)
    page = client.get(reverse("mfa_phone_setup")).content.decode()
    assert "Save recovery codes" not in page  # phone codes have none: two steps
    client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    page = client.get(reverse("mfa_phone_confirm")).content.decode()
    assert "Confirm the code" in page and "Save this phone" not in page
    response = client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    assert response.status_code == 302
    landing = client.get(response["Location"], follow=True)
    assert landing.status_code == 200
    assert all(r[1] != 405 for r in landing.redirect_chain)
    page = landing.content.decode()
    assert "Your sign-in is ready. Next time" in page
    assert "all set" not in page  # steps are left (owner 2026-12-30)


def test_the_phone_setup_finishes_only_with_a_usable_second_factor(
    client,
    fake,  # noqa: F811
    feature_on,  # noqa: F811
    monkeypatch,
):
    """Review 0.84.0 L9 (0.85.0): as account_setup_done, the phone path checks
    the second factor before it ends the setup."""
    from accounts import phone_views

    owner = _owner()
    client.force_login(owner)
    _window(client)
    client.post(reverse("mfa_phone_setup"), {"number": NUMBER_TYPED, "channel": "sms"})
    called = []
    monkeypatch.setattr(phone_views, "has_second_factor", lambda user: False)
    monkeypatch.setattr("accounts.views.finish_setup", lambda *a, **k: called.append(1))
    client.post(reverse("mfa_phone_confirm"), {"code": CODE})
    assert called == []

"""allauth's messages are rendered without the request (0.87.0): signing in no
longer builds the sidebar's navigation and My items counts just to render the
(empty) "signed in" message, and every message keeps its text."""

from __future__ import annotations

from unittest import mock

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from accounts.adapter import AccountAdapter
from accounts.tests.helpers import current_totp
from accounts.tests.test_signin import _password_login, owner  # noqa: F401 - the fixture

pytestmark = pytest.mark.django_db

# The authenticator-code POST that signs in: 164 queries before, 78 after
# (measured 2026-12-09); the bound leaves room without letting the
# navigation's counts (about 85 queries) come back unnoticed.
SIGN_IN_QUERIES = 110


def test_signing_in_builds_no_navigation_counts(client, owner):  # noqa: F811
    _password_login(client, owner.email)
    with (
        mock.patch("core.my_items.nav_counts", side_effect=AssertionError("nav_counts")) as spy,
        CaptureQueriesContext(connection) as queries,
    ):
        response = client.post(
            reverse("mfa_authenticate"), {"code": current_totp(owner.totp_secret)}
        )
    assert response.status_code == 302
    assert client.session.get("_auth_user_id") == str(owner.pk)  # really signed in
    assert not spy.called
    assert len(queries) <= SIGN_IN_QUERIES, len(queries)


@pytest.mark.parametrize(
    "template,context,text",
    [
        ("account/messages/logged_out.txt", {}, "You have signed out."),
        ("account/messages/password_changed.txt", {}, "Password successfully changed."),
        (
            "account/messages/email_confirmed.txt",
            {"email": "someone@example.com"},
            "You have confirmed someone@example.com.",
        ),
        ("mfa/messages/totp_activated.txt", {}, "Authenticator app activated."),
        ("account/messages/logged_in.txt", {"user": None}, None),  # the portal's: empty
    ],
)
def test_messages_keep_their_text_without_the_request(rf, template, context, text):
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.contrib.sessions.backends.db import SessionStore

    request = rf.get("/")
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    with mock.patch("core.my_items.nav_counts", side_effect=AssertionError("nav_counts")):
        AccountAdapter(request).add_message(request, 20, template, context)
    stored = [m.message for m in get_messages(request)]
    assert stored == ([text] if text else [])


def test_a_plain_message_and_a_missing_template_behave_as_allauths(rf):
    from django.contrib.messages.storage.fallback import FallbackStorage
    from django.contrib.sessions.backends.db import SessionStore

    request = rf.get("/")
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    adapter = AccountAdapter(request)
    adapter.add_message(request, 20, message="Plain words")
    adapter.add_message(request, 20, "account/messages/no_such_message.txt")
    assert [m.message for m in get_messages(request)] == ["Plain words"]

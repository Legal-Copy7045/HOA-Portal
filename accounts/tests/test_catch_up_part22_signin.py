"""Catch-up part 22, sign-in: what an outsider can tell from a code or reset request (#407)
and the word after a new code (#379, #383)."""

from __future__ import annotations

import datetime
from unittest import mock

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts import later_mail
from community.tests.factories import make_member
from core.email import (
    TROUBLE_CACHE_KEY,
    EmailUnavailable,
    _note_failure,
    _note_recovery,
    signin_mail,
)

pytestmark = pytest.mark.django_db

ASKS = [("account_request_login_code", "login"), ("account_reset_password", "email")]


@pytest.fixture
def owner():
    cache.clear()
    return make_member()


@pytest.mark.parametrize(("page", "field"), ASKS)
def test_no_email_is_sent_inside_the_request(
    client, owner, settings, page, field, django_capture_on_commit_callbacks
):
    settings.SIGNIN_MAIL_INLINE = False
    mail.outbox = []
    pool = mock.Mock()
    with (
        mock.patch.object(later_mail, "_pool", return_value=pool),
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = client.post(reverse(page), {field: owner.email})
        assert response.status_code == 302 and mail.outbox == []
        assert not pool.submit.called  # only once the request's changes are saved
    (run, _function, message), _ = pool.submit.call_args
    assert callable(run) and message.to == [owner.email]


@pytest.mark.parametrize(("page", "field"), ASKS)
def test_a_known_and_an_unknown_address_answer_alike_while_email_is_down(
    client, owner, page, field
):
    down = mock.patch(
        "django.core.mail.backends.locmem.EmailBackend.send_messages", side_effect=EmailUnavailable
    )
    with down as sending:
        known = client.post(reverse(page), {field: owner.email})
        client.cookies.clear()
        unknown = client.post(reverse(page), {field: "nobody@example.com"})
        assert sending.call_count == 1
    assert known.status_code == unknown.status_code == 302
    assert known["Location"] == unknown["Location"]


def test_the_thread_sends_the_message_and_closes_its_connections():
    message = mock.Mock()
    with mock.patch.object(later_mail.connections, "close_all") as closed:
        later_mail._in_a_thread(message)
        message.send.side_effect = RuntimeError("x")
        later_mail._in_a_thread(message)  # never an exception in a thread nobody reads
    assert message.send.call_count == 2 and closed.call_count == 2


def test_email_trouble_is_said_to_everyone_and_only_while_it_is_recent(client, owner):
    pages = []
    for address in (owner.email, "nobody@example.com"):
        client.cookies.clear()
        response = client.post(reverse("account_request_login_code"), {"login": address})
        for minutes in (5, 45):
            at = timezone.now() - datetime.timedelta(minutes=minutes)
            cache.set(TROUBLE_CACHE_KEY, at.isoformat(), 600)
            pages.append("email-trouble" in client.get(response["Location"]).content.decode())
        cache.delete(TROUBLE_CACHE_KEY)
    assert pages == [True, False, True, False]
    done = client.get(reverse("account_reset_password_done")).content.decode()
    assert "If that address has an account" in done and "email-trouble" not in done


def test_a_sign_in_email_never_changes_what_those_pages_say():
    """Its own failure, or success, would tell that the address asked for has a login."""
    cache.clear()
    with signin_mail():
        _note_failure(EmailUnavailable("x"))
    assert not later_mail.trouble()
    _note_failure(EmailUnavailable("x"))
    with signin_mail():
        _note_recovery()
    assert later_mail.trouble()
    _note_recovery()
    assert not later_mail.trouble()


@pytest.mark.parametrize("known", [True, False])
def test_the_code_page_says_how_to_get_a_new_code(client, owner, known):
    """#379, #383: the portal has no "Send a new code" button (one code per ask, a few tries),
    so the page says the way that works, the same for any address, and it does work."""
    address = owner.email if known else "nobody@example.com"
    for _ in range(2):
        asked = client.post(reverse("account_request_login_code"), {"login": address})
        assert asked.status_code == 302 and not list(get_messages(asked.wsgi_request))
        page = client.get(asked["Location"]).content.decode()
        assert "For a new code, cancel and ask again." in page and "Send a new code" not in page
        client.post(reverse("account_logout"), {"next": reverse("account_login")})


def test_the_last_passkeys_refusal_names_the_wait_the_board_set(monkeypatch):
    """#503: it said 24 hours whatever the approval rule said."""
    from accounts import mfa_views, new_methods

    monkeypatch.setattr(new_methods, "wait", lambda: datetime.timedelta(hours=48))
    for held in (True, False):
        monkeypatch.setattr(new_methods, "needs_hold", lambda request, user, held=held: held)
        said = mfa_views.last_one(mock.Mock())
        assert ("(a new one works after 48 hours)" in said) is held

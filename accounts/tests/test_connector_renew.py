"""Renewing a Claude connection before it ends (D-CONNECTOR, owner 2026-12-29): who may,
what it changes, the reminder, and what Claude is told once it has ended."""

from __future__ import annotations

import datetime
from importlib import import_module

import pytest
from django.apps import apps
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import connector, connector_renew
from accounts.models import ConnectorGrant
from accounts.tests.test_connector import _fresh, _mcp, _tokens
from audit.models import AuditEvent
from community.tests.factories import make_member
from core import features, my_items
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = "https://portal.example.test"


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture(autouse=True)
def on(site):
    features.set_feature(connector.FEATURE, True, actor=SYSTEM)


def _grant(**changes):
    if changes:
        ConnectorGrant.objects.unscoped("t").update(**changes)
    return ConnectorGrant.objects.unscoped("t").get()


def _in(**delta):
    return timezone.now() + datetime.timedelta(**delta)


def _renew(client, pk):
    return client.post(
        reverse("connector_page"), {"action": "renew", "grant": str(pk)}, follow=True
    )


def _ping(client, tokens):
    return _mcp(client, tokens["access_token"], "ping")


def test_a_connection_lasts_30_days_and_a_week_without_a_question(client, board):
    _client, tokens = _tokens(client, board)
    grant = _grant()
    assert grant.expires_at - grant.created_at == datetime.timedelta(days=30)
    _grant(last_used_at=_in(days=-6, hours=-23))
    assert _ping(client, tokens).status_code == 200
    _grant(last_used_at=_in(days=-7, hours=-1))
    assert _ping(client, tokens).status_code == 401


def test_renewing_moves_the_end_and_claude_goes_on_unchanged(client, board):
    _client, tokens = _tokens(client, board)
    before = _grant(expires_at=_in(days=2), reminded_at=timezone.now())
    _fresh(client, board)
    assert b"Renewed for 30 days" in _renew(client, before.pk).content
    after = _grant()
    assert after.expires_at > _in(days=29, hours=23)
    assert after.reminded_at is None
    assert (after.access_hash, after.refresh_hash) == (before.access_hash, before.refresh_hash)
    event = AuditEvent.objects.get(action="connector.renewed")
    assert (event.actor_id, event.target_id) == (board.pk, str(after.pk))
    client.logout()
    assert _ping(client, tokens).status_code == 200


def test_a_renewal_saved_while_a_question_is_checked_keeps_the_connection(
    client, board, monkeypatch
):
    _client, tokens = _tokens(client, board)
    _grant(expires_at=_in(seconds=-1))
    real, seen = connector._still_good, []

    def renewed_just_after_the_first_look(grant):
        problem = real(grant)
        if not seen:
            seen.append(problem)
            _grant(expires_at=_in(days=30))
        return problem

    monkeypatch.setattr(connector, "_still_good", renewed_just_after_the_first_look)
    assert _ping(client, tokens).status_code == 200
    assert seen == [ConnectorGrant.Ended.EXPIRED]
    assert _grant().ended_at is None


def test_renewing_needs_a_fresh_check(client, board):
    _tokens(client, board)
    grant = _grant(expires_at=_in(days=2))
    client.force_login(board)
    response = client.post(reverse("connector_page"), {"action": "renew", "grant": grant.pk})
    assert response.status_code == 302
    assert "reauthenticate" in response["Location"]
    assert _grant().expires_at == grant.expires_at


def test_nobody_renews_another_members_connection(client, board):
    _tokens(client, board)
    grant = _grant(expires_at=_in(days=2))
    _fresh(client, make_member(board=True))
    assert _renew(client, grant.pk).status_code == 404
    _fresh(client, make_member())
    assert _renew(client, grant.pk).status_code == 403
    assert _grant().expires_at == grant.expires_at


@pytest.mark.parametrize(
    "ended", ({"expires_at": -1}, {"last_used_at": -8}, {"ended_at": -1}), ids=str
)
def test_an_ended_connection_is_never_brought_back(client, board, ended):
    _client, tokens = _tokens(client, board)
    grant = _grant(**{name: _in(days=days) for name, days in ended.items()})
    _fresh(client, board)
    said = [str(m) for m in _renew(client, grant.pk).context["messages"]]
    assert said == ["That connection already ended. To connect again, use the steps below."]
    assert _grant().expires_at == grant.expires_at
    assert _grant().ended_at is not None
    client.logout()
    assert _ping(client, tokens).status_code == 401


def test_no_renewal_during_the_lock_after_a_recovery(client, board, monkeypatch):
    from accounts import recovery

    _tokens(client, board)
    grant = _grant(expires_at=_in(days=2))
    _fresh(client, board)
    monkeypatch.setattr(recovery, "locked_until", lambda user: _in(days=1))
    _renew(client, grant.pk)
    assert _grant().expires_at == grant.expires_at


def test_one_reminder_in_the_last_days(client, board):
    _tokens(client, board)
    mail.outbox.clear()
    assert connector_renew.send_reminders() == 0
    assert connector_renew.ending_soon(board) == []
    _grant(expires_at=_in(days=4))
    assert connector_renew.send_reminders() == 1
    (message,) = mail.outbox
    assert message.to == [board.email]
    assert "/account/claude/" in message.body and "Renew" in message.body
    assert connector_renew.send_reminders() == 0
    titles = [i.title for i in my_items.items_for(board)]
    assert titles.count("Renew your Claude connection") == 1
    other = make_member(board=True)
    assert "Renew your Claude connection" not in [i.title for i in my_items.items_for(other)]


def test_no_reminder_once_it_is_not_needed(client, board):
    """Renewed, quiet for a week, ended, or switched off since the list was made."""
    _tokens(client, board)
    mail.outbox.clear()
    pk, now = _grant().pk, timezone.now()
    for changes in (
        {"expires_at": _in(days=30)},
        {"expires_at": _in(days=3), "last_used_at": _in(days=-8)},
        {"last_used_at": now, "ended_at": now},
    ):
        _grant(**changes)
        assert connector_renew._remind(pk, now) is False
    _grant(ended_at=None)
    features.set_feature(connector.FEATURE, False, actor=SYSTEM)
    assert connector_renew.send_reminders() == 0
    assert mail.outbox == []
    assert connector_renew.ending_soon(board) == []


def test_a_reminder_that_failed_is_sent_the_next_day(client, board, monkeypatch):
    _tokens(client, board)
    _grant(expires_at=_in(days=4))
    mail.outbox.clear()

    def refuse(*args, **kwargs):
        raise OSError("mail service down")

    with monkeypatch.context() as patch:
        patch.setattr("django.core.mail.send_mail", refuse)
        with pytest.raises(OSError):
            connector_renew.send_reminders()
    assert _grant().reminded_at is None
    assert connector_renew.send_reminders() == 1


def test_claude_is_told_how_to_connect_again_once_it_has_ended(client, board):
    client_id, tokens = _tokens(client, board)
    _grant(access_expires_at=_in(minutes=-1))  # only needs a refresh: nothing is said
    response = _ping(client, tokens)
    assert response.status_code == 401
    assert "error_description" not in response.json()
    _grant(expires_at=_in(days=-1))
    response = _ping(client, tokens)
    assert response.json()["error_description"] == connector.ENDED_WORDS
    assert f'error_description="{connector.ENDED_WORDS}"' in response["WWW-Authenticate"]
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_id,
        },
    )
    assert response.json() == {
        "error": "invalid_grant",
        "error_description": connector.ENDED_WORDS,
    }
    unknown = _mcp(client, "not-a-token", "ping")
    assert "error_description" not in unknown.json()


def test_connections_open_at_the_update_get_the_30_days(client, board):
    _client, tokens = _tokens(client, board)
    made = _in(days=-3)
    _grant(created_at=made, expires_at=_in(days=4))
    module = import_module("accounts.migrations.0028_connector_renewal")
    quiet = import_module("accounts.migrations.0029_end_quiet_connections")

    def longer():
        with system_access("the migration's own model is not scoped"):
            module.longer(apps, None)
            quiet.end_quiet(apps, None)

    longer()
    assert _grant().expires_at == made + datetime.timedelta(days=30)
    assert _ping(client, tokens).status_code == 200
    # One that had run out, by its days or by the old 24 quiet hours, stays ended.
    for ran_out in (
        {"expires_at": _in(days=-1), "last_used_at": _in(hours=-1)},
        {"expires_at": _in(days=4), "last_used_at": _in(hours=-25)},
    ):
        _grant(ended_at=None, ended_reason="", **ran_out)
        longer()
        assert (_grant().ended_at is None, _grant().ended_reason) == (False, "expired")
        _grant(expires_at=_in(days=4), last_used_at=timezone.now())
        assert _ping(client, tokens).status_code == 401


def test_no_reminder_for_a_connection_that_was_made_again(client, board):
    _tokens(client, board)
    old = _grant(expires_at=_in(days=3))
    new = _grant()
    new.pk = None
    new.access_hash, new.refresh_hash, new.family_hash = "a" * 64, "b" * 64, "c" * 64
    new.created_at, new.expires_at = _in(minutes=1), _in(days=30)
    new.save()
    mail.outbox.clear()
    assert connector_renew.ending_soon(board) == []
    assert connector_renew._remind(old.pk, timezone.now()) is False
    assert mail.outbox == []


def test_claude_sends_the_person_to_their_page_when_connect_alone_would_fail(client, board):
    """A new client ID was made, or the seat ended."""
    _client, tokens = _tokens(client, board)
    _fresh(client, board)
    client.post(reverse("connector_page"), {"action": "client"})
    client.logout()
    assert _ping(client, tokens).json()["error_description"] == connector.ENDED_WORDS_PAGE

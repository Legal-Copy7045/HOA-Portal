"""The Claude connector (D-CONNECTOR, owner 2026-12-21): sign-in, tokens, the
MCP endpoint and its refusals. Every path that lets Claude read the portal is
checked for who may use it, what it shows and what it records."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts import connector, connector_tools
from accounts.models import ConnectorClient, ConnectorCode, ConnectorGrant
from audit.models import AuditEvent
from community.tests.factories import LotFactory, make_member
from core import features, fresh_mfa
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db

BASE = "https://portal.example.test"
CALLBACK = "https://claude.ai/api/mcp/auth_callback"
VERIFIER = "v" * 20 + "erifier-0123456789-abcdefghijklmnop"


def _challenge(verifier: str = VERIFIER) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


@pytest.fixture(autouse=True)
def site(settings):
    settings.PORTAL_BASE_URL = BASE


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def on():
    features.set_feature(connector.FEATURE, True, actor=SYSTEM)


def _fresh(client, user):
    client.force_login(user)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    session.save()


def _client_id(client, user) -> str:
    _fresh(client, user)
    response = client.post(reverse("connector_page"), {"action": "client"})
    assert response.status_code == 302
    return ConnectorClient.objects.unscoped("t").get(user=user, revoked_at__isnull=True).client_id


def _authorize_params(client_id: str, **extra) -> dict:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "state": "s-123",
        "scope": "hoa.read",
        "code_challenge": _challenge(),
        "code_challenge_method": "S256",
        "resource": BASE + "/mcp",
    }
    params.update(extra)
    return params


def _code(client, user) -> tuple[str, str]:
    client_id = _client_id(client, user)
    params = _authorize_params(client_id)
    response = client.get(reverse("oauth_authorize"), params)
    assert response.status_code == 200
    assert b"Allow" in response.content
    response = client.post(reverse("oauth_authorize"), {**params, "decision": "allow"})
    assert response.status_code == 302
    location = urlparse(response["Location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == CALLBACK
    query = parse_qs(location.query)
    assert query["state"] == ["s-123"]
    assert query["iss"] == [BASE]
    return client_id, query["code"][0]


def _tokens(client, user) -> tuple[str, dict]:
    client_id, code = _code(client, user)
    client.logout()
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
            "resource": BASE + "/mcp",
        },
    )
    assert response.status_code == 200, response.content
    assert "no-store" in response["Cache-Control"]
    return client_id, response.json()


def _mcp(client, token, method, params=None, msg_id=1, **headers):
    body = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        body["params"] = params
    return client.post(
        reverse("mcp_endpoint"),
        data=json.dumps(body),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}" if token else "",
        **headers,
    )


# --- Off by default ---------------------------------------------------------------------


def test_every_connector_address_is_404_while_the_board_has_it_off(client, board):
    client.force_login(board)
    for name in sorted(features.BY_KEY[connector.FEATURE].url_names):
        url = reverse(name)
        assert client.get(url).status_code == 404, name
        assert client.post(url, {}).status_code == 404, name


def test_one_board_member_turns_it_on_alone(client, board):
    """Owner 2026-12-29: no second board member, no fresh check, outside setup mode too."""
    from core import setup_mode
    from core.models import DelayedAction

    make_member(board=True)
    assert not setup_mode.may_use_alone(board)
    client.force_login(board)
    response = client.post(
        reverse("feature_settings"), {"feature": connector.FEATURE, "enabled": "on"}, follow=True
    )
    assert b"Claude connector (AI, board only) switched on." in response.content
    assert features.enabled(connector.FEATURE) is True
    assert not DelayedAction.objects.exists()


def test_only_the_board_turns_it_on(client, board):
    from community.models import Role

    for person in (make_member(lots=[LotFactory()]), make_member(roles=[Role.SYSADMIN])):
        client.force_login(person)
        response = client.post(
            reverse("feature_settings"), {"feature": connector.FEATURE, "enabled": "on"}
        )
        assert response.status_code == 403
    assert features.enabled(connector.FEATURE) is False


def _left_waiting(board):
    """A request to turn it on, as 0.227.0 to 0.229.0 left it."""
    from core.models import DelayedAction

    return DelayedAction.objects.create(
        kind="connector_turn_on",
        payload={"feature": connector.FEATURE, "proposed_by": board.pk},
        summary="Turn on Claude connector (AI, board only)",
        proposed_by=board,
        approvals_needed=1,
        delay_hours=0,
    )


def test_a_request_left_from_before_can_still_be_agreed_to(board):
    from core import delayed

    other, action = make_member(board=True), _left_waiting(board)
    assert [i.title for i in delayed.board_items(other)] == [action.summary]
    assert delayed.agree(action, actor=other).state == delayed.APPLIED
    assert features.enabled(connector.FEATURE) is True


def test_a_request_left_from_before_can_be_canceled(board):
    from core import delayed

    action = _left_waiting(board)
    assert delayed.cancel(action, actor=board).state == delayed.CANCELLED
    assert features.enabled(connector.FEATURE) is False
    assert features.set_feature(connector.FEATURE, True, actor=board) is None
    assert features.enabled(connector.FEATURE) is True


def test_a_request_left_from_before_ends_when_somebody_turns_it_on(board):
    from core import delayed

    other, action = make_member(board=True), _left_waiting(board)
    read_before = next(a for a in delayed.open_actions() if a.pk == action.pk)
    assert features.set_feature(connector.FEATURE, True, actor=board) is None
    assert features.enabled(connector.FEATURE) is True
    assert delayed.board_items(other) == []
    st = delayed.state(action, list(action.events.all()))
    assert (st.state, st.ended.by_id) == (delayed.APPLIED, board.pk)
    with pytest.raises(delayed.DelayedError):
        delayed.agree(action, actor=other)
    assert delayed.settle(action, actor=board, note="Again") is False
    assert delayed.settle(read_before, actor=board, note="Again") is False  # reads it afresh


def test_a_request_canceled_at_the_same_moment_is_no_error(board, monkeypatch):
    from core import delayed

    action = _left_waiting(board)
    seen_open = delayed.state(action)
    delayed.cancel(action, actor=board)
    monkeypatch.setattr(delayed, "state", lambda *args: seen_open)  # read just before
    assert delayed.settle(action, actor=board, note="Turned on") is False


# --- Metadata --------------------------------------------------------------------------


def test_metadata_names_only_this_portal_and_no_registration(client, on):
    resource = client.get(reverse("oauth_resource_metadata_mcp")).json()
    assert resource["resource"] == BASE + "/mcp"
    assert resource["authorization_servers"] == [BASE]
    assert resource["scopes_supported"] == ["hoa.read"]
    server = client.get(reverse("oauth_server_metadata")).json()
    assert server["issuer"] == BASE
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["grant_types_supported"] == ["authorization_code", "refresh_token"]
    assert server["token_endpoint_auth_methods_supported"] == ["none"]
    assert "registration_endpoint" not in server
    assert server["authorization_response_iss_parameter_supported"] is True


def test_mcp_without_a_token_asks_for_sign_in_with_the_metadata_address(client, on):
    response = _mcp(client, "", "tools/list")
    assert response.status_code == 401
    challenge = response["WWW-Authenticate"]
    assert f'resource_metadata="{BASE}/.well-known/oauth-protected-resource/mcp"' in challenge
    assert 'scope="hoa.read"' in challenge
    response = _mcp(client, "not-a-token", "tools/list")
    assert response.status_code == 401
    assert 'error="invalid_token"' in response["WWW-Authenticate"]


# --- Who may connect --------------------------------------------------------------------


def test_owners_and_sysadmins_without_a_seat_cannot_connect(client, on):
    from community.models import Role

    owner = make_member(lots=[LotFactory()])
    sysadmin = make_member(roles=[Role.SYSADMIN])
    for person in (owner, sysadmin):
        _fresh(client, person)
        assert client.get(reverse("connector_page")).status_code == 403
        assert client.post(reverse("connector_page"), {"action": "client"}).status_code == 403
        assert not ConnectorClient.objects.unscoped("t").filter(user=person).exists()
        page = client.get(reverse("oauth_authorize"), _authorize_params("hoa-not-theirs"))
        assert page.status_code == 400
        assert reverse("connector_page").encode() not in page.content  # review SIR-505


def test_making_a_client_id_needs_a_fresh_check(client, board, on):
    client.force_login(board)
    response = client.post(reverse("connector_page"), {"action": "client"})
    assert response.status_code == 302 and "reauthenticate" in response["Location"]
    assert not ConnectorClient.objects.unscoped("t").filter(user=board).exists()


def test_the_consent_page_needs_a_fresh_check(client, board, on):
    client_id = _client_id(client, board)
    client.logout()
    client.force_login(board)  # signed in, but no fresh check in this session
    response = client.get(reverse("oauth_authorize"), _authorize_params(client_id))
    assert response.status_code == 302 and "reauthenticate" in response["Location"]


def test_the_consent_page_needs_sign_in_first(client, board, on):
    client_id = _client_id(client, board)
    client.logout()
    response = client.get(reverse("oauth_authorize"), _authorize_params(client_id))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("account_login"))


def test_another_members_client_id_never_works(client, board, on):
    other = make_member(board=True)
    client_id = _client_id(client, other)
    _fresh(client, board)
    response = client.get(reverse("oauth_authorize"), _authorize_params(client_id))
    assert response.status_code == 400
    assert b"belongs to another person" in response.content


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example/api/mcp/auth_callback",
        "http://localhost:3118/callback",
        "https://claude.ai/api/mcp/auth_callback/../x",
    ],
)
def test_only_claudes_own_callbacks_are_accepted_and_never_redirected_to(
    client, board, on, redirect
):
    client_id = _client_id(client, board)
    response = client.get(
        reverse("oauth_authorize"), _authorize_params(client_id, redirect_uri=redirect)
    )
    assert response.status_code == 400
    assert "Location" not in response


@pytest.mark.parametrize(
    "bad",
    [
        {"code_challenge_method": "plain"},
        {"code_challenge": ""},
        {"resource": "https://other.example/mcp"},
        {"scope": "hoa.read hoa.write"},
        {"response_type": "token"},
    ],
)
def test_a_bad_request_goes_back_to_claude_as_an_error(client, board, on, bad):
    client_id = _client_id(client, board)
    response = client.get(reverse("oauth_authorize"), _authorize_params(client_id, **bad))
    assert response.status_code == 302
    query = parse_qs(urlparse(response["Location"]).query)
    assert "code" not in query and query["error"]


def test_saying_no_sends_no_code(client, board, on):
    client_id = _client_id(client, board)
    params = _authorize_params(client_id)
    response = client.post(reverse("oauth_authorize"), {**params, "decision": "deny"})
    query = parse_qs(urlparse(response["Location"]).query)
    assert query["error"] == ["access_denied"] and "code" not in query
    assert not ConnectorCode.objects.unscoped("t").exists()


# --- Tokens ----------------------------------------------------------------------------


def test_the_whole_flow_connects_and_tells_the_board(
    client, board, on, django_capture_on_commit_callbacks
):
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        tokens = _tokens(client, board)[1]
    assert tokens["token_type"] == "Bearer"
    assert connector.ACCESS_SECONDS - 60 < tokens["expires_in"] <= connector.ACCESS_SECONDS
    assert tokens["scope"] == "hoa.read"
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    # Only hashes are stored.
    assert grant.access_hash != tokens["access_token"]
    assert grant.refresh_hash == connector.token_hash(tokens["refresh_token"])
    sent = [m for m in mail.outbox if "connected Claude" in m.subject]
    assert sent and BASE + "/board/features/" in sent[0].body
    assert AuditEvent.objects.filter(action="connector.connected", actor=board).exists()


def test_a_code_works_once_and_only_with_its_verifier(client, board, on):
    client_id, code = _code(client, board)
    client.logout()
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": CALLBACK,
        "code_verifier": "w" * 43,
        "resource": BASE + "/mcp",
    }
    response = client.post(reverse("oauth_token"), data)
    assert response.status_code == 400 and response.json()["error"] == "invalid_grant"
    # A wrong verifier spends the code: the right one no longer works either.
    response = client.post(reverse("oauth_token"), {**data, "code_verifier": VERIFIER})
    assert response.status_code == 400
    assert not ConnectorGrant.objects.unscoped("t").exists()


def test_an_expired_code_is_refused(client, board, on):
    client_id, code = _code(client, board)
    ConnectorCode.objects.unscoped("t").update(expires_at=timezone.now() - timedelta(seconds=1))
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
        },
    )
    assert response.status_code == 400


def test_refresh_rotates_and_an_old_refresh_token_ends_the_connection(client, board, on):
    client_id, tokens = _tokens(client, board)
    data = {"grant_type": "refresh_token", "client_id": client_id}
    first = client.post(reverse("oauth_token"), {**data, "refresh_token": tokens["refresh_token"]})
    assert first.status_code == 200
    new = first.json()
    assert new["refresh_token"] != tokens["refresh_token"]
    # The old access token stopped working; the new one works.
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401
    assert _mcp(client, new["access_token"], "tools/list").status_code == 200
    # The first refresh token used again: theft signal, the connection ends.
    again = client.post(reverse("oauth_token"), {**data, "refresh_token": tokens["refresh_token"]})
    assert again.status_code == 400
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    assert grant.ended_reason == ConnectorGrant.Ended.REFRESH_REUSED
    assert _mcp(client, new["access_token"], "tools/list").status_code == 401


def test_any_earlier_refresh_token_ends_the_connection(client, board, on):
    """Two refreshes later the first token is still known (review SIR-501)."""
    client_id, tokens = _tokens(client, board)
    data = {"grant_type": "refresh_token", "client_id": client_id}
    latest = tokens["refresh_token"]
    for _ in range(2):
        latest = client.post(reverse("oauth_token"), {**data, "refresh_token": latest}).json()[
            "refresh_token"
        ]
    # A made-up token without the connection's own part ends nothing.
    bad = client.post(reverse("oauth_token"), {**data, "refresh_token": "guess." + latest[-20:]})
    assert bad.status_code == 400
    assert ConnectorGrant.objects.unscoped("t").get(user=board).ended_at is None
    old = client.post(reverse("oauth_token"), {**data, "refresh_token": tokens["refresh_token"]})
    assert old.status_code == 400
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    assert grant.ended_reason == ConnectorGrant.Ended.REFRESH_REUSED


def test_a_removed_password_or_a_new_server_key_ends_the_connection(client, board, on, monkeypatch):
    """Both sign the person out of their browsers, so of Claude too (SIR-504, SIR-003)."""
    from django.core.management import call_command

    from accounts import password_purge

    _tokens(client, board)
    board.set_password("Long-enough-9-words")
    board.save(update_fields=["password"])
    monkeypatch.setattr(password_purge, "other_way_in", lambda ids: set(ids))
    monkeypatch.setattr(password_purge.policy, "require", lambda *a, **k: None)
    monkeypatch.setattr(password_purge.fresh_mfa, "require", lambda *a, **k: None)
    password_purge.remove(actor=board, request=None, user_ids=[board.pk])
    ended = ConnectorGrant.objects.unscoped("t").filter(ended_reason="signed_out")
    assert ended.count() == 1
    monkeypatch.undo()
    connector_client = ConnectorClient.objects.unscoped("t").first()
    ConnectorGrant.objects.unscoped("t").create(
        client=connector_client,
        user=board,
        scope="hoa.read",
        resource=connector.resource_url(),
        expires_at=timezone.now() + timedelta(days=1),
        access_hash="a" * 64,
        access_expires_at=timezone.now(),
        refresh_hash="b" * 64,
        family_hash="c" * 64,
    )
    call_command("end_all_sessions")
    assert ended.count() == 2


def test_odd_requests_never_reach_the_audit_or_break(client, board, on):
    token = _tokens(client, board)[1]["access_token"]
    assert _mcp(client, token, "tools/call", {"name": "Pat\x00 Doe"}).status_code == 200
    event = AuditEvent.objects.filter(action="connector.call").latest("pk")
    assert event.metadata["tool"] == "unknown"
    deep = client.post(
        reverse("mcp_endpoint"),
        data="[" * 60000,
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer " + token,
    )
    assert deep.status_code == 400


def test_a_state_too_long_to_give_back_is_refused(client, board, on):
    params = _authorize_params(_client_id(client, board), state="s" * 501)
    assert client.get(reverse("oauth_authorize"), params).status_code == 400


def test_a_long_list_keeps_what_is_due_soonest():
    from core.my_items import Item

    def item(title, **extra):
        return Item(area="A", title=title, detail="", url="/", **extra)

    today = timezone.localdate()
    rows = [item(f"later {n}") for n in range(60)]
    rows += [item("urgent", tone="danger"), item("late", due=today - timedelta(days=3))]
    shown = [r["title"] for r in connector_tools._item_rows(rows)]
    assert shown[:3] == ["late", "urgent", "later 0"] and len(shown) == connector_tools.MAX_ROWS


def test_the_privacy_policy_names_claude_only_while_it_is_on(on):
    from community import privacy_policy

    name = "Claude (AI, by Anthropic)"
    assert name in dict(privacy_policy.services())
    features.set_feature(connector.FEATURE, False, actor=SYSTEM)
    assert name not in dict(privacy_policy.services())


def test_an_expired_access_token_gets_401(client, board, on):
    tokens = _tokens(client, board)[1]
    ConnectorGrant.objects.unscoped("t").update(
        access_expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_a_connection_ends_after_its_days_or_a_quiet_day(client, board, on):
    tokens = _tokens(client, board)[1]
    ConnectorGrant.objects.unscoped("t").update(
        last_used_at=timezone.now() - timedelta(days=connector.IDLE_DAYS, hours=1)
    )
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401
    assert (
        ConnectorGrant.objects.unscoped("t").get(user=board).ended_reason
        == ConnectorGrant.Ended.EXPIRED
    )


def test_a_token_in_the_address_is_never_read(client, board, on):
    tokens = _tokens(client, board)[1]
    url = reverse("mcp_endpoint") + "?access_token=" + tokens["access_token"]
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert client.post(url, body, content_type="application/json").status_code == 401


def test_switching_it_off_ends_every_connection(client, board, on):
    tokens = _tokens(client, board)[1]
    features.set_feature(connector.FEATURE, False, actor=board)
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    assert grant.ended_reason == ConnectorGrant.Ended.FEATURE_OFF
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 404
    features.set_feature(connector.FEATURE, True, actor=SYSTEM)
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_a_board_seat_that_ends_stops_the_next_call(client, board, on):
    from community import services
    from community.models import BoardSeat
    from community.tests.factories import days_ago

    tokens = _tokens(client, board)[1]
    seat = BoardSeat.objects.unscoped("t").get(person__user=board)
    services.end_board_seat(seat, reason="resigned", ended_on=days_ago(1), actor=SYSTEM)
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401
    assert (
        ConnectorGrant.objects.unscoped("t").get(user=board).ended_reason
        == ConnectorGrant.Ended.NOT_ALLOWED
    )


def test_signing_out_everywhere_ends_the_connection(client, board, on):
    # An account recovery, an MFA reset or a suspension bumps the login's
    # session generation (review SIR-001).
    tokens = _tokens(client, board)[1]
    board.session_generation += 1
    board.save(update_fields=["session_generation"])
    assert connector.connections_of(board) == []  # review SIR-603
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401
    assert (
        ConnectorGrant.objects.unscoped("t").get(user=board).ended_reason
        == ConnectorGrant.Ended.SIGNED_OUT
    )


def test_a_password_change_ends_the_connection_at_once(client, board, on):
    # Through the real Change password page (review SIR-201 / SIR-701).
    board.set_password("Old-pass-for-tests-1!")
    board.save()
    tokens = _tokens(client, board)[1]
    _fresh(client, board)
    response = client.post(
        reverse("account_change_password"),
        {
            "oldpassword": "Old-pass-for-tests-1!",
            "password1": "New-pass-for-tests-2?xyz",
            "password2": "New-pass-for-tests-2?xyz",
        },
    )
    assert response.status_code in (200, 302)
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    assert grant.ended_reason == ConnectorGrant.Ended.SIGNED_OUT
    assert AuditEvent.objects.filter(action="connector.disconnected").exists()
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_signing_out_everywhere_is_recorded_at_once(client, board, on):
    # Review SIR-202: no wait for Claude's next call.
    _tokens(client, board)
    board.session_generation += 1
    board.save(update_fields=["session_generation"])
    grant = ConnectorGrant.objects.unscoped("t").get(user=board)
    assert grant.ended_reason == ConnectorGrant.Ended.SIGNED_OUT


def test_no_client_id_or_connection_during_the_recovery_lock(client, board, on, monkeypatch):
    from accounts import recovery

    _fresh(client, board)
    monkeypatch.setattr(recovery, "lock_floor", lambda: True)
    monkeypatch.setattr(recovery, "locked_until", lambda user: timezone.now() + timedelta(days=1))
    client.post(reverse("connector_page"), {"action": "client"})
    assert not ConnectorClient.objects.unscoped("t").filter(user=board).exists()


def test_the_consent_page_refuses_during_the_recovery_lock(client, board, on, monkeypatch):
    from accounts import recovery

    client_id = _client_id(client, board)
    monkeypatch.setattr(recovery, "lock_floor", lambda: True)
    monkeypatch.setattr(recovery, "locked_until", lambda user: timezone.now() + timedelta(days=1))
    params = _authorize_params(client_id)
    assert client.get(reverse("oauth_authorize"), params).status_code == 403
    response = client.post(reverse("oauth_authorize"), {**params, "decision": "allow"})
    assert response.status_code == 403  # review SIR-101: a refusal, never a server error
    assert not ConnectorCode.objects.unscoped("t").exists()


def test_a_code_allowed_before_signing_out_everywhere_connects_nothing(client, board, on):
    client_id, code = _code(client, board)
    client.logout()
    board.session_generation += 1
    board.save(update_fields=["session_generation"])
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
        },
    )
    assert response.status_code == 400
    assert not ConnectorGrant.objects.unscoped("t").exists()


def test_only_a_question_keeps_a_connection_from_going_quiet(client, board, on):
    tokens = _tokens(client, board)[1]
    quiet = timezone.now() - timedelta(hours=2)
    ConnectorGrant.objects.unscoped("t").update(last_used_at=quiet)
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 200
    assert ConnectorGrant.objects.unscoped("t").get(user=board).last_used_at == quiet
    call = _mcp(client, tokens["access_token"], "tools/call", {"name": "my_items", "arguments": {}})
    assert call.status_code == 200
    assert ConnectorGrant.objects.unscoped("t").get(user=board).last_used_at > quiet


def test_a_quiet_connection_is_not_listed_as_connected(client, board, on):
    _tokens(client, board)
    assert connector.connections_of(board)
    ConnectorGrant.objects.unscoped("t").update(
        last_used_at=timezone.now() - timedelta(days=connector.IDLE_DAYS, hours=1)
    )
    assert connector.connections_of(board) == []


def test_a_switched_off_page_has_no_tool(client, board, on):
    tokens = _tokens(client, board)[1]
    features.set_feature("calendar", False, actor=SYSTEM)
    listed = _mcp(client, tokens["access_token"], "tools/list").json()["result"]["tools"]
    assert "calendar" not in {t["name"] for t in listed}
    call = _mcp(client, tokens["access_token"], "tools/call", {"name": "calendar", "arguments": {}})
    assert call.json()["result"]["isError"] is True


def test_my_profile_links_the_page_only_for_board_members_while_on(client, board):
    client.force_login(board)
    assert b"claude-connector-link" not in client.get(reverse("my_profile")).content
    features.set_feature(connector.FEATURE, True, actor=SYSTEM)
    assert b"claude-connector-link" in client.get(reverse("my_profile")).content
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert b"claude-connector-link" not in client.get(reverse("my_profile")).content


def test_a_new_client_id_ends_the_old_ones_connections(client, board, on):
    tokens = _tokens(client, board)[1]
    _fresh(client, board)
    client.post(reverse("connector_page"), {"action": "client"})
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_disconnect_reaches_only_ones_own_connections(client, board, on):
    other = make_member(board=True)
    tokens = _tokens(client, other)[1]
    theirs = ConnectorGrant.objects.unscoped("t").get(user=other)
    client.force_login(board)
    response = client.post(
        reverse("connector_page"), {"action": "disconnect", "grant": str(theirs.pk)}
    )
    assert response.status_code == 404
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 200
    client.force_login(other)
    client.post(reverse("connector_page"), {"action": "disconnect", "grant": str(theirs.pk)})
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_revocation_endpoint_ends_the_connection(client, board, on):
    client_id, tokens = _tokens(client, board)
    response = client.post(
        reverse("oauth_revoke"), {"token": tokens["refresh_token"], "client_id": client_id}
    )
    assert response.status_code == 200
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


# --- The MCP endpoint ------------------------------------------------------------------


def test_handshake_list_and_call(client, board, on):
    tokens = _tokens(client, board)[1]
    token = tokens["access_token"]
    init = _mcp(
        client,
        token,
        "initialize",
        {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t"}},
    ).json()
    assert init["result"]["protocolVersion"] == "2025-11-25"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    note = client.post(
        reverse("mcp_endpoint"),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert note.status_code == 202
    listed = _mcp(client, token, "tools/list", HTTP_MCP_PROTOCOL_VERSION="2025-11-25").json()
    names = {t["name"] for t in listed["result"]["tools"]}
    assert {"board_needs", "my_items", "calendar"} <= names
    assert all(t["annotations"]["readOnlyHint"] for t in listed["result"]["tools"])
    for name in sorted({"board_needs", "my_items", "calendar"}):
        called = _mcp(
            client,
            token,
            "tools/call",
            {"name": name, "arguments": {}},
            HTTP_MCP_PROTOCOL_VERSION="2025-11-25",
        ).json()["result"]
        assert called["isError"] is False, (name, called)
        assert called["structuredContent"]["note"]
        assert json.loads(called["content"][0]["text"]) == called["structuredContent"]
    calls = AuditEvent.objects.filter(action="connector.call", actor=board)
    assert calls.count() == 3
    for event in calls:
        assert set(event.metadata) == {"tool", "count", "ms"}


def test_the_2026_revision_discovers_and_lists_without_a_handshake(client, board, on):
    tokens = _tokens(client, board)[1]
    meta = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}
    found = _mcp(client, tokens["access_token"], "server/discover", meta).json()["result"]
    assert "2026-07-28" in found["supportedVersions"]
    assert found["resultType"] == "complete"
    listed = _mcp(
        client,
        tokens["access_token"],
        "tools/list",
        meta,
        HTTP_MCP_PROTOCOL_VERSION="2026-07-28",
    ).json()["result"]
    assert listed["resultType"] == "complete" and len(listed["tools"]) == len(connector_tools.TOOLS)


def test_unknown_methods_tools_and_arguments_are_refused(client, board, on):
    tokens = _tokens(client, board)[1]
    token = tokens["access_token"]
    assert _mcp(client, token, "resources/list").json()["error"]["code"] == -32601
    bad = _mcp(client, token, "tools/call", {"name": "export_everything"}).json()["result"]
    assert bad["isError"] is True
    bad = _mcp(client, token, "tools/call", {"name": "calendar", "arguments": {"sql": "x"}}).json()[
        "result"
    ]
    assert bad["isError"] is True
    bad = _mcp(
        client, token, "tools/call", {"name": "calendar", "arguments": {"days": 5000}}
    ).json()["result"]
    assert bad["isError"] is True
    batch = client.post(
        reverse("mcp_endpoint"),
        json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )
    assert batch.status_code == 400


def test_a_browser_from_another_site_is_refused(client, board, on):
    tokens = _tokens(client, board)[1]
    response = _mcp(
        client, tokens["access_token"], "tools/list", HTTP_ORIGIN="https://evil.example"
    )
    assert response.status_code == 403


def test_get_on_mcp_opens_no_stream(client, board, on):
    tokens = _tokens(client, board)[1]
    response = client.get(
        reverse("mcp_endpoint"), HTTP_AUTHORIZATION=f"Bearer {tokens['access_token']}"
    )
    assert response.status_code == 405


def test_calls_are_rate_limited(client, board, on, monkeypatch):
    tokens = _tokens(client, board)[1]
    monkeypatch.setattr(connector, "CALLS_PER_10_MINUTES", 2)
    token = tokens["access_token"]
    assert _mcp(client, token, "tools/list").status_code == 200
    assert _mcp(client, token, "tools/list").status_code == 200
    assert _mcp(client, token, "tools/list").status_code == 429


def test_tools_show_only_what_the_members_own_pages_show(client, board, on):
    """My items through the connector equals My items on the page: another
    member's own-home items never appear."""
    from core import my_items

    owner = make_member(lots=[LotFactory(street_address="9 Private Lane")])
    tokens = _tokens(client, board)[1]
    result = _mcp(
        client, tokens["access_token"], "tools/call", {"name": "my_items", "arguments": {}}
    ).json()["result"]["structuredContent"]
    assert result["total"] == len(my_items.items_for(board))
    text = json.dumps(result)
    assert "9 Private Lane" not in text
    assert owner.email not in text and board.email not in text


# --- The tool allowlist ------------------------------------------------------------------


def test_every_tool_names_a_real_page_permission_and_scope():
    from core import policy

    for tool in connector_tools.TOOLS:
        assert reverse(tool.page)
        assert tool.permission in policy.PERMISSIONS, tool.name
        assert tool.scope in connector.SCOPES, tool.name
        assert tool.read_only, tool.name
        assert tool.input_schema.get("additionalProperties") is False, tool.name
    assert len({t.name for t in connector_tools.TOOLS}) == len(connector_tools.TOOLS)


def test_only_board_seat_holders_hold_the_connector_permission():
    from core import policy

    assert policy.PERMISSIONS["connector.use"] == frozenset({policy.BOARD})


# --- Signing out since 0.183 (review 2026-12-29) ----------------------------------------------


def _ended(user) -> str:
    return ConnectorGrant.objects.unscoped("t").get(user=user).ended_reason


def test_signing_out_the_other_devices_ends_claude_too(client, board, on):
    tokens = _tokens(client, board)[1]
    client.force_login(board)
    client.post(reverse("sign_out_others"))
    assert _ended(board) == ConnectorGrant.Ended.SIGNED_OUT
    assert _mcp(client, tokens["access_token"], "tools/list").status_code == 401


def test_removing_a_passkey_or_app_ends_its_connections(client, board, on, rf):
    """A lost phone: its key is removed, and what it allowed ends with it."""
    from allauth.mfa.models import Authenticator
    from allauth.mfa.signals import authenticator_removed

    other = make_member(board=True)
    _tokens(client, board)
    _tokens(client, other)
    key = Authenticator(user=board, type=Authenticator.Type.TOTP, data={})
    authenticator_removed.send(
        sender=Authenticator, request=rf.post("/"), user=board, authenticator=key
    )
    assert _ended(board) == ConnectorGrant.Ended.SIGNED_OUT
    assert not _ended(other)


def test_one_that_had_run_out_keeps_that_reason_when_signed_out(client, board, on):
    _tokens(client, board)
    ConnectorGrant.objects.unscoped("t").update(expires_at=timezone.now() - timedelta(days=1))
    connector.end_for_user(board, "signed_out")
    assert _ended(board) == ConnectorGrant.Ended.EXPIRED


def test_allow_after_the_check_ran_out_asks_again_with_everything_kept(client, board, on):
    client_id = _client_id(client, board)
    params = _authorize_params(client_id)
    session = client.session
    session[fresh_mfa.SESSION_KEY] = []
    session.save()
    response = client.post(reverse("oauth_authorize"), {**params, "decision": "allow"})
    assert response.status_code == 302
    back = urlparse(response["Location"])
    assert back.path == reverse("oauth_authorize") and not back.netloc
    assert {k: v[0] for k, v in parse_qs(back.query).items()} == params
    assert not ConnectorCode.objects.unscoped("t").exists()


def test_signing_everyone_out_spends_the_unused_codes(client, board, on):
    from django.core.management import call_command

    client_id, code = _code(client, board)
    call_command("end_all_sessions")
    client.logout()
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
        },
    )
    assert response.status_code == 400
    assert not ConnectorGrant.objects.unscoped("t").exists()


def test_a_token_near_the_end_of_the_connection_says_its_real_time(client, board, on):
    client_id, tokens = _tokens(client, board)
    assert 0 < tokens["expires_in"] <= connector.ACCESS_SECONDS
    ConnectorGrant.objects.unscoped("t").update(expires_at=timezone.now() + timedelta(minutes=5))
    response = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": client_id,
        },
    )
    assert 0 < response.json()["expires_in"] <= 300


def test_connecting_and_switching_off_take_turns(client, board, on, monkeypatch):
    """The switch goes off after the request began: it is read again under the shared lock."""
    from django.test import RequestFactory

    from core import locks

    client_id, code = _code(client, board)
    real, taken = locks.lock, []

    def lock(model, *keys, **kwargs):
        real(model, *keys, **kwargs)
        if keys == (connector.ALL_CONNECTIONS,) and not taken:
            taken.append(1)
            features.set_feature(connector.FEATURE, False, actor=SYSTEM)

    monkeypatch.setattr(locks, "lock", lock)
    with pytest.raises(connector.OAuthError):
        connector.exchange_code(
            {
                "code": code,
                "client_id": client_id,
                "redirect_uri": CALLBACK,
                "code_verifier": VERIFIER,
            },
            request=RequestFactory().post("/oauth/token"),
        )
    assert taken and not ConnectorGrant.objects.unscoped("t").exists()


def test_a_strangers_token_requests_do_not_use_up_the_members(client, board, on, monkeypatch):
    """Every Claude user comes from the same addresses (EXP-001, BUG-002 of 0.227.0's review)."""
    monkeypatch.setattr(connector, "TOKEN_REQUESTS_PER_IP_HOUR", 2)
    client_id, tokens = _tokens(client, board)
    junk = {"grant_type": "refresh_token", "client_id": "made-up"}
    answers = [client.post(reverse("oauth_token"), junk).status_code for _ in range(4)]
    assert answers[-1] == 429
    refreshed = client.post(
        reverse("oauth_token"),
        {
            "grant_type": "refresh_token",
            "client_id": client_id,
            "refresh_token": tokens["refresh_token"],
        },
    )
    assert refreshed.status_code == 200


def test_allowing_and_switching_off_take_turns(client, board, on, monkeypatch):
    """The switch goes off after Allow was pressed: no code is left behind."""
    from core import locks

    real, taken = locks.lock, []

    def lock(model, *keys, **kwargs):
        real(model, *keys, **kwargs)
        if keys == (connector.ALL_CONNECTIONS,) and not taken:
            taken.append(1)
            features.set_feature(connector.FEATURE, False, actor=SYSTEM)

    monkeypatch.setattr(locks, "lock", lock)
    with pytest.raises(KeyError, match="code"):  # back to Claude with an error, no code
        _code(client, board)
    assert taken and not ConnectorCode.objects.unscoped("t").filter(used_at=None).exists()


def test_a_client_id_that_is_no_client_id_is_refused_and_counted(client, on, monkeypatch):
    monkeypatch.setattr(connector, "TOKEN_REQUESTS_PER_IP_HOUR", 1)
    bad = {"grant_type": "refresh_token", "client_id": "hoa\x00"}
    answers = [client.post(reverse("oauth_token"), bad).status_code for _ in range(3)]
    assert answers[0] in (400, 401) and answers[-1] == 429


# --- A nearly empty portal ----------------------------------------------------------------


@pytest.mark.parametrize("tool", sorted(connector_tools.BY_NAME))
def test_every_tool_answers_on_a_nearly_empty_portal(client, on, tool):
    """A new portal: a board, no homes, no records (inspections failed there, 2026-12-29)."""
    _client, tokens = _tokens(client, make_member(board=True, roles=["sysadmin"]))
    one = {"arc_request": {"number": 1}, "meeting": {"number": 1}, "home": {"lot": 1}}
    given = {"search": {"query": "fence"}, **one}.get(tool, {})
    response = _mcp(
        client, tokens["access_token"], "tools/call", {"name": tool, "arguments": given}
    )
    assert response.status_code == 200, response.content
    result = response.json()["result"]
    if tool in one:
        assert result["isError"] is True  # there is no such record
    else:
        assert result["isError"] is False, result
        json.dumps(result["structuredContent"])

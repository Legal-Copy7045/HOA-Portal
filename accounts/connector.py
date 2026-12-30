"""The Claude connector's sign-in (D-CONNECTOR, owner 2026-12-21).

The portal is its own OAuth 2.1 authorization server and the MCP resource
server (MCP specification 2026-07-28, "Authorization"). The surface is kept
small on purpose:

* Pre-registered public clients only: a board member makes their own client ID
  on their Claude connector page (a fresh passkey or authenticator check). No
  dynamic client registration, no client secret, no other grant types.
* The only redirect addresses are Claude's own callbacks
  (:data:`REDIRECT_URIS`); Claude Code's localhost redirect is refused, so a
  program on a computer can't pose as Claude.
* PKCE with S256 on every authorization; the ``resource`` parameter must name
  this portal's ``/mcp`` address, and tokens are refused anywhere else.
* The consent page needs a fresh passkey or authenticator check (D168's
  check; a password, an emailed code or a recovery code never counts).
* Access tokens last 15 minutes, refresh tokens rotate on every use, and an
  old refresh token used again ends the connection (theft signal). A
  connection ends after 30 days unless its member renews it with a fresh check
  (``accounts/connector_renew.py``), after 7 days without a question, when the
  person disconnects, when the board switches the connector off, or as soon
  as the person may no longer connect (their board seat ends).
* Only SHA-256 hashes of tokens and codes are stored.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

FEATURE = "claude_connector"
SCOPE_READ = "hoa.read"
SCOPES = (SCOPE_READ,)
SCOPE_WORDS = {SCOPE_READ: "Read what your board account can see (nothing is changed)"}
REDIRECT_URIS = (
    "https://claude.ai/api/mcp/auth_callback",
    # Anthropic's help center: the callback may move to claude.com; both allowed.
    "https://claude.com/api/mcp/auth_callback",
)
REDIRECT_ORIGINS = tuple(uri.rsplit("/api/", 1)[0] for uri in REDIRECT_URIS)
CODE_SECONDS = 60
ACCESS_SECONDS = 15 * 60
CONNECTION_DAYS = 30  # owner 2026-12-29 (7 before); renewed by accounts.connector_renew
IDLE_DAYS = 7
# Said to Claude, which shows it to the person. Plain ASCII without quotes: it is sent in
# a header too (RFC 6750).
ENDED_WORDS = (
    "This Claude connection to the HOA portal has ended. To use it again, open Settings in "
    "Claude, then Connectors, choose Connect next to the HOA portal, and allow it with your "
    "passkey or authenticator app."
)
# When Connect alone would be refused: a new client ID was made, or the person may not
# connect now (their seat, their second factor, the switch).
ENDED_WORDS_PAGE = (
    "This Claude connection to the HOA portal has ended. Only board members can connect "
    "Claude: the Claude connector page, under My profile in the portal, has the steps."
)


def ended_words(grant) -> str:
    """How the person of an ended connection gets Claude back."""
    if grant.client.revoked_at is not None or refusal(grant.user):
        return ENDED_WORDS_PAGE
    return ENDED_WORDS


# Rate limits (core.rate_limit): per connection, per client ID, per person.
CALLS_PER_10_MINUTES = 60
CALLS_PER_DAY = 600
TOKEN_REQUESTS_PER_HOUR = 30
TOKEN_REQUESTS_PER_IP_HOUR = 60
CONSENTS_PER_HOUR = 5
MAX_STATE = 500
ALL_CONNECTIONS = "all"  # the lock that connecting and ending every connection share
PKCE_VERIFIER = re.compile(r"[A-Za-z0-9\-._~]{43,128}")
PKCE_CHALLENGE = re.compile(r"[A-Za-z0-9\-_]{43}")
CLIENT_ID = re.compile(r"hoa-[A-Za-z0-9_-]{20,60}")


class OAuthError(Exception):
    """An error answered in the OAuth error format (RFC 6749 5.2)."""

    def __init__(self, error: str, description: str = "", status: int = 400):
        super().__init__(description or error)
        self.error = error
        self.description = description
        self.status = status


def base_url() -> str:
    return settings.PORTAL_BASE_URL.rstrip("/")


def issuer() -> str:
    return base_url()


def resource_url() -> str:
    """The MCP server's canonical address (RFC 8707), the tokens' audience."""
    return base_url() + "/mcp"


def resource_metadata_url() -> str:
    return base_url() + "/.well-known/oauth-protected-resource/mcp"


def same_resource(value: str) -> bool:
    """RFC 8707: the resource named, compared without case in the scheme and
    host and without a trailing slash."""
    if not isinstance(value, str) or not value:
        return False
    want = resource_url()
    got = value.strip()
    if got.endswith("/"):
        got = got[:-1]
    scheme_host, _, path = got.partition("://")
    want_scheme_host, _, want_path = want.partition("://")
    if scheme_host.lower() != want_scheme_host.lower():
        return False
    host, _, rest = path.partition("/")
    want_host, _, want_rest = want_path.partition("/")
    return host.lower() == want_host.lower() and rest == want_rest


def token_hash(value: str) -> str:
    return hashlib.sha256((value or "").encode()).hexdigest()


def pkce_ok(verifier: str, challenge: str) -> bool:
    if not isinstance(verifier, str) or not PKCE_VERIFIER.fullmatch(verifier):
        return False
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    made = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return secrets.compare_digest(made, challenge or "")


def enabled(request=None) -> bool:
    from core import features

    return features.enabled(FEATURE, request)


def refusal(user) -> str:
    """Why ``user`` may not connect Claude now ("" when they may)."""
    from accounts.auth import has_second_factor
    from core import policy

    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return "Sign in first."
    if not enabled():
        return "The board has not switched the Claude connector on."
    if not policy.can(user, "connector.use"):
        return "Only members of the board who hold a seat today can connect Claude."
    if not has_second_factor(user):
        return "Set up a passkey or an authenticator app first."
    try:
        _refuse_if_locked(user)
    except OAuthError as exc:
        return exc.description
    return ""


def may_connect(user) -> bool:
    return not refusal(user)


def scopes_from(value: str) -> tuple[str, ...] | None:
    """The scopes asked for, in our order; None if any is unknown. An empty
    request means the read scope."""
    asked = [s for s in (value or "").split() if s]
    if not asked:
        return (SCOPE_READ,)
    if any(s not in SCOPES for s in asked):
        return None
    return tuple(s for s in SCOPES if s in asked)


# --- Clients -----------------------------------------------------------------------------


def active_client(user):
    from accounts.models import ConnectorClient

    return (
        ConnectorClient.objects.for_user(user)
        .filter(user=user, revoked_at__isnull=True)
        .order_by("-created_at", "-id")
        .first()
    )


def _refuse_if_locked(user) -> None:
    """No new client ID or connection during the lock after an account
    recovery (D58), like every other sensitive change."""
    from accounts import recovery

    try:
        recovery.refuse_if_locked(user, "connect Claude")
    except recovery.RecoveryLocked as exc:
        raise OAuthError("access_denied", str(exc), 403) from exc


def make_client(user, *, request=None):
    """A new client ID for ``user`` (their page asked for a fresh check
    first). Any earlier client ID and its connections end."""
    from accounts.models import ConnectorClient, ConnectorGrant
    from audit.services import record_event
    from core import fresh_mfa, locks, policy

    policy.require(user, "connector.use")
    fresh_mfa.require(request)
    _refuse_if_locked(user)
    if not enabled(request):
        raise OAuthError("access_denied", "The Claude connector is switched off.", 403)
    now = timezone.now()
    with transaction.atomic():
        locks.lock(ConnectorClient, user.pk)  # a double click makes one client ID
        old = list(
            ConnectorClient.objects.for_user(user).filter(user=user, revoked_at__isnull=True)
        )
        for client in old:
            client.revoked_at = now
            client.save(update_fields=["revoked_at"])
            for grant in ConnectorGrant.objects.for_user(user).filter(
                client=client, ended_at__isnull=True
            ):
                _end(grant, ConnectorGrant.Ended.REVOKED, actor=user, request=request)
        client = ConnectorClient.objects.create(
            client_id="hoa-" + secrets.token_urlsafe(24), user=user
        )
        record_event(
            "connector.client_made",
            actor=user,
            request=request,
            target=client,
            metadata={"replaced": len(old)},
        )
    return client


def client_for_authorize(client_id: str):
    """The active client named in an authorization request, or None."""
    from accounts.models import ConnectorClient

    if not isinstance(client_id, str) or not CLIENT_ID.fullmatch(client_id):
        return None
    return (
        ConnectorClient.objects.unscoped("Claude connector: the client ID is the lookup key")
        .select_related("user")
        .filter(client_id=client_id, revoked_at__isnull=True)
        .first()
    )


# --- Authorization ------------------------------------------------------------------------


@dataclass(frozen=True)
class AuthorizeRequest:
    client: object
    redirect_uri: str
    state: str
    code_challenge: str
    scopes: tuple[str, ...]
    resource: str


def check_authorize(params, user) -> AuthorizeRequest:
    """Validate an authorization request (RFC 6749 4.1.1, PKCE, RFC 8707).

    Raises ``OAuthError`` with ``status`` 400 when the client or the redirect
    address can't be trusted (the page shows the error; nothing is sent
    anywhere), else with ``status`` 302 (the error goes back to Claude)."""
    client = client_for_authorize(params.get("client_id", ""))
    redirect_uri = params.get("redirect_uri", "")
    if client is None:
        raise OAuthError("invalid_client", "This client ID is not known or was replaced.", 400)
    if redirect_uri not in REDIRECT_URIS:
        raise OAuthError(
            "invalid_request", "Only Claude's own apps can connect (unknown return address).", 400
        )
    if client.user_id != user.pk:
        raise OAuthError(
            "invalid_client",
            "This client ID belongs to another person. Use the client ID from your own "
            "Claude connector page.",
            400,
        )
    if len(str(params.get("state", ""))) > MAX_STATE:
        # Never cut: Claude would not know its own value back.
        raise OAuthError("invalid_request", "The state value is too long.", 400)
    if params.get("response_type") != "code":
        raise OAuthError("unsupported_response_type", "Only response_type=code.", 302)
    if params.get("code_challenge_method") != "S256" or not PKCE_CHALLENGE.fullmatch(
        params.get("code_challenge", "")
    ):
        raise OAuthError("invalid_request", "PKCE with S256 is required.", 302)
    if not same_resource(params.get("resource", "")):
        raise OAuthError("invalid_target", "The resource must be this portal's /mcp.", 302)
    scopes = scopes_from(params.get("scope", ""))
    if scopes is None:
        raise OAuthError("invalid_scope", "Unknown scope.", 302)
    return AuthorizeRequest(
        client=client,
        redirect_uri=redirect_uri,
        state=str(params.get("state", "")),
        code_challenge=params["code_challenge"],
        scopes=scopes,
        resource=resource_url(),
    )


def issue_code(asked: AuthorizeRequest, user, *, request=None) -> str:
    """The person approved on the consent page (with a fresh check)."""
    from django.db import transaction

    from accounts.models import ConnectorClient, ConnectorCode
    from audit.services import record_event
    from core import fresh_mfa, locks, policy, request_cache

    policy.require(user, "connector.use")
    fresh_mfa.require(request)
    _refuse_if_locked(user)
    with transaction.atomic():
        # Takes turns with switching off (end_all), and reads the switch again: no code is
        # left over from before the board switched the connector off.
        locks.lock(ConnectorClient, ALL_CONNECTIONS)
        request_cache.forget("features")
        if refusal(user):
            raise OAuthError("access_denied", refusal(user), 403)
        code = secrets.token_urlsafe(32)
        ConnectorCode.objects.create(
            code_hash=token_hash(code),
            client=asked.client,
            user=user,
            redirect_uri=asked.redirect_uri,
            code_challenge=asked.code_challenge,
            scope=" ".join(asked.scopes),
            resource=asked.resource,
            expires_at=timezone.now() + timedelta(seconds=CODE_SECONDS),
            session_generation=user.session_generation,
        )
        record_event(
            "connector.approved",
            actor=user,
            request=request,
            target=asked.client,
            metadata={"scope": " ".join(asked.scopes)},
        )
    return code


# --- Tokens -------------------------------------------------------------------------------


def _token_response(grant, access: str, refresh: str) -> dict:
    return {
        "access_token": access,
        "token_type": "Bearer",  # nosec B105 - the OAuth token type name, not a secret
        "expires_in": max(int((grant.access_expires_at - timezone.now()).total_seconds()), 0),
        "refresh_token": refresh,
        "scope": grant.scope,
    }


def _refresh_token(family: str) -> str:
    """A refresh token: the connection's own unguessable part, kept through every
    replacement so an earlier token is known again, then a new secret."""
    return f"{family}.{secrets.token_urlsafe(32)}"


def _limit_token_requests(client_id: str, request) -> None:
    """A member's own client ID has its own allowance. Requests with any other ID share
    their address's: every Claude user arrives from the same few addresses, so a
    stranger's requests must not use up the members'."""
    from accounts.models import ConnectorClient
    from core import rate_limit
    from core.net import client_ip

    known = bool(CLIENT_ID.fullmatch(client_id)) and (
        ConnectorClient.objects.unscoped("Claude connector: is this a client ID of ours")
        .filter(client_id=client_id, revoked_at=None)
        .exists()
    )
    if known:
        key, limit = f"connector:token:{token_hash(client_id)[:32]}", TOKEN_REQUESTS_PER_HOUR
    else:
        address = token_hash(client_ip(request) or "-")[:32]
        key, limit = f"connector:token-ip:{address}", TOKEN_REQUESTS_PER_IP_HOUR
    if rate_limit.over(key, limit):
        raise OAuthError("slow_down", "Too many token requests; try again later.", 429)


def exchange_code(params, *, request=None) -> dict:
    """grant_type=authorization_code (RFC 6749 4.1.3 with PKCE)."""
    from accounts.models import ConnectorClient, ConnectorCode, ConnectorGrant
    from audit.services import record_event
    from core import locks, request_cache

    client_id = params.get("client_id", "")
    _limit_token_requests(client_id, request)
    code = params.get("code", "")

    def locked():
        # Switching off (end_all) and connecting take turns, and the switch is read again
        # here: no connection is made beside the one that ends them all.
        locks.lock(ConnectorClient, ALL_CONNECTIONS)
        request_cache.forget("features")
        row = (
            ConnectorCode.objects.unscoped("Claude connector: the code is the credential")
            .select_for_update()
            .select_related("client", "user")
            .filter(code_hash=token_hash(code))
            .first()
        )
        if (
            row is None
            or row.used_at is not None
            or row.expires_at <= timezone.now()
            or row.client.client_id != client_id
            or row.client.revoked_at is not None
            or row.redirect_uri != params.get("redirect_uri", "")
            or not pkce_ok(params.get("code_verifier", ""), row.code_challenge)
            or not same_resource(params.get("resource", "") or row.resource)
        ):
            if row is not None and row.used_at is None:
                row.used_at = timezone.now()  # one try only
                row.save(update_fields=["used_at"])
            record_event(
                "connector.refused",
                request=request,
                outcome="denied",
                metadata={"step": "code"},
            )
            return OAuthError("invalid_grant", "The code is not valid.")
        row.used_at = timezone.now()
        row.save(update_fields=["used_at"])
        user = row.user  # locked with the code, so a recovery or reset can't slip in between
        if refusal(user) or row.session_generation != user.session_generation:
            record_event(
                "connector.refused",
                request=request,
                outcome="denied",
                metadata={"step": "code"},
            )
            return OAuthError("invalid_grant", "This person may not connect Claude now.")
        family = secrets.token_urlsafe(16)
        access, refresh = secrets.token_urlsafe(32), _refresh_token(family)
        now = timezone.now()
        grant = ConnectorGrant.objects.create(
            client=row.client,
            user=user,
            scope=row.scope,
            resource=row.resource,
            created_at=now,
            expires_at=now + timedelta(days=CONNECTION_DAYS),
            last_used_at=now,
            access_hash=token_hash(access),
            access_expires_at=now + timedelta(seconds=ACCESS_SECONDS),
            refresh_hash=token_hash(refresh),
            family_hash=token_hash(family),
            session_generation=row.session_generation,
        )
        record_event(
            "connector.connected",
            actor=user,
            request=request,
            target=grant,
            metadata={"scope": grant.scope},
        )
        _tell_board_connected(user, grant)
        return _token_response(grant, access, refresh)

    with transaction.atomic():
        outcome = locked()
    if isinstance(outcome, OAuthError):
        raise outcome  # after the commit, so the spent code and the audit stay
    return outcome


def refresh_tokens(params, *, request=None) -> dict:
    """grant_type=refresh_token: a new access token and a new refresh token;
    the old refresh token is dead from now on (OAuth 2.1 rotation). Any earlier
    one of the connection used again ends it, however many came after it."""
    from accounts.models import ConnectorGrant
    from audit.services import record_event

    client_id = params.get("client_id", "")
    _limit_token_requests(client_id, request)
    token = params.get("refresh_token", "")
    presented = token_hash(token)
    family = token_hash(token.partition(".")[0])

    def locked():
        grant = (
            ConnectorGrant.objects.unscoped("Claude connector: the refresh token is the credential")
            .select_for_update()
            .select_related("client", "user")
            .filter(refresh_hash=presented)
            .first()
        )
        if grant is None:
            # Not the connection's current token, but one of its own: an earlier
            # one, or one that another request replaced while this one waited.
            reused = (
                ConnectorGrant.objects.unscoped("Claude connector: a reused refresh token")
                .select_for_update()
                .filter(family_hash=family, ended_at__isnull=True)
                .first()
            )
            if reused is not None:
                _end(reused, ConnectorGrant.Ended.REFRESH_REUSED, request=request)
                return OAuthError("invalid_grant", "This refresh token was already used.")
        if grant is None or grant.client.client_id != client_id:
            record_event(
                "connector.refused", request=request, outcome="denied", metadata={"step": "refresh"}
            )
            return OAuthError("invalid_grant", "The refresh token is not valid.")
        if params.get("resource") and not same_resource(params.get("resource")):
            return OAuthError("invalid_target", "The resource must be this portal's /mcp.")
        asked = scopes_from(params.get("scope", "") or grant.scope)
        if asked is None or not set(asked) <= set(grant.scope.split()):
            return OAuthError("invalid_scope", "A refresh can't add scopes.")
        problem = _still_good(grant)
        if problem:
            _end(grant, problem, request=request)
            return OAuthError("invalid_grant", ended_words(grant))
        access = secrets.token_urlsafe(32)
        refresh = _refresh_token(token.partition(".")[0])
        now = timezone.now()
        grant.refresh_hash = token_hash(refresh)
        grant.access_hash = token_hash(access)
        grant.access_expires_at = min(now + timedelta(seconds=ACCESS_SECONDS), grant.expires_at)
        grant.save(
            update_fields=[
                "refresh_hash",
                "access_hash",
                "access_expires_at",
            ]
        )
        return _token_response(grant, access, refresh)

    with transaction.atomic():
        outcome = locked()
    if isinstance(outcome, OAuthError):
        raise outcome  # after the commit, so an ended connection stays ended
    return outcome


def _still_good(grant) -> str:
    """ "" while the connection may go on, else the reason it ends."""
    from accounts.models import ConnectorGrant

    now = timezone.now()
    if grant.ended_at is not None:
        return grant.ended_reason or ConnectorGrant.Ended.REVOKED
    if grant.client.revoked_at is not None:
        return ConnectorGrant.Ended.REVOKED
    if grant.expires_at <= now or grant.last_used_at <= now - timedelta(days=IDLE_DAYS):
        return ConnectorGrant.Ended.EXPIRED
    if not enabled():
        return ConnectorGrant.Ended.FEATURE_OFF
    if grant.session_generation != grant.user.session_generation:
        # A password change, an account recovery or an MFA reset signs the
        # login out everywhere; its Claude connections end with its sessions.
        return ConnectorGrant.Ended.SIGNED_OUT
    if refusal(grant.user):
        return ConnectorGrant.Ended.NOT_ALLOWED
    return ""


def authenticate(header: str, *, request=None):
    """The connection behind an ``Authorization: Bearer`` header, or None.
    A connection that may no longer go on is ended here."""
    from accounts.models import ConnectorGrant

    if not isinstance(header, str) or not header.startswith("Bearer "):
        return None
    token = header[len("Bearer ") :].strip()
    if not token or len(token) > 200:
        return None
    grant = (
        ConnectorGrant.objects.unscoped("Claude connector: the access token is the credential")
        .select_related("client", "user")
        .filter(access_hash=token_hash(token), ended_at__isnull=True)
        .first()
    )
    if grant is None or grant.access_expires_at <= timezone.now():
        return None
    if not same_resource(grant.resource):
        return None
    return grant if not _still_good(grant) else _read_again(grant, request)


def _read_again(stale, request):
    """The connection as it is now, under its lock: a renewal saved since it was read
    keeps it. None once it has ended, or when it ends here."""
    from accounts.models import ConnectorGrant

    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.unscoped("Claude connector: ending this one connection")
            .select_for_update(of=("self",))
            .select_related("client", "user")
            .filter(pk=stale.pk, access_hash=stale.access_hash, ended_at__isnull=True)
            .first()
        )
        problem = _still_good(grant) if grant else ""
        if problem:
            _end(grant, problem, request=request)
            return None
    return grant


def over_call_limit(grant) -> bool:
    from core import rate_limit

    return rate_limit.over(
        f"connector:calls10:{grant.pk}", CALLS_PER_10_MINUTES, window=600
    ) or rate_limit.over(f"connector:callsday:{grant.pk}", CALLS_PER_DAY, window=86400)


def note_call(grant, *, question: bool) -> None:
    """Count a call; only a question (a tool call) keeps the connection from
    ending after :data:`IDLE_DAYS` (a ping or a tool list does not)."""
    from django.db.models import F

    from accounts.models import ConnectorGrant

    fields = {"calls": F("calls") + 1}
    if question:
        fields["last_used_at"] = timezone.now()
    ConnectorGrant.objects.unscoped("Claude connector: counting a call").filter(pk=grant.pk).update(
        **fields
    )


# --- Ending connections -------------------------------------------------------------------


def _end(grant, reason: str, *, actor=None, request=None) -> None:
    from accounts.models import ConnectorGrant
    from audit.services import record_event

    if grant.ended_at is not None:
        return
    now = timezone.now()
    # A conditional update, so two requests ending one connection at once
    # record it once.
    ended = (
        ConnectorGrant.objects.unscoped("Claude connector: ending this one connection")
        .filter(pk=grant.pk, ended_at__isnull=True)
        .update(ended_at=now, ended_reason=str(reason))
    )
    grant.ended_at, grant.ended_reason = now, str(reason)
    if not ended:
        return
    record_event(
        "connector.disconnected",
        actor=actor,
        request=request,
        target=grant,
        metadata={"reason": str(reason)},
    )


def disconnect(grant_id: int, *, actor, request=None) -> None:
    """The person ends one of their own connections."""
    from accounts.models import ConnectorGrant

    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.for_user(actor)
            .select_for_update()
            .filter(pk=grant_id, user=actor)
            .first()
        )
        if grant is None:
            from django.http import Http404

            raise Http404
        _end(grant, ConnectorGrant.Ended.REVOKED, actor=actor, request=request)


def end_by_sysadmin(grant_id: int, *, actor, request=None) -> bool:
    """A sysadmin ends someone's connection (System administration, Claude
    connections); the member is emailed."""
    from accounts.models import ConnectorGrant
    from core import policy

    policy.require(actor, "system.connector_review")
    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.unscoped("Claude connector: a sysadmin ends one connection")
            .select_for_update()
            .select_related("user")
            .filter(pk=grant_id)
            .first()
        )
        if grant is None:
            from django.http import Http404

            raise Http404
        if grant.ended_at is not None:
            return False  # ended while the page was open (#422)
        problem = _still_good(grant)
        if problem:
            # It had already stopped (quiet, signed out, off the board): ended
            # for that reason, and nobody is told an administrator did it.
            _end(grant, problem, request=request)
            return False
        _end(grant, ConnectorGrant.Ended.REVOKED_BY_OTHER, actor=actor, request=request)
        member = grant.user

        def tell():
            from django.core.mail import send_mail

            if member.email:
                send_mail(
                    "Your Claude connection to the portal was ended",
                    "A system administrator ended your Claude connection to the portal. "
                    "Nothing else changed. You can connect again from your Claude connector "
                    f"page: {base_url()}/account/claude/",
                    None,
                    [member.email],
                    fail_silently=True,
                )

        transaction.on_commit(tell)
    return True


def all_connections() -> list:
    """Every open connection, for the sysadmin's page (names, dates and counts
    only)."""
    from accounts.models import ConnectorGrant

    now = timezone.now()
    rows = (
        ConnectorGrant.objects.unscoped("Claude connector: the sysadmin's list of connections")
        .select_related("user", "client")
        .filter(ended_at__isnull=True, expires_at__gt=now)
        .order_by("-last_used_at")
    )
    # A connection that could no longer answer (quiet, signed out, off the board)
    # is ended here for that reason, as its next call would; the rest are listed.
    live = []
    for grant in rows:
        problem = _still_good(grant)
        if problem:
            with transaction.atomic():
                _end(grant, problem)
        else:
            live.append(grant)
    return live


def end_all(reason: str, *, actor=None, request=None) -> int:
    """Every open connection ends (the board switched the connector off)."""
    from accounts.models import ConnectorClient, ConnectorCode, ConnectorGrant
    from core import locks

    with transaction.atomic():
        locks.lock(ConnectorClient, ALL_CONNECTIONS)
        ConnectorCode.objects.unscoped("Claude connector: every unused code ends too").filter(
            used_at__isnull=True
        ).update(used_at=timezone.now())
        grants = list(
            ConnectorGrant.objects.unscoped("Claude connector: switched off, every connection ends")
            .select_for_update()
            .filter(ended_at__isnull=True)
        )
        for grant in grants:
            _end(grant, reason, actor=actor, request=request)
    return len(grants)


def revoke_token(params, *, request=None) -> None:
    """RFC 7009: a token the client no longer needs. Unknown tokens are not
    an error (the answer is the same either way)."""
    from accounts.models import ConnectorGrant

    value = token_hash(params.get("token", ""))
    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.unscoped("Claude connector: the token is the credential")
            .select_for_update()
            .select_related("client")
            .filter(ended_at__isnull=True)
            .filter(access_hash=value)
            .first()
        ) or (
            ConnectorGrant.objects.unscoped("Claude connector: the token is the credential")
            .select_for_update()
            .select_related("client")
            .filter(ended_at__isnull=True, refresh_hash=value)
            .first()
        )
        if grant is not None and grant.client.client_id == params.get("client_id", ""):
            _end(grant, ConnectorGrant.Ended.REVOKED, request=request)


def end_for_user(user, reason: str, *, stale_only: bool = False, request=None) -> int:
    """End ``user``'s open connections (a password change, or, with
    ``stale_only``, those from before the login's session generation moved)."""
    from accounts.models import ConnectorGrant

    if user is None or not getattr(user, "pk", None):
        return 0
    with transaction.atomic():
        grants = ConnectorGrant.objects.unscoped(
            "Claude connector: the login signed out everywhere"
        ).filter(user_id=user.pk, ended_at__isnull=True)
        if stale_only:
            grants = grants.exclude(session_generation=user.session_generation)
        else:
            from accounts.models import ConnectorCode

            ConnectorCode.objects.unscoped("Claude connector: the login's own unused codes").filter(
                user_id=user.pk, used_at__isnull=True
            ).update(used_at=timezone.now())
        ended = 0
        now = timezone.now()
        for grant in grants:
            over = grant.expires_at <= now or grant.last_used_at <= now - timedelta(days=IDLE_DAYS)
            # One that had run out already keeps that as its reason (#422).
            _end(grant, ConnectorGrant.Ended.EXPIRED if over else reason, request=request)
            ended += 1
    return ended


def connections_of(user) -> list:
    from accounts.models import ConnectorGrant

    return list(
        ConnectorGrant.objects.for_user(user)
        .filter(
            user=user,
            ended_at__isnull=True,
            expires_at__gt=timezone.now(),
            last_used_at__gt=timezone.now() - timedelta(days=IDLE_DAYS),
            session_generation=user.session_generation,
        )
        .order_by("-created_at")
    )


def _tell_board_connected(user, grant) -> None:
    """Every board member is told by email when someone connects Claude."""
    from django.db import transaction as tx

    from core.people import display_name

    name = display_name(user)
    url = base_url() + "/account/claude/"
    features_url = base_url() + reverse("feature_settings")

    def go():
        from comms.notify import mail_board
        from community.services import board_emails

        mail_board(
            board_emails(),
            subject=f"{name} connected Claude to the portal",
            body=(
                f"{name} connected Claude to the portal (read only). Claude can read what "
                f"their board account can see, and nothing is changed. The connection lasts "
                f"{CONNECTION_DAYS} days unless they renew it.\n\nAny board member can switch the "
                f"Claude connector off from the Features page, which ends every connection at "
                f"once: "
                f"{features_url}\n\nYour own Claude connector page: {url}"
            ),
            urgent=True,
            area="Keys, server and data",
        )

    tx.on_commit(go)


def metadata_resource() -> dict:
    """RFC 9728 protected resource metadata for ``/mcp``."""
    return {
        "resource": resource_url(),
        "authorization_servers": [issuer()],
        "scopes_supported": list(SCOPES),
        "bearer_methods_supported": ["header"],
        "resource_name": "HOA portal (board)",
    }


def metadata_server() -> dict:
    """RFC 8414 authorization server metadata. No registration endpoint
    (pre-registered clients only)."""
    base = base_url()
    return {
        "issuer": issuer(),
        "authorization_endpoint": base + "/oauth/authorize",
        "token_endpoint": base + "/oauth/token",
        "revocation_endpoint": base + "/oauth/revoke",
        "response_types_supported": ["code"],
        "response_modes_supported": ["query"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": list(SCOPES),
        "authorization_response_iss_parameter_supported": True,
        "client_id_metadata_document_supported": False,
    }

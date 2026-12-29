"""Pages and endpoints of the Claude connector (D-CONNECTOR).

* ``connector_page`` (/account/claude/): the signed-in board member's own
  page: their client ID (made with a fresh check), how to add the connector
  in Claude, and their connections with Renew and Disconnect.
* ``oauth_authorize``: the consent page Claude sends the person to (signed
  in, fresh passkey or authenticator check, the person approves).
* ``oauth_token``, ``oauth_revoke``, ``mcp_endpoint`` and the two metadata
  documents: called by Claude's servers, no session; the token is the
  credential. Each answers 404 while the board has the connector off
  (``core.features``).
"""

from __future__ import annotations

import json
from urllib.parse import urlencode

from csp.decorators import csp_update
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt

from accounts import connector, connector_mcp, connector_renew


def _json(data, status: int = 200, headers: dict | None = None) -> JsonResponse:
    response = JsonResponse(data, status=status)
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    for key, value in (headers or {}).items():
        response[key] = value
    return response


# --- The person's own page ----------------------------------------------------------------


@login_required
@never_cache
def connector_admin(request):
    """System administration, Claude connections (D-CONNECTOR): who has
    Claude connected and how much it is used; a sysadmin may end one."""
    from core import policy
    from core.people import display_name

    policy.require(request.user, "system.connector_review")
    if request.method == "POST":
        try:
            grant_id = int(request.POST.get("grant", ""))
        except ValueError:
            grant_id = 0
        if connector.end_by_sysadmin(grant_id, actor=request.user, request=request):
            messages.success(request, "Connection ended. The board member was emailed.")
        else:
            messages.info(request, "That connection had already stopped; nobody was emailed.")
        return redirect("connector_admin")
    rows = [
        {
            "pk": g.pk,
            "who": display_name(g.user),
            "since": g.created_at,
            "last_used": g.last_used_at if g.last_used_at > g.created_at else None,
            "calls": g.calls,
            "ends": g.expires_at,
        }
        for g in connector.all_connections()
    ]
    return render(
        request,
        "accounts/connector_admin.html",
        {"rows": rows, "enabled": connector.enabled(request)},
    )


@login_required
@never_cache
def connector_page(request):
    from core import fresh_mfa, policy

    user = request.user
    if not policy.can(user, "connector.use"):
        raise PermissionDenied("connector.use")
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "client":
            if not fresh_mfa.is_fresh(request):
                return fresh_mfa.ask(request)
            try:
                connector.make_client(user, request=request)
            except connector.OAuthError as exc:
                messages.error(request, exc.description)
                return redirect("connector_page")
            messages.success(request, "Your client ID is ready. Any earlier one no longer works.")
            return redirect("connector_page")
        if action == "renew":
            if not fresh_mfa.is_fresh(request):
                return fresh_mfa.ask(request)
            try:
                grant_id = int(request.POST.get("grant", ""))
            except ValueError:
                grant_id = 0
            try:
                renewed = connector_renew.renew(grant_id, actor=user, request=request)
            except connector.OAuthError as exc:
                messages.error(request, exc.description)
                return redirect("connector_page")
            if renewed:
                messages.success(
                    request,
                    f"Renewed for {connector.CONNECTION_DAYS} days. It ends sooner after "
                    f"{connector.IDLE_DAYS} days without a question.",
                )
            else:
                messages.info(
                    request,
                    request,
                    "That connection already ended. To connect again, use the steps below.",
                )
            return redirect("connector_page")
        if action == "disconnect":
            try:
                grant_id = int(request.POST.get("grant", ""))
            except ValueError:
                grant_id = 0
            connector.disconnect(grant_id, actor=user, request=request)
            messages.success(request, "Disconnected. Claude can no longer read the portal there.")
            return redirect("connector_page")
        return redirect("connector_page")
    client = connector.active_client(user)
    return render(
        request,
        "accounts/connector.html",
        {
            "client": client,
            "server_url": connector.resource_url(),
            "connections": connector.connections_of(user),
            "connection_days": connector.CONNECTION_DAYS,
            "idle_days": connector.IDLE_DAYS,
            "renew_days": connector_renew.RENEW_DAYS,
            "refusal": connector.refusal(user),
        },
    )


# --- Consent ------------------------------------------------------------------------------


def _back_to_client(asked_redirect: str, params: dict) -> HttpResponse:
    params = {k: v for k, v in params.items() if v != ""}
    params["iss"] = connector.issuer()
    response = HttpResponse(status=302)
    response["Location"] = f"{asked_redirect}?{urlencode(params)}"
    return response


@csp_update({"form-action": list(connector.REDIRECT_ORIGINS)})
@login_required
@never_cache
def oauth_authorize(request):
    from core import fresh_mfa, policy, rate_limit

    source = request.POST if request.method == "POST" else request.GET
    params = {k: source.get(k, "") for k in AUTHORIZE_FIELDS}
    try:
        asked = connector.check_authorize(params, request.user)
    except connector.OAuthError as exc:
        if exc.status == 302:
            return _back_to_client(
                params["redirect_uri"],
                {
                    "error": exc.error,
                    "error_description": exc.description,
                    "state": params["state"],
                },
            )
        return render(
            request,
            "accounts/connector_authorize.html",
            {
                "problem": exc.description,
                "may_open_page": policy.can(request.user, "connector.use"),
            },
            status=400,
        )
    problem = connector.refusal(request.user)
    if problem:
        return render(
            request,
            "accounts/connector_authorize.html",
            {"problem": problem, "may_open_page": policy.can(request.user, "connector.use")},
            status=403,
        )
    if not fresh_mfa.is_fresh(request):
        if request.method == "POST":
            # The check ran out before Allow: back to the page's own address, which asks
            # again and keeps what Claude sent (#422).
            return redirect(f"{reverse('oauth_authorize')}?{urlencode(params)}")
        return fresh_mfa.ask(request)
    if request.method == "POST":
        if rate_limit.over(f"connector:consent:{request.user.pk}", connector.CONSENTS_PER_HOUR):
            return render(
                request,
                "accounts/connector_authorize.html",
                {
                    "problem": "Too many tries; wait an hour and connect again.",
                    "may_open_page": True,
                },
                status=429,
            )
        if request.POST.get("decision") != "allow":
            return _back_to_client(
                asked.redirect_uri,
                {
                    "error": "access_denied",
                    "error_description": "The person said no.",
                    "state": asked.state,
                },
            )
        try:
            code = connector.issue_code(asked, request.user, request=request)
        except connector.OAuthError as exc:  # switched off, or the seat ended, meanwhile
            return _back_to_client(
                asked.redirect_uri,
                {
                    "error": exc.error,
                    "error_description": exc.description,
                    "state": asked.state,
                },
            )
        return _back_to_client(asked.redirect_uri, {"code": code, "state": asked.state})
    return render(
        request,
        "accounts/connector_authorize.html",
        {
            "params": params,
            "scope_words": [connector.SCOPE_WORDS[s] for s in asked.scopes],
            "redirect_host": asked.redirect_uri.split("/")[2],
            "connection_days": connector.CONNECTION_DAYS,
        },
    )


AUTHORIZE_FIELDS = (
    "response_type",
    "client_id",
    "redirect_uri",
    "state",
    "scope",
    "code_challenge",
    "code_challenge_method",
    "resource",
)


# --- Called by Claude's servers -----------------------------------------------------------


@csrf_exempt
@never_cache
def oauth_token(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    params = request.POST
    try:
        grant_type = params.get("grant_type", "")
        if grant_type == "authorization_code":
            data = connector.exchange_code(params, request=request)
        elif grant_type == "refresh_token":
            data = connector.refresh_tokens(params, request=request)
        else:
            raise connector.OAuthError("unsupported_grant_type", "Not supported.")
    except connector.OAuthError as exc:
        body = {"error": exc.error}
        if exc.description:
            body["error_description"] = exc.description
        return _json(body, status=exc.status)
    return _json(data)


@csrf_exempt
@never_cache
def oauth_revoke(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    connector.revoke_token(request.POST, request=request)
    return _json({})


def oauth_server_metadata(request):
    return _json(connector.metadata_server())


def oauth_resource_metadata(request):
    return _json(connector.metadata_resource())


def _unauthorized(error: str = "", words: str = "") -> HttpResponse:
    challenge = (
        f'Bearer resource_metadata="{connector.resource_metadata_url()}", '
        f'scope="{connector.SCOPE_READ}"'
    )
    if error:
        challenge += f', error="{error}"'
    body = {"error": error or "unauthorized"}
    if words:
        challenge += f', error_description="{words}"'
        body["error_description"] = words
    return _json(body, status=401, headers={"WWW-Authenticate": challenge})


def _origin_ok(request) -> bool:
    """DNS-rebinding guard (MCP transport): a browser's Origin must be ours."""
    origin = request.headers.get("Origin")
    return not origin or origin.rstrip("/") == connector.base_url()


@csrf_exempt
@never_cache
def mcp_endpoint(request):
    from audit.services import record_event

    if not _origin_ok(request):
        return _json({"error": "forbidden"}, status=403)
    header = request.headers.get("Authorization", "")
    grant = connector.authenticate(header, request=request)
    if grant is None:
        if not header:
            return _unauthorized()
        return _unauthorized("invalid_token", connector_renew.ended_words(header))
    if request.method != "POST":
        response = HttpResponseNotAllowed(["POST"])
        response["Cache-Control"] = "no-store"
        return response
    if connector.over_call_limit(grant):
        return _json(
            connector_mcp._error(None, connector_mcp.INVALID_REQUEST, "Too many calls; slow down."),
            status=429,
            headers={"Retry-After": "600"},
        )
    status, body, facts = connector_mcp.handle(
        request.body, grant=grant, header_version=request.headers.get("MCP-Protocol-Version", "")
    )
    connector.note_call(grant, question=bool(facts.get("tool")))
    if facts.get("tool"):
        record_event(
            "connector.call",
            actor=grant.user,
            request=request,
            target=grant,
            outcome="success" if facts.get("ok") else "failure",
            metadata={
                "tool": facts["tool"],
                "count": int(facts.get("count", 0)),
                "ms": int(facts.get("ms", 0)),
            },
        )
    if body is None:
        return HttpResponse(status=status)
    response = HttpResponse(
        json.dumps(body), status=status, content_type="application/json; charset=utf-8"
    )
    response["Cache-Control"] = "no-store"
    return response

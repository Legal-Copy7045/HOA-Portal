"""Renewing a Claude connection before it ends (D-CONNECTOR, owner 2026-12-29).

A connection lasts ``connector.CONNECTION_DAYS``. In its last :data:`RENEW_DAYS` days its
member gets one email and an entry in My items, only while the connection still works and
is in use. They renew it on their Claude connector page with a fresh passkey or
authenticator check, as when they first allowed it; nothing changes in Claude. A renewal
moves the end date only: every other reason a connection ends stays.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from accounts import connector

RENEW_DAYS = 5
logger = logging.getLogger(__name__)


def renew(grant_id: int, *, actor, request=None) -> bool:
    """The person renews one of their own connections: it ends CONNECTION_DAYS from now.
    False when it had already stopped (it is never brought back)."""
    from django.http import Http404

    from accounts.models import ConnectorGrant
    from audit.services import record_event
    from core import fresh_mfa, policy

    policy.require(actor, "connector.use")
    fresh_mfa.require(request)
    connector._refuse_if_locked(actor)
    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.for_user(actor)
            .select_for_update(of=("self",))
            .select_related("client", "user")
            .filter(pk=grant_id, user=actor)
            .first()
        )
        if grant is None:
            raise Http404
        problem = connector._still_good(grant)
        if problem:
            connector._end(grant, problem, request=request)
            return False
        grant.expires_at = timezone.now() + timedelta(days=connector.CONNECTION_DAYS)
        grant.reminded_at = None  # the next end date gets its own reminder
        grant.save(update_fields=["expires_at", "reminded_at"])
        record_event("connector.renewed", actor=actor, request=request, target=grant)
    return True


def ending_soon(user) -> list:
    """The person's working connections in their last days, soonest first (My items)."""
    from core import policy

    if not connector.enabled() or not policy.can(user, "connector.use"):
        return []
    until = timezone.now() + timedelta(days=RENEW_DAYS)
    working = connector.connections_of(user)
    found = [
        g
        for g in working
        if g.expires_at <= until and not any(_replaces(other, g) for other in working)
    ]
    if not found or not connector.may_connect(user):
        return []
    return sorted(found, key=lambda g: g.expires_at)


def _replaces(newer, grant) -> bool:
    """The person connected the same client ID again since, so this one may simply end."""
    return newer.client_id == grant.client_id and newer.created_at > grant.created_at


def _due(now) -> list[int]:
    from accounts.models import ConnectorGrant

    return list(
        ConnectorGrant.objects.unscoped("Claude connector: connections about to end")
        .filter(
            ended_at__isnull=True,
            reminded_at__isnull=True,
            expires_at__gt=now,
            expires_at__lte=now + timedelta(days=RENEW_DAYS),
        )
        .order_by("expires_at", "pk")
        .values_list("pk", flat=True)
    )


def send_reminders(now=None) -> int:
    """One email for each connection about to end that still works; how many went. One
    whose email failed is tried again the next day."""
    now = now or timezone.now()
    if not connector.enabled():
        return 0
    sent, failed = 0, None
    for pk in _due(now):
        try:
            sent += _remind(pk, now)
        except Exception as exc:  # one refused address never stops the others
            logger.error("connector.reminder_failed", extra={"error": type(exc).__name__})
            failed = exc
    if failed is not None:
        raise failed  # the job is reported as failed
    return sent


def _remind(pk: int, now) -> bool:
    """Reads the connection again under its lock, so nobody is reminded of one that was
    renewed, replaced or ended meanwhile (D-STILL-NEEDED)."""
    from django.core.mail import send_mail

    from accounts.models import ConnectorGrant

    with transaction.atomic():
        grant = (
            ConnectorGrant.objects.unscoped("Claude connector: reminding its own member")
            .select_for_update(of=("self",))
            .select_related("client", "user")
            .filter(pk=pk, reminded_at__isnull=True)
            .first()
        )
        if (
            grant is None
            or grant.expires_at > now + timedelta(days=RENEW_DAYS)
            or connector._still_good(grant)
            or any(_replaces(other, grant) for other in connector.connections_of(grant.user))
            or not grant.user.email
        ):
            return False
        ends = timezone.localtime(grant.expires_at)
        send_mail(
            "Your Claude connection to the portal ends soon",
            f"Your Claude connection to the portal ends on {ends:%B} {ends.day} at "
            f"{ends:%-I:%M %p}. To keep it for another {connector.CONNECTION_DAYS} days, open "
            "your Claude connector page and choose Renew, then confirm it's you with your "
            "passkey or authenticator app. Nothing changes in Claude. A connection also ends after "
            f"{connector.IDLE_DAYS} days without a question.\n\n"
            f"{connector.base_url()}{reverse('connector_page')}\n\n"
            "If you let it end, you can connect again from Claude's own settings at any time. "
            "If you no longer use it, you need not do anything.",
            None,
            [grant.user.email],
        )
        grant.reminded_at = now
        grant.save(update_fields=["reminded_at"])
    return True


def ended_words(header: str) -> str:
    """What to tell Claude, and so the person, when the connection behind this access token
    has ended ("" for an unknown token, or one that only needs refreshing)."""
    from accounts.models import ConnectorGrant

    token = header[len("Bearer ") :].strip() if header.startswith("Bearer ") else ""
    if not token or len(token) > 200:
        return ""
    grant = (
        ConnectorGrant.objects.unscoped("Claude connector: the access token is the credential")
        .select_related("client", "user")
        .filter(access_hash=connector.token_hash(token))
        .first()
    )
    if grant is None or not connector._still_good(grant):
        return ""
    return connector.ended_words(grant)

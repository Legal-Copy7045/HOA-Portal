"""The Claude connector (D-CONNECTOR, owner 2026-12-21): board members use
Claude with the portal through a small MCP endpoint (``/mcp``), signing in
through the portal's own OAuth 2.1 pages (``accounts/connector.py``).

* ``ConnectorClient``: one client ID per board member, made on their own
  Claude connector page. A public client (no secret, PKCE only), pinned to
  Claude's callback addresses and bound to the login that made it: nobody
  else can sign in through it.
* ``ConnectorCode``: a one-time authorization code (60 seconds), stored as a
  hash with the PKCE challenge it must match.
* ``ConnectorGrant``: one connection. Only hashes of its tokens are kept;
  the access token lasts 15 minutes, the refresh token is rotated on every
  use (an old one used again revokes the connection), and the connection ends
  after 30 days (its member can renew it) or 7 days without a question.

Nothing here holds what Claude asked or what the tools answered; the audit
records the tool's name and a count only (``connector.call``).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.scoping import ScopedModel, ScopedQuerySet


class ConnectorClient(ScopedModel):
    client_id = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="connector_clients"
    )
    created_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Claude connector client #{self.pk}"


class ConnectorCode(ScopedModel):
    code_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(ConnectorClient, on_delete=models.CASCADE, related_name="codes")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    redirect_uri = models.CharField(max_length=200)
    code_challenge = models.CharField(max_length=128)
    scope = models.CharField(max_length=100)
    resource = models.CharField(max_length=200)
    expires_at = models.DateTimeField()
    # The login's session generation when the person allowed it (see ConnectorGrant).
    session_generation = models.PositiveIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"

    class Meta:
        ordering = ["-expires_at", "-id"]

    def __str__(self) -> str:
        return f"Claude connector code #{self.pk}"


class ConnectorGrant(ScopedModel):
    class Ended(models.TextChoices):
        REVOKED = "revoked", "Disconnected by the person"
        REVOKED_BY_OTHER = "revoked_by_other", "Disconnected by a sysadmin"
        FEATURE_OFF = "feature_off", "The board switched the connector off"
        REFRESH_REUSED = "refresh_reused", "An old refresh token was used again"
        NOT_ALLOWED = "not_allowed", "No longer allowed to connect"
        EXPIRED = "expired", "Ran out of time"
        SIGNED_OUT = "signed_out", "Signed out everywhere (password change, recovery or reset)"

    client = models.ForeignKey(ConnectorClient, on_delete=models.PROTECT, related_name="grants")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="connector_grants"
    )
    scope = models.CharField(max_length=100)
    resource = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(default=timezone.now)
    access_hash = models.CharField(max_length=64, unique=True)
    access_expires_at = models.DateTimeField()
    refresh_hash = models.CharField(max_length=64, unique=True)
    # The part every refresh token of this connection starts with: one that
    # carries it but isn't the current one was used before, so the connection ends.
    family_hash = models.CharField(max_length=64, unique=True)
    # The login's session generation when it connected: signing out everywhere
    # (a password change, recovery or MFA reset bumps it) ends the connection.
    session_generation = models.PositiveIntegerField(default=0)
    calls = models.PositiveIntegerField(default=0)
    # When its member was emailed that it ends soon (once for each end date).
    reminded_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_reason = models.CharField(max_length=20, choices=Ended.choices, blank=True)

    objects = ScopedQuerySet.as_manager()
    scope_person_path = "user__person"

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Claude connection #{self.pk}"

    @property
    def active(self) -> bool:
        now = timezone.now()
        return self.ended_at is None and self.expires_at > now

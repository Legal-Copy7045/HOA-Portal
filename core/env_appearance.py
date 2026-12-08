"""Which color scheme this site shows, and its tab tint (D182).

Each site has its own default scheme, the one people see until they pick
their own on My profile: production Oak Green, the development site and the
test box Creek Blue, so they look different at a glance. A sysadmin of that
site can change it (System status, Site color scheme). The development site
and the test box also tint the browser tab (its toolbar color and a dot on
the tab icon), amber and red; the live portal has no tint. The test box keeps
its red banner (D132) exactly as it was.

Stored per environment on this server (``core.EnvironmentAppearance``), read
only where the row's fingerprint matches this running server, so a database
copied from production or restored from a backup never carries production's
choice into the test box: the copy's row belongs to another server and is
ignored (and the masker drops the table). Not a credential, no personal data.
Changing it is not an elevated action: it never loosens or tightens security.
"""

from __future__ import annotations

import hashlib
import time

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import palettes, policy

PERMISSION = "site_scheme.manage"
PRODUCTION, DEVELOPMENT, TEST = "production", "development", "test"
NAMES = {PRODUCTION: "live portal", DEVELOPMENT: "development site", TEST: "test box"}


class SiteSchemeError(ValueError):
    pass


def key() -> str:
    """Which environment this server is: test, development or production."""
    from comms import testmail
    from core import environment

    # The same two flags as environment.summary(), read directly: summary()
    # also reads the test phone (comms.TestPhone), a query this runs on every
    # page (0.86.0 integration, the query budget).
    if environment.is_test():
        return TEST
    return DEVELOPMENT if testmail.active() else PRODUCTION


def fingerprint(env_key: str | None = None) -> str:
    """Names this server and environment without revealing the secret."""
    raw = f"environment-appearance|{settings.SECRET_KEY}|{env_key or key()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# Read at most every 30 seconds per process (and at once after a save here), so
# the choice costs no query on a page; another process shows a change within 30 s.
_TTL = 30.0
_cache: dict[str, tuple[float, str]] = {}


def clear_cache() -> None:
    _cache.clear()


def _stored() -> str:
    """The scheme saved for this server, "" for none."""
    fp = fingerprint()
    now = time.monotonic()
    hit = _cache.get(fp)
    if hit and hit[0] > now:
        return hit[1]
    from core.models import EnvironmentAppearance

    row = EnvironmentAppearance.objects.filter(instance=fp).first()
    scheme = row.scheme if row else ""
    _cache[fp] = (now + _TTL, scheme)
    return scheme


def environment_default() -> str:
    return palettes.SITE_DEFAULTS[key()]


def site_default() -> str:
    """The scheme people see until they pick their own."""
    stored = _stored()
    return stored if stored in palettes.BY_KEY else environment_default()


def tint() -> str:
    """The tab tint of a test or development site, else "" (the live portal)."""
    return palettes.TAB_TINTS.get(key(), "")


def settings_view() -> dict:
    env = key()
    return {
        "environment": env,
        "name": NAMES[env],
        "current": site_default(),
        "default": environment_default(),
        "is_default": not _stored() or _stored() == environment_default(),
    }


def save(*, scheme: str, actor, request=None) -> bool:
    """Save this server's default scheme; True when it changed. One sysadmin,
    no second person (not an elevated action). Audited by setting name."""
    from audit.services import record_event
    from core.models import EnvironmentAppearance

    policy.require(actor, PERMISSION)
    if scheme not in palettes.BY_KEY:
        raise SiteSchemeError("Choose one of the color schemes.")
    env = key()
    stored = "" if scheme == palettes.SITE_DEFAULTS[env] else scheme
    with transaction.atomic():
        row, _created = EnvironmentAppearance.objects.select_for_update().get_or_create(
            instance=fingerprint(), defaults={"environment": env}
        )
        if stored == row.scheme:
            return False
        row.scheme = stored
        row.environment = env
        row.updated_by = actor
        row.updated_at = timezone.now()
        row.save()
        record_event(
            "core.site_scheme_changed",
            actor=actor,
            request=request,
            target=row,
            metadata={"setting": "site_default_scheme", "environment": env, "scheme": scheme},
        )
    clear_cache()
    return True

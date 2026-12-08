"""The environment color bar (D182): which site this is, on top of every
person's own color scheme.

The production site, the development site (the proof of concept with testers)
and the test box (D132) each have their own bar color and optional label.
Defaults: production none; development amber, "Development site"; the test
box red, "TEST — not the live portal" (always shown; it can change color,
never go away). The bar, the browser tab color and the tab icon's tint all
come from here; a person's own scheme never hides them.

Stored per environment on this server (``core.EnvironmentAppearance``), read
only where the row's fingerprint matches this running server, so a database
copied from production or restored from a backup never carries production's
color into the test box: the copy's row belongs to another server and is
ignored (and the masker drops the table). Not a credential, no personal data.
Changing it is not an elevated action: it never loosens or tightens security.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import palettes, policy, request_cache

PERMISSION = "environment.colors"
PRODUCTION, DEVELOPMENT, TEST = "production", "development", "test"
NAMES = {PRODUCTION: "Production site", DEVELOPMENT: "Development site", TEST: "Test box"}
# environment -> (default color key or "", default bar text)
DEFAULTS = {
    PRODUCTION: ("", "Production"),
    DEVELOPMENT: ("amber", "Development site"),
    TEST: ("red", ""),  # the text is environment.BANNER_TEXT
}
NONE = "none"  # the form's "no bar" choice (stored as "none" to tell it from "default")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .,'&()/+\u00b7\u2013-]{0,23}$")


class EnvironmentColorError(ValueError):
    pass


def key() -> str:
    """Which environment this server is: test, development or production."""
    from core import environment

    s = environment.summary()
    return TEST if s["test"] else (DEVELOPMENT if s["dev"] else PRODUCTION)


def fingerprint(env_key: str | None = None) -> str:
    """Names this server and environment without revealing the secret."""
    raw = f"environment-appearance|{settings.SECRET_KEY}|{env_key or key()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


# Read at most every 30 seconds per process (and at once after a save here), so
# the bar costs no query on a page; another process shows a change within 30 s.
_TTL = 30.0
_cache: dict[str, tuple[float, str, str]] = {}


def clear_cache() -> None:
    _cache.clear()


def _stored() -> tuple[str, str]:
    """(color, label) stored for this server, "" for none."""
    fp = fingerprint()
    now = time.monotonic()
    hit = _cache.get(fp)
    if hit and hit[0] > now:
        return hit[1], hit[2]
    from core.models import EnvironmentAppearance

    row = EnvironmentAppearance.objects.filter(instance=fp).first()
    stored = (row.color, row.label) if row else ("", "")
    _cache[fp] = (now + _TTL, *stored)
    return stored


@dataclass(frozen=True)
class Bar:
    environment: str
    color: str  # a palettes.BAR_COLORS key
    background: str
    foreground: str
    text: str  # the bar's headline
    label: str  # the optional environment label
    is_test: bool
    note: str  # the test box's explanation (empty elsewhere)


def settings_view() -> dict:
    """What the sysadmin page shows: the current values and the defaults."""
    env = key()
    stored, label = _stored()
    default_color, _ = DEFAULTS[env]
    return {
        "environment": env,
        "name": NAMES[env],
        "color": stored or default_color or NONE,
        "is_default_color": not stored,
        "default_color": default_color or NONE,
        "label": label,
        "can_be_none": env != TEST,
    }


def bar() -> Bar | None:
    """The bar to draw, or None (production's default). Read once per request."""
    return request_cache.remember("env.bar", _bar)


def _bar() -> Bar | None:
    from core import environment

    env = key()
    stored, stored_label = _stored()
    default_color, default_text = DEFAULTS[env]
    color = stored or default_color
    if env == TEST and color in ("", NONE):
        color = default_color  # the test box always shows its bar
    if color in ("", NONE) or color not in palettes.BAR_COLORS:
        return None
    _, background, foreground = palettes.BAR_COLORS[color]
    label = stored_label
    if env == TEST:
        text, note = (
            environment.BANNER_TEXT,
            (
                "Masked copy of production: every person here is fictional, email goes to "
                "the test inbox and nothing is charged."
            ),
        )
    else:
        text, note = label or default_text, ""
    return Bar(
        env, color, background, foreground, text, label if env == TEST else "", env == TEST, note
    )


def save(*, color: str, label: str, actor, request=None) -> list[str]:
    """Save this server's color and label; returns the settings changed
    ("environment_color", "environment_label"). One sysadmin, no second
    person (it is not an elevated action). Audited by setting name only."""
    from audit.services import record_event
    from core.models import EnvironmentAppearance

    policy.require(actor, PERMISSION)
    env = key()
    default_color, _ = DEFAULTS[env]
    color = (color or "").strip()
    label = " ".join((label or "").split())
    if color not in palettes.BAR_COLORS and color != NONE:
        raise EnvironmentColorError("Choose one of the colors.")
    if color == NONE and env == TEST:
        raise EnvironmentColorError("The test box always shows its bar; choose a color for it.")
    if label and not LABEL_RE.match(label):
        raise EnvironmentColorError(
            "The label can be up to 24 letters, numbers, spaces and simple punctuation."
        )
    stored = "" if color == (default_color or NONE) else color
    changed: list[str] = []
    with transaction.atomic():
        row, _created = EnvironmentAppearance.objects.select_for_update().get_or_create(
            instance=fingerprint(), defaults={"environment": env}
        )
        if stored != row.color:
            row.color = stored
            changed.append("environment_color")
        if label != row.label:
            row.label = label
            changed.append("environment_label")
        if not changed:
            return []
        row.environment = env
        row.updated_by = actor
        row.updated_at = timezone.now()
        row.save()
        for setting in changed:
            record_event(
                "core.environment_appearance_changed",
                actor=actor,
                request=request,
                target=row,
                metadata={
                    "setting": setting,
                    "environment": env,
                    **({"color": color} if setting == "environment_color" else {}),
                },
            )
    clear_cache()
    request_cache.forget("env.bar")
    return changed


def favicon_svg(*, default_logo: bool, initial: str) -> str:
    """The tab icon with the environment's tint: the leaf mark (or the site's
    initial when the association uses its own logo) with a bar-colored badge."""
    b = bar()
    color = b.background if b else "#1f5a43"
    letter = (initial or "H")[:1].upper()
    if default_logo:
        from pathlib import Path

        base = (Path(settings.BASE_DIR) / "static" / "img" / "favicon.svg").read_text()
        # Add the badge as the last child of the svg.
        badge = f'<circle cx="24" cy="24" r="7" fill="{color}" stroke="#fff" stroke-width="2"/>'
        return base.replace("</svg>", f"{badge}</svg>", 1)
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
        f'<rect width="64" height="64" rx="12" fill="{color}"/>'
        '<text x="32" y="44" font-family="sans-serif" font-size="34" font-weight="700" '
        f'text-anchor="middle" fill="#fff">{letter}</text></svg>'
    )

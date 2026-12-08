"""A person's color mode and scheme, and the community default (D182).

* Personal (My profile -> Appearance): ``User.theme_mode`` (system, light or
  dark) and ``User.color_scheme`` (a palette key, or empty for the community
  default). Saved on the login, so every device shows it; applied by the
  server on ``<html data-theme data-scheme>`` so there is no flash. A display
  choice, never a permission, and not audited (like Homeowner / Board Mode,
  D116).
* Community default (Settings -> Look and features): the palette new and
  unset logins see, and the one the sign-in pages always use. One board
  member; audited by setting name.
* The environment bar (core/env_appearance.py) is drawn on top of both.

Palettes: core/palettes.py.
"""

from __future__ import annotations

from core import palettes, policy, request_cache

COMMUNITY_PERMISSION = "appearance.manage"


class AppearanceError(ValueError):
    pass


def community_default() -> str:
    """The community's palette key (the built-in green when none is set)."""

    def read() -> str:
        # The profile every page already reads once (core.site_name).
        from core.site_name import community_profile

        return palettes.valid_scheme(community_profile().default_color_scheme)

    return request_cache.remember("appearance.default", read)


def for_user(user) -> tuple[str, str]:
    """(mode, scheme) to draw for this login. Signed-out pages and the sign-in
    steps always get the community default in System mode."""
    if user is None or not getattr(user, "is_authenticated", False):
        return "system", community_default()
    mode = user.theme_mode if user.theme_mode in palettes.MODE_KEYS else "system"
    scheme = user.color_scheme if user.color_scheme in palettes.BY_KEY else community_default()
    return mode, scheme


def set_personal(user, *, mode: str, scheme: str) -> None:
    """Save the signed-in login's own choice. ``scheme`` "" means "the
    community default"."""
    from accounts.models import User

    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    if mode not in palettes.MODE_KEYS:
        raise AppearanceError("Choose System, Light or Dark.")
    if scheme and scheme not in palettes.BY_KEY:
        raise AppearanceError("Choose one of the color schemes.")
    User.objects.filter(pk=user.pk).update(theme_mode=mode, color_scheme=scheme)
    user.theme_mode, user.color_scheme = mode, scheme


def set_community_default(*, scheme: str, actor, request=None) -> bool:
    """The board's default scheme. Returns True when it changed."""
    from django.db import transaction

    from audit.services import record_event
    from community.models import CommunityProfile

    policy.require(actor, COMMUNITY_PERMISSION)
    if scheme not in palettes.BY_KEY:
        raise AppearanceError("Choose one of the color schemes.")
    stored = "" if scheme == palettes.DEFAULT_SCHEME else scheme
    with transaction.atomic():
        profile = CommunityProfile.objects.select_for_update().get(pk=CommunityProfile.get().pk)
        if (profile.default_color_scheme or "") == stored:
            return False
        profile.default_color_scheme = stored
        profile.save(update_fields=["default_color_scheme", "updated_at"])
        record_event(
            "community.color_scheme_default_changed",
            actor=actor,
            request=request,
            target=profile,
            metadata={"setting": "default_color_scheme", "scheme": scheme},
        )
    request_cache.forget("appearance.default")
    request_cache.forget("community.profile")
    return True


def context(request) -> dict:
    """Template values for every page (core.context_processors.appearance)."""
    from core import env_appearance

    mode, scheme = for_user(getattr(request, "user", None))
    bar = env_appearance.bar()
    palette = palettes.BY_KEY[scheme]
    return {
        "ui_theme": "" if mode == "system" else mode,
        "ui_scheme": scheme,
        "env_bar": bar,
        "theme_color_light": bar.background if bar else palette.light["--green-700"],
        "theme_color_dark": bar.background if bar else palette.dark["--green-900"],
    }

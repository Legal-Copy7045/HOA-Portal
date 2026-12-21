"""A person's color mode and scheme (D182).

* Personal (My profile -> Appearance): ``User.theme_mode`` (system, light or
  dark) and ``User.color_scheme`` (a palette key, or empty for the site's
  default). Saved on the login, so every device shows it; applied by the
  server on ``<html data-theme data-scheme>``, so there is no flash. A display
  choice, never a permission, and not audited (like Homeowner / Board Mode,
  D116).
* The site's default scheme (core/env_appearance.py) is what everyone sees
  until they pick their own, and what the sign-in pages always use.

Palettes: core/palettes.py. Icons: static/img/schemes/ (scripts/make_scheme_icons.py).
"""

from __future__ import annotations

from core import palettes


class AppearanceError(ValueError):
    pass


def site_default() -> str:
    from core import env_appearance

    return env_appearance.site_default()


def for_user(user) -> tuple[str, str]:
    """(mode, scheme) to draw for this login. Signed-out pages and the sign-in
    steps always get the site default in System mode."""
    if user is None or not getattr(user, "is_authenticated", False):
        return "system", site_default()
    mode = user.theme_mode if user.theme_mode in palettes.MODE_KEYS else "system"
    scheme = user.color_scheme if user.color_scheme in palettes.BY_KEY else site_default()
    return mode, scheme


def set_personal(user, *, mode: str, scheme: str) -> None:
    """Save the signed-in login's own choice. ``scheme`` "" means "the site's
    default"."""
    from accounts.models import User

    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    if mode not in palettes.MODE_KEYS:
        raise AppearanceError("Choose System, Light or Dark.")
    if scheme and scheme not in palettes.BY_KEY:
        raise AppearanceError("Choose one of the color schemes.")
    User.objects.filter(pk=user.pk).update(theme_mode=mode, color_scheme=scheme)
    user.theme_mode, user.color_scheme = mode, scheme


def context(request) -> dict:
    """Template values for every page (core.context_processors.appearance)."""
    from core import env_appearance

    mode, scheme = for_user(getattr(request, "user", None))
    palette = palettes.BY_KEY[scheme]
    tint = env_appearance.tint()
    return {
        "ui_theme": "" if mode == "system" else mode,
        "ui_scheme": scheme,
        "ui_site_scheme": site_default(),
        "env_tint": tint,
        "theme_color_light": tint or palette.light["--green-700"],
        "theme_color_dark": tint or palette.dark["--green-900"],
    }

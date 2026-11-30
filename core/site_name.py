"""The short name (owner request 2026-11-29): what menus, tab titles and email subject
prefixes call the association. Blank means the SITE_NAME setting. Documents, letters,
certificates and statements keep the legal name."""

from __future__ import annotations

from django.conf import settings

SHORT_NAME_MAX = 24


def short_name() -> str:
    try:
        from community.models import CommunityProfile
        from core import request_cache

        return request_cache.remember(
            "short_name",
            lambda: (CommunityProfile.get().short_name or "").strip() or settings.SITE_NAME,
        )
    except Exception:  # a subject line or a page never fails for its branding
        return settings.SITE_NAME

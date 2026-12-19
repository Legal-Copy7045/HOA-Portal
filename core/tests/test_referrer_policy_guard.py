"""Referrer policy guard (D79 addendum, owner 2026-12-10, "Same-site
referrer"): every page sends the site's policy (SECURE_REFERRER_POLICY,
same-origin); only the views and templates listed here set their own, each
with its reason. A new per-view override fails until it is listed."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings

ROOT = Path(__file__).resolve().parents[2]

# file -> why it sets its own referrer policy. Keep this short.
ALLOWED = {
    "operations/onboarding_views.py": (
        "the public vendor form (D79): same-origin on its steps; no-referrer on the "
        "token link (a redirect), so the token's address is never sent"
    ),
    "templates/operations/onboarding/public_base.html": (
        "the public vendor pages' own <meta name=referrer>, the same as their header"
    ),
    "governance/amendment_paper_views.py": (
        "the public paper-ballot photo page (owner card 5, D-AMEND-PAPER, built like the "
        "vendor form): same-origin on its steps; no-referrer on the QR token link"
    ),
    "templates/governance/amendment_photo/base.html": (
        "the photo page's own <meta name=referrer>, the same as its header"
    ),
}
SKIP_PARTS = {".git", ".venv", "node_modules", "staticfiles", ".claude", "tests", "migrations"}
# The site-wide policy itself (SECURE_REFERRER_POLICY) lives in the settings.
SKIP_PARTS |= {"settings"}
HEADER = re.compile(r"""\[\s*["']Referrer-Policy["']\s*\]|referrer_policy\s*=""", re.I)
META = re.compile(r"""<meta[^>]+name=["']referrer["']""", re.I)


def _sets_its_own(path: Path) -> bool:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        return bool(HEADER.search(text))
    return path.suffix == ".html" and bool(META.search(text))


def _files():
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if path.is_file() and not SKIP_PARTS & set(rel.parts) and _sets_its_own(path):
            yield rel.as_posix()


def test_only_the_listed_views_set_their_own_referrer_policy():
    found = set(_files())
    extra = sorted(found - set(ALLOWED))
    assert not extra, (
        "These set their own Referrer-Policy: use the site's (SECURE_REFERRER_POLICY) "
        "or list them in ALLOWED with the owner's reason:\n  " + "\n  ".join(extra)
    )
    assert set(ALLOWED) <= found, sorted(set(ALLOWED) - found)


@pytest.mark.django_db
def test_the_site_policy_is_same_origin_and_a_portal_page_sends_it(client):
    assert settings.SECURE_REFERRER_POLICY == "same-origin"
    response = client.get("/accounts/login/")
    assert response["Referrer-Policy"] == "same-origin"

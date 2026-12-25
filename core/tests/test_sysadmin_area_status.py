"""System administration area pages gather only what they show (catch-up #349)
and the two-person warning folds away when it is long (catch-up #348).

``core.sysadmin.AREA_STATUS`` names the System status parts each area page
shows; ``status_context(only=...)`` gathers just those. The guard below reads
the area template and every partial it includes, so a new card that uses a
status name its area doesn't gather fails here, not on the live page."""

from __future__ import annotations

import re
from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.test import RequestFactory

from community.models import Role
from community.tests.factories import make_member
from core import sysadmin
from core.views import status_context

pytestmark = pytest.mark.django_db

TEMPLATES = Path(settings.BASE_DIR) / "templates"
TAG = re.compile(r"\{\{(.*?)\}\}|\{%(.*?)%\}", re.S)
INCLUDE = re.compile(r'\{%\s*include\s+"([^"]+)"(?:\s+with\s+(.*?))?\s*%\}', re.S)
OPENER = re.compile(r'^\s*\{%\s*(?:if|elif)\s+area\.slug\s*==\s*"(\w+)"[^%]*%\}\s*$')
CLOSER = re.compile(r"^\s{2}\{%\s*(?:elif|else|endif)\b")
SLUG = re.compile(r'area\.slug\s*==\s*"(\w+)"')


def _names(text: str) -> set[str]:
    """The top-level names a piece of template reads (not attributes or filters)."""
    out: set[str] = set()
    for tag in TAG.findall(text):
        body = re.sub(r'"[^"]*"|\'[^\']*\'', " ", tag[0] or tag[1])
        out |= set(re.findall(r"(?<![.|:\w])([A-Za-z_]\w*)", body))
    return out


def _reads(text: str, seen: frozenset = frozenset()) -> set[str]:
    """Names ``text`` reads from its context, following includes: a name an
    include sets with ``with`` comes from that tag, not the page."""
    names = _names(
        INCLUDE.sub(lambda m: "{% " + re.sub(r"\w+\s*=", " ", m.group(2) or "") + " %}", text)
    )
    for path, given in INCLUDE.findall(text):
        if path in seen:
            continue
        inner = _reads((TEMPLATES / path).read_text(), seen | {path})
        set_here = set(re.findall(r"(\w+)\s*=", given or ""))
        names |= inner - set_here
    return names


def _area_text() -> dict[str, str]:
    """The lines of the area page each area draws ("" = every area)."""
    parts: dict[str, list[str]] = {}
    current: str | None = None
    for line in (TEMPLATES / "core/ops/area.html").read_text().splitlines():
        opened = OPENER.match(line)
        if opened:
            current = opened.group(1)
            continue
        if current and CLOSER.match(line):
            current = None
            if line.strip().startswith("{% endif"):
                continue
        slugs = SLUG.findall(line) if current is None else [current]
        for slug in slugs or [""]:
            parts.setdefault(slug, []).append(line)
    return {k: "\n".join(v) for k, v in parts.items()}


@pytest.fixture
def admin():
    return make_member(roles=[Role.SYSADMIN])


def test_every_area_gathers_what_its_cards_show(admin):
    request = RequestFactory().get("/")
    request.user = admin
    known = set(status_context(request))
    text = _area_text()
    common = _reads(text.get("", "")) & known
    assert not common, f"Every area page reads these: gather them for all areas: {common}"
    for area in sysadmin.AREAS:
        if area.url_name:
            continue
        shown = _reads(text.get(area.slug, "")) & known
        missing = shown - sysadmin.AREA_STATUS[area.slug]
        assert not missing, (
            f"{area.slug} shows {sorted(missing)}: add them to core.sysadmin.AREA_STATUS"
        )


def test_an_area_page_gathers_only_its_part(admin):
    request = RequestFactory().get("/")
    request.user = admin
    with mock.patch("core.views.run_checks") as checks:
        got = status_context(request, only=sysadmin.AREA_STATUS["testing"])
    checks.assert_not_called()  # no health checks for the testing area
    assert set(got) >= {"environment", "test_copy"}
    assert "health" not in got and "thin" not in got
    with mock.patch("core.views.run_checks", return_value=[]) as checks:
        status_context(request)
    checks.assert_called_once()  # the dashboard still gathers everything


def _page(client, url) -> str:
    html = client.get(url).content.decode()
    return re.sub(r'name="csrfmiddlewaretoken" value="[^"]*"', "", html)


def test_each_area_page_reads_the_same_with_only_its_part(client, admin):
    client.force_login(admin)
    for area in sysadmin.AREAS:
        if area.url_name:
            continue
        narrow = _page(client, sysadmin.url(area.slug))
        with mock.patch.dict(sysadmin.AREA_STATUS, clear=True):
            full = _page(client, sysadmin.url(area.slug))
        assert narrow == full, area.slug


# --- #348: the two-person warning folds away when it is long ----------------------------------


def test_a_long_two_person_warning_is_folded(client, admin):
    many = {f"system.action_{i}": 1 for i in range(6)}
    client.force_login(admin)
    from django.urls import reverse

    with mock.patch("core.policy.thinly_covered_actions", return_value=many):
        home = client.get(reverse("sysadmin_home")).content.decode()
        access = client.get(sysadmin.url("access")).content.decode()
    for page in (home, access):
        assert 'data-testid="thin-fold"' in page
        assert "6 actions have fewer than two people with MFA" in page


def test_a_short_two_person_warning_stays_open(client, admin):
    from django.urls import reverse

    client.force_login(admin)
    with mock.patch("core.policy.thinly_covered_actions", return_value={"system.run_task": 1}):
        home = client.get(reverse("sysadmin_home")).content.decode()
    assert 'data-testid="thin-actions"' in home and 'data-testid="thin-fold"' not in home

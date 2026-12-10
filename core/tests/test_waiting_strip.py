"""0.89.0 (owner on the preview): every page whose menu entry or hub tile
shows a count says, at the top, what that count is ("Waiting for you",
core.waiting_strip), with the same number; no strip when the count is 0.

The demo sweep signs in as every demo persona, in each mode they have, and
opens every menu entry and hub tile that shows a count: the page's strip
shows that number and lists exactly that many items. The demo is seeded once
per worker for the module and rolled back at its end (as
community/tests/test_demo_coverage.py), each test in its own savepoint.
"""

from __future__ import annotations

import io
import re

import pytest
from django.core.management import call_command
from django.db import transaction
from django.test import override_settings
from django.urls import reverse

from community.demo.states import PERSONAS
from community.tests.factories import LotFactory, enroll_totp, make_member
from core import navigation, policy, waiting_strip
from core.scoping import system_access

pytestmark = pytest.mark.django_db

STRIP = re.compile(r'data-testid="waiting-strip" data-count="(\d+)"')
LINE = re.compile(r'data-testid="waiting-strip-line" data-n="(\d+)"')


def _strip(html: str) -> tuple[int, int] | None:
    """(the strip's number, the items it lists) or None without a strip."""
    found = STRIP.search(html)
    if not found:
        return None
    body = html[found.start() : html.index("</section>", found.start())]
    return int(found.group(1)), sum(int(n) for n in LINE.findall(body))


def _modes(client, user):
    """Each mode this login draws (D116): both for board and staff, else one."""
    groups = policy.roles_for(user).groups
    if not navigation.has_toggle(groups):
        yield None
        return
    for mode in (navigation.HOME_MODE, navigation.BOARD_MODE):
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        yield mode


def _counted_links(client, user):
    """(label, url, count) of every menu entry and hub tile drawn for this
    login, in each of its modes, with the count it shows."""
    client.force_login(user)
    out = []
    for mode in _modes(client, user):
        response = client.get(reverse("home"))
        request = response.wsgi_request
        groups = policy.roles_for(user).groups
        counts = navigation.waiting_counts(request)
        for section in response.context["nav"]["sections"]:
            for item in navigation.entries(section):
                out.append((mode, f"menu {item['label']}", item["url"], item["count"]))
        for hub in navigation.HUBS:
            if hub == "voting":
                continue  # never drawn as tiles: the page lists them itself
            for link in navigation.hub_links(request, hub, groups, counts):
                out.append((mode, f"tile {link['label']}", link["url"], link["count"]))
        for hub in navigation.SECTION_HUBS:
            if navigation.section_hub_shown(request, hub, groups):
                for link in navigation.section_hub_links(request, hub, groups, counts):
                    out.append((mode, f"tile {link['label']}", link["url"], link["count"]))
    return out


def _check(client, user, who):
    wrong, seen_positive, seen_zero = [], 0, 0
    for mode, what, url, count in _counted_links(client, user):
        if mode:
            client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        path = url.partition("#")[0]
        name = navigation_name(path)
        if name in waiting_strip.SELF_EXPLAINED:
            continue
        response = client.get(path)
        if response.status_code != 200:
            continue  # a dispatcher or download; its target is checked as its own link
        shown = _strip(response.content.decode())
        if count:
            seen_positive += 1
            if shown != (count, count):
                wrong.append((who, mode, what, url, count, shown))
        else:
            seen_zero += 1
            if shown is not None:
                wrong.append((who, mode, what, url, 0, shown))
    return wrong, seen_positive, seen_zero


def navigation_name(path: str) -> str:
    from django.urls import Resolver404, resolve

    try:
        return resolve(path.partition("?")[0]).url_name or ""
    except Resolver404:
        return ""


# --- Unit: People and its access review -------------------------------------------------------


def test_people_says_what_its_count_is(client):
    from accounts.access_review import is_due

    board = make_member(board=True, lots=[LotFactory()])
    assert is_due()  # no review recorded yet
    client.force_login(board)
    client.post(reverse("ui_mode"), {"mode": navigation.BOARD_MODE, "next": "/"})
    response = client.get(reverse("people"))
    entry = next(
        i
        for s in response.context["nav"]["sections"]
        for i in navigation.entries(s)
        if i["name"] == "people"
    )
    html = response.content.decode()
    assert entry["count"] >= 1
    assert _strip(html) == (entry["count"], entry["count"])
    strip = html[html.index('data-testid="waiting-strip"') :].split("</section>", 1)[0]
    # The count comes from a page reached from People: the strip names it and links it.
    assert f'<a class="waiting-where" href="{reverse("access_review")}">Access review</a>' in strip
    assert "Quarterly access review" in strip  # My items' own words


def test_no_strip_when_the_count_is_zero(client):
    from accounts.models import AccessReview

    board = make_member(board=True, lots=[LotFactory()])
    with system_access("test"):
        AccessReview.objects.create(reviewed_by=board)
    client.force_login(board)
    client.post(reverse("ui_mode"), {"mode": navigation.BOARD_MODE, "next": "/"})
    response = client.get(reverse("people"))
    entry = next(
        i
        for s in response.context["nav"]["sections"]
        for i in navigation.entries(s)
        if i["name"] == "people"
    )
    if entry["count"] == 0:
        assert _strip(response.content.decode()) is None
    # An owner with nothing waiting: no strip on any page they open.
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    for page in ("documents", "calendar", "help"):
        assert 'data-testid="waiting-strip"' not in client.get(reverse(page)).content.decode()


def test_the_strip_is_in_the_base_page_and_adds_no_queries_per_row():
    from pathlib import Path

    base = Path("templates/base.html").read_text()
    assert (
        '{% if nav.waiting_strip %}{% include "partials/waiting_strip.html" %}{% endif %}' in base
    )
    source = Path(waiting_strip.__file__).read_text()
    # Built from the request's cached My items and the menu's own counts.
    assert "items_for_request(request)" in source and '"_nav_counts"' in source
    assert ".objects." not in source


def test_every_subpage_that_can_carry_a_count_has_a_name():
    """A page reached from a menu page whose items count in that page's bubble
    (an item's ``nav`` key) is named in the strip, never a code name."""
    from pathlib import Path

    root = Path(waiting_strip.__file__).resolve().parents[1]
    keys = set()
    for path in root.rglob("*.py"):
        if ".venv" in path.parts or "tests" in path.parts:
            continue
        keys |= set(re.findall(r'nav="([a-z_?=0-9]+)"', path.read_text()))
    subs = {n for s in navigation.SUBPAGES.values() for n in s}
    subs |= {n for s in navigation.TILE_SUBPAGES.values() for n in s}
    counted = subs & keys
    assert "access_review" in counted
    unnamed = sorted(n for n in counted if n not in waiting_strip._labels())
    assert not unnamed, unnamed


# --- Demo sweep: every role, every counted menu entry and tile --------------------------------


@pytest.fixture(scope="module")
def seeded(django_db_setup, django_db_blocker):
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            with override_settings(SEED_DEMO_ALLOWED=True, VENDOR_DOCUMENT_KEY=""):
                call_command("seed_demo", stdout=io.StringIO())
            from community.tests.test_demo_coverage import _persona_users

            with system_access("waiting strip sweep"):
                users = _persona_users()
            for user in users.values():
                enroll_totp(user)
            yield users
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.mark.parametrize("key", [p.key for p in PERSONAS])
def test_every_counted_menu_entry_and_tile_opens_a_page_that_says_the_same_number(
    client, seeded, key
):
    wrong, positive, zero = _check(client, seeded[key], key)
    assert not wrong, wrong
    assert positive + zero  # the persona has a menu
    if key in ("president", "manager", "treasurer"):
        assert positive, "the demo puts work on this role's menu (test_demo_coverage)"

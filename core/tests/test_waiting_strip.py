"""0.89.0 (owner on the preview): every page whose menu entry or hub tile
shows a count says, at the top, what that count is ("Waiting for you",
core.waiting_strip), with the same number; no strip when the count is 0.

The demo sweep (every demo persona, in each mode, every menu entry and hub tile
that shows a count) is core/tests/test_waiting_strip_sweep.py (0.92.1): its
seeded demo stays open for its whole module, so these tests, which make their
own homes, never run inside it.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member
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


def _modes(client, user, only=None):
    """Each mode this login draws (D116): both for board and staff, else one;
    ``only`` names one of the two (the sweep runs each mode as its own test)."""
    groups = policy.roles_for(user).groups
    if not navigation.has_toggle(groups):
        yield None
        return
    for mode in (navigation.HOME_MODE, navigation.BOARD_MODE):
        if only is not None and mode != only:
            continue
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        yield mode


def _counted_links(client, user, only=None):
    """(mode, what, url, count) of every menu entry and hub tile drawn for
    this login, in each of its modes (or the one named), with the count it
    shows: a menu entry's on the dashboard, a tile's on its hub page as drawn."""
    client.force_login(user)
    out = []
    groups = policy.roles_for(user).groups
    for mode in _modes(client, user, only):
        response = client.get(reverse("home"), follow=True)
        nav = (response.context or {}).get("nav") if response.context else None
        if not nav or "sections" not in nav:
            continue  # a sign-in step stands in front of the portal (a reset waiting)
        for section in nav["sections"]:
            for item in navigation.entries(section):
                out.append((mode, f"menu {item['label']}", item["url"], item["count"]))
        hubs = [h for h in navigation.HUBS if h != "voting"]  # voting lists its own pages
        for hub in hubs + list(navigation.SECTION_HUBS):
            page = client.get(reverse(hub))
            if page.status_code != 200 or not page.context or "nav" not in page.context:
                continue
            request = page.wsgi_request
            counts = getattr(request, "_nav_counts", {})
            if hub in navigation.SECTION_HUBS:
                links = navigation.section_hub_links(request, hub, groups, counts)
            else:
                links = navigation.hub_links(request, hub, groups, counts)
            for link in links:
                if link["url"].partition("#")[0] == reverse(hub):
                    continue  # a tile for the hub page itself (Setup guide on Settings)
                out.append((mode, f"tile {link['label']}", link["url"], link["count"]))
    return out


def _check(client, user, who, only=None):
    wrong, seen_positive, seen_zero = [], 0, 0
    for mode, what, url, count in _counted_links(client, user, only):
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


def test_a_late_item_is_tagged_inside_its_row_never_a_coloured_band():
    """Owner 2026-12-13: the overdue row was a beige band across the card. The
    status is a small tag inside the row (Overdue, Due soon); the row itself
    carries no tone class, so nothing paints it edge to edge."""
    from django.template.loader import render_to_string

    def line(status, tone="danger"):
        return {
            "n": 1,
            "title": "Vote",
            "detail": "",
            "url": "/x/",
            "tone": tone,
            "status": status,
            "where": "",
        }

    # The tag follows the date (status), never the tone (0.106.0 review BUG-001).
    nav = {"waiting_strip": {"count": 3, "shown": [line("overdue"), line("due_soon"), line("")]}}
    html = render_to_string("partials/waiting_strip.html", {"nav": nav})
    rows = re.findall(r'<li [^>]*data-testid="waiting-strip-line".*?</li>', html, flags=re.S)
    assert len(rows) == 3
    assert all("class=" not in r.split(">", 1)[0] for r in rows)
    assert 'class="status tone-danger" data-testid="waiting-strip-status">Overdue<' in rows[0]
    assert 'class="status tone-warning" data-testid="waiting-strip-status">Due soon<' in rows[1]
    assert "waiting-strip-status" not in rows[2]
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    rule = [r for r in css.split("}") if r.strip().endswith(".waiting-strip-list li {")] or []
    assert not any("background" in r for r in rule)


def test_the_tag_follows_the_date_not_the_tone():
    """0.106.0 review BUG-001: an undated danger item (a disputed phone vote)
    carries no Overdue tag; a date in the past does, within two days Due soon."""
    import datetime

    from django.utils import timezone

    from core.waiting_strip import due_status

    today = timezone.localdate()
    assert due_status(None) == ""
    assert due_status(today - datetime.timedelta(days=1)) == "overdue"
    assert due_status(today) == "due_soon"
    assert due_status(today + datetime.timedelta(days=2)) == "due_soon"
    assert due_status(today + datetime.timedelta(days=3)) == ""


def test_a_long_list_shows_the_most_urgent_and_folds_the_rest(rf, monkeypatch):
    """Issue 695: 37 waiting items pushed the page's own title off the screen."""
    import datetime

    from django.template.loader import render_to_string

    from core.my_items import Item

    day = datetime.date(2030, 1, 1)
    items = [
        Item("Tasks", f"Task-{n}.", "x", f"/t/{n}/", due=day + datetime.timedelta(days=n), nav="t")
        for n in range(37, 0, -1)
    ]
    monkeypatch.setattr("core.my_items.items_for_request", lambda r: items)
    monkeypatch.setattr("core.my_items.on_side", lambda found, side: found)
    monkeypatch.setattr("core.my_items.view_side", lambda r: "")
    monkeypatch.setattr(
        waiting_strip,
        "_entry_for",
        lambda r, nav: {"name": "t", "count": len(items), "keys": {"t": len(items)}},
    )
    request = rf.get("/t/")
    request._nav_counts = {"t": 37}
    found = waiting_strip.strip(request, {"sections": []})
    assert [line["title"] for line in found["shown"]] == [f"Task-{n}." for n in range(1, 6)]
    assert len(found["rest"]) == 32 and found["listed"] == 37
    html = render_to_string("partials/waiting_strip.html", {"nav": {"waiting_strip": found}})
    assert "Show all 37" in html
    # One more than five is shown, never folded.
    del items[6:]
    assert waiting_strip.strip(request, {"sections": []})["rest"] == []


def test_pages_that_open_on_their_own_list_have_no_strip():
    assert {"inbox", "finance_overview"} <= waiting_strip.SELF_EXPLAINED

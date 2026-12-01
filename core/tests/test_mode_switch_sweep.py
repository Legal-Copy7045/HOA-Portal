"""The Board / Owner switch works on every page (D116, owner 2026-12-01: "won't
toggle back" on /finance/collections/1/ and other pages).

For every named GET page of the URL matrix that a board member who also owns a
home opens with the switch drawn, in both directions: switch from the page and
follow the redirect; the page it lands on must be drawn in the requested mode
with that segment of the switch checked. Query variants the menu uses (?mine=1,
?manage=1 and the in-page views) are swept too. Most targets of the matrix are
the board member's own matters (lot B, the ARC request, the violation), so
own-matter pages are covered.
"""

import re
from unittest import mock

import pytest
from django.urls import get_resolver
from django.urls.exceptions import NoReverseMatch

from core import navigation
from core.tests.test_url_matrix import COMMUNITY_DETAIL, PK_ONE, PROTECTED, _url, world  # noqa: F401

pytestmark = pytest.mark.django_db

SWITCH_FORM = re.compile(
    r'<form class="mode-switch[^"]*"[^>]*data-mode-switch[^>]*>(.*?)</form>', re.S
)
HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)"')
UI_MODE = re.compile(r'data-ui-mode="(\w+)"')
CHECKED = re.compile(r'value="(\w+)" role="radio"[^>]*aria-checked="true"')
# In-page views the app links to (nav.subnav tabs, My items, the dashboard).
QUERY_VARIANTS = {
    "lot_list": ["?view=signups"],
    "decisions": ["?kind=second"],
    "voting_manage": ["?type=surveys"],
    "voting": ["?type=surveys"],
    "my_items": ["?kind=board", "?kind=home"],
}


def _key_for(name):
    for table in (PROTECTED, COMMUNITY_DETAIL):
        if name in table:
            method, key = table[name]
            return key if method == "GET" else False
    return None


def _pages(targets):
    """(name, url) of every named page that builds with the matrix's targets,
    plus the query variants of the side tables and QUERY_VARIANTS."""
    out = []
    for name in sorted(k for k in get_resolver().reverse_dict if isinstance(k, str)):
        key = _key_for(name)
        if key is False:
            continue
        if name in PK_ONE:
            targets = {**targets, "_one": 1}
            key = "_one"
        try:
            url = _url(name, key, targets)
        except (NoReverseMatch, KeyError, TypeError):
            continue
        out.append((name, url))
        variants = [k.partition("?")[2] for k in _all_side_keys() if k.partition("?")[0] == name]
        out += [(name, f"{url}?{q}") for q in variants if q]
        out += [(name, url + q) for q in QUERY_VARIANTS.get(name, [])]
    return out


def _all_side_keys():
    board, home = navigation._raw_sides()
    return board | home


def _switch(client, page, mode):
    """Switch to ``mode`` from ``page`` as the switch's own form does; return
    (where it landed, data-ui-mode there, checked segment there)."""
    form = SWITCH_FORM.search(page)
    fields = dict(HIDDEN.findall(form.group(1)))
    fields["mode"] = mode
    response = client.post("/mode/", fields)
    landed = response.get("Location", "")
    if response.status_code != 302:
        return landed, f"status {response.status_code}", ""
    final = client.get(landed, follow=True)
    html = final.content.decode()
    ui = UI_MODE.search(html)
    form = SWITCH_FORM.search(html)
    checked = CHECKED.search(form.group(1)) if form else None
    return landed, ui.group(1) if ui else "none", checked.group(1) if checked else "none"


def _sweep(client, pages):
    swept, failures = 0, []
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        for name, url in pages:
            for start, goal in (
                (navigation.BOARD_MODE, navigation.HOME_MODE),
                (navigation.HOME_MODE, navigation.BOARD_MODE),
            ):
                session = client.session
                session[navigation.MODE_SESSION_KEY] = start
                session.save()
                response = client.get(url)
                if response.status_code != 200 or "text/html" not in response.get(
                    "Content-Type", ""
                ):
                    break
                page = response.content.decode()
                if not SWITCH_FORM.search(page):
                    break
                swept += 1
                landed, ui, checked = _switch(client, page, goal)
                if ui != goal or checked != goal:
                    failures.append(
                        f"{url} ({name}): switch to {goal} from {start}, page drawn "
                        f"{UI_MODE.search(page).group(1)} -> landed {landed}, drawn {ui}, "
                        f"checked {checked}"
                    )
    return swept, failures


def _report(failures):
    return f"{len(failures)} switches did not land in the mode asked:\n" + "\n".join(failures)


def test_the_switch_lands_in_the_requested_mode_on_every_page(client, world):  # noqa: F811
    """Owner B: board, treasurer, ARC reviewer, owns lot B; most targets are
    lot B's, so detail pages are this member's own matters."""
    client.force_login(world["owner_b"])
    swept, failures = _sweep(client, _pages(world["targets"]))
    assert swept > 200, f"only {swept} page switches swept"
    assert not failures, _report(failures)


def test_the_switch_lands_in_the_requested_mode_on_someone_elses_matters(client, world):  # noqa: F811
    """A board member who owns lot A opens lot B's matters (someone else's:
    drawn in Board Mode) and switches to Homeowner Mode and back."""
    from community import services
    from community.models import Person
    from community.tests.factories import days_ago
    from core.policy import SYSTEM

    board = world["board"]
    person = Person.objects.unscoped("t").get(user=board)
    services.record_ownership(
        person=person, lot=world["lot_a"], start_date=days_ago(1), actor=SYSTEM
    )
    client.force_login(board)
    details = [(n, u) for n, u in _pages(world["targets"]) if re.search(r"/\d+/", u)]
    swept, failures = _sweep(client, details)
    assert swept > 20, f"only {swept} page switches swept"
    assert not failures, _report(failures)


def test_a_switch_without_the_drawn_side_leaves_a_page_its_view_decides(rf, world):  # noqa: F811
    """An old form without page_side: an ARC request's side depends on whose
    it is, so switching lands on the dashboard rather than risk being pulled
    back; with the side it was drawn in, the page itself when it matches."""
    request = rf.post("/mode/")
    arc = f"/arc/{world['targets']['arc_b']}/"
    assert navigation.switch_target(request, "home", arc) == "/"
    assert navigation.switch_target(request, "home", arc, "home") == arc
    assert navigation.switch_target(request, "board", arc, "home") == "/"
    assert navigation.switch_target(request, "home", arc, "board") == "/"
    assert navigation.switch_target(request, "board", arc, "neutral") == arc
    # A side the page can never have is ignored (a forged field).
    assert navigation.switch_target(request, "home", "/finance/collections/", "home") == "/"

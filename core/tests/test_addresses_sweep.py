"""No page names a home by its lot number (decision D40): the page sweep.

Board, owner and owner-with-board views of a broad set of pages: the address
shows, "Lot N" never does outside the ``.lot-ref`` subtitle. Moved out of
core/tests/test_addresses.py (0.86.0), where it was one test of about 610 s on
the owner's PC: here it is one test per page (the pages listed at collection
time, ``PAGES``), so pytest-xdist spreads it over its workers, and the URL
matrix's world is built once per worker for the module and rolled back at its
end (``sweep_world``), each test in its own savepoint inside it, as in
core/tests/test_mode_switch_sweep.py. ``test_the_sweep_has_its_pages`` keeps the
page list from shrinking unnoticed and proves the sweep really renders pages
for each of the three people (what the old single test's "more than 150 pages
rendered" guarded; about half the entries are files, downloads or pages a
person is refused, which are skipped as before).
"""

import pytest
from django.db import transaction
from django.urls import reverse

from core.tests.test_addresses import SKIP, _no_arg_get_urls, _offending
from core.tests.test_url_matrix import PROTECTED, _url, build_world

pytestmark = pytest.mark.django_db

PEOPLE = ("board", "owner_b", "owner_a")
MINE = ("arc_list", "violations", "requests")
ROSTER = ("lot_list",)


def _pages() -> list[str]:
    """One entry per page the old single test opened: a URL name (no
    arguments, or a URL-matrix GET page with its target), plus the query
    views ``?mine=1`` and ``?view=roster``."""
    pages = [
        name
        for name in _no_arg_get_urls()
        if name not in SKIP and not name.startswith(("account_", "mfa_"))
    ]
    pages += [f"{name}?mine=1" for name in MINE]
    pages += [name for name, (method, key) in sorted(PROTECTED.items()) if method == "GET" and key]
    pages += [f"{name}?view=roster" for name in ROSTER]
    return pages


PAGES = _pages()

# Pages the sweep must get as HTML: each for someone, at least two for everyone
# (its own proof that it renders).
RENDERED = ("my_lot", "arc_list?mine=1", "violations?mine=1", "requests?mine=1", "lot_list")


def _url_for(page: str, targets) -> str:
    name, _, query = page.partition("?")
    if name in PROTECTED and PROTECTED[name][1]:
        url = _url(name, PROTECTED[name][1], targets)
    else:
        url = reverse(name)
    return f"{url}?{query}" if query else url


@pytest.fixture(scope="module")
def sweep_world(django_db_setup, django_db_blocker):
    """The URL matrix's world, built once per worker for this module and
    rolled back at its end; each test runs in a savepoint inside it."""
    with django_db_blocker.unblock():
        atomic = transaction.atomic()
        atomic.__enter__()
        try:
            yield build_world()
        finally:
            transaction.set_rollback(True)
            atomic.__exit__(None, None, None)


@pytest.fixture
def world(sweep_world, db):
    return sweep_world


def test_the_sweep_has_its_pages(client, world):
    """The page list did not shrink (more than 400 pages, more than 300 with a
    target from the URL matrix, every query view), has no duplicates, and the
    sweep's way of opening a page renders HTML for each of the three people."""
    assert len(PAGES) == len(set(PAGES))
    assert len(PAGES) > 400, f"only {len(PAGES)} pages to sweep"
    targeted = [p for p in PAGES if p in PROTECTED]
    assert len(targeted) > 300, f"only {len(targeted)} target pages"
    for name in MINE:
        assert f"{name}?mine=1" in PAGES
    rendered = {
        (who, page)
        for page in RENDERED
        for who in PEOPLE
        if _html(client, world[who], _url_for(page, world["targets"]))
    }
    for page in RENDERED:
        assert page in PAGES and any((who, page) in rendered for who in PEOPLE), page
    for who in PEOPLE:
        assert sum((who, page) in rendered for page in RENDERED) >= 2, (who, rendered)


def _html(client, user, url) -> str | None:
    client.force_login(user)
    response = client.get(url)
    if response.status_code == 200 and response.get("Content-Type", "").startswith("text/html"):
        return response.content.decode()
    return None


@pytest.mark.page_sweep  # sampled on a builder's pull request (D-CI-HALF, core/tests/ci_select.py)
@pytest.mark.parametrize("page", PAGES)
def test_no_page_names_a_home_by_lot_number(client, world, page):
    url = _url_for(page, world["targets"])
    problems = {}
    for who in PEOPLE:
        html = _html(client, world[who], url)
        bad = _offending(html) if html else []
        if bad:
            problems[f"{who} {url}"] = bad[:3]
    assert not problems, problems

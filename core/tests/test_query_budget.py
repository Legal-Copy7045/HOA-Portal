"""Query budgets for the pages everyone opens (0.54.0).

Every page draws the menu, its counts and My items; they used to cost about
220 queries a page (392 on a board member's dashboard in the full demo).
Values the whole community shares (features, governing rules, the security
level, setup mode, the closed months...) are now read once per page
(core.request_cache), and My items' providers read their rows in a fixed
number of queries. These budgets keep it that way: each is a little above
what the page costs today, so a new query per menu entry, per item or per
home shows up here.

Measured on the full oak_creek demo (scratch measurement, not run here),
before -> after: board member's dashboard 392 -> about 260, the manager's
199 -> about 120, an owner's 126 -> about 85, the sysadmin's 76 -> about 55.
"""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import request_cache

pytestmark = pytest.mark.django_db

# (role, page) -> the most queries the page may take in the fixture below
# (six homes): the count measured when the budget was set, plus 6. A page a
# role may not open (403) still draws the menu, so it has a budget too. If a
# change needs more, find the query per entry or per row first; raise a
# budget only for a page that really does more.
BUDGETS = {
    ("owner", "home"): 72,  # 107 before 0.54.0, 66 now
    ("owner", "my_items"): 56,  # 77 before 0.54.0, 50 now
    ("owner", "my_account"): 119,  # 0.55.0: 113 now (0.56.0 sprint)
    ("owner", "my_lot"): 62,  # 83 before 0.54.0, 56 now
    ("board", "home"): 199,  # 0.55.0: 193 now (0.56.0 sprint)
    ("board", "my_items"): 168,  # 0.55.0: 162 now (0.56.0 sprint)
    ("board", "my_account"): 231,  # 0.55.0: 225 now (0.56.0 sprint)
    # D147: + the fund strip before the books start (the typed cash book, a
    # fixed dozen queries, never one per home): 170 -> 189.
    ("board", "finance_overview"): 221,  # 0.55.0: 215 now (0.56.0 sprint)
    ("board", "people"): 178,  # 0.55.0: 172 now (0.56.0 sprint)
    ("board", "my_lot"): 174,  # 0.55.0: 168 now (0.56.0 sprint)
    ("manager", "home"): 89,  # 108 before 0.54.0, 83 now
    ("manager", "my_items"): 69,  # 88 before 0.54.0, 63 now
    ("manager", "finance_overview"): 124,  # 0.55.0: 118 now (0.56.0 sprint)
    ("manager", "people"): 69,  # 88 before 0.54.0, 63 now
    ("sysadmin", "home"): 60,  # 74 before 0.54.0, 54 now
    ("sysadmin", "my_items"): 36,  # 46 before 0.54.0, 30 now
    ("sysadmin", "people"): 36,  # 46 before 0.54.0, 30 now
}


@pytest.fixture
def community():
    lots = [LotFactory() for _ in range(6)]
    return {
        "lots": lots,
        "owner": make_member(lots=[lots[0]]),
        "board": make_member(board=True, lots=[lots[1]]),
        "manager": make_member(roles=[Role.MANAGER]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }


def _queries(client, page) -> tuple[int, int]:
    with CaptureQueriesContext(connection) as ctx:
        response = client.get(reverse(page))
    return response.status_code, len(ctx.captured_queries)


def _measure(client, community) -> dict:
    out = {}
    for (role, page), _budget in BUDGETS.items():
        client.force_login(community[role])
        client.get(reverse(page))  # first visit of the session: setup, zones
        out[(role, page)] = _queries(client, page)
    return out


def test_pages_stay_within_their_query_budget(client, community):
    over = {}
    measured = _measure(client, community)
    for key, (status, n) in measured.items():
        assert status in (200, 403), (key, status)
        if n > BUDGETS[key]:
            over[key] = n
    assert not over, f"over budget (role, page) -> queries: {over}"


def test_the_menu_and_my_items_do_not_grow_with_the_community(client, community):
    """No query per home, owner or menu entry: more homes and owners cost
    the board member's dashboard nothing."""
    client.force_login(community["board"])
    client.get(reverse("home"))
    _status, few = _queries(client, "home")
    for _ in range(8):
        make_member(lots=[LotFactory()], mfa=False)
    _status, more = _queries(client, "home")
    assert more <= few + 2


def test_settings_shared_by_everyone_are_read_once_per_page(client, community):
    """Features, governing rules and the security level: read once per page
    however many menu entries, counts and items ask (twice at most: the
    dashboard records the visit, and a write reads them again)."""
    client.force_login(community["board"])
    client.get(reverse("home"))
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(reverse("home")).status_code == 200
    sqls = [q["sql"] for q in ctx.captured_queries]
    assert sum('FROM "core_featuresetting"' in s for s in sqls) <= 2
    assert sum('FROM "community_governingrule"' in s for s in sqls) <= 3
    assert sum('FROM "core_securitylevelchange"' in s for s in sqls) <= 2


# --- core.request_cache ------------------------------------------------------------------


def test_nothing_is_remembered_outside_a_request():
    calls = []
    assert request_cache.remember("k", lambda: calls.append(1) or len(calls)) == 1
    assert request_cache.remember("k", lambda: calls.append(1) or len(calls)) == 2
    assert not request_cache.active()


def _in_request(method="GET", inner=None):
    seen = {}

    def view(request):
        seen["active"] = request_cache.active()
        if inner:
            inner(seen)
        return "response"

    from django.test import RequestFactory

    request = getattr(RequestFactory(), method.lower())("/")
    result = request_cache.RequestCacheMiddleware(view)(request)
    return result, seen


def test_a_page_remembers_until_it_ends_and_the_next_page_reads_again():
    calls = []

    def compute():
        calls.append(1)
        return len(calls)

    def inner(seen):
        seen["first"] = request_cache.remember("k", compute)
        seen["second"] = request_cache.remember("k", compute)

    _r, seen = _in_request(inner=inner)
    assert seen == {"active": True, "first": 1, "second": 1}
    _r, seen = _in_request(inner=inner)
    assert seen["first"] == 2  # a new page reads it again
    assert not request_cache.active()


def test_a_form_sent_always_reads_the_database():
    calls = []

    def inner(seen):
        seen["a"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))
        seen["b"] = request_cache.remember("k", lambda: calls.append(1) or len(calls))

    _r, seen = _in_request("POST", inner=inner)
    assert seen == {"active": False, "a": 1, "b": 2}


def test_any_write_in_the_page_drops_what_it_remembered(community):
    from community import rules
    from community import services as community_services
    from core.policy import SYSTEM

    def inner(seen):
        seen["before"] = rules.rule("help.welcome_days")
        community_services.set_rule(
            key="help.welcome_days", value="7", citation="Test only", actor=SYSTEM
        )
        seen["after"] = rules.rule("help.welcome_days")

    _r, seen = _in_request(inner=inner)
    assert seen["before"] != 7
    assert seen["after"] == 7


def test_each_login_has_its_own_entries(community):
    """Per-login values (the authenticator check) are keyed by the login, so
    two people never share one, even inside one request."""
    from accounts.auth import has_strong_authenticator

    no_mfa = make_member(mfa=False)

    def inner(seen):
        seen["owner"] = has_strong_authenticator(community["owner"])
        seen["no_mfa"] = has_strong_authenticator(no_mfa)

    _r, seen = _in_request(inner=inner)
    assert seen["owner"] is True and seen["no_mfa"] is False

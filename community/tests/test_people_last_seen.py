"""Board -> People: the Login column shows the last-seen date (owner 2026-12-12).

The Login column became "Last seen": "Active" became when they last signed
in ("Today", "Yesterday", "3 days ago" up to two weeks, then the date, the
exact time on hover); never signed in stays "Not yet"; a login switched off
stays "Switched off". The person page says the same. The page
stays board-only (test_people_homes_roles.test_people_stays_board_only).
Synthetic data only.
"""

import datetime
import re

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, PersonFactory, make_member

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _poc_seat_rules(settings):
    settings.BOARD_SEAT_SECOND_APPROVAL = False


def _row(html, name):
    for row in re.findall(r"<tr>.*?</tr>", html, re.S):
        if f">{name}</a>" in row:
            return row
    raise AssertionError(f"no row for {name}")


def _cell(row):
    m = re.search(r'data-testid="login-last-seen">(.*?)</td>', row, re.S)
    assert m, row
    return m.group(1)


@pytest.fixture
def world():
    w = {"board": make_member(board=True, lots=[LotFactory()])}
    seen = make_member(lots=[LotFactory()])
    seen.person.display_name = "Avery Seen"
    seen.person.save(update_fields=["display_name"])
    when = timezone.now() - datetime.timedelta(days=3)
    get_user_model().objects.filter(pk=seen.pk).update(last_login=when)
    w["when"] = when
    w["seen"] = seen
    never = make_member(lots=[LotFactory()])
    never.person.display_name = "Blake Never"
    never.person.save(update_fields=["display_name"])
    get_user_model().objects.filter(pk=never.pk).update(last_login=None)
    w["never"] = never
    off = make_member(lots=[LotFactory()])
    off.person.display_name = "Casey Off"
    off.person.save(update_fields=["display_name"])
    get_user_model().objects.filter(pk=off.pk).update(last_login=when, is_active=False)
    w["off"] = off
    w["nologin"] = PersonFactory(display_name="Dana Nologin")
    return w


def test_login_column_shows_last_seen_date(client, world):
    client.force_login(world["board"])
    html = client.get(reverse("people")).content.decode()
    assert ">Active<" not in html
    assert "<th>Last seen</th>" in html and "<th>Login</th>" not in html
    seen = _cell(_row(html, "Avery Seen"))
    assert ">3 days ago<" in seen
    on = timezone.localtime(world["when"])
    assert f'title="Last signed in {on:%b} {on.day}, {on.year},' in seen
    assert "Not yet" in _cell(_row(html, "Blake Never"))  # a login never used
    assert "Not yet" in _cell(_row(html, "Dana Nologin"))  # no login at all
    off = _cell(_row(html, "Casey Off"))
    assert "Switched off" in off and "Last seen" not in off


def test_person_page_shows_last_seen(client, world):
    client.force_login(world["board"])
    html = client.get(reverse("person_detail", args=[world["seen"].person.pk])).content.decode()
    assert ">3 days ago</span>." in html and "Last seen:" in html
    html = client.get(reverse("person_detail", args=[world["never"].person.pk])).content.decode()
    assert "Not signed in yet." in html


@pytest.mark.parametrize("role", [None, Role.MANAGER], ids=["owner", "manager"])
def test_last_seen_not_shown_outside_the_board(client, world, role):
    user = make_member(roles=[role]) if role else make_member(lots=[LotFactory()])
    client.force_login(user)
    assert client.get(reverse("people")).status_code in (403, 404)
    detail = client.get(reverse("person_detail", args=[world["seen"].person.pk]))
    assert detail.status_code in (403, 404)
    assert b"Last seen" not in detail.content


@pytest.mark.parametrize(
    ("days_back", "words"),
    [(0, "Today"), (1, "Yesterday"), (2, "2 days ago"), (13, "13 days ago")],
    ids=["today", "yesterday", "2-days", "13-days"],
)
def test_last_seen_words_recent(days_back, words):
    from core.templatetags.portal import last_seen

    noon = timezone.localtime().replace(hour=12, minute=0, second=0, microsecond=0)
    assert last_seen(noon - datetime.timedelta(days=days_back)) == words


def test_last_seen_older_is_the_date_and_never_is_blank():
    from core.templatetags.portal import last_seen

    old = timezone.make_aware(datetime.datetime(2025, 10, 3, 9, 0))
    assert last_seen(old) == "Oct 3, 2025"
    assert last_seen(None) == ""

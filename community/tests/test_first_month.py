"""The first month in an office (issue 697): one short list for each office on Getting started,
one line on the dashboard while the office is new; how-tos found in Search and opened on a page
of their own. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

from community import checklist, first_month, howtos, services
from community.models import BoardSeat, HelpMark, Office, Person, Role
from community.tests.factories import LotFactory, days_ago, make_member
from core import policy, search
from core.policy import SYSTEM
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _office(user, office, since=None):
    with system_access("t"):
        person = Person.objects.get(user=user)
    services.record_office(
        person=person, office=office, start_date=since or timezone.localdate(), actor=SYSTEM
    )


def _who(user):
    return [f.who for f in first_month.lists(user)]


@pytest.mark.parametrize("office", [Office.PRESIDENT, Office.TREASURER, Office.SECRETARY])
def test_each_office_gets_its_own_list(client, office):
    user = make_member(board=True, lots=[LotFactory()])
    assert _who(user) == ["board"]
    _office(user, office)
    policy_user = type(user).objects.get(pk=user.pk)
    assert _who(policy_user) == [office.value]
    client.force_login(policy_user)
    page = client.get(reverse("getting_started")).content.decode()
    assert page.index(f'data-testid="first-month-{office.value}"') < page.index("Your steps")
    for step in first_month.lists(policy_user)[0].steps:
        assert client.get(step.url.partition("#")[0], follow=True).status_code == 200, step.key


def test_two_offices_get_both_lists():
    user = make_member(board=True)
    _office(user, Office.TREASURER)
    _office(user, Office.SECRETARY)
    assert _who(type(user).objects.get(pk=user.pk)) == ["treasurer", "secretary"]


def test_a_reviewer_without_a_home_gets_a_list_and_opens_every_page(client):
    user = make_member(roles=[Role.ARC_REVIEWER])
    client.force_login(user)
    page = client.get(reverse("getting_started"))
    assert (
        page.status_code == 200 and "Your first month as an ARC reviewer" in page.content.decode()
    )
    assert "Your steps" not in page.content.decode()
    for step in first_month.lists(user)[0].steps:
        assert client.get(step.url, follow=True).status_code == 200, step.key
    assert 'data-testid="help-tile-first-month"' in client.get(reverse("help")).content.decode()


def test_a_list_ends_when_its_steps_are_done(client):
    user = make_member(roles=[Role.ARC_REVIEWER])
    client.force_login(user)
    for step in first_month.lists(user)[0].steps:
        client.post(reverse("getting_started"), {"action": step.action})
    assert first_month.lists(user) == []
    assert (
        'data-testid="first-month-done"' in client.get(reverse("getting_started")).content.decode()
    )
    assert HelpMark.objects.filter(user=user, key__startswith="fm_arc_").count() == 3


def test_an_unknown_step_is_refused_and_owners_have_no_list(client):
    owner = make_member(lots=[LotFactory()])
    assert first_month.lists(owner) == [] and first_month.dashboard_line(owner) is None
    with pytest.raises(ValueError):
        checklist.act(owner, "seen_fm_treasurer_nothing")


def test_a_step_the_office_may_not_open_is_left_out(monkeypatch):
    user = make_member(board=True)
    real = policy.can
    monkeypatch.setattr(policy, "can", lambda u, p, *a: p != "finance.view" and real(u, p, *a))
    keys = [s.key for s in first_month.lists(user)[0].steps]
    assert "fm_board_money" not in keys and "fm_board_agenda" in keys


def test_the_dashboard_says_so_while_the_office_is_new_and_can_be_hidden(client):
    user = make_member(board=True, lots=[LotFactory()])  # on the board for 200 days
    assert first_month.dashboard_line(user) is None
    _office(user, Office.TREASURER, since=days_ago(3))
    user = type(user).objects.get(pk=user.pk)
    line = first_month.dashboard_line(user)
    assert line["title"] == "Your first month as treasurer" and line["done"] == 0
    client.force_login(user)
    client.post(reverse("ui_mode"), {"mode": "board", "next": "/"})
    assert 'data-testid="first-month-line"' in client.get("/").content.decode()
    client.post(reverse("getting_started"), {"action": "hide_first_month"})
    assert 'data-testid="first-month-line"' not in client.get("/").content.decode()
    assert first_month.lists(user)  # still on Getting started


def _term(user, start, end=None):
    with system_access("t"):
        person = Person.objects.get(user=user)
        BoardSeat.objects.create(
            person=person, seat_type="owner_elected", term_start=start, ended_on=end,
            end_reason="term_expired" if end else "",
        )  # fmt: skip


@pytest.mark.parametrize("gap", [1, 40])
def test_another_term_right_after_the_last_is_no_first_month(gap):
    """#785: re-elected, they are not new; back after a break, they are."""
    user = make_member(lots=[LotFactory()])
    _term(user, days_ago(700), days_ago(5 + gap))
    _term(user, days_ago(5))
    line = first_month.dashboard_line(type(user).objects.get(pk=user.pk))
    assert (line is None) is (gap == 1)


def test_a_new_role_shows_its_first_month_also_when_the_seat_was_renewed_since():
    user = make_member(lots=[LotFactory()])
    _term(user, days_ago(700), days_ago(5))
    _term(user, days_ago(5))
    _office(user, Office.TREASURER, since=days_ago(20))
    line = first_month.dashboard_line(type(user).objects.get(pk=user.pk))
    assert line["title"] == "Your first month as treasurer"


# --- How-tos in Search ---------------------------------------------------------------------------


def _titles(user, q):
    return [r.title for a in search.search(user, q) if a.area.key == "howtos" for r in a.results]


def test_every_howto_is_found_by_its_own_title():
    from community.assistant import search_howtos

    everything = list(howtos.all_howtos())
    assert [h.title for h in everything if h not in search_howtos(h.title, everything)] == []


@pytest.mark.parametrize(
    ("asked", "title"),
    [
        ("approve invoice", "Approve an invoice"),
        ("how do I approve an invoice", "Approve an invoice"),
        ("add vendor", "Add a vendor"),
        ("budget 2027", "Prepare next year's budget"),
        ("cancel meeting", "Cancel or move a board meeting"),
        ("waive late fee", "Waive a late fee"),
        ("resign", "Leave the board, or have someone cover while you are away"),
    ],
)
def test_the_board_finds_the_howto_by_the_words_of_the_task(asked, title):
    assert title in _titles(make_member(board=True), asked)


def test_owners_find_and_open_only_what_they_can_do(client):
    owner = make_member(lots=[LotFactory()])
    assert "Approve an invoice" not in _titles(owner, "approve invoice")
    assert "Add a passkey or change how you sign in" in _titles(owner, "passkey")
    client.force_login(owner)
    assert client.get(reverse("howto", args=["approve-an-invoice"])).status_code == 404
    assert client.get(reverse("howto", args=["nothing-like-it"])).status_code == 404


def test_a_howto_page_shows_its_steps_and_its_button(client):
    client.force_login(make_member(board=True))
    page = client.get(reverse("howto", args=["approve-an-invoice"])).content.decode()
    assert "<ol>" in page and "<strong>Before you approve</strong>" in page
    assert f'href="{reverse("invoices")}"' in page

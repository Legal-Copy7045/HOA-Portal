"""The finance pages of D-PAGES-0242 (issue #862): a bank line is never coded by a choice
nobody made, and the close page and the finance tabs fit who is looking."""

from __future__ import annotations

import datetime
import re

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from ledger.books import coding
from ledger.books.models import CodingRule, GLEntry
from ledger.tests.test_books import OCT, _cat, _line, w  # noqa: F401

pytestmark = pytest.mark.django_db
DAY = datetime.date(2026, 10, 9)


def _selects(html: str) -> list[str]:
    return re.findall(r'<select[^>]*name="category"[^>]*>.*?</option>', html, re.S)


@pytest.mark.parametrize("page", ["books_close", "books_coding"])
def test_a_bank_line_starts_with_no_category_chosen(client, w, page):  # noqa: F811
    _line(w["op"], DAY, -4200, "RIVERBEND ELECTRIC 100926")
    client.force_login(w["board"])
    html = client.get(reverse(page) + f"?period={OCT}").content.decode()
    selects = _selects(html)
    assert selects
    for select in selects:
        assert "required" in select and '<option value="">Choose a category</option>' in select
    assert "selected" not in "".join(selects)


def test_coding_without_a_category_is_refused_and_books_nothing(client, w):  # noqa: F811
    line = _line(w["op"], DAY, -4200, "RIVERBEND ELECTRIC")
    client.force_login(w["board"])
    done = client.post(
        reverse("books_action"), {"action": "code", "line": line.pk, "category": ""}, follow=True
    )
    assert "Choose a category." in done.content.decode()
    assert not GLEntry.objects.exists() and line in coding.unhandled_lines()
    done = client.post(
        reverse("books_coding"),
        {"action": "rule", "contains": "RIVERBEND", "sign": "out", "category": ""},
        follow=True,
    )
    assert "Choose a category." in done.content.decode() and not CodingRule.objects.exists()


def test_what_people_coded_before_is_said_and_never_chosen(client, w):  # noqa: F811
    before = _line(w["op"], datetime.date(2026, 10, 2), -4000, "RIVERBEND ELECTRIC 1")
    coding.code_line(before, _cat("utilities"), actor=w["board"])
    _line(w["op"], DAY, -4200, "RIVERBEND ELECTRIC 2")
    client.force_login(w["board"])
    for page in ("books_close", "books_coding"):
        html = client.get(reverse(page) + f"?period={OCT}").content.decode()
        said = html.split('data-testid="coded-before"', 1)[1].split("</p>", 1)[0]
        assert _cat("utilities").name in said
        assert "selected" not in "".join(_selects(html))


def test_nothing_is_said_when_lines_like_it_went_two_ways_or_name_nobody(w):  # noqa: F811
    for n, key in ((1, "utilities"), (2, "bank_fees")):
        line = _line(w["op"], datetime.date(2026, 10, n), -4000, f"RIVERBEND ELECTRIC {n}")
        coding.code_line(line, _cat(key), actor=w["board"])
    bare = _line(w["op"], datetime.date(2026, 10, 3), -900, "CHECK 1001")
    coding.code_line(bare, _cat("bank_fees"), actor=w["board"])
    refund = _line(w["op"], DAY, 4000, "RIVERBEND ELECTRIC 3")  # money in: another thing
    waiting = [
        _line(w["op"], DAY, -4200, "RIVERBEND ELECTRIC 4"),
        _line(w["op"], DAY, -900, "CHECK 1002"),
        refund,
    ]
    coding.mark_coded_before(waiting)
    assert [line.coded_before for line in waiting] == ["", "", ""]


def test_only_who_can_set_up_the_books_is_offered_it(client):
    board, auditor = make_member(board=True), make_member(roles=[Role.AUDITOR])
    url = reverse("books_close") + f"?period={OCT}"
    client.force_login(board)
    assert ">Set up the books</a>" in client.get(url).content.decode()
    client.force_login(auditor)
    html = client.get(url).content.decode()
    assert 'data-testid="books-setup-first"' in html and 'data-testid="books-setup-who"' in html
    assert ">Set up the books</a>" not in html


def test_the_finance_tabs_have_invoices(client, w):  # noqa: F811
    client.force_login(w["board"])
    for page in ("ledger_home", "invoices"):
        html = client.get(reverse(page)).content.decode()
        tabs = html.split('aria-label="Finance">', 1)[1].split("</nav>", 1)[0]
        assert f'href="{reverse("invoices")}"' in tabs
        assert ('aria-current="page">Invoices<' in tabs) is (page == "invoices")


def test_a_category_no_longer_offered_is_not_named_and_still_counts(w):  # noqa: F811
    old = _cat("utilities")
    coding.code_line(
        _line(w["op"], datetime.date(2026, 10, 2), -4000, "RIVERBEND ELECTRIC 1"),
        old,
        actor=w["board"],
    )
    line = _line(w["op"], DAY, -4200, "RIVERBEND ELECTRIC 2")
    coding.mark_coded_before([line])
    assert line.coded_before == old.name
    type(old).objects.filter(pk=old.pk).update(active=False)
    coding.mark_coded_before([line])
    assert line.coded_before == ""
    # Two ways before, one of them retired: still two ways.
    coding.code_line(line, _cat("bank_fees"), actor=w["board"])
    again = _line(w["op"], DAY, -4300, "RIVERBEND ELECTRIC 3")
    coding.mark_coded_before([again])
    assert again.coded_before == ""

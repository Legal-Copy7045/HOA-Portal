"""Bank balances on the Finance overview (the owner: "The finance overview
should show the amount in the bank accounts here").

One tile per bank account in the books: the newest balance the bank
reported (SimpleFIN feed or the newest committed statement import's closing
balance), the books' own balance today, and a difference note against the
books on the bank figure's date. Read only; who sees it is unchanged."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.policy import SYSTEM
from ledger import bank_position
from ledger.bankfeeds.models import SimpleFINAccount, StatementImport
from ledger.books import funds, journal
from ledger.books.models import Fund
from ledger.models import AccountingSetup, BankBalance, BankConnection

pytestmark = pytest.mark.django_db

TODAY = timezone.localdate()
START = TODAY - datetime.timedelta(days=90)
FEED_DAY = TODAY - datetime.timedelta(days=1)
STATEMENT_DAY = TODAY.replace(day=1) - datetime.timedelta(days=1)
EXTERNAL_ID = "SF-ACT-55551234560101"


def _day(d: datetime.date) -> str:
    text = f"{d:%b} {d.day}"
    return text if d.year == TODAY.year else f"{text}, {d.year}"


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    setup = AccountingSetup.get()
    setup.opening_cash_on = START
    setup.opening_cash_cents = 600000
    setup.save()
    from ledger.bankfeeds.models import FeedConnection

    source = FeedConnection.objects.create(
        name="SimpleFIN", provider="simplefin", credential="simplefin"
    )
    op = BankConnection.objects.create(
        provider="simplefin",
        feed=source,
        display_name="Operating checking",
        account_last_four="0101",
        external_account_id=EXTERNAL_ID,
        created_by=board,
    )
    rs = BankConnection.objects.create(
        provider="file", display_name="Reserve savings", account_last_four="0202", created_by=board
    )
    funds.save_account(
        op, fund=Fund.OPERATING, is_primary=True, opening_balance_cents=100000, actor=SYSTEM
    )
    funds.save_account(rs, fund=Fund.RESERVE, opening_balance_cents=500000, actor=SYSTEM)
    features.set_feature("bank_feeds", True, actor=board)
    return {"board": board, "op": op, "rs": rs}


def _feed(cents, day=FEED_DAY):
    from ledger.bankfeeds.models import FeedConnection

    SimpleFINAccount.objects.update_or_create(
        feed=FeedConnection.objects.get(credential="simplefin"),
        external_id=EXTERNAL_ID,
        defaults={
            "name": "Checking",
            "last_four": "0101",
            "balance_cents": cents,
            "balance_on": day,
        },
    )


def _statement(w, conn, cents, day=STATEMENT_DAY, status="committed"):
    imp = StatementImport.objects.create(
        connection=conn,
        kind="ofx",
        status=status,
        period_start=day.replace(day=1),
        period_end=day,
        closing_cents=cents,
        uploaded_by=w["board"],
    )
    BankBalance.objects.create(
        connection=conn, as_of=day, balance_cents=cents, source="ofx", statement_import=imp
    )
    return imp


def _tiles(client, user):
    client.force_login(user)
    response = client.get(reverse("finance_overview"))
    assert response.status_code == 200
    rows = {r["name"]: r for r in response.context["bank"]["accounts"]}
    return response, rows


def test_feed_balance_is_the_headline_with_its_date(client, w):
    _feed(100000)
    _statement(w, w["op"], 99000, day=STATEMENT_DAY)  # older than the feed
    response, rows = _tiles(client, w["board"])
    op = rows["Operating checking"]
    assert op["bank"].cents == 100000 and op["bank"].source == bank_position.FEED
    html = response.content.decode()
    assert f"In the bank: Bank feed, {_day(FEED_DAY)}" in html
    assert "$1,000.00" in html and "Operating fund" in html


def test_statement_closing_balance_when_there_is_no_feed(client, w):
    _statement(w, w["rs"], 500000)
    response, rows = _tiles(client, w["board"])
    rs = rows["Reserve savings"]
    assert rs["bank"].source == bank_position.STATEMENT and rs["bank"].cents == 500000
    assert f"Statement to {_day(STATEMENT_DAY)}" in response.content.decode()
    # A newer statement than the feed wins.
    _feed(100000, day=STATEMENT_DAY - datetime.timedelta(days=10))
    _statement(w, w["op"], 100000, day=STATEMENT_DAY)
    assert bank_position.bank_figure(w["op"]).source == bank_position.STATEMENT


def test_an_import_not_committed_is_not_a_bank_figure(w):
    _statement(w, w["rs"], 123, status="preview")
    assert bank_position.statement_figure(w["rs"]) is None


def test_neither_says_so_and_links_to_connect_or_import(client, w):
    response, rows = _tiles(client, w["board"])
    assert rows["Reserve savings"]["bank"] is None
    html = response.content.decode()
    assert "No balance from the bank yet" in html
    assert reverse("bank_connect") in html
    assert reverse("bank_feed") + "#import-statement" in html
    assert 'data-testid="bank-total"' not in html


def test_difference_shown_against_the_books_on_the_bank_date(client, w):
    _feed(90000)  # the books say $1,000.00
    response, rows = _tiles(client, w["board"])
    op = rows["Operating checking"]
    assert op["difference"] == -10000
    html = response.content.decode()
    assert "Differs from the books by $100.00: reconcile" in html
    url = reverse("books_workbench", args=[w["op"].pk]) + f"?period={FEED_DAY:%Y-%m}"
    assert url in html
    assert client.get(url).status_code == 200


def test_no_difference_when_bank_and_books_agree(client, w):
    _feed(100000)
    _statement(w, w["rs"], 500000)
    response, rows = _tiles(client, w["board"])
    assert rows["Operating checking"]["difference"] == 0
    assert rows["Reserve savings"]["difference"] == 0
    html = response.content.decode()
    assert 'data-testid="bank-difference"' not in html
    # Both known: the total across accounts, by fund.
    assert response.context["bank"]["total"]["cents"] == 600000
    assert 'data-testid="bank-total"' in html and "$6,000.00" in html


def test_books_balance_comes_from_the_books_function(client, w, monkeypatch):
    _feed(100000)
    real = journal.reconcile_account
    calls = []

    def spy(setup, as_of, items=None):
        calls.append((setup.connection_id, as_of))
        rec = real(setup, as_of, items)
        rec.book_cents = 4242
        return rec

    monkeypatch.setattr(journal, "reconcile_account", spy)
    response, rows = _tiles(client, w["board"])
    assert rows["Operating checking"]["books"] == 4242
    assert (w["op"].pk, TODAY) in calls and (w["op"].pk, FEED_DAY) in calls
    assert "In the books today: $42.42" in response.content.decode()
    # And against the books' figure on the bank's date.
    assert rows["Operating checking"]["difference"] == 100000 - 4242


def test_only_the_last_four_digits_appear(client, w):
    _feed(100000)
    response, _rows = _tiles(client, w["board"])
    html = response.content.decode()
    assert "Operating checking ··0101" in html and "Reserve savings ··0202" in html
    assert EXTERNAL_ID not in html and "5555123456" not in html


def test_read_only_no_writes(client, w):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    _feed(90000)
    client.force_login(w["board"])
    with CaptureQueriesContext(connection) as ctx:
        bank_position.accounts(client.get(reverse("finance_overview")).wsgi_request)
    writes = [
        q["sql"]
        for q in ctx.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
        and "bank" in q["sql"].lower()
    ]
    assert writes == []


def test_authorization_is_unchanged(client, w):
    _feed(100000)
    manager = make_member(roles=[Role.MANAGER])
    auditor = make_member(roles=[Role.AUDITOR])
    response, rows = _tiles(client, manager)
    assert rows["Operating checking"]["books"] == 100000
    html = response.content.decode()
    assert reverse("bank_feed") + "#import-statement" in html  # the manager imports
    assert reverse("bank_connect") not in html.split("<h1>")[1]  # connecting is the board's
    response, rows = _tiles(client, auditor)
    html = response.content.decode()
    assert 'data-testid="bank-tiles"' in html and "No balance from the bank yet" in html
    body = html.split("<h1>")[1]
    assert reverse("bank_connect") not in body and "#import-statement" not in body
    for user in (make_member(lots=[LotFactory()]), make_member(roles=[Role.ARC_REVIEWER])):
        client.force_login(user)
        assert client.get(reverse("finance_overview")).status_code in (403, 404)


def test_switched_off_books_shows_no_bank_tiles(client, w):
    features.set_feature("books", False, actor=w["board"])
    client.force_login(w["board"])
    response = client.get(reverse("finance_overview"))
    assert response.context["bank"] == {}
    assert 'data-testid="bank-tiles"' not in response.content.decode()


def test_bank_tiles_stack_on_phones_with_44px_links():
    from pathlib import Path

    from django.conf import settings

    css = (Path(settings.BASE_DIR) / "static/css/site.css").read_text()
    assert ".grid-3.bank-tiles:has(> .stat) { grid-template-columns: minmax(0, 1fr); }" in css
    assert (
        ".link-row a, p.link-row > a { display: inline-flex; align-items: center; "
        "gap: .35rem; min-height: 44px; }"
    ) in css
    html = (Path(settings.BASE_DIR) / "templates/ledger/finance_overview.html").read_text()
    assert html.count('<p class="link-row small"><a ') == 3

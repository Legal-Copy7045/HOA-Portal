"""One menu place per page (owner 2026-12-02: "don't duplicate items on the
menu in different sections"). A page has one entry in one section of the
sidebar, and an overview never offers a page that another section of the
sidebar already lists (Vendors stays under Property and vendors, not also on
the Finance overview)."""

from __future__ import annotations

from core import navigation
from ledger import finance_overview


def _menu_sections() -> dict[str, str]:
    """url (with its query) -> the section it is listed in; fails on a page
    listed in two sections. A filtered twin (``?mine=1`` for one's own,
    ``?manage=1`` for the board's tools) is a different entry, and the menu
    already draws only one of a pair (D-MENUS)."""
    where: dict[str, str] = {}
    twice = []
    for title, rows in navigation.SECTIONS:
        for row in rows:
            name = row[1]
            if name in where and where[name] != title:
                twice.append((name, where[name], title))
            where.setdefault(name, title)
    assert not twice, twice
    return where


def test_no_page_is_listed_in_two_menu_sections():
    _menu_sections()


def test_the_finance_overview_offers_only_finance_pages():
    where = _menu_sections()
    elsewhere = [
        (card.label, where[card.url_name])
        for card in finance_overview.CARDS
        if card.url_name in where and where[card.url_name] != "Finance"
    ]
    assert not elsewhere, elsewhere


def test_vendors_is_under_property_and_vendors_only():
    assert _menu_sections()["vendors"] == "Property and vendors"
    assert all(card.url_name != "vendors" for card in finance_overview.CARDS)

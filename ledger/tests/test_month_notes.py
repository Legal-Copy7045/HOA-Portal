"""The Owner accounts page and the budget page say what the list of posted
months alone would hide: a home whose monthly charge was reversed and not
charged again, and a month posted ahead of an amount change (review of the
rest of the portal, 2026-12-25, issue 708)."""

import datetime

import pytest
from django.utils import timezone

from community.tests.factories import make_member, owned_lot
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import dues
from ledger import services as ledger
from ledger.books import funds
from ledger.models import LedgerEntry
from ledger.models_dues import RateSource

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    funds.ensure_default_categories()
    board = make_member(board=True)
    return {
        "board": board,
        "a": owned_lot(street_address="1 Alpha Way"),
        "b": owned_lot(street_address="2 Bravo Way"),
    }


def _rate(cents, month):
    dues._record(
        amount_cents=cents,
        effective_month=month,
        source=RateSource.RULE,
        citation="Board resolution 2026-01",
        actor=SYSTEM,
    )


def _month(today, period):
    return next(m for m in ledger.assessment_months(today) if m["value"] == period)


def test_a_month_as_posted_has_no_note(w):
    _rate(4000, datetime.date(2026, 1, 1))
    today = timezone.localdate()
    assert ledger.post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM) == 2
    row = _month(today, f"{today:%Y-%m}")
    assert row["posted"] and row["notes"] == []
    assert row["reversed_homes"] == 0 and row["old_amount_cents"] is None


def test_a_reversed_charge_is_named_until_the_home_is_charged_again(w):
    _rate(4000, datetime.date(2026, 1, 1))
    today = timezone.localdate()
    ledger.post_monthly_assessments(year=today.year, month=today.month, actor=SYSTEM)
    with system_access("test"):
        entry = LedgerEntry.objects.get(lot=w["a"], kind="assessment")
    ledger.reverse_entry(entry, reason="Posted in error", actor=SYSTEM)
    row = _month(today, f"{today:%Y-%m}")
    assert row["reversed_homes"] == 1
    (note,) = row["notes"]
    assert f"{today:%B %Y}" in note and "reversed on 1 home." in note
    assert "Charge back a cost" in note


def test_a_month_posted_ahead_of_an_amount_change_says_so(w):
    _rate(4000, datetime.date(2026, 1, 1))
    today = timezone.localdate()
    ahead = dues.add_months(today.replace(day=1), 1)
    ledger.post_monthly_assessments(year=ahead.year, month=ahead.month, actor=SYSTEM)
    _rate(5000, ahead)
    row = _month(today, f"{ahead:%Y-%m}")
    assert row["old_amount_cents"] == 4000 and row["amount_cents"] == 5000
    (note,) = row["notes"]
    assert f"{ahead:%B %Y} was posted at the old amount ($40.00" in note
    assert "$50.00" in note
    # Nothing moved by itself: the homes keep what was posted.
    with system_access("test"):
        amounts = set(
            LedgerEntry.objects.filter(kind="assessment", period=f"{ahead:%Y-%m}").values_list(
                "amount_cents", flat=True
            )
        )
    assert amounts == {4000}
    assert dues.posted_from(ahead) == [ahead]
    assert dues.posted_from(dues.add_months(ahead, 1)) == []


def test_the_owner_accounts_page_shows_the_note_to_the_board(w, client):
    _rate(4000, datetime.date(2026, 1, 1))
    today = timezone.localdate()
    ahead = dues.add_months(today.replace(day=1), 1)
    ledger.post_monthly_assessments(year=ahead.year, month=ahead.month, actor=SYSTEM)
    _rate(5000, ahead)
    client.force_login(w["board"])
    from django.urls import reverse

    page = client.get(reverse("ledger_home")).content.decode()
    assert 'data-testid="month-note"' in page
    assert "was posted at the old amount" in page

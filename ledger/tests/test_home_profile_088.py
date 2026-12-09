"""My account (owner 2026-12-08, 0.88.0): Upcoming charges show the next 90
days only, titled "Upcoming charges (next 90 days)"; a special assessment's
card shows the share and "N of M payments made - due monthly on the 7th",
with the schedule folded. Nothing changes in the ledger. Fictional data."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from community import services as community
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import services as ledger
from ledger import special_assessments as sa
from ledger.models import LedgerEntry

pytestmark = pytest.mark.django_db
NOW = datetime.datetime(2026, 11, 30, 15, tzinfo=datetime.UTC)
D = datetime.date


@pytest.fixture
def w():
    with time_machine.travel(NOW, tick=False):
        lots = [LotFactory(), LotFactory()]
        owners = [make_member(lots=[lot]) for lot in lots]
        board = make_member(board=True)
        community.set_rule(
            key="dues.monthly_cents", value="4500", citation="Decl (t)", actor=SYSTEM
        )
        community.set_rule(key="dues.due_day", value="1", citation="Decl (t)", actor=SYSTEM)
        sa.levy(
            title="Pond dredging",
            purpose="Dredge the pond",
            total_cents=10 * 2 * 2500,
            due_dates=[D(2026 + (11 + i) // 12, (11 + i) % 12 + 1, 7) for i in range(10)],
            resolution_ref="Resolution 2026-20",
            actor=board,
        )
        yield {"lots": lots, "owners": owners, "board": board}


# --- Upcoming charges (next 90 days) ----------------------------------------------------------


def test_only_the_next_90_days_are_listed_whatever_the_kind(w):
    with time_machine.travel(NOW, tick=False):
        rows = ledger.upcoming_within(0, lot_id=w["lots"][0].pk, days=90)
    end = D(2026, 11, 30) + datetime.timedelta(days=90)  # Feb 28, 2027
    assert rows and all(r.due_on <= end for r in rows)
    specials = [r.due_on for r in rows if r.kind == "special"]
    assert specials == [D(2026, 12, 7), D(2027, 1, 7), D(2027, 2, 7)]
    assert [r.due_on for r in rows if r.kind == "dues"] == [
        D(2026, 12, 1),
        D(2027, 1, 1),
        D(2027, 2, 1),
    ]
    # Nothing is posted by listing them.
    assert not LedgerEntry.objects.unscoped("t").filter(kind="special_assessment").exists()


def test_a_credit_is_drawn_down_as_before(w):
    with time_machine.travel(NOW, tick=False):
        rows = ledger.upcoming_within(-9500, lot_id=w["lots"][0].pk, days=90)
    assert [(r.kind, r.covered_by_credit) for r in rows[:3]] == [
        ("dues", True),
        ("special", True),
        ("dues", False),
    ]


def test_my_account_titles_it_and_lists_no_installment_past_90_days(client, w):
    client.force_login(w["owners"][0])
    with time_machine.travel(NOW, tick=False):
        page = client.get(reverse("my_account")).content.decode()
    assert "Upcoming charges (next 90 days)" in page
    table = page.split('data-testid="upcoming-title"', 1)[1].split("</table>", 1)[0]
    assert "Feb 7, 2027" in table and "Mar 7, 2027" not in table
    assert table.count("Pond dredging") == 3


# --- The special assessment's card -----------------------------------------------------------


def test_the_card_reads_n_of_m_payments_made_with_the_schedule_folded(client, w):
    client.force_login(w["owners"][0])
    with time_machine.travel(NOW, tick=False):
        page = client.get(reverse("my_account")).content.decode()
    card = page.split('data-testid="special-assessment"', 1)[1].split("</section>", 1)[0]
    assert "Your home&#x27;s share" in card or "Your home's share" in card
    progress = card.split('data-testid="special-progress"', 1)[1].split("</p>", 1)[0]
    assert "0 of 10 payments made" in progress
    assert "due monthly on the 7th" in progress
    assert "next $25.00 on" in progress
    schedule = card.split('data-testid="special-schedule"', 1)[1]
    assert "<summary>Show the schedule</summary>" in schedule
    assert schedule.count("$25.00") == 10


def test_another_homes_owner_sees_only_their_own_home(client, w):
    """Cross-owner: each owner's My account shows their own home's card and
    upcoming charges only (the levy is on both homes, each with its share)."""
    client.force_login(w["owners"][1])
    with time_machine.travel(NOW, tick=False):
        page = client.get(reverse("my_account")).content.decode()
    assert w["lots"][0].street_address not in page
    assert w["lots"][1].street_address in page


@pytest.mark.parametrize(
    ("dates", "words"),
    [
        ([D(2027, 1, 7), D(2027, 2, 7), D(2027, 3, 7)], "due monthly on the 7th"),
        ([D(2027, 1, 1), D(2027, 4, 1)], "due every 3 months on the 1st"),
        ([D(2027, 1, 22), D(2028, 1, 22)], "due yearly on January 22"),
        ([D(2027, 3, 2)], "due on Mar 2, 2027"),
        ([D(2027, 1, 7), D(2027, 2, 9)], ""),  # no single pattern: no words
        ([D(2027, 1, 23), D(2027, 2, 23)], "due monthly on the 23rd"),
        ([D(2027, 1, 11), D(2027, 2, 11)], "due monthly on the 11th"),
    ],
)
def test_cadence_in_plain_words(dates, words):
    assert sa.cadence(dates) == words


def test_progress_counts_paid_of_owed_and_names_the_next():
    rows = [
        {
            "number": 1,
            "due_on": D(2026, 10, 7),
            "amount_cents": 2500,
            "status": "before your ownership",
        },
        {"number": 2, "due_on": D(2026, 11, 7), "amount_cents": 2500, "status": "paid"},
        {"number": 3, "due_on": D(2026, 12, 7), "amount_cents": 2500, "status": "due"},
        {"number": 4, "due_on": D(2027, 1, 7), "amount_cents": 2500, "status": "upcoming"},
        {"number": 5, "due_on": D(2027, 2, 7), "amount_cents": 2500, "status": "cancelled"},
    ]
    out = sa.progress(rows)
    assert (out["paid_count"], out["owed_count"]) == (1, 3)
    assert out["next_unpaid"]["number"] == 3
    assert out["cadence"] == "due monthly on the 7th"

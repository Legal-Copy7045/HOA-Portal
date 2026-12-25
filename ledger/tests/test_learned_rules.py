"""The portal learns how to book bank lines (D-LEARN-RULES). Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from ledger.books import close, coding, learned_rules
from ledger.books.models import CodingRule, GLEntry
from ledger.tests import test_books
from ledger.tests.test_books import RUN_DAY, _cat, _line
from operations.standing_specs import CODING
from operations.tests.standing_helpers import turn_on

pytestmark = pytest.mark.django_db
w = test_books.w
NAME = "BRIGHTWATER ELECTRIC"


def allow(w, times=3, most=500_00):
    limits = {"times": times, "most_cents": most}
    return turn_on(CODING, by=w["board"], second=w["board2"], limits=limits)


def coded(w, *, days=(3, 10, 17), cents=(-2000, -2200, -2400), text=NAME, key="utilities"):
    for day, amount in zip(days, cents, strict=True):
        line = _line(w["op"], datetime.date(2026, 10, day), amount, text)
        coding.code_line(line, _cat(key), actor=w["manager"])


def test_after_three_times_the_portal_starts_a_narrow_rule(w):
    coded(w)
    assert learned_rules.learn() == 0  # off until the board turns it on
    allow(w)
    assert learned_rules.learn() == 1 and learned_rules.learn() == 0
    r = CodingRule.objects.get()
    assert r.created_by is None and r.connection == w["op"] and r.category.key == "utilities"
    assert (r.min_cents, r.max_cents) == (1500, 3000)
    near = _line(w["op"], datetime.date(2026, 10, 24), -2900, NAME)
    far = _line(w["op"], datetime.date(2026, 10, 25), -9900, NAME)
    coding.apply_rules()
    assert GLEntry.objects.filter(transaction=near, rule=r).exists()
    assert far in coding.unhandled_lines()  # unusual: a person books it


def test_the_daily_close_learns_first_and_books_with_it(w):
    allow(w)
    coded(w)
    line = _line(w["op"], datetime.date(2026, 10, 24), -2100, NAME)
    close.run(today=RUN_DAY)
    assert GLEntry.objects.filter(transaction=line, rule__isnull=False).exists()


@pytest.mark.parametrize(
    "change",
    [
        {"days": (3, 3, 10)},  # two days only
        {"cents": (-2000, -2200, -60000)},  # above the board's limit
        {"text": "ACH DEBIT PAYMENT"},  # names nobody
        {"key": "transfer"},
    ],
)
def test_what_isnt_clear_is_left_to_a_person(w, change):
    allow(w)
    coded(w, **change)
    assert learned_rules.learn() == 0


def test_a_name_booked_two_ways_teaches_nothing(w):
    allow(w)
    coded(w)
    coded(w, days=(20,), cents=(-2000,), key="bank_fees")
    assert learned_rules.learn() == 0


def test_a_rule_a_person_ended_stays_ended(w):
    allow(w)
    coded(w)
    learned_rules.learn()
    coding.end_rule(CodingRule.objects.get(), actor=w["board"])
    assert learned_rules.learn() == 0
    assert "(ended)" in learned_rules.recent()[0][1]


def test_the_board_gets_the_months_new_rules(w, django_capture_on_commit_callbacks):
    allow(w)
    coded(w)
    learned_rules.learn()
    later = timezone.localdate().replace(day=28) + datetime.timedelta(days=5)
    with django_capture_on_commit_callbacks(execute=True):
        assert learned_rules.send_summary(later) == 1
    assert any(NAME.casefold() in m.body.casefold() for m in mail.outbox)
    assert learned_rules.send_summary(later + datetime.timedelta(days=40)) == 0


def test_fewer_times_or_a_larger_amount_needs_the_board():
    old = {"times": 3, "most_cents": 100}
    assert learned_rules.loosens(old, {"times": 2, "most_cents": 100})
    assert learned_rules.loosens(old, {"times": 3, "most_cents": 101})
    assert not learned_rules.loosens(old, {"times": 4, "most_cents": 99})

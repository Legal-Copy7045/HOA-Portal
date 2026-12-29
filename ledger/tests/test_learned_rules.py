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


def test_a_services_top_ups_teach_nothing(w, monkeypatch):
    """They have a rule and limits of their own, also after the board ended it."""
    allow(w)
    coded(w)
    monkeypatch.setattr(learned_rules, "_top_ups", lambda: ["BRIGHTWATER"])
    assert learned_rules.learn() == 0


@pytest.mark.parametrize("what", ["top_up", "ended"])
def test_words_after_the_first_three_count_too(w, monkeypatch, what):
    """A learned rule holds three words; a top-up's or an ended rule may hold later ones."""
    allow(w)
    words = f"{NAME} AUTOPAY"
    coded(w, text=f"ACH {words}")
    if what == "top_up":
        monkeypatch.setattr(learned_rules, "_top_ups", lambda: [words])
    else:
        r = coding.save_rule(
            name="Electric",
            contains=words,
            sign="out",
            category=_cat("utilities"),
            apply_now=False,
            actor=w["board"],
        )
        coding.end_rule(r, actor=w["board"])
    assert learned_rules.learn() == 0


def test_money_a_person_put_in_the_other_fund_teaches_nothing(w):
    allow(w)
    for day in (3, 10, 17):
        line = _line(w["op"], datetime.date(2026, 10, day), -2000, NAME)
        coding.code_line(line, _cat("utilities"), fund="reserve", actor=w["manager"])
    assert learned_rules.learn() == 0


def test_lines_booked_late_count_by_the_banks_days(w, monkeypatch):
    """Lines of closed months are all booked on the first open day."""
    from ledger.books import periods

    allow(w)
    monkeypatch.setattr(periods, "open_date", lambda _day: datetime.date(2026, 11, 2))
    coded(w)
    assert {e.posted_on for e in GLEntry.objects.all()} == {datetime.date(2026, 11, 2)}
    assert learned_rules.learn() == 1


def test_the_months_list_goes_out_on_a_later_morning_and_once(w, monkeypatch):
    from core import delayed

    allow(w)
    coded(w)
    learned_rules.learn()
    told = []
    monkeypatch.setattr(delayed, "tell_board", lambda *a, **k: told.append(a))
    later = timezone.localdate().replace(day=28) + datetime.timedelta(days=9)
    assert learned_rules.send_summary(later) == 1
    assert learned_rules.send_summary(later + datetime.timedelta(days=1)) == 0
    assert len(told) == 1 and len(learned_rules.recent()) == 1


@pytest.mark.parametrize("state", ["draft", "pending_approval", "approved"])
@pytest.mark.parametrize("cents", [2200, 2350])
def test_a_line_naming_a_vendor_with_an_open_bill_is_left_to_a_person(w, state, cents):
    """Booked by a rule, the cost would be there twice once the bill is approved."""
    from operations.models import ExpenseCategory, Invoice, Vendor

    allow(w)
    coded(w)
    assert learned_rules.learn() == 1
    bill = Invoice.objects.create(
        vendor=Vendor.objects.create(name="Brightwater Electric"),
        number="E-1",
        invoice_date=datetime.date(2026, 10, 20),
        amount_cents=cents,
        category=ExpenseCategory.objects.create(code="5300", name="Electricity"),
        state=state,
        entered_by=w["manager"],
    )
    line = _line(w["op"], datetime.date(2026, 10, 24), -2200, NAME)
    coding.apply_rules()
    assert line in coding.unhandled_lines()
    Invoice.objects.filter(pk=bill.pk).update(state="void")
    coding.apply_rules()
    assert GLEntry.objects.filter(transaction=line, rule__isnull=False).exists()


def test_an_upload_not_entered_yet_keeps_its_vendors_line_from_the_rules(w):
    from operations.bill_models import BillReading

    allow(w)
    coded(w)
    learned_rules.learn()
    upload = BillReading.objects.create(
        state="read", proposal={"vendor_name": "Brightwater Electric"}, created_by=w["manager"]
    )
    line = _line(w["op"], datetime.date(2026, 10, 24), -2200, NAME)
    other = _line(w["op"], datetime.date(2026, 10, 25), -2200, "QUILLFEATHER PONDS")
    assert coding._vendor_bill_open([line, other]) == {line.pk}
    BillReading.objects.filter(pk=upload.pk).update(set_aside_at=timezone.now())
    assert coding._vendor_bill_open([line, other]) == set()


def test_money_in_teaches_nothing(w):
    """Owner payments booked by mistake: a rule would hide the next ones."""
    allow(w)
    coded(w, cents=(2000, 2200, 2400), key="other_income")
    assert learned_rules.learn() == 0

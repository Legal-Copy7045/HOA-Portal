"""Money when a recorded sale's day is corrected (D-SALE-MOVED-MONEY). Fictional data only."""

import datetime

import pytest

from community import sale_change
from community import services as community
from community.models import Account
from community.tests.factories import LONG_AGO, LotFactory, PersonFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services
from ledger.models import EntryKind, LedgerEntry
from ledger.tests.test_late_fee_auto import on_day, rule

pytestmark = pytest.mark.django_db
D = datetime.date


@pytest.fixture
def w():
    with on_day(2027, 3, 1):
        rule("dues.monthly_cents", 45_00)
        rule("dues.due_day", 1)
        rule("late_fee.cents", 25_00)
        rule("late_fee.grace_days", 15)
        board = make_member(board=True)
        lot = LotFactory(street_address="12 Juniper Court")
        make_member(lots=[lot], since=LONG_AGO)
        buyer = PersonFactory(display_name="Lee Okoro", email="lee.okoro@example.org")
    return {"board": board, "lot": lot, "buyer": buyer}


def sell(w, on):
    return community.transfer_lot(
        w["lot"], new_owners=[w["buyer"]], transfer_date=on, actor=w["board"]
    )


def bal(w):
    """Balance of the sellers' and of the buyers' account."""
    with system_access("t"):
        ids = list(Account.objects.filter(lot=w["lot"]).order_by("id").values_list("pk", flat=True))
    return [services.balance(w["lot"].pk, account=pk) for pk in ids]


def pay(w, cents, day, ref, **kw):
    return services.record_payment(
        lot=w["lot"], amount_cents=cents, received_on=day, reference=ref, actor=w["board"], **kw
    )


def close(w, month):
    from ledger.books.models import PeriodClose

    PeriodClose.objects.create(
        kind="month",
        period=f"2027-{month:02}",
        starts_on=D(2027, month, 1),
        ends_on=D(2027, month + 1, 1) - datetime.timedelta(days=1),
        how="manual",
    )


def months(*ms):
    for m in ms:
        with on_day(2027, m, 1):
            services.post_monthly_assessments(year=2027, month=m, actor=SYSTEM)


@pytest.mark.parametrize("to", [D(2027, 5, 20), None])
def test_sellers_check_comes_back_when_a_mistyped_sale_day_is_corrected(w, to):
    """Sale of May 20 typed as April 20: the seller's May check goes to the buyers with May.
    Corrected (or called off): both must come back."""
    months(4, 5)
    with on_day(2027, 5, 5):
        pay(w, 90_00, D(2027, 5, 5), "1001")
    assert bal(w) == [0]
    with on_day(2027, 5, 21):
        sell(w, D(2027, 4, 20))
    with on_day(2027, 5, 22):
        sale_change.change(w["lot"], to=to, expected=D(2027, 4, 20), actor=w["board"])
    assert bal(w) == [0, 0]


def test_buyers_check_fee_and_returned_fee_stay_with_the_buyers(w):
    rule("payments.check_fee_cents", 5_00)
    months(4)
    with on_day(2027, 4, 5):
        pay(w, 45_00, D(2027, 4, 5), "1001")
    before = bal(w)
    with on_day(2027, 4, 20):
        sell(w, D(2027, 4, 20))
    months(5)
    with on_day(2027, 5, 5):
        pay(w, 45_00, D(2027, 5, 5), "777")
    with on_day(2027, 5, 22):
        sale_change.change(w["lot"], to=None, expected=D(2027, 4, 20), actor=w["board"])
    assert bal(w)[0] == before[0] + 45_00  # May's dues only


def agree(w):
    """Balance, printed statement rows and the journal's receivable say the same, per home."""

    out = {}
    with system_access("t"):
        accounts = list(Account.objects.filter(lot=w["lot"]).order_by("id"))
        for a in accounts:
            total = services.balance(w["lot"].pk, account=a.pk)
            st = services.owner_statement(w["lot"].pk, a.opened_on, account=a.pk)
            per = services.period_statement(
                w["lot"].pk, a.opened_on, a.closed_on, account=a.pk, include_after_end=True
            )
            rows = services.statement_rows(st)
            assert st.balance == per.balance == total, a.number
            if rows:
                assert rows[-1].balance_cents == total, a.number
            out[a.number] = total
        book = sum(LedgerEntry.objects.filter(lot=w["lot"]).values_list("amount_cents", flat=True))
        assert book == services.balance(w["lot"].pk) == sum(out.values())
    return out


def test_many_changes_in_a_row_keep_balance_and_statement_together(w):
    rule("resale.capital_contribution_cents", 500_00)
    months(4)
    with on_day(2027, 4, 3):
        pay(w, 45_00, D(2027, 4, 3), "1001")
    with on_day(2027, 4, 20):
        community.transfer_lot(
            w["lot"],
            new_owners=[w["buyer"]],
            transfer_date=D(2027, 4, 20),
            actor=w["board"],
            contribution={"method": "closing", "check_reference": "4417"},
        )
    months(5)
    with on_day(2027, 5, 4):
        pay(w, 45_00, D(2027, 5, 4), "b-1")
        agree(w)
        pay_entry = LedgerEntry.objects.unscoped("t").get(
            kind=EntryKind.PAYMENT, amount_cents=-500_00
        )
        from ledger import accounting

        accounting.create_deposit(
            entry_ids=[pay_entry.pk], deposited_on=D(2027, 5, 4), actor=w["board"]
        )
    was = D(2027, 4, 20)
    for day, to in ((10, D(2027, 6, 5)), (12, D(2027, 5, 2)), (13, D(2027, 5, 11))):
        with on_day(2027, 5, day):
            sale_change.change(w["lot"], to=to, expected=was, actor=w["board"])
            was = to
    months(6)
    with on_day(2027, 6, 20):
        sale_change.change(w["lot"], to=None, expected=was, actor=w["board"])
        got = agree(w)
    seller, buyers = got.values()
    assert seller == 90_00  # May and June
    assert buyers == -(45_00 + 500_00)  # their own check, and the banked contribution


def test_a_returned_check_fee_of_the_buyers(w):
    from ledger import returned_checks

    rule("collections.returned_check_fee_cents", 30_00)
    months(4)
    with on_day(2027, 4, 3):
        pay(w, 45_00, D(2027, 4, 3), "1001")
    with on_day(2027, 4, 20):
        sell(w, D(2027, 4, 20))
    months(5)
    with on_day(2027, 5, 4):
        p = pay(w, 45_00, D(2027, 5, 4), "b-1")
    with on_day(2027, 5, 9):
        returned_checks.record(p, actor=w["board"])
    with on_day(2027, 5, 22):
        sale_change.change(w["lot"], to=None, expected=D(2027, 4, 20), actor=w["board"])
    assert bal(w) == [45_00, 30_00]


def test_a_payment_sent_in_the_moved_grace_days_is_never_late(w):
    """The board's list judges a moved month by the same day as the automatic late fee."""
    from unittest import mock

    months(5)
    with on_day(2027, 5, 10):
        sell(w, D(2027, 5, 1))
    with on_day(2027, 5, 22):
        sale_change.change(w["lot"], to=D(2027, 5, 25), expected=D(2027, 5, 1), actor=w["board"])
    seen = []
    with (
        on_day(2027, 6, 8),
        mock.patch(
            "payments.bank_status.paid_in_time",
            side_effect=lambda entry, cents, late_from, on: bool(seen.append(late_from)) or True,
        ),
    ):
        assert services.late_fee_candidates(year=2027, month=5) == []
    assert seen == [D(2027, 6, 7)]  # May 1 + 16 days, + the 21 days it came late


@pytest.mark.parametrize("closed", [False, True])
def test_a_banked_contribution_pays_the_moved_charge_before_an_open_month(w, closed):
    from ledger import accounting, allocation

    def april():
        with system_access("t"):
            left = allocation.state_as_of(w["lot"].pk, D(2027, 4, 30)).open
        return {pk: cents for pk, cents in left.items() if cents}

    rule("resale.capital_contribution_cents", 500_00)
    with on_day(2027, 4, 20):
        community.transfer_lot(
            w["lot"],
            new_owners=[w["buyer"]],
            transfer_date=D(2027, 4, 20),
            actor=w["board"],
            contribution={"method": "closing", "check_reference": "4417"},
        )
    months(5)
    with on_day(2027, 5, 4):
        paid = LedgerEntry.objects.unscoped("t").get(kind=EntryKind.PAYMENT, amount_cents=-500_00)
        accounting.create_deposit(entry_ids=[paid.pk], deposited_on=D(2027, 5, 4), actor=w["board"])
    if closed:
        close(w, 4)
    before = april()
    with on_day(2027, 5, 10):
        sale_change.change(w["lot"], to=D(2027, 4, 25), expected=D(2027, 4, 20), actor=w["board"])
        with system_access("t"):
            left = allocation.state_as_of(w["lot"].pk, D(2027, 5, 10)).open
            open_ = {
                LedgerEntry.objects.get(pk=pk).kind: cents
                for pk, cents in left.items()
                if cents > 0
            }
    assert april() == before == {}  # what April's aging says stays
    assert open_ == {EntryKind.ASSESSMENT: 45_00}


@pytest.mark.parametrize("closed", [False, True])
def test_a_month_moved_long_after_it_was_due_still_reaches_the_boards_list(w, closed):
    """The later late day may fall months on; every other month keeps its own window."""
    from ledger import late_fee_auto

    def listed(day):
        with on_day(2027, day.month, day.day):
            rows = late_fee_auto.rows(day)
        return [(r["entry"].period, r["entry"].moved_from_id is not None) for r in rows]

    other = LotFactory(street_address="14 Juniper Court")  # its May is just as open
    with on_day(2027, 3, 1):
        make_member(lots=[other], since=LONG_AGO)
    months(5)
    with on_day(2027, 5, 10):
        sell(w, D(2027, 5, 1))
    if closed:  # the moved charge is then posted on the day of the move
        close(w, 5)
    with on_day(2027, 6, 20):
        sale_change.change(w["lot"], to=D(2027, 5, 25), expected=D(2027, 5, 1), actor=w["board"])
    assert ("2027-05", True) not in listed(D(2027, 7, 5))
    assert listed(D(2027, 7, 6)) == [("2027-05", True)]


def test_the_payoff_page_counts_a_moved_months_fee_as_the_daily_job_does(w, settings, monkeypatch):
    """On hold on May 17, when the month fell late for the owners before them."""
    from ledger import collection_holds, late_fee_auto, payoff
    from operations.standing_specs import LATE_FEES
    from operations.tests.standing_helpers import turn_on

    settings.LEDGER_LATE_FEES_ENABLED = True
    months(5)
    with on_day(2027, 5, 10):
        sell(w, D(2027, 5, 1))
        turn_on(
            LATE_FEES,
            by=w["board"],
            second=make_member(board=True),
            limits={"fee_cents": 25_00, "homes": 5, "bank_days": 3},
        )
    with on_day(2027, 6, 20):
        sale_change.change(w["lot"], to=D(2027, 5, 25), expected=D(2027, 5, 1), actor=w["board"])
    monkeypatch.setattr(
        collection_holds.PastHolds, "cover", lambda _s, _l, _a, day: day == D(2027, 5, 17)
    )
    lot = w["lot"].pk
    with on_day(2027, 7, 1), system_access("t"):
        seller = Account.objects.filter(lot_id=lot).order_by("id").first().pk
        listed = payoff._late_fees(lot, seller, D(2027, 7, 1), D(2027, 7, 10), [])
    assert listed == [("Late fee", D(2027, 7, 6), 25_00)]
    with on_day(2027, 7, 6):
        assert [r["entry"].period for r in late_fee_auto.rows(D(2027, 7, 6))] == ["2027-05"]

"""Money paid ahead that runs short when the monthly amount rises (#674 points 2 and 3):
the owner reads how much, for which month and who collects it.
Fictional data only."""

from __future__ import annotations

import datetime
import html

import pytest
from django.urls import reverse

from community import services as community
from community.models import Account
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from ledger import dues, letters, prepaid_gap, services, statement_email
from ledger.models import LedgerEntry
from ledger.models_dues import RateSource

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 12, 15)
D = datetime.date
CITE = "Budget FY2028 (fictional)"


def _amount(cents: int, month: D) -> None:
    dues._record(
        amount_cents=cents,
        effective_month=month,
        source=RateSource.BUDGET,
        citation=CITE,
        actor=SYSTEM,
    )


def _pay_ahead(w, cents: int, lot=None, reference: str = "") -> None:
    services.record_payment(
        lot=lot or w["lot"],
        amount_cents=cents,
        received_on=D(2027, 12, 10),
        reference=reference or f"9{cents}",
        actor=w["board"],
    )


@pytest.fixture
def w():
    community.set_rule(key="dues.monthly_cents", value="4000", citation=CITE, actor=SYSTEM)
    community.set_rule(key="dues.due_day", value="1", citation=CITE, actor=SYSTEM)
    lot = LotFactory(street_address="43 Lakeview Way")
    out = {
        "board": make_member(board=True),
        "lot": lot,
        "owner": make_member(lots=[lot], since=D(2024, 1, 1)),
    }
    with system_access("t"):
        out["account"] = Account.objects.get(lot=lot, closed_on__isnull=True)
    services.post_monthly_assessments(year=2027, month=12, actor=SYSTEM)
    _pay_ahead(out, 4000)
    return out


def _gap(w):
    return prepaid_gap.gap_for(w["account"])


def test_the_exact_gap_is_known_when_the_new_amount_is_adopted(w):
    _pay_ahead(w, 12000)  # January to March at $40.00
    assert _gap(w) is None
    _amount(4100, D(2028, 1, 1))
    gap = _gap(w)
    assert (gap.short_cents, gap.covered_cents, gap.due_on) == (300, 3800, D(2028, 3, 1))
    text = gap.text()
    assert "rises from $40.00 to $41.00 in January 2028" in text
    assert "covers only $38.00 of March 2028, so $3.00 is left to pay by March 1, 2028." in text
    assert "yearly" not in text


def test_the_gap_stays_the_same_as_the_months_are_posted(w):
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    for month in (1, 2):
        services.post_monthly_assessments(year=2028, month=month, actor=SYSTEM)
        gap = prepaid_gap.gap_for(w["account"], D(2028, month, 5))
        assert (gap.short_cents, gap.due_on) == (300, D(2028, 3, 1))
    assert "rose from $40.00" in gap.text(D(2028, 2, 5))
    services.post_monthly_assessments(year=2028, month=3, actor=SYSTEM)
    assert prepaid_gap.gap_for(w["account"], D(2028, 3, 5)) is None  # an open charge now


@pytest.mark.parametrize(
    "ahead, new",
    [
        (12000, 4000),  # the same amount
        (12000, 3900),  # a cut never leaves a gap
        (12300, 4100),  # whole months at the new amount
        (0, 4100),  # nothing paid ahead
        (1500, 4100),  # a small credit: not the rise's doing
    ],
)
def test_no_gap_is_named_without_one(w, ahead, new):
    if ahead:
        _pay_ahead(w, ahead)
    _amount(new, D(2028, 1, 1))
    assert _gap(w) is None and prepaid_gap.line(w["account"]) == ""


def test_a_monthly_automatic_payment_collects_it_so_nothing_is_said(w, monkeypatch):
    from payments import autopay

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    monkeypatch.setattr(
        autopay, "state", lambda pk: autopay.State(status=autopay.ON, schedule=autopay.MONTHLY)
    )
    monkeypatch.setattr(autopay, "autopay_enabled", lambda: True)
    assert _gap(w) is None
    monkeypatch.setattr(autopay, "autopay_enabled", lambda: False)
    assert _gap(w) is not None  # automatic payments are switched off: nothing collects it


@pytest.mark.parametrize("covered", [True, False])
def test_a_yearly_payer_reads_that_the_yearly_payment_includes_it(w, monkeypatch, covered):
    from payments import autopay

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    monkeypatch.setattr(
        autopay, "state", lambda pk: autopay.State(status=autopay.ON, schedule=autopay.ANNUAL)
    )
    monkeypatch.setattr(autopay, "autopay_enabled", lambda: True)
    monkeypatch.setattr(autopay, "next_annual_date", lambda account, st: D(2028, 4, 1))
    monkeypatch.setattr(autopay, "covered_by_annual", lambda pk, period, st=None: covered)
    gap = _gap(w)
    if not covered:  # those months are still charged one by one
        assert gap is None
        return
    text = gap.text()
    assert "$3.00 is left to pay. You can pay it by March 1, 2028, or leave it: your yearly" in text
    assert "automatic payment on April 1, 2028 includes whatever the change left open" in text
    monkeypatch.setattr(autopay, "next_annual_date", lambda account, st: D(2028, 3, 1))
    assert _gap(w) is None  # the yearly payment starts with that month


def _yearly(monkeypatch, next_on):
    from payments import autopay

    st = autopay.State(status=autopay.ON, schedule=autopay.ANNUAL, method=object())
    monkeypatch.setattr(autopay, "state", lambda pk: st)
    monkeypatch.setattr(autopay, "autopay_enabled", lambda: True)
    monkeypatch.setattr(autopay, "on_hold", lambda lot_id: False)
    monkeypatch.setattr(autopay, "next_annual_date", lambda account, st: next_on)
    monkeypatch.setattr(autopay, "_next_annual_due", lambda account, st: next_on)
    monkeypatch.setattr(autopay, "covered_by_annual", lambda pk, period, st=None: True)
    return st


def test_a_yearly_payer_pays_the_part_a_raise_did_not_leave(w, monkeypatch):
    """An installment took part of the credit: the yearly payment won't collect that."""
    from types import SimpleNamespace

    from payments import autopay

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    row = SimpleNamespace(due_on=D(2028, 1, 15), amount_cents=500)
    monkeypatch.setattr(services, "_upcoming_specials", lambda *a: [row])
    st = _yearly(monkeypatch, D(2028, 4, 1))
    gap = _gap(w)
    assert (gap.short_cents, gap.collected) == (800, False)
    assert "$8.00 is left to pay by March 1, 2028." in gap.text()
    assert "doesn't include it, so please pay it yourself" in gap.text()
    assert autopay._rise_to_come(w["account"], st, "2028-04") == 0


def test_a_bank_payment_on_its_way_counts_for_the_yearly_amount(w, monkeypatch):
    """SIR-703: $120.00 paid ahead and $41.00 on its way: April is $3.00 short."""
    from payments import autopay, bank_status

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    monkeypatch.setattr(bank_status, "all_on_the_way", lambda lot_id: [(4100, [])])
    monkeypatch.setattr(bank_status, "all_processing_cents", lambda lot_id: 4100)
    st = _yearly(monkeypatch, D(2028, 5, 1))
    gap = _gap(w)
    assert (gap.due_on, gap.short_cents, gap.collected) == (D(2028, 4, 1), 300, True)
    assert autopay._rise_to_come(w["account"], st, "2028-05") == 300


def test_what_the_yearly_payment_takes_draws_no_reminder_step_or_interest(w, monkeypatch):
    """The owner reads that it may wait for that payment (stand-in SIR-002)."""
    from ledger import collection_policy, interest
    from payments import autopay, autopay_review

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    _post((2028, 1), (2028, 2), (2028, 3))
    day, policy = D(2028, 5, 20), interest.current_policy()
    lot, account = w["lot"].pk, w["account"].pk

    def asked():
        return (
            collection_policy.reminder_asks(lot, day),
            collection_policy._past_due(lot, day)[0],
            interest.principal_for(lot, account, day, policy),
        )

    monkeypatch.setattr("django.utils.timezone.localdate", lambda *a, **k: day)
    assert asked() == (300, 300, 300)  # nothing collects it
    st = _yearly(monkeypatch, D(2029, 1, 1))
    assert asked() == (0, 0, 0)
    with monkeypatch.context() as m:  # the board declined this year's: a year more to wait
        m.setattr(autopay_review, "status", lambda review: autopay_review.DECLINED)
        assert asked() == (300, 300, 300)
        # The same after New Year, until that payment.
        assert autopay.yearly_refused(w["account"], D(2028, 12, 1))
        m.setattr(autopay, "_from_day", lambda: D(2029, 1, 2))
        assert autopay.yearly_refused(w["account"], D(2029, 12, 1))
    _post((2028, 4))  # a whole month nobody paid ahead: still asked for
    assert asked() == (4100, 4100, 4100)
    st.schedule = "monthly"
    assert asked() == (4400, 4400, 4400)


def test_email_paper_and_my_account_say_it(client, w):
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    said = "$3.00 is left to pay by March 1, 2028"
    assert said in statement_email.month_line(w["account"], year=2027, month=12).text
    with system_access("t"):
        paras, _due = letters.statement_paragraphs(w["lot"])
    assert any(said in str(p) for p in paras)
    assert "$3.00 is left to pay" in " ".join(pdf_text(services.statement_pdf(w["lot"])).split())
    client.force_login(w["owner"])
    page = html.unescape(client.get(reverse("my_account")).content.decode())
    assert 'data-testid="prepaid-gap"' in page and said in page


def test_another_home_never_reads_it(client, w):
    other_lot = LotFactory()
    other = make_member(lots=[other_lot], since=D(2024, 1, 1))
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    client.force_login(other)
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="prepaid-gap"' not in page and "43 Lakeview Way" not in page


def test_a_sold_homes_account_is_never_told(w):
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    community.transfer_lot(
        w["lot"], new_owners=[make_member().person], transfer_date=D(2027, 12, 15), actor=SYSTEM
    )
    w["account"].refresh_from_db()
    assert _gap(w) is None
    assert prepaid_gap.line_for_home(w["lot"].pk) == ""  # the buyer paid nothing ahead


@pytest.mark.parametrize("new, told", [(4100, True), (3900, False), (4000, False)])
def test_the_adopted_budget_notice_warns_only_of_a_rise(w, monkeypatch, new, told):
    from ledger.models import Budget, BudgetStatus

    budget = Budget.objects.create(
        fiscal_year=2028, status=BudgetStatus.ADOPTED, adopted_on=D(2027, 12, 1)
    )
    monkeypatch.setattr(services, "_budget_dues", lambda b: (new, CITE, D(2028, 1, 1)))
    body = services.budget_notice_values(budget, "adopted")["body"]
    assert ("this uses up the money you paid sooner" in body) == told


def test_months_before_the_portals_first_charge_use_nothing(w):
    """Review: with a first charge on April 1, the credit pays April on, not January on."""
    from ledger import go_live

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    community.set_rule(
        key=go_live.FIRST_CHARGE_RULE, value="2028-04-01", citation=CITE, actor=SYSTEM
    )
    assert _gap(w).due_on == D(2028, 6, 1)


def test_a_bank_payment_on_its_way_already_fills_it(w, monkeypatch):
    from payments import bank_status

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    monkeypatch.setattr(bank_status, "all_processing_cents", lambda lot_id: 300)
    assert _gap(w) is None


def test_a_planned_sale_ends_the_months_that_count(w):
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    with system_access("t"):
        Account.objects.filter(pk=w["account"].pk).update(closed_on=D(2028, 4, 15))
        w["account"].refresh_from_db()
        assert _gap(w).due_on == D(2028, 3, 1)  # still theirs until then
        Account.objects.filter(pk=w["account"].pk).update(closed_on=D(2028, 2, 15))
        w["account"].refresh_from_db()
    assert _gap(w) is None


def test_money_kept_for_a_refund_does_not_pay_the_coming_months(w, monkeypatch):
    from ledger import allocation

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    assert _gap(w).due_on == D(2028, 3, 1)
    monkeypatch.setattr(allocation, "free_credit", lambda *a, **kw: 8000)
    assert _gap(w).due_on == D(2028, 2, 1)  # $40.00 of it is going back


def test_special_assessment_installments_use_the_credit_first(w, monkeypatch):
    from types import SimpleNamespace

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))

    def levied(cents):
        row = SimpleNamespace(due_on=D(2028, 1, 15), amount_cents=cents)
        monkeypatch.setattr(services, "_upcoming_specials", lambda *a: [row])

    levied(4000)
    gap = _gap(w)
    assert (gap.due_on, gap.short_cents, gap.covered_cents) == (D(2028, 2, 1), 200, 3900)
    levied(12000)  # it takes the rest: no shortfall the raise caused
    assert _gap(w) is None


# --- No late fee over the raise's difference (#674, D-PRACTICE-YEAR) ------------------------


def _late_rules():
    for key, value in (("late_fee.cents", "2500"), ("late_fee.grace_days", "15")):
        community.set_rule(key=key, value=value, citation=CITE, actor=SYSTEM)


def _late(lot, year, month, day=20):
    with system_access("t"):
        rows = services.late_fee_candidates(year=year, month=month, on=D(year, month, day))
    return [r["balance_cents"] for r in rows if r["lot"].pk == lot.pk]


def _post(*months):
    for year, month in months:
        services.post_monthly_assessments(year=year, month=month, actor=SYSTEM)


def test_no_late_fee_while_only_the_raise_is_open_on_a_month_paid_ahead(w):
    _late_rules()
    _pay_ahead(w, 12000)  # January to March at $40.00
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2), (2028, 3), (2028, 4))
    assert _late(w["lot"], 2028, 2) == []
    assert _late(w["lot"], 2028, 3) == []  # $2.00 of March is open
    assert _late(w["lot"], 2028, 4) == [4100]  # nothing was paid ahead for April
    assert services.balance(w["lot"].pk) == 4300  # the difference is still owed


def test_an_old_fee_that_took_part_of_a_payment_ahead_brings_no_late_fee(w):
    """BUG-006: the law paid the fee from money that would have covered March (D-LAW-ORDER)."""
    _late_rules()
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=w["lot"],
            account_id=w["account"].pk,
            kind="late_fee",
            amount_cents=2500,
            posted_on=D(2027, 12, 5),
            description="Late fee",
        )
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2), (2028, 3), (2028, 4))
    assert _late(w["lot"], 2028, 3) == []  # $25.00 of the fee and $2.00 of the raise
    assert _late(w["lot"], 2028, 4) == [4100]


def test_an_old_fee_beside_two_payments_ahead_brings_no_late_fee(w):
    """SIR-802: as above, the money sent in two checks."""
    _late_rules()
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=w["lot"],
            account_id=w["account"].pk,
            kind="late_fee",
            amount_cents=2500,
            posted_on=D(2027, 12, 5),
            description="Late fee",
        )
    _pay_ahead(w, 8000)
    _pay_ahead(w, 4000, reference="second")
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2), (2028, 3), (2028, 4))
    assert _late(w["lot"], 2028, 3) == []
    assert _late(w["lot"], 2028, 4) == [4100]


def test_an_old_fee_paid_on_top_of_whole_months_covers_no_other_month(w):
    """SIR-903: two payments of $65.00, each a $25.00 fee and the next month's $40.00."""
    _late_rules()
    for day, month in ((D(2027, 12, 20), (2028, 1)), (D(2028, 1, 28), (2028, 2))):
        with system_access("t"):
            LedgerEntry.objects.create(
                lot=w["lot"],
                account_id=w["account"].pk,
                kind="late_fee",
                amount_cents=2500,
                posted_on=day,
                description="Late fee",
            )
        services.record_payment(
            lot=w["lot"],
            amount_cents=6500,
            received_on=day,
            reference=f"b{day.day}",
            actor=w["board"],
        )
        _post(month)
    _post((2028, 3))
    assert _late(w["lot"], 2028, 2) == []
    assert _late(w["lot"], 2028, 3) == [4000]


def test_old_fees_worth_a_whole_month_bring_no_late_fee_after_a_raise(w):
    """SIR-1002: $40.00 of fees taken from three months paid ahead."""
    _late_rules()
    with system_access("t"):
        LedgerEntry.objects.create(
            lot=w["lot"],
            account_id=w["account"].pk,
            kind="late_fee",
            amount_cents=4000,
            posted_on=D(2027, 12, 5),
            description="Late fees",
        )
    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2), (2028, 3))
    assert _late(w["lot"], 2028, 3) == []


def test_paying_part_of_the_difference_brings_no_late_fee(w):
    _late_rules()
    _pay_ahead(w, 8000)
    _amount(4500, D(2028, 1, 1))
    _post((2028, 1), (2028, 2))
    services.record_payment(
        lot=w["lot"],
        amount_cents=300,
        received_on=D(2028, 2, 5),
        reference="part",
        actor=w["board"],
    )
    assert _late(w["lot"], 2028, 2) == []


def test_a_month_short_by_more_than_the_raise_is_still_late(w):
    _late_rules()
    _pay_ahead(w, 7800)  # $2.00 short before any raise
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2))
    assert _late(w["lot"], 2028, 2) == [300]


def test_a_payment_after_the_raise_took_effect_is_short_as_before(w):
    _late_rules()
    _amount(4100, D(2027, 12, 1))
    _pay_ahead(w, 4000, reference="again")  # paid while the amount was already $41.00
    _post(
        (2028, 1),
    )
    assert _late(w["lot"], 2028, 1) == [100]


def test_two_payments_ahead_that_pay_a_month_together_count_as_one(w):
    _late_rules()
    _pay_ahead(w, 6000, reference="one")  # January and half of February at $40.00
    _pay_ahead(w, 2000, reference="two")
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2))
    assert _late(w["lot"], 2028, 2) == []  # $1.00 is open, the raise


def test_an_old_cheaper_month_takes_nothing_from_payments_made_together(w):
    _late_rules()
    lot = LotFactory(street_address="46 Lakeview Way")
    make_member(lots=[lot], since=D(2024, 1, 1))
    _amount(3500, D(2027, 11, 1))
    _amount(4000, D(2027, 12, 1))
    _post((2027, 11))
    _pay_ahead(w, 9500, lot=lot, reference="first")  # November, January, half of February
    _pay_ahead(w, 2000, lot=lot, reference="second")
    _amount(4100, D(2028, 2, 1))
    _post((2028, 1), (2028, 2))
    assert _late(lot, 2028, 2) == []


def test_a_payment_after_the_raise_that_clears_an_older_month_is_short_as_before(w):
    """The amount on the day it was paid counts, not the one of the oldest month it pays."""
    _late_rules()
    lot = LotFactory(street_address="45 Lakeview Way")
    make_member(lots=[lot], since=D(2024, 1, 1))
    _post((2027, 11))
    _amount(4100, D(2027, 12, 1))
    _pay_ahead(w, 8000, lot=lot)  # November, and $40.00 toward a $41.00 month
    _post((2028, 1))
    assert _late(lot, 2028, 1) == [100]


def test_an_owner_who_paid_nothing_ahead_is_late_as_before(w):
    _late_rules()
    lot = LotFactory(street_address="44 Lakeview Way")
    make_member(lots=[lot], since=D(2024, 1, 1))
    _amount(4100, D(2028, 1, 1))
    _post(
        (2028, 1),
    )
    assert _late(lot, 2028, 1) == [4100]


def test_a_reversed_payment_ahead_no_longer_counts(w):
    _late_rules()
    entry = services.record_payment(
        lot=w["lot"],
        amount_cents=4000,
        received_on=D(2027, 12, 10),
        reference="back",
        actor=w["board"],
    )
    _amount(4100, D(2028, 1, 1))
    _post(
        (2028, 1),
    )
    assert _late(w["lot"], 2028, 1) == []
    services.reverse_entry(entry, reason="Bounced (test)", actor=w["board"])
    assert _late(w["lot"], 2028, 1) == [4100]


def test_posting_late_fees_leaves_the_raises_difference_alone(w):
    _late_rules()
    _pay_ahead(w, 4000, reference="again")
    _amount(4100, D(2028, 1, 1))
    _post(
        (2028, 1),
    )
    posted = services.post_late_fees(year=2028, month=1, actor=w["board"], on=D(2028, 1, 20))
    assert posted == 0


def test_a_year_paid_ahead_of_a_raise_is_not_late_in_its_last_month(w):
    """$480.00 for January to December, then $44.00 a month from January: December is
    wholly open, and all of it is the raise's doing."""
    _late_rules()
    _pay_ahead(w, 48000)
    _amount(4400, D(2028, 1, 1))
    _post(*[(2028, m) for m in range(1, 13)], (2029, 1))
    assert _late(w["lot"], 2028, 11) == []
    assert _late(w["lot"], 2028, 12) == []
    assert _late(w["lot"], 2029, 1) == [4400]  # the year paid ahead is over


def test_months_before_the_payment_reaches_do_not_widen_the_allowance(w):
    """The raise counts from the first month the money paid, not from the payment's day."""
    from ledger.prepaid_gap import _amount_then, _rise_since

    _amount(5000, D(2028, 1, 1))
    paid = {"2028-04": 3000}
    then = _amount_then(paid, D(2027, 12, 31), dues)
    assert then == 4000
    assert _rise_since("2028-04", paid, then, dues) == 0  # less than one month
    assert _rise_since("2028-04", {"2028-04": 4000}, then, dues) == 1000


def test_money_from_before_the_first_scheduled_amount_is_recognized(w):
    from ledger.prepaid_gap import _amount_then, _rise_since

    community.set_rule(key="dues.monthly_cents", value="", citation=CITE, actor=SYSTEM)
    _amount(4000, D(2028, 1, 1))
    _amount(4100, D(2028, 2, 1))
    paid = {"2028-01": 4000, "2028-02": 4000}
    then = _amount_then(paid, D(2026, 6, 1), dues)
    assert _rise_since("2028-02", paid, then, dues) == 100

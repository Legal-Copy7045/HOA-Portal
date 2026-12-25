"""Money paid ahead that runs short when the monthly amount rises (#674 points 2 and 3):
the owner reads how much, for which month and that no automatic payment collects it.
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


def _pay_ahead(w, cents: int, lot=None) -> None:
    services.record_payment(
        lot=lot or w["lot"],
        amount_cents=cents,
        received_on=D(2027, 12, 10),
        reference=f"9{cents}",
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
    assert _gap(w) is None


@pytest.mark.parametrize("covered", [True, False])
def test_a_yearly_payer_reads_that_the_yearly_payment_leaves_it_out(w, monkeypatch, covered):
    from payments import autopay

    _pay_ahead(w, 12000)
    _amount(4100, D(2028, 1, 1))
    monkeypatch.setattr(
        autopay, "state", lambda pk: autopay.State(status=autopay.ON, schedule=autopay.ANNUAL)
    )
    monkeypatch.setattr(autopay, "next_annual_date", lambda account, st: D(2028, 4, 1))
    monkeypatch.setattr(autopay, "covered_by_annual", lambda pk, period, st=None: covered)
    gap = _gap(w)
    if not covered:  # those months are still charged one by one
        assert gap is None
        return
    assert "Your yearly automatic payment on April 1, 2028 doesn't include it" in gap.text()
    monkeypatch.setattr(autopay, "next_annual_date", lambda account, st: D(2028, 3, 1))
    assert _gap(w) is None  # the yearly payment starts with that month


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

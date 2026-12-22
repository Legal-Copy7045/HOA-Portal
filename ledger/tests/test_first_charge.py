"""Nothing due through the portal before its first charge (G3, go-live plan,
owner 2026-12-21: owners "create their accounts and setup their payments,
but nothing be done until the first assessment is posted in April";
ledger/go_live.py, rule ``golive.first_charge_on``)."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse

from community import pa_law
from community import services as community
from community.rules import REGISTRY
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from ledger import autopost, go_live, services
from ledger import tasks as ledger_tasks
from ledger.models import AssessmentPostingCheck, LedgerEntry

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]
FIXED_DAY = datetime.date(2027, 2, 10)
FIRST = datetime.date(2027, 4, 1)
CITE = "Board resolution 2027-02 (test)"


def _rule(key, value):
    community.set_rule(key=key, value=value, citation=CITE, actor=SYSTEM)


@pytest.fixture
def w():
    board = make_member(board=True)
    lot = LotFactory(street_address="1 Alpha Way")
    owner = make_member(lots=[lot], since=datetime.date(2025, 1, 1))
    _rule("dues.monthly_cents", "4000")
    _rule("golive.first_charge_on", FIRST.isoformat())
    return {"board": board, "lot": lot, "owner": owner}


def test_the_rule_is_cited_optional_and_has_a_guide():
    spec = REGISTRY["golive.first_charge_on"]
    assert spec.citation_required and spec.optional and spec.cited
    assert pa_law.guide("golive.first_charge_on") is not None


def test_no_rule_means_no_first_charge_mode():
    assert go_live.first_charge_on() is None
    assert go_live.before_first_charge() is None
    assert go_live.nothing_due_words() == ""


def test_before_the_day_the_portal_takes_no_money(w):
    assert go_live.before_first_charge() == FIRST
    assert go_live.before_first_charge(FIRST) is None
    assert "April 1, 2027" in go_live.nothing_due_words()
    assert "April 1, 2027" in go_live.autopay_words()


def test_an_earlier_month_is_never_posted(w):
    with pytest.raises(services.LedgerError, match="April 2027"):
        services.post_monthly_assessments(year=2027, month=3, actor=w["board"])
    assert not LedgerEntry.objects.unscoped("t").filter(kind="assessment").exists()


def test_the_first_month_posts(w):
    assert services.post_monthly_assessments(year=2027, month=4, actor=w["board"]) == 1


def test_automatic_posting_skips_earlier_months_quietly(w):
    _rule("dues.auto_post", "true")
    assert ledger_tasks.monthly_assessments(timestamp=0) == 0
    assert not AssessmentPostingCheck.objects.filter(failed_at__isnull=False).exists()
    assert autopost.missed() is None


def test_no_one_time_payment_or_prepayment_is_taken(w):
    from payments import checkout

    with pytest.raises(checkout.PaymentError, match="Nothing is due here yet"):
        checkout.quote(w["owner"], w["lot"], amount_cents=4000)


def test_an_open_charge_is_not_taken_either(w):
    # Release stand-in SIR-002: nothing at all is paid here before the day.
    from payments import checkout

    services.post_charge(
        lot=w["lot"],
        kind="other_charge",
        amount_cents=2500,
        description="A charge (test)",
        actor=SYSTEM,
    )
    with pytest.raises(checkout.PaymentError, match="Nothing is due here yet"):
        checkout.quote(w["owner"], w["lot"])


def test_a_pay_code_asks_for_nothing_before_the_day(w):
    from payments import pay_codes

    class Row:
        lot_id = w["lot"].pk

    assert pay_codes.amount_due(Row()) == (0, [])


def test_upcoming_charges_start_with_the_first_charge_month(w):
    rows = services.upcoming_charges(-8000, lot_id=w["lot"].pk, months=3)
    assert (rows[0].due_on.year, rows[0].due_on.month) == (2027, 4)
    # The credit is used from April, not by the months before it.
    assert rows[0].covered_by_credit


def test_my_account_says_nothing_is_due_and_drops_the_check_address(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="first-charge-line"' in page
    assert "April 1, 2027" in page
    assert 'data-testid="pay-by-check"' not in page
    assert 'data-testid="pay-online-first"' not in page  # SIR-603


def test_the_dashboard_tells_owners_to_keep_paying_as_today(client, w):
    client.force_login(w["owner"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="first-charge-banner"' in page
    assert "beginning with the April 2027 payment" in page
    assert "Pay earlier months the way you do today." in page


def test_a_mid_month_first_charge_day_names_the_month_the_portal_collects(w):
    # Release 0.155 stand-in SIR-801: with dues due on the 1st and the first
    # charge on the 15th, the portal collects April itself, so owners are told
    # April is the first payment here and only earlier months go the old way.
    _rule("golive.first_charge_on", "2027-04-15")
    banner = go_live.owner_banner(w["owner"])
    assert "beginning with the April 2027 payment" in banner
    assert "through April 14" not in banner
    assert "the April 2027 payment, due April 15, 2027" in go_live.nothing_due_words()
    assert "for April 2027" in go_live.autopay_words()


def test_a_board_member_who_owns_no_home_sees_no_owner_banner(client, w):
    client.force_login(w["board"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="first-charge-banner"' not in page


def test_the_banner_never_names_the_payment_supplier(w):
    words = go_live.owner_banner(w["owner"]) + go_live.nothing_due_words()
    assert "Stripe" not in words and "stripe" not in words.lower()


def test_the_wizard_paying_step_gives_the_first_payment_day(w):
    from community.owner_setup_views import _first_charge_words

    assert "First automatic payment: April 1, 2027" in _first_charge_words()


def test_without_automatic_payments_the_wizard_says_nothing_is_due(w):
    from community.owner_setup_views import _first_charge_words

    words = _first_charge_words(autopay=False)
    assert "Nothing is due here yet" in words and "automatic" not in words


def test_the_dues_posting_card_never_defaults_to_an_earlier_month(client, w):
    client.force_login(w["board"])
    response = client.get(reverse("ledger_home"))
    assert response.context["default_period"] >= "2027-04"


def test_on_the_day_everything_is_normal(w):
    import time_machine

    with time_machine.travel(datetime.datetime(2027, 4, 1, 17, 0), tick=False):
        assert go_live.before_first_charge() is None
        assert go_live.owner_banner(w["owner"]) == ""


def test_make_a_payment_offers_no_one_time_pay_before_the_day(rf, w):
    # Release 0.155 stand-in SIR-506: checkout would refuse every amount.
    from payments import hub

    request = rf.get("/")
    request.user = w["owner"]
    panel = hub.panel(request, w["lot"], option=hub.PAY)
    assert hub.PAY not in [b["option"] for b in panel["buttons"]]
    assert panel["option"] == "" and "quote" not in panel
    assert "Nothing is due here yet" in panel["first_charge_words"]


def test_the_pay_code_page_gives_the_first_payment_day_before_it(w):
    # Release 0.155 stand-in SIR-505: never "nothing is due, thank you".
    from payments import guest_views

    assert "April 1, 2027" in guest_views._first_charge_words()
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "templates/payments/guest/pay.html").read_text()
    assert 'data-testid="guest-first-charge"' in page

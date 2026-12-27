"""Owner 2026-12-13: while a bank payment that covers the whole amount due is
processing, My account and the dashboard say "Payment processing" instead of
"Past due" and do not urge a second payment (the pay buttons stay, outlined);
a payment that covers only part keeps "Past due" and the solid buttons."""

import re

import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, days_ago, make_member
from core.policy import SYSTEM
from ledger import services as ledger
from payments.models import CheckoutState
from payments.tests.test_stripe import _refresh, _return, _start, fake, w  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def late(w):  # noqa: F811
    """An owner whose two charges ($100 + $50) are 40 days old: past due."""
    lot = LotFactory(street_address="3 Charlie Way")
    owner = make_member(lots=[lot])
    c1 = ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=10_000,
        description="Old pond fee",
        posted_on=days_ago(40),
        actor=SYSTEM,
    )
    c2 = ledger.post_charge(
        lot=lot,
        kind="other_charge",
        amount_cents=5_000,
        description="Old gate key",
        posted_on=days_ago(40),
        actor=SYSTEM,
    )
    return {**w, "lot": lot, "owner": owner, "c1": c1, "c2": c2}


def _bank(client, w, charges):  # noqa: F811
    checkout = _start(client, w, "bank", charges=charges)
    _pi, _ = w["fake"].pay(checkout.session_id, bank=True, status="processing")
    _return(client, checkout)
    assert _refresh(checkout).state == CheckoutState.PROCESSING


def _account(client, user):
    client.force_login(user)
    response = client.get(reverse("my_account"))
    assert response.status_code == 200
    return response.content.decode()


def _buttons(page):
    nav = page.split('aria-label="Ways to pay"', 1)[1].split("</nav>", 1)[0]
    return re.findall(r'<a class="([^"]*)"[^>]*data-testid="option-(\w+)"', nav)


def test_past_due_with_solid_buttons_before_any_payment(client, late):
    page = _account(client, late["owner"])
    assert "Past due since" in page and "Payment processing" not in page
    buttons = _buttons(page)
    assert buttons and all("secondary" not in cls for cls, _ in buttons)


def test_a_full_payment_on_its_way_replaces_past_due_and_calms_the_buttons(client, late):
    _bank(client, late, [late["c1"], late["c2"]])
    page = _account(client, late["owner"])
    assert "Past due" not in page
    assert 'data-testid="payment-processing-status"' in page and "Payment processing" in page
    buttons = _buttons(page)
    assert buttons and all("secondary" in cls for cls, _ in buttons)


def test_a_part_payment_keeps_past_due(client, late):
    _bank(client, late, [late["c1"]])
    page = _account(client, late["owner"])
    assert "Past due since" in page and "Payment processing" not in page
    assert all("secondary" not in cls for cls, _ in _buttons(page))


def test_my_account_sections_run_in_the_owners_order(client, late):
    _bank(client, late, [late["c1"]])
    page = _account(client, late["owner"])
    marks = [
        'data-testid="due-by"',
        'data-testid="bank-processing"',
        'data-testid="make-payment"',
        'data-testid="how-to-pay"',
        'data-testid="statement-section"',
    ]
    at = [page.index(m) for m in marks]
    assert at == sorted(at)
    assert "Open charges" in page
    assert page.index("Open charges") < page.index('data-testid="statement-section"')
    # The autopay line (when shown) sits between the amount due and the bank notice.
    assert page.index('data-testid="due-by"') < page.index('data-testid="make-payment"')
    # The statement tools live in the Statement section, the yearly summary inside "Statement for…".
    section = page.split('data-testid="statement-section"', 1)[1]
    assert "Download statement (PDF)" in section
    period = section.split('data-testid="period-statement"', 1)[1].split("</details>", 1)[0]
    assert 'data-testid="yearly-summary-picker"' in period and "Open yearly summary" in period
    before = page.split('data-testid="statement-section"', 1)[0]
    assert "Download statement (PDF)" not in before and "yearly-summary-picker" not in before


def test_the_dashboard_has_one_pay_route_and_says_processing(client, late):
    client.force_login(late["owner"])
    html = client.get(reverse("home")).content.decode()
    assert html.count('data-testid="owner-pay-now"') == 1
    assert 'data-testid="pay-now"' not in html and "Pay $" not in html
    _bank(client, late, [late["c1"], late["c2"]])
    html = client.get(reverse("home")).content.decode()
    card = html.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]
    assert "$150.00 is on its way." in card and "is processing" in card
    assert 'data-testid="owner-pay-now"' not in html
    assert 'data-testid="owner-see-account"' in card


def test_the_dashboard_part_payment_still_urges_pay_now(client, late):
    _bank(client, late, [late["c1"]])
    html = client.get(reverse("home")).content.decode()
    assert html.count('data-testid="owner-pay-now"') == 1 and "is processing" not in html
    # Go-live rehearsal 2026-12-27: the part on its way is said beside it.
    card = html.split('data-testid="owner-balance"', 1)[1].split("</section>", 1)[0]
    assert "You owe $150.00." in card
    assert "A bank payment of $100.00 is on its way and not taken off yet." in card

"""B082 (owner 2026-12-07): My account says which upcoming charges autopay
pays. Autopay charges only the month's assessment (D46, D47): the dues
rows read "paid by autopay", a special assessment installment "not paid by
autopay" with a line saying to pay it; nothing about what is charged
changes. A fake stands in for api.stripe.com."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.dashboard_zones import next_payment
from ledger import services as ledger
from ledger import special_assessments as sa_service
from payments import autopay
from payments.tests.test_autopay import _enrol

pytestmark = pytest.mark.django_db


def _levy(aw, due_on):
    return sa_service.levy(
        title="Gatehouse roof",
        purpose="Replace the gatehouse roof",
        total_cents=20_000,
        due_dates=[due_on],
        resolution_ref="Resolution 2026-30",
        actor=aw["board"],
    )


@pytest.mark.usefixtures("fixed_day")
def test_autopay_state_on_each_upcoming_charge(client, aw):
    far = timezone.localdate() + datetime.timedelta(days=200)
    _levy(aw, far)
    assert not autopay.paying(aw["lot"].pk)
    _enrol(client, aw, "card")
    assert autopay.paying(aw["lot"].pk) and not autopay.paying(aw["other_lot"].pk)
    rows = autopay.mark_upcoming(
        aw["lot"].pk, ledger.upcoming_charges(0, lot_id=aw["lot"].pk, installments=True)
    )
    assert {(r.kind, r.autopay) for r in rows} == {("dues", True), ("special", False)}
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="upcoming-autopay"' in page
    # 0.88.0: the 90-day list leaves the installment 200 days out; the special
    # assessment card's schedule shows it, marked as not paid by autopay.
    card = page.split('data-testid="special-assessment"', 1)[1].split("</section>", 1)[0]
    assert 'data-testid="schedule-not-autopay"' in card
    # Owner B has no autopay: no marks on their schedule, and none of A's.
    client.force_login(aw["owner_b"])
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="upcoming-autopay"' not in page
    assert 'data-testid="upcoming-not-autopay"' not in page
    assert 'data-testid="schedule-not-autopay"' not in page


def test_dashboard_next_payment_says_what_autopay_pays(client, aw):
    _enrol(client, aw, "card")
    dues = next_payment(0, aw["lot"].pk, timezone.localdate())
    assert dues.autopay is True and dues.special == ""
    _levy(aw, dues.due_on)  # an installment due with the dues
    both = next_payment(0, aw["lot"].pk, timezone.localdate())
    assert both.amount_cents == dues.amount_cents + 10_000
    assert both.autopay is False and both.autopay_cents == dues.amount_cents
    page = client.get(reverse("home")).content.decode()
    assert "not the special assessment: pay that part with Pay now on My account" in page


def test_marking_changes_nothing_autopay_charges(client, aw):
    _enrol(client, aw, "card")
    before = autopay.next_charge(autopay._current_account(aw["lot"].pk))
    _levy(aw, aw["due"])
    client.get(reverse("my_account"))
    assert autopay.next_charge(autopay._current_account(aw["lot"].pk)) == before

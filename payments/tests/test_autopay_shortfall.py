"""Autopay won't clear the balance (Steve 2026-12-18, D-AUTOPAY-SHORT).

Autopay pays each month's charge, and special assessment installments only
when the payer included them; never an open balance (back charges, fees,
fines). When the next automatic payment leaves money owed, My account says
so under the autopay line, with "Pay $X now" (the rest prefilled in the
One-time payment) and, when part of it is installments, "Include in
monthly payment". A fake stands in for api.stripe.com."""

import datetime
import html

import pytest
from django.urls import reverse

from ledger import special_assessments as sa_service
from payments import autopay, hub
from payments.tests.test_autopay import MONTHLY, _enrol, _fresh, _post_dues

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]

OLD = 15_000  # the world's two open charges (Pond fee, Gate key)


def _levy(aw, *due_dates, total=20_000):
    return sa_service.levy(
        title="Gatehouse roof",
        purpose="Replace the gatehouse roof",
        total_cents=total,
        due_dates=list(due_dates),
        resolution_ref="Resolution 2026-31",
        actor=aw["board"],
    )


def _note(page: str) -> str:
    return html.unescape(
        page.split('data-testid="autopay-short"', 1)[1].split("</div></div>", 1)[0]
    )


def test_no_note_without_autopay(client, aw):
    _fresh(client, aw["owner"])
    assert autopay.shortfall(aw["lot"].pk) is None
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="autopay-short"' not in page


def test_open_charges_autopay_does_not_pay_get_the_note_and_a_pay_link(client, aw):
    _enrol(client, aw, "card", funding="debit")
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == OLD and short["installments_cents"] == 0
    page = client.get(reverse("my_account")).content.decode()
    note = _note(page)
    assert "Autopay won't clear this." in note
    assert "$150.00" in note and "pays only each month" in note
    pay = hub.option_url(aw["lot"].pk, hub.PAY, amount="150.00")
    assert f'href="{pay}" data-testid="autopay-short-pay"' in note
    assert "Pay $150.00 now" in note
    assert 'data-testid="autopay-short-include"' not in note


def test_the_months_charge_autopay_pays_is_not_counted(client, aw):
    """This month's posted charge goes with the next automatic payment, so
    only the older charges are left."""
    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == OLD
    assert short["next_cents"] == MONTHLY


def test_installments_not_included_offer_include_in_monthly_payment(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"], aw["due"] + datetime.timedelta(days=60))  # 5,000 each for this home
    sa_service.post_due(today=aw["due"])
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == OLD + 5_000 and short["installments_cents"] == 5_000
    note = _note(client.get(reverse("my_account")).content.decode())
    include = hub.option_url(aw["lot"].pk, hub.MONTHLY, include=1)
    assert 'data-testid="autopay-short-include"' in note
    assert "$50.00 of it is special assessment installments" in note
    assert f'href="{include}"' in note
    # Included: the installment goes with the next payment; the rest stays.
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == OLD and short["installments_cents"] == 0
    assert short["with_installments"]
    note = _note(client.get(reverse("my_account")).content.decode())
    assert "special assessment installments, so $150.00" in note
    assert 'data-testid="autopay-short-include"' not in note


def test_nothing_left_means_no_note(client, aw):
    """Only this month's charge open: the next payment clears it."""
    from ledger import services as ledger

    _enrol(client, aw, "card", funding="debit")
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=OLD,
        received_on=aw["due"],
        reference="1001",
        apply_to=[aw["c1"].pk, aw["c2"].pk],
        actor=aw["board"],
    )
    _post_dues(aw)
    assert autopay.shortfall(aw["lot"].pk) is None
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="autopay-short"' not in page


def test_another_owner_never_sees_the_note_for_a_home_they_do_not_pay_for(client, aw):
    _enrol(client, aw, "card", funding="debit")
    client.force_login(aw["owner_b"])
    page = client.get(reverse("my_account")).content.decode()
    assert "$150.00 owed now" not in page and "$150.00 past due" not in page
    assert hub.option_url(aw["lot"].pk, hub.PAY, amount="150.00").replace("&", "&amp;") not in page


# --- The prefilled amount ------------------------------------------------------------------


def _amount_box(client, aw, amount: str) -> str:
    page = client.get(hub.option_url(aw["lot"].pk, hub.PAY, amount=amount)).content.decode()
    return page.split('class="amount-input" name="amount"', 1)[1].split(">", 1)[0]


def test_the_pay_link_prefills_the_amount(client, aw):
    _fresh(client, aw["owner"])
    assert 'value="40.00"' in _amount_box(client, aw, "40.00")


@pytest.mark.parametrize("bad", ["999.00", "0", "-5", "1e3", "12.5", "<b>", "40.00x"])
def test_a_strange_or_too_large_amount_is_ignored(client, aw, bad):
    """Only a plain figure up to what is due; else the amount due as before."""
    _fresh(client, aw["owner"])
    assert 'value="150.00"' in _amount_box(client, aw, bad)


# --- The dashboard -------------------------------------------------------------------------


def test_the_dashboard_you_owe_card_warns_too(client, aw):
    _enrol(client, aw, "card", funding="debit")
    page = html.unescape(client.get(reverse("home")).content.decode())
    line = page.split('data-testid="owner-autopay-short"', 1)[1].split("</span>", 1)[0]
    assert "Autopay won't clear the $150.00 you owe now" in line
    assert "Pay it with Pay now." in line


def test_no_dashboard_warning_without_autopay(client, aw):
    _fresh(client, aw["owner"])
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="owner-autopay-short"' not in page

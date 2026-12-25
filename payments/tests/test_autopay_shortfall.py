"""Autopay won't clear the balance (owner 2026-12-18, D-AUTOPAY-SHORT).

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


def test_a_view_only_contact_never_sees_the_note_or_the_warning(client, aw):
    """Aikido PR 264 (low): view-only contacts are not payers."""
    from payments.tests.test_autopay import _contact

    _enrol(client, aw, "card", funding="debit")
    client.force_login(_contact(aw["lot"], "view_only"))
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="autopay-short"' not in page
    page = client.get(reverse("home")).content.decode()
    assert 'data-testid="owner-autopay-short"' not in page


def test_credit_that_lowers_the_next_charge_is_not_counted_twice(client, aw, monkeypatch):
    """Aikido PR 264 (medium): the next charge pays only what it charges, so
    with 50.00 credit against this month's 200.00 the old 150.00 is still
    left, not 100.00."""
    from payments import checkout

    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    monkeypatch.setattr(autopay, "_credit_and_on_the_way", lambda *a, **k: 5_000)
    monkeypatch.setattr(checkout, "payable_cents", lambda lot_id: OLD + MONTHLY - 5_000)
    short = autopay.shortfall(aw["lot"].pk)
    assert short["next_cents"] == MONTHLY - 5_000
    assert short["left_cents"] == OLD


def test_an_automatic_bank_debit_on_its_way_is_not_asked_for_again(client, aw):
    """Aikido PR 264 (medium): this month's automatic bank debit is still
    processing, so the next charge is next month's; the note asks only for
    the older charges, not the month the debit already pays."""
    from core.scoping import system_access
    from payments.models import AutopayAttempt, CheckoutState, PendingCheckout
    from payments.tests.test_autopay import _account
    from payments.tests.test_autopay_late_bank_failure import _bank_payment_for

    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    with system_access("t"):
        AutopayAttempt.objects.create(
            lot=aw["lot"],
            account=_account(aw["lot"]),
            charge=dues,
            period=aw["period"],
            checkout=checkout,
        )
        assert PendingCheckout.objects.get(pk=checkout.pk).state == CheckoutState.PROCESSING
    short = autopay.shortfall(aw["lot"].pk)
    assert short["when"] > aw["due"]
    assert short["left_cents"] == OLD


@pytest.mark.parametrize(("included", "automatic"), [(False, False), (True, False), (True, True)])
def test_an_installment_a_bank_payment_is_paying_is_not_the_next_payments(
    client, aw, included, automatic
):
    """Catch-up #321: 5,000 of installments posted, and a one-time bank payment for them on its
    way. The next automatic payment does not pay them, and they are not offered for it."""
    from ledger import allocation
    from payments.tests.test_autopay_late_bank_failure import _bank_payment_for

    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"], aw["due"] + datetime.timedelta(days=60))
    sa_service.post_due(today=aw["due"])
    if included:
        autopay.set_installments(aw["owner"], aw["lot"], include=True)
    (installment,) = [
        v.entry
        for v in allocation.open_charges(aw["lot"].pk)
        if v.entry.kind == "special_assess" and v.open_cents
    ]
    checkout = _bank_payment_for(aw, installment)
    if automatic:  # one of ours on its way is not taken off a second time either
        from core.scoping import system_access
        from payments.models import AutopayAttempt
        from payments.tests.test_autopay import _account

        with system_access("t"):
            AutopayAttempt.objects.create(
                lot=aw["lot"],
                account=_account(aw["lot"]),
                charge=installment,
                period=aw["period"],
                checkout=checkout,
            )
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == OLD and short["installments_cents"] == 0


def test_only_what_stays_is_called_past_due(client, aw, monkeypatch):
    """Catch-up #321: this month's charge being late says nothing about an older one that is not."""
    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    for late, word in ((True, "past due"), (False, "owed now")):
        real = autopay.shortfall(aw["lot"].pk)
        monkeypatch.setattr(
            autopay, "shortfall", lambda lot_id, real=real, late=late: {**real, "late": late}
        )
        page = client.get(reverse("my_account")).content.decode()
        assert f"$150.00 {word} stays" in _note(page)
        home = html.unescape(client.get(reverse("home")).content.decode())
        line = home.split('data-testid="owner-autopay-short"', 1)[1].split("</span>", 1)[0]
        assert ("it's past due" in line) is late
        monkeypatch.undo()


def test_a_month_an_automatic_debit_is_paying_makes_nothing_else_late(client, aw, monkeypatch):
    """Stand-in review SIR-002/507: this month's debit is on its way past the due day, and a
    small charge due later is all that stays."""
    from core.policy import SYSTEM
    from core.scoping import system_access
    from ledger import services as ledger
    from payments.models import AutopayAttempt
    from payments.tests.test_autopay import _account
    from payments.tests.test_autopay_late_bank_failure import _bank_payment_for

    _enrol(client, aw, "card", funding="debit")
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=OLD,
        received_on=aw["due"],
        reference="1001",
        apply_to=[aw["c1"].pk, aw["c2"].pk],
        actor=aw["board"],
    )
    dues = _post_dues(aw)
    checkout = _bank_payment_for(aw, dues)
    with system_access("t"):
        AutopayAttempt.objects.create(
            lot=aw["lot"],
            account=_account(aw["lot"]),
            charge=dues,
            period=aw["period"],
            checkout=checkout,
        )
    fee = ledger.post_charge(
        lot=aw["lot"],
        kind="other_charge",
        amount_cents=2_500,
        description="Gate key",
        posted_on=dues.posted_on + datetime.timedelta(days=3),
        actor=SYSTEM,
    )
    day = datetime.timedelta(days=1)
    from ledger import allocation

    due = {v.entry.pk: v.due_on for v in allocation.open_charges(aw["lot"].pk)}
    assert due[dues.pk] < due[fee.pk]
    monkeypatch.setattr(autopay, "_today", lambda: due[dues.pk] + day)
    short = autopay.shortfall(aw["lot"].pk)
    assert short["left_cents"] == 2_500 and short["late"] is False
    monkeypatch.setattr(autopay, "_today", lambda: due[fee.pk] + day)
    assert autopay.shortfall(aw["lot"].pk)["late"] is True
    monkeypatch.setattr(autopay, "_today", lambda: max(due[fee.pk], due[dues.pk]))
    if due[dues.pk] < due[fee.pk]:
        assert autopay.shortfall(aw["lot"].pk)["late"] is False

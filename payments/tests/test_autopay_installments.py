"""Special assessments in the monthly automatic payment (owner 2026-12-10:
"I want a pay now option, but also for them to 'include in monthly
payment' option - if that changes a standing debit, or credit card
authorization, then that's fine").

The payer may include special assessment installments in monthly
automatic payments (an append-only "special" event, the authorization
ticked, audited); the monthly charge then pays the month's assessment and
every installment due by the end of the month (those due later in the
month early, drawn down as a credit when they post). Yearly payments pay
the monthly charges only. Notices that say autopay does not pay an
installment link to Pay now and to including it. A fake stands in for
api.stripe.com."""

import datetime

import pytest
from django.urls import reverse

from audit.models import AuditEvent
from core.scoping import system_access
from ledger import allocation
from ledger import services as ledger
from ledger import special_assessments as sa_service
from ledger.models import LedgerEntry
from payments import autopay, hub
from payments.models import AutopayAttempt, AutopayEvent, AutopayEventKind, AutopayReview
from payments.tests.test_autopay import (
    MONTHLY,
    _account,
    _enrol,
    _fresh,
    _intent_posts,
    _post_dues,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


def _levy(aw, *due_dates, total=20_000):
    """Two homes: each home's share is half of ``total``, split over the
    installments."""
    return sa_service.levy(
        title="Gatehouse roof",
        purpose="Replace the gatehouse roof",
        total_cents=total,
        due_dates=list(due_dates),
        resolution_ref="Resolution 2026-31",
        actor=aw["board"],
    )


def _include(client, aw, *, user=None, lot=None, authorize=True, include="1"):
    lot = lot or aw["lot"]
    _fresh(client, user or aw["owner"])
    data = {"include": include}
    if authorize:
        data["authorize"] = "1"
    return client.post(reverse("autopay_installments", args=[lot.pk]), data)


def _installment_charges(lot):
    with system_access("t"):
        return list(
            LedgerEntry.objects.filter(lot=lot, kind="special_assess").order_by("posted_on", "id")
        )


def _state(aw):
    return autopay.state(_account(aw["lot"]).pk)


# --- Choosing it ---------------------------------------------------------------------------


def test_including_needs_the_authorization_and_is_audited(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"])
    page = client.get(hub.option_url(aw["lot"].pk, hub.MONTHLY)).content.decode()
    assert 'data-testid="autopay-installments-off"' in page
    assert "also pays every special assessment installment due by the end of that month" in page
    # Without the box ticked nothing changes.
    response = _include(client, aw, authorize=False)
    assert response.status_code == 302
    assert not _state(aw).installments
    response = _include(client, aw)
    assert response["Location"] == hub.option_url(aw["lot"].pk, hub.MONTHLY)
    st = _state(aw)
    assert st.installments and st.pays_installments
    with system_access("t"):
        event = AutopayEvent.objects.get(kind=AutopayEventKind.SPECIAL)
    assert event.installments is True and event.user_id == aw["owner"].pk
    audit = AuditEvent.objects.get(action="payments.autopay_installments_changed")
    assert audit.metadata == {
        "lot_id": aw["lot"].pk,
        "account_id": _account(aw["lot"]).pk,
        "included": True,
    }
    page = client.get(hub.option_url(aw["lot"].pk, hub.MONTHLY)).content.decode()
    assert 'data-testid="autopay-installments-on"' in page
    # Taking them out again is one press, also recorded.
    _include(client, aw, include="0", authorize=False)
    assert not _state(aw).installments
    assert AuditEvent.objects.filter(action="payments.autopay_installments_changed").count() == 2


def test_another_owner_cannot_change_it_for_a_home_they_do_not_pay_for(client, aw):
    _enrol(client, aw, "card", funding="debit")
    response = _include(client, aw, user=aw["owner_b"])
    assert response.status_code == 404
    assert not _state(aw).installments
    assert not AuditEvent.objects.filter(action="payments.autopay_installments_changed").exists()


def test_refused_without_autopay_and_on_the_yearly_schedule(client, aw):
    lot = aw["lot"]
    with pytest.raises(autopay.AutopayError):
        autopay.set_installments(aw["owner"], lot, include=True)
    _enrol(client, aw, "card", funding="debit")
    autopay.set_installments(aw["owner"], lot, include=True)
    with pytest.raises(autopay.AutopayError, match="already included"):
        autopay.set_installments(aw["owner"], lot, include=True)
    # Switching to once a year takes them out (recorded), and they cannot be
    # included while yearly.
    autopay.change_schedule(aw["owner"], lot, schedule="annual", annual_month=aw["due"].month)
    st = _state(aw)
    assert not st.installments and not st.pays_installments
    with system_access("t"):
        assert list(
            AutopayEvent.objects.filter(kind=AutopayEventKind.SPECIAL).values_list(
                "installments", "code"
            )
        ) == [(True, ""), (False, "schedule")]
    with pytest.raises(autopay.AutopayError, match="Only monthly"):
        autopay.set_installments(aw["owner"], lot, include=True)


def test_a_new_payment_method_or_set_up_asks_again(client, aw):
    # A new method's authorization names the monthly charge only, so the
    # installments are not carried over to it (0.92.0 review M1).
    _enrol(client, aw, "card", funding="debit")
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    _enrol(client, aw, "card", funding="debit")  # replaces the method
    assert not _state(aw).installments
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    autopay.cancel(aw["owner"], aw["lot"])
    _enrol(client, aw, "card", funding="debit")
    assert not _state(aw).installments


def test_only_the_method_holder_may_include_them_any_payer_may_take_them_out(client, aw):
    # 0.92.0 review M2: another payer of the home cannot add installments to
    # the card or bank someone else set up.
    from payments.tests.test_autopay import _contact

    _enrol(client, aw, "card", funding="debit")
    authorized = _contact(aw["lot"], "authorized")
    with pytest.raises(autopay.AutopayError, match="Only the person who set up"):
        autopay.set_installments(authorized, aw["lot"], include=True)
    response = _include(client, aw, user=authorized)
    assert response.status_code == 302
    assert not _state(aw).installments
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    autopay.set_installments(authorized, aw["lot"], include=False)
    assert not _state(aw).installments


def test_view_only_contacts_and_a_former_owner_are_refused(client, aw):
    from community import services as community
    from community.tests.factories import days_ago
    from core.policy import SYSTEM
    from payments.tests.test_autopay import _contact

    _enrol(client, aw, "card", funding="debit")
    for user in (_contact(aw["lot"], "view_only"), _contact(aw["lot"], "tenant")):
        assert _include(client, aw, user=user).status_code in (403, 404)
    buyer = community.record_person(display_name="Buyer", actor=SYSTEM)
    community.transfer_lot(aw["lot"], new_owners=[buyer], transfer_date=days_ago(0), actor=SYSTEM)
    assert _include(client, aw).status_code in (403, 404)
    assert not AuditEvent.objects.filter(action="payments.autopay_installments_changed").exists()


def test_a_get_changes_nothing(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _fresh(client, aw["owner"])
    client.get(
        reverse("autopay_installments", args=[aw["lot"].pk]), {"include": "1", "authorize": "1"}
    )
    assert not _state(aw).installments


def test_a_yearly_set_up_never_carries_them_back_to_monthly(client, aw):
    # 0.92.0 review L1: a replacement set-up on the yearly schedule, then
    # monthly again: installments are asked again.
    _enrol(client, aw, "card", funding="debit")
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    autopay.change_schedule(aw["owner"], aw["lot"], schedule="annual", annual_month=aw["due"].month)
    autopay.change_schedule(aw["owner"], aw["lot"], schedule="monthly", annual_month=None)
    assert not _state(aw).installments


# --- Charging ------------------------------------------------------------------------------


def test_the_monthly_charge_pays_the_installment_due_with_it(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"], aw["due"] + datetime.timedelta(days=60))  # 5,000 each for this home
    sa_service.post_due(today=aw["due"])
    (first,) = _installment_charges(aw["lot"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    dues = _post_dues(aw)
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY + 5_000
    autopay.run()
    (call,) = _intent_posts(aw["fake"])
    assert call["body"]["amount"] == str(MONTHLY + 5_000)
    # The bank or card statement says what was paid (0.92.0 review L3).
    assert "and special assessment installments" in call["body"]["description"]
    with system_access("t"):
        attempt = AutopayAttempt.objects.get()
    assert attempt.checkout.charge_ids == [dues.pk, first.pk]
    assert allocation.charge_status(dues) == "paid"
    assert allocation.charge_status(first) == "paid"
    # The next installment, two months out, is not charged early.
    assert allocation.unapplied_credit(aw["lot"].pk) == 0


def test_an_installment_due_later_in_the_month_is_paid_early_with_it(client, aw):
    _enrol(client, aw, "card", funding="debit")
    # Older open charges would take money first (open-item allocation, D30):
    # this home has none.
    ledger.record_payment(
        lot=aw["lot"],
        amount_cents=15_000,
        received_on=aw["due"] - datetime.timedelta(days=1),
        reference="1003",
        actor=aw["board"],
    )
    later = aw["due"] + datetime.timedelta(days=10)  # same month (due day 5)
    _levy(aw, later)  # 10,000 for this home, not posted yet
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    _post_dues(aw)
    autopay.run()
    (call,) = _intent_posts(aw["fake"])
    assert call["body"]["amount"] == str(MONTHLY + 10_000)
    assert allocation.unapplied_credit(aw["lot"].pk) == 10_000
    sa_service.post_due(today=later)
    (installment,) = _installment_charges(aw["lot"])
    assert allocation.charge_status(installment) == "paid"
    assert allocation.unapplied_credit(aw["lot"].pk) == 0


def test_without_the_choice_only_the_month_is_charged(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"])
    sa_service.post_due(today=aw["due"])
    (installment,) = _installment_charges(aw["lot"])
    _post_dues(aw)
    autopay.run()
    (call,) = _intent_posts(aw["fake"])
    assert call["body"]["amount"] == str(MONTHLY)
    assert allocation.charge_status(installment) == "open"


def test_it_waits_for_the_months_assessment_to_post(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"])
    sa_service.post_due(today=aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    autopay.run()
    assert not _intent_posts(aw["fake"])
    _post_dues(aw)
    autopay.run()
    (call,) = _intent_posts(aw["fake"])
    assert call["body"]["amount"] == str(MONTHLY + 10_000)


def test_above_the_review_limit_it_waits_for_the_board(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"], total=100_000)  # 50,000 for this home
    sa_service.post_due(today=aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    _post_dues(aw)
    autopay.run()
    assert not _intent_posts(aw["fake"])
    with system_access("t"):
        review = AutopayReview.objects.get()
    assert review.base_cents == MONTHLY + 50_000
    # The board's item says the amount also pays installments (0.92.0 review BUG-003).
    from payments import autopay_review

    assert autopay_review.what_text(review).endswith("and special assessment installments")
    # While it waits, the choice cannot change under it (0.92.0 review BUG-002).
    with pytest.raises(autopay.AutopayError, match="waiting for a board member"):
        autopay.set_installments(aw["owner"], aw["lot"], include=False)


def test_an_installment_past_due_and_never_posted_is_not_paid_early(client, aw):
    # 0.92.0 review BUG-001: an installment whose due day passed unposted (no
    # owner that day, D175) is never posted, so it is never charged early.
    from ledger.services import special_installments_not_posted

    _enrol(client, aw, "card", funding="debit")
    past = aw["due"] - datetime.timedelta(days=3)
    _levy(aw, past)  # 10,000 for this home, due before today, not posted
    account = _account(aw["lot"])
    assert (
        special_installments_not_posted(aw["lot"].pk, account.pk, aw["due"], since=past) == 10_000
    )
    assert (
        special_installments_not_posted(aw["lot"].pk, account.pk, aw["due"], since=aw["due"]) == 0
    )
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    _post_dues(aw)
    assert autopay.next_charge(account)[1] == MONTHLY


# --- What the owner sees -------------------------------------------------------------------


def test_notices_link_to_pay_now_and_to_including_it(client, aw):
    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"] + datetime.timedelta(days=20))
    page = client.get(reverse("my_account")).content.decode()
    pay_now = hub.option_url(aw["lot"].pk, hub.PAY).replace("&", "&amp;")
    include = hub.option_url(aw["lot"].pk, hub.MONTHLY, include=1).replace("&", "&amp;")
    assert "autopay pays only the monthly charge" in page
    assert f'href="{pay_now}" data-testid="upcoming-pay-now"' in page
    assert f'href="{include}" data-testid="upcoming-include"' in page
    assert 'data-testid="special-how-to-pay"' in page
    assert "pay this yourself" not in page
    # The include link opens the choice.
    page = client.get(hub.option_url(aw["lot"].pk, hub.MONTHLY, include=1)).content.decode()
    assert 'data-testid="autopay-installments-off" open' in page
    # Once included the installment reads "paid by autopay" and the links go.
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    rows = autopay.mark_upcoming(
        aw["lot"].pk, ledger.upcoming_charges(0, lot_id=aw["lot"].pk, installments=True)
    )
    assert {(r.kind, r.autopay) for r in rows} == {("dues", True), ("special", True)}
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="upcoming-not-autopay"' not in page
    assert 'data-testid="upcoming-include"' not in page
    assert 'data-testid="special-how-to-pay"' not in page


def test_yearly_payers_get_pay_now_but_no_include_link(client, aw):
    _enrol(client, aw, "card", funding="debit")
    autopay.change_schedule(aw["owner"], aw["lot"], schedule="annual", annual_month=1)
    _levy(aw, aw["due"] + datetime.timedelta(days=20))
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="upcoming-pay-now"' in page
    assert 'data-testid="upcoming-include"' not in page
    page = client.get(hub.option_url(aw["lot"].pk, hub.ANNUAL)).content.decode()
    assert 'data-testid="autopay-installments-annual"' in page


@pytest.fixture(autouse=True)
def _at_high_security_level(high_security_level):
    """The High security level's rules (D111), as in test_autopay.py: the
    $500 review limit."""


def test_a_pay_now_bank_payment_still_processing_is_not_charged_again(client, aw):
    """0.92.0 review BUG-005 (in 0.96.0): money already on its way by a one-time
    bank payment to this month's charges is left out of the monthly charge.
    A typed amount pays the oldest open charges first (here the fixture's
    older charges), so it leaves the month alone (0.96.0 review BUG-001)."""
    from payments import checkout as flow

    _enrol(client, aw, "card", funding="debit")
    _levy(aw, aw["due"], aw["due"] + datetime.timedelta(days=60))  # 5,000 each for this home
    sa_service.post_due(today=aw["due"])
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    _post_dues(aw)
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY + 5_000
    _processing_bank_payment(aw, amount_cents=5_000)
    assert flow.processing_cents(aw["lot"].pk) == 5_000
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY + 5_000
    (installment,) = [
        v.entry for v in allocation.open_charges(aw["lot"].pk) if v.entry.kind == "special_assess"
    ]
    _processing_bank_payment(aw, charge_ids=[installment.pk])
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY


def _processing_bank_payment(aw, **kw):
    from payments import checkout as flow
    from payments.models import CheckoutState, PendingCheckout

    assert flow.start(aw["owner"], aw["lot"], method="bank", **kw)
    with system_access("t"):
        checkout = PendingCheckout.objects.unscoped("t").order_by("pk").last()
    PendingCheckout.objects.unscoped("t").filter(pk=checkout.pk).update(
        state=CheckoutState.PROCESSING
    )


def _fine(aw, cents):
    from core.policy import SYSTEM

    return ledger.post_charge(
        lot=aw["lot"],
        kind="other_charge",
        amount_cents=cents,
        description="Fictional fine",
        posted_on=aw["due"],
        actor=SYSTEM,
    )


def test_a_bank_payment_chosen_for_a_fine_leaves_the_monthly_charge_alone(client, aw):
    """0.96.0 review BUG-001: a one-time bank payment still processing that
    the owner chose for another charge (a fine) pays that charge when it
    clears, so autopay still charges the whole month."""
    _enrol(client, aw, "card", funding="debit")
    _post_dues(aw)
    fine = _fine(aw, 5_000)
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY
    _processing_bank_payment(aw, charge_ids=[fine.pk])
    assert autopay.next_charge(_account(aw["lot"]))[1] == MONTHLY
    assert autopay.amount_for(aw["lot"].pk, _account(aw["lot"]).pk, aw["period"])[1] == MONTHLY


def test_what_a_chosen_bank_payment_leaves_over_still_counts(client, aw):
    """The part of a chosen payment beyond its charge pays the month by the
    rule when it clears, so only that part is left out of the charge."""
    _enrol(client, aw, "card", funding="debit")
    dues = _post_dues(aw)
    fine = _fine(aw, 5_000)
    _processing_bank_payment(aw, charge_ids=[fine.pk, dues.pk])
    assert autopay.next_charge(_account(aw["lot"]))[1] == 0


def test_my_account_says_under_autopay_whether_it_pays_the_special_assessment(client, aw):
    """Owner 2026-12-14 (0.108): with a special assessment still to pay, a
    line under "Autopay: Monthly" says whether autopay includes it; when it
    doesn't, an "Include in monthly payment" link (not a button) opens the
    choice."""
    _enrol(client, aw, "card", funding="debit")
    page = client.get(reverse("my_account")).content.decode()
    assert 'data-testid="special-autopay"' not in page  # no special assessment yet
    _levy(aw, aw["due"] + datetime.timedelta(days=20))
    page = client.get(reverse("my_account")).content.decode()
    line = page.split('data-testid="special-autopay"')[1].split("</p>")[0]
    include = hub.option_url(aw["lot"].pk, hub.MONTHLY, include=1).replace("&", "&amp;")
    assert "not" in line.lower()
    assert f'href="{include}"' in line and "Include in monthly payment" in line
    assert '<a class="btn' not in line
    autopay.set_installments(aw["owner"], aw["lot"], include=True)
    page = client.get(reverse("my_account")).content.decode()
    line = page.split('data-testid="special-autopay"')[1].split("</p>")[0]
    assert 'data-testid="special-autopay-include"' not in line

"""The low money points of the review before owners get access (#650): a refund check's
entry, credit a bank can still take back, late fees and interest while a bank payment is
on its way,
and one statement file uploaded twice."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import disbursements as disb
from ledger import interest, services
from ledger.bankfeeds import imports
from ledger.bankfeeds.base import BankFeedError
from ledger.models import BankTransaction, DisbursementEntry, LedgerEntry
from ledger.tests.test_disbursements import TODAY, _approved_refund, _refund
from ledger.tests.test_disbursements import w as refunds  # noqa: F401
from ledger.tests.test_finance_options import _interest_setup, _last
from ledger.tests.test_finance_options import w as options  # noqa: F401
from ledger.tests.test_import_safety import _csv, _import, _totals
from ledger.tests.test_import_safety import w as bank  # noqa: F401
from ledger.tests.test_late_fees import AFTER_GRACE, MONTH
from ledger.tests.test_late_fees import w as fees  # noqa: F401
from payments.models import CheckoutState, PendingCheckout, StripePayment

pytestmark = pytest.mark.django_db


# --- A refund by check -------------------------------------------------------------------------


def _issued(w):
    old, batch = _approved_refund(w)
    (check,) = disb.issue_checks(batch, first_number="1042", issued_on=TODAY, actor=w["manager"])
    return old, check, DisbursementEntry.objects.unscoped("t").get(check_record=check).entry


def test_a_refund_checks_entry_is_never_reversed_by_hand(client, refunds):  # noqa: F811
    old, check, entry = _issued(refunds)
    with pytest.raises(services.LedgerError, match="Void the check"):
        services.reverse_entry(entry, reason="Mistake", actor=refunds["board"])
    assert disb.account_credit(old) == 0
    client.force_login(refunds["board"])
    page = client.get(reverse("lot_ledger", args=[entry.lot_id])).content.decode()
    assert "Paid by check. To take it back, void the check" in page
    disb.void_check(check, reason="Lost", actor=refunds["board"])
    assert disb.account_credit(old) == 12345


def test_a_check_whose_entry_was_reversed_before_can_still_be_voided(refunds):  # noqa: F811
    old, check, entry = _issued(refunds)
    with system_access("t"):
        done = LedgerEntry.objects.create(
            lot_id=entry.lot_id,
            posted_on=TODAY,
            kind="reversal",
            amount_cents=-entry.amount_cents,
            reverses=entry,
            description="Reversed by hand",
        )
    event = disb.void_check(check, reason="Lost", actor=refunds["board"])
    assert event.reversal_id == done.pk and disb.check_status(check) == "voided"
    assert disb.account_credit(old) == 12345  # once, not twice


@pytest.mark.parametrize(("days", "warned"), [(1, True), (30, False)])
def test_a_refund_names_a_payment_the_bank_can_still_send_back(
    client,
    refunds,  # noqa: F811
    days,
    warned,
):
    lot = refunds["lots"][0]
    services.record_payment(
        lot=lot,
        amount_cents=5000,
        received_on=TODAY - datetime.timedelta(days=days),
        method="check",
        reference="78",
        actor=refunds["board"],
    )
    account = disb._open_account(lot.pk)
    client.force_login(refunds["board"])
    url = reverse("disbursement_new") + f"?kind=refund&account={account.pk}"
    assert (b"can still send it back" in client.get(url).content) is warned
    batch = _refund(refunds, account, amount=5000)
    page = client.get(reverse("disbursement_detail", args=[batch.pk])).content
    assert (b"can still send it back" in page) is warned


# --- Late fees and bank payments on their way -----------------------------------------------------


def _bank_payment(lot, day, cents=4500, state=CheckoutState.PROCESSING):
    with system_access("t"):
        dues = LedgerEntry.objects.get(lot=lot, kind="assessment")
        payer = make_member()
    return PendingCheckout.objects.create(
        nonce=f"{lot.pk}".rjust(64, "n"),
        lot=lot,
        account_id=dues.account_id,
        person=payer.person,
        user=payer,
        method="bank",
        charge_ids=[dues.pk],
        base_cents=cents,
        total_cents=cents,
        state=state,
        created_at=timezone.make_aware(datetime.datetime.combine(day, datetime.time(12))),
        expires_at=timezone.now() + datetime.timedelta(days=30),
    )


@pytest.mark.parametrize(
    ("day", "cents", "late"),
    [(16, 4500, False), (17, 4500, True), (16, 1000, True)],
    ids=["in-time", "after-the-grace-period", "part-of-it"],
)
def test_a_bank_payment_on_its_way_in_time_is_not_late(fees, day, cents, late):  # noqa: F811
    lot = fees["late"]
    _bank_payment(lot, datetime.date(2026, 10, day), cents)
    waiting: list = []
    rows = services.late_fee_candidates(
        year=MONTH[0], month=MONTH[1], on=AFTER_GRACE, on_the_way=waiting
    )
    assert [r["lot"] for r in rows] == ([lot] if late else [])
    assert waiting == ([] if late else [lot.label])


def test_the_fee_is_due_once_that_payment_fails(fees):  # noqa: F811
    row = _bank_payment(fees["late"], datetime.date(2026, 10, 16))
    assert services.post_late_fees(year=2026, month=10, actor=fees["board"], on=AFTER_GRACE) == 0
    PendingCheckout.objects.unscoped("t").filter(pk=row.pk).update(state=CheckoutState.FAILED)
    assert services.post_late_fees(year=2026, month=10, actor=fees["board"], on=AFTER_GRACE) == 1


def test_a_month_closed_later_knows_the_payment_that_cleared_meanwhile(fees):  # noqa: F811
    lot = fees["late"]
    checkout = _bank_payment(lot, datetime.date(2026, 10, 16), state=CheckoutState.PAID)
    entry = services.record_payment(
        lot=lot, amount_cents=4500, received_on=datetime.date(2026, 11, 2), actor=fees["board"]
    )
    end = datetime.date(2026, 10, 31)
    assert services.late_fee_candidates(year=2026, month=10, on=end) != []
    StripePayment.objects.create(
        checkout=checkout,
        lot=lot,
        entry=entry,
        payment_intent_id="pi_1",
        charge_id="ch_1",
        method="bank",
        base_cents=4500,
    )
    assert services.late_fee_candidates(year=2026, month=10, on=end) == []


def test_what_somebody_pays_late_by_check_is_still_late(fees):  # noqa: F811
    """Stand-in SIR-4779: a small bank payment made in time excuses only itself."""
    lot, end = fees["late"], datetime.date(2026, 10, 31)
    checkout = _bank_payment(lot, datetime.date(2026, 10, 16), cents=1000, state=CheckoutState.PAID)
    entry = services.record_payment(
        lot=lot, amount_cents=1000, received_on=datetime.date(2026, 11, 2), actor=fees["board"]
    )
    StripePayment.objects.create(
        checkout=checkout,
        lot=lot,
        entry=entry,
        payment_intent_id="pi_1",
        charge_id="ch_1",
        method="bank",
        base_cents=1000,
    )
    services.record_payment(
        lot=lot, amount_cents=3500, received_on=datetime.date(2026, 11, 5), actor=fees["board"]
    )
    rows = services.late_fee_candidates(year=2026, month=10, on=end)
    assert [r["lot"] for r in rows] == [lot]


def test_a_check_after_the_month_takes_nothing_from_a_payment_made_in_time(fees):  # noqa: F811
    """Stand-in SIR-4780."""
    lot, end = fees["late"], datetime.date(2026, 10, 31)
    _bank_payment(lot, datetime.date(2026, 10, 16))
    services.record_payment(
        lot=lot, amount_cents=2000, received_on=datetime.date(2026, 11, 2), actor=fees["board"]
    )
    assert services.late_fee_candidates(year=2026, month=10, on=end) == []


def test_the_close_names_the_home_also_when_no_other_is_late(fees):  # noqa: F811
    from ledger.books import close

    _bank_payment(fees["late"], datetime.date(2026, 10, 16))
    check = close._late_fee_check("2026-10")
    assert not check.items and fees["late"].label in check.ok_text


# --- Interest while a bank payment is on its way ------------------------------------------------


@pytest.fixture
def overdue(options):  # noqa: F811
    """Homes A and B owe two months of $45.00, both more than 30 days late on the 15th."""
    _interest_setup()
    return options


def _sent(lot, day, cents, state=CheckoutState.PROCESSING):
    with system_access("t"):
        dues = LedgerEntry.objects.filter(lot=lot, kind="assessment").order_by("posted_on")
        first, payer = dues.first(), make_member()
        return PendingCheckout.objects.create(
            nonce=f"{lot.pk}-{day}".rjust(64, "n"),
            lot=lot,
            account_id=first.account_id,
            person=payer.person,
            user=payer,
            method="bank",
            charge_ids=[],
            base_cents=cents,
            total_cents=cents,
            state=state,
            created_at=timezone.make_aware(datetime.datetime.combine(day, datetime.time(12))),
            expires_at=timezone.now() + datetime.timedelta(days=30),
        )


def _principal(lot):
    m = _last()
    rows = interest.candidates(year=m.year, month=m.month)
    return next((r.principal_cents for r in rows if r.lot.pk == lot.pk), 0)


@pytest.mark.parametrize(
    ("day", "cents", "principal"),
    [(15, 9000, 0), (14, 4500, 4500), (14, 1000, 8000), (16, 9000, 9000)],
    ids=["on-the-day", "one-month", "part-of-it", "a-day-late"],
)
def test_interest_counts_a_bank_payment_on_the_day_it_was_sent(overdue, day, cents, principal):
    lot = overdue["lot_a"]
    assert _principal(lot) == 9000
    _sent(lot, _last().replace(day=day), cents)
    assert _principal(lot) == principal
    assert _principal(overdue["lot_b"]) == 9000


def test_interest_follows_when_the_bank_refuses_the_payment(overdue):
    lot, m = overdue["lot_a"], _last()
    checkout = _sent(lot, m.replace(day=14), 9000)
    assert interest.post_interest(year=m.year, month=m.month, actor=SYSTEM) == 1  # home B
    checkout.state = CheckoutState.FAILED
    checkout.save(update_fields=["state"])
    assert interest.post_interest(year=m.year, month=m.month, actor=SYSTEM) == 1
    assert _principal(lot) == 0  # posted, once


def test_the_daily_run_waits_for_the_day_after_the_posting_day(overdue):
    m = _last()
    assert interest.run_monthly(today=m.replace(day=15)) == 0  # a payment today still counts
    assert interest.run_monthly(today=m.replace(day=16)) == 2
    with system_access("t"):
        days = set(LedgerEntry.objects.filter(kind="interest").values_list("posted_on", flat=True))
    assert days == {m.replace(day=15)}


def test_interest_leaves_out_a_payment_that_was_posted_after_the_day(overdue):
    lot, m = overdue["lot_a"], _last()
    checkout = _sent(lot, m.replace(day=14), 9000, state=CheckoutState.PAID)
    entry = services.record_payment(
        lot=lot, amount_cents=9000, received_on=m.replace(day=18), actor=overdue["board"]
    )
    assert _principal(lot) == 9000  # a check that came on the 18th is late
    StripePayment.objects.create(
        checkout=checkout,
        lot=lot,
        entry=entry,
        payment_intent_id="pi_9",
        charge_id="ch_9",
        method="bank",
        base_cents=9000,
    )
    assert _principal(lot) == 0
    services.reverse_entry(entry, reason="Sent back by the bank", actor=overdue["board"])
    assert _principal(lot) == 9000


# --- One statement file twice -------------------------------------------------------------------


def test_two_open_previews_of_one_file_store_every_line_once(bank):  # noqa: F811
    first = _import(bank, _csv((2026, 1)))
    second = _import(bank, _csv((2026, 1)))
    assert imports.commit(first, actor=bank["manager"], confirm_warnings=True)["new"] == 44
    before = _totals(bank["conn"])
    with pytest.raises(BankFeedError, match="came in since this preview"):
        imports.commit(second, actor=bank["manager"], confirm_warnings=True)
    assert _totals(bank["conn"]) == before and BankTransaction.objects.count() == 44
    second.refresh_from_db()
    lines = list(second.lines.all())
    assert second.duplicates == 44 and not any(x.include for x in lines)
    assert {x.duplicate_kind for x in lines} == {"same"}
    # One ticked again on purpose is a person's choice, as before.
    imports.set_included(second, [lines[0].pk], actor=bank["manager"])
    assert imports.commit(second, actor=bank["manager"], confirm_warnings=True)["new"] == 1


def test_opening_a_waiting_import_marks_what_arrived_since(client, bank):  # noqa: F811
    first = _import(bank, _csv((2026, 1)))
    second = _import(bank, _csv((2026, 1)))
    imports.commit(first, actor=bank["manager"], confirm_warnings=True)
    client.force_login(bank["manager"])
    page = client.get(reverse("bank_import_review", args=[second.pk]))
    assert b"came in since this preview" in page.content
    assert page.context["included_count"] == 0


def test_the_manager_cannot_propose_what_the_board_could_never_approve(client, refunds):  # noqa: F811
    """Stand-in SIR-4785."""
    from ledger import charge_reversals

    _old, _check, entry = _issued(refunds)
    with pytest.raises(charge_reversals.ReversalError, match="Void the check"):
        charge_reversals.propose(entry, reason="Mistake", actor=refunds["manager"])
    client.force_login(refunds["manager"])
    page = client.get(reverse("lot_ledger", args=[entry.lot_id])).content.decode()
    assert "Paid by check. To take it back, void the check" in page

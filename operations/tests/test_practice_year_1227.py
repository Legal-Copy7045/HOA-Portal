# ruff: noqa: F811  (the shared fixture)
"""What the practice year of 0.205.0 found (#808): the yearly limit offered for routine bills,
false duplicate alarms, one old invoice that stopped all later charges, and the mail service
asked for a W-9. Fictional data only."""

from __future__ import annotations

import datetime
from types import SimpleNamespace

import pytest
from django.utils import timezone

from comms.models import Mailing, MailingKind, ProviderMailing
from core.scoping import system_access
from ledger import anomalies
from ledger.tests.test_settle import DAY, bill, line, state, w  # noqa: F401
from operations import standing_together, use_charges, vendor_chase, vendor_onboarding
from operations.models import Invoice, InvoiceApproval, Vendor
from operations.onboarding_models import VendorProfile
from operations.tests.test_use_charges import CHARGE, on, only, sent

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("days", "a_year"),
    [
        ((0, 30, 61), 12),  # monthly
        ((0, 7, 14, 21), 52),  # weekly
        ((0, 91, 182), 4),  # each quarter
        ((0, 1, 2, 3), 53),  # never more than weekly
        ((0, 0, 30, 30, 61, 61), 24),  # two meters, billed the same day
        ((0, 0, 0), 3),  # all on one day: only what came
    ],
)
def test_the_yearly_limit_offered_covers_a_full_year_of_bills(days, a_year):
    start = datetime.date(2027, 4, 1)
    bills = [SimpleNamespace(invoice_date=start + datetime.timedelta(days=d)) for d in days]
    assert standing_together._bills_a_year(bills) == a_year


@pytest.mark.usefixtures("fixed_day")
def test_an_old_invoice_does_not_stop_a_charge_that_is_plainly_another_ones(w):
    on(w, tolerance_cents=1_00)
    old = sent(w, 9_10, day=DAY - datetime.timedelta(days=60))
    new = sent(w, 44_00, number="B-2")
    line(w, 44_00, CHARGE)
    assert use_charges.settle_waiting() == 1
    assert (state(old), state(new)) == ("approved", "paid")


@pytest.mark.usefixtures("fixed_day")
@pytest.mark.parametrize("old", [9_10, 50])
def test_two_new_invoices_of_the_same_amount_still_wait(w, old):
    on(w, tolerance_cents=1_00)
    sent(w, old, day=DAY - datetime.timedelta(days=60))
    sent(w, 44_00, number="B-2")
    sent(w, 44_00, number="B-3")
    line(w, 44_00, CHARGE)
    assert "older one is still open" in only().why


@pytest.mark.usefixtures("fixed_day")
@pytest.mark.parametrize("old", [9_10, 50])
def test_a_late_charge_is_not_taken_for_a_newer_invoice_of_the_same_amount(w, old):
    on(w, tolerance_cents=1_00)
    sent(w, old, day=DAY - datetime.timedelta(days=60))
    sent(w, 44_00, number="B-2", day=DAY - datetime.timedelta(days=12))
    sent(w, 44_00, number="B-3")
    line(w, 44_00, CHARGE)
    assert "older one is still open" in only().why


@pytest.mark.usefixtures("fixed_day")
@pytest.mark.parametrize("old", [9_10, 50])  # 50: the oldest run fits the tolerance too
def test_a_charge_that_several_invoices_also_come_to_waits(w, old):
    on(w, tolerance_cents=1_00)
    sent(w, old, day=DAY - datetime.timedelta(days=60))
    for n, cents in enumerate((20_00, 24_00, 44_00)):
        sent(w, cents, number=f"C-{n}")
    line(w, 44_00, CHARGE)
    assert use_charges.settle_waiting() == 0
    assert "older one is still open" in only().why


@pytest.mark.usefixtures("fixed_day")
def test_an_invoice_not_approved_yet_that_also_fits_makes_it_wait(w):
    on(w, tolerance_cents=1_00)
    sent(w, 9_10, day=DAY - datetime.timedelta(days=60))
    sent(w, 44_00, number="B-2")
    bill(w, 44_00, state="pending_approval", number="B-3")
    line(w, 44_00, CHARGE)
    assert use_charges.settle_waiting() == 0


def _send(w, vendor, number, *, linked=True):
    invoice = Invoice.objects.create(
        vendor=vendor,
        number=number,
        invoice_date=timezone.localdate(),
        amount_cents=1_16,
        category=w["cat"],
        state="approved",
        entered_by=w["manager"],
    )
    if linked:
        with system_access("t"):
            mailing = Mailing.objects.create(
                kind=MailingKind.LETTER,
                homes_count=1,
                letters_count=1,
                letter_date=timezone.localdate(),
                created_by=w["board"],
            )
            ProviderMailing.objects.create(
                mailing=mailing, live=True, invoice=invoice, sent_by=w["board"]
            )
    return invoice


def _duplicates():
    return [f for f in anomalies.detect() if f.rule == "duplicate_invoice"]


def test_the_portals_own_mailings_are_no_duplicates_of_each_other(w):
    mail = Vendor.objects.create(name="PostGrid")
    _send(w, mail, "PG-1041")
    _send(w, mail, "PG-1042")
    assert _duplicates() == []
    # One a person typed in beside them is compared as ever.
    _send(w, mail, "PG-1043", linked=False)
    assert len(_duplicates()) == 2


@pytest.mark.usefixtures("fixed_day")
def test_the_mail_service_is_asked_for_no_documents(w):
    mail = Vendor.objects.create(name="PostGrid", email="billing@example.com")
    other = Vendor.objects.create(name="Pretend Post LLC (test)", email="post@example.com")
    for n, vendor in enumerate((mail, other)):
        _send(w, vendor, f"PG-{n}", linked=False)
    assert vendor_onboarding.vendors_missing_w9() == [other]
    assert not vendor_onboarding.required_documents(mail)
    assert not vendor_chase._needs(mail, vendor_chase.CERTIFICATE)
    assert vendor_chase._needs(other, vendor_chase.CERTIFICATE)
    assert "w9" in vendor_onboarding.not_asked(mail)
    assert vendor_onboarding.not_asked(other) == set()
    assert vendor_onboarding.missing_for_grandfathered(mail) == []
    # One that was asked before this rule has a record of another kind of work.
    VendorProfile.objects.create(vendor=mail, vendor_type="other", invited_by=w["board"])
    assert vendor_onboarding.vendors_missing_w9() == [other]
    assert not vendor_onboarding.required_documents(mail)


def test_who_set_up_the_vendor_and_approves_is_said_once_a_year(w):
    vendor = Vendor.objects.create(name="Bramblewick Ponds (test)")
    for n in range(3):
        invoice = _send(w, vendor, f"X-{n}00", linked=False)
        InvoiceApproval.objects.create(
            invoice=invoice, approver=w["board"], decision="approve", amount_cents=1_16
        )
    now = timezone.now()
    since = timezone.localdate() - datetime.timedelta(days=30)

    def keys(changes):
        found = anomalies._self_approved(since, {}, changes, {vendor.pk: w["board"].pk})
        return {f.key for f in found}

    assert len(keys({})) == 1
    before = [(now - datetime.timedelta(days=1), w["board"].pk)]
    assert keys({vendor.pk: before}).isdisjoint(keys({}))  # its payee details changed: again

"""A vendor's first bill needs a second person (D-SIMPLER, owner 2026-12-25).

One board member may add a vendor and approve a work-order estimate alone since
D-SIMPLER, so the first bill is where somebody else always looks: whatever its
amount, whatever Approval rules says, and also through a contract."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community.models import BoardSeat
from core import approval_rules as ar
from core.scoping import system_access
from operations import services
from operations.demo_files import attach_sample_invoice
from operations.models import Vendor
from operations.tests.test_invoice_spending import DAY, w  # noqa: F401 - shared fixture

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _one_board_member_approves():
    ar._record("invoice.approve", ar.APPROVERS, ar.ONE, actor=None, how="test")


def _bill(w, number, *, by="b1", vendor=None, cents=4000, **kw):  # noqa: F811
    inv = services.create_invoice(
        vendor=vendor or w["vendor"],
        number=number,
        invoice_date=DAY,
        amount_cents=cents,
        category=w["cat"],
        actor=w[by],
        **kw,
    )
    attach_sample_invoice(inv, w[by])
    inv = services.INVOICE.apply(inv, "submit", actor=w[by])
    inv.refresh_from_db()
    return inv


def test_the_first_bill_needs_somebody_else_and_the_next_does_not(w):  # noqa: F811
    first = _bill(w, "A-1")
    assert services.first_bill(first)
    with pytest.raises(services.OperationsError, match="first bill from this vendor"):
        services.approve(first, actor=w["b1"])
    first.refresh_from_db()
    assert first.state == "pending_approval"
    # A second bill waiting beside it changes nothing.
    second = _bill(w, "A-2")
    assert services.first_bill(second) and services.first_bill(first)
    assert services.approve(first, actor=w["b2"]).state == "approved"
    assert not services.first_bill(second)
    assert services.approve(second, actor=w["b1"]).state == "approved"
    # Another vendor starts again.
    other = Vendor.objects.create(name="Pond Pros (demo)")
    assert services.first_bill(_bill(w, "P-1", vendor=other))


def test_a_rejected_first_bill_does_not_count(w):  # noqa: F811
    first = _bill(w, "A-1")
    services.reject(first, note="Wrong amount", actor=w["b2"])
    again = _bill(w, "A-1b")
    assert services.first_bill(again)
    with pytest.raises(services.OperationsError, match="first bill"):
        services.approve(again, actor=w["b1"])


def test_a_first_bill_one_member_approved_and_another_rejected_does_not_count(w):  # noqa: F811
    ar._record("invoice.approve", ar.APPROVERS_OVER, ar.TWO, actor=None, how="test")
    first = _bill(w, "A-1", by="manager", cents=300_000)
    services.approve(first, actor=w["b2"])
    services.reject(first, note="Never came", actor=w["b1"])
    assert services.first_bill(_bill(w, "A-2"))


def test_waiting_days_never_finish_a_first_bill(w):  # noqa: F811
    from core.tests.test_approval_rules import fresh

    ar._record("invoice.approve", ar.APPROVERS, ar.OTHER, actor=None, how="test")
    ar._record("invoice.approve", ar.ESCALATE, 3, actor=None, how="test")
    long_ago = timezone.now() - datetime.timedelta(days=10)
    first = _bill(w, "A-1")
    type(first).objects.filter(pk=first.pk).update(created_at=long_ago)
    first.refresh_from_db()
    assert not services.may_approve_own(w["b1"], first)
    with pytest.raises(services.OperationsError):
        services.approve(first, actor=w["b1"], request=fresh(w["b1"]))
    services.approve(first, actor=w["b2"])
    second = _bill(w, "A-2")  # not the first: the days apply as before
    type(second).objects.filter(pk=second.pk).update(created_at=long_ago)
    second.refresh_from_db()
    assert services.approve(second, actor=w["b1"], request=fresh(w["b1"])).state == "approved"


def test_a_contract_its_only_approver_bills_under_does_not_stand_in(w):  # noqa: F811
    contract = services.create_contract(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=40000,
        total_cap_cents=100000,
        starts_on=datetime.date(2026, 1, 1),
        citation="Board resolution 2026-02",
        actor=w["b1"],
    )
    contract = services.approve_contract(contract, note="Minutes", actor=w["b2"])
    assert _bill(w, "C-1", by="b2", contract=contract).state == "pending_approval"


@pytest.mark.parametrize("approver", ["b1", "b2"])
def test_a_contract_one_person_made_does_not_stand_in_for_the_second(w, approver):  # noqa: F811
    ar._record("contract.approve", ar.APPROVERS, ar.ONE, actor=None, how="test")
    contract = services.create_contract(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        amount_cap_cents=40000,
        total_cap_cents=100000,
        starts_on=datetime.date(2026, 1, 1),
        citation="Board resolution 2026-02",
        actor=w["b1"],
    )
    contract = services.approve_contract(contract, note="Minutes", actor=w[approver])
    bill = _bill(w, "C-1", contract=contract)
    # Entered and approved by one person: the bill waits. Approved by another: as before.
    assert bill.state == ("pending_approval" if approver == "b1" else "approved")


def test_the_page_says_why_and_offers_no_dead_end(client, w):  # noqa: F811
    bill = _bill(w, "A-1")
    url = reverse("invoice_detail", args=[bill.pk])
    client.force_login(w["b1"])
    page = client.get(url).content.decode()
    assert 'data-testid="first-bill"' in page and "first bill from this vendor" in page
    assert reverse("invoice_action", args=[bill.pk, "approve"]) not in page
    client.force_login(w["b2"])
    page = client.get(url).content.decode()
    assert reverse("invoice_action", args=[bill.pk, "approve"]) in page


def test_the_only_board_member_is_not_stuck(w):  # noqa: F811
    """A board of one still finishes it; setup mode alone does not (D-OWN-BILL)."""
    from core import setup_mode
    from core.tests.test_approval_rules import fresh

    setup_mode.start()
    bill = _bill(w, "A-1")
    with pytest.raises(services.OperationsError, match="first bill from this vendor"):
        services.approve(bill, actor=w["b1"], request=fresh(w["b1"]))
    with system_access("test"):
        BoardSeat.objects.exclude(person__user=w["b1"]).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1), end_reason="resigned"
        )
    assert services.approve(bill, actor=w["b1"], request=fresh(w["b1"])).state == "approved"

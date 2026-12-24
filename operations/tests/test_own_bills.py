"""Who approves a bill they entered or submitted themselves (D-OWN-BILL, owner
2026-12-24): up to the amount on Approval rules, or as the only board member, with a
fresh check; never a vendor they are or have an interest in."""

from __future__ import annotations

import datetime

import pytest
from django.utils import timezone

from community.models import BoardSeat, Person
from core import approval_rules as ar
from core import my_items, setup_mode
from core.models import ApprovalRuleUse, SoloApproval
from core.scoping import system_access
from core.tests.test_setup_mode import fresh, stale
from operations import services, vendor_onboarding
from operations.models import Contract, ContractApproval
from operations.services import OperationsError
from operations.tests.test_expense_lines import bill, w  # noqa: F401

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def limit():
    """Up to $500: whoever entered it. Above: one other board member."""
    for setting, value in (
        (ar.APPROVERS, ar.ONE),
        (ar.APPROVERS_OVER, ar.OTHER),
    ):
        ar._record(services.INVOICE_RULE, setting, value, actor=None, how="test")
    from community.services import set_rule
    from core.policy import SYSTEM

    set_rule(key="invoice.dual_approval_cents", value="50001", citation="Test", actor=SYSTEM)


@pytest.fixture
def sole(w):  # noqa: F811
    """Only w["board"] is left on the board."""
    with system_access("test"):
        person = Person.objects.get(user=w["board2"])
        BoardSeat.objects.filter(person=person).update(
            ended_on=timezone.localdate() - datetime.timedelta(days=1),
            end_reason="resigned",
        )


def mine(w, cents, **over):  # noqa: F811
    return bill(w, entered="board", submitted="board", cents=cents, **over)


def state(invoice):
    invoice.refresh_from_db()
    return invoice.state


def page(client, user, invoice):
    client.force_login(user)
    return client.get(f"/finance/invoices/{invoice.pk}/").content.decode()


def test_up_to_the_amount_alone_with_the_check_and_marked(w, limit, client):  # noqa: F811
    invoice = mine(w, 50_000)
    assert "Your approval" in page(client, w["board"], invoice)
    assert [i for i in my_items.items_for(w["board"]) if i.area == "Invoices"]
    with pytest.raises(OperationsError, match="confirm it's you"):
        services.approve(invoice, actor=w["board"], request=stale(w["board"]))
    services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    assert state(invoice) == "approved"
    use = ApprovalRuleUse.objects.get()
    assert (use.key, use.basis, use.by) == ("invoice.approve", ar.BASIS_RULE, w["board"])


def test_above_the_amount_one_second_person(w, limit, client):  # noqa: F811
    invoice = mine(w, 50_001)
    with pytest.raises(OperationsError, match="other board members must approve it"):
        services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    text = page(client, w["board"], invoice)
    assert "Your approval" not in text and "invoice-who-approves" in text
    other = Person.objects.unscoped("test").get(user=w["board2"]).display_name
    assert "You entered or submitted this invoice." in text and f"{other} can approve it" in text
    services.approve(invoice, actor=w["board2"])  # one is enough
    assert state(invoice) == "approved"


def test_until_a_limit_is_set_a_second_person_also_in_setup_mode(w, client):  # noqa: F811
    invoice = mine(w, 10_000)
    setup_mode.start(reason="fresh install")
    with pytest.raises(OperationsError, match="other board members must approve it"):
        services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    assert "Your approval" not in page(client, w["board"], invoice)


def test_the_only_board_member_approves_their_own(w, sole, client):  # noqa: F811
    invoice = mine(w, 900_000)
    assert "Your approval" in page(client, w["board"], invoice)
    with pytest.raises(OperationsError, match="You are the only board member"):
        services.approve(invoice, actor=w["board"], request=stale(w["board"]))
    services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    assert state(invoice) == "approved"
    assert SoloApproval.objects.filter(basis="sole_board").exists()


@pytest.mark.parametrize("how", ["interest", "name", "email"])
def test_never_a_vendor_of_ones_own(w, sole, limit, client, monkeypatch, how):  # noqa: F811
    """At any amount, whoever entered it, and as the only board member."""
    invoice = bill(w, cents=10_000)  # the manager's
    vendor, board = invoice.vendor, w["board"]
    if how == "interest":
        monkeypatch.setattr(vendor_onboarding, "person_conflicted", lambda u, v: u == board)
    elif how == "name":
        name = Person.objects.unscoped("test").get(user=board).display_name
        type(vendor).objects.filter(pk=vendor.pk).update(name=name.upper())
    else:
        type(vendor).objects.filter(pk=vendor.pk).update(email=board.email.upper())
    invoice = type(invoice).objects.get(pk=invoice.pk)
    for step in (
        lambda: services.approve(invoice, actor=board, request=fresh(board)),
        lambda: services.change_expense_line(
            invoice, w["snow"].pk, actor=board, request=fresh(board)
        ),
    ):
        with pytest.raises(OperationsError, match="another board member approves it"):
            step()
    assert state(invoice) == "pending_approval"
    text = page(client, board, invoice)
    assert "Your approval" not in text and "No board member can approve it now" in text


def test_a_contract_they_approved_with_an_interest_approves_no_bill(w, monkeypatch):  # noqa: F811
    contract = Contract.objects.create(
        vendor=w["vendor"],
        title="Mowing",
        category=w["cat"],
        schedule="monthly",
        citation="Minutes (test)",
        amount_cap_cents=100_000,
        starts_on=datetime.date(2026, 1, 1),
        ends_on=datetime.date(2026, 12, 31),
        state="active",
        entered_by=w["manager"],
    )
    ContractApproval.objects.create(
        contract=contract, approver=w["board"], amount_cap_cents=100_000
    )
    first = bill(w)
    type(first).objects.filter(pk=first.pk).update(contract=contract)
    first.refresh_from_db()
    monkeypatch.setattr("operations.spending.approval_view", lambda i: {"warnings": []})
    assert services._contract_period(first)
    monkeypatch.setattr(vendor_onboarding, "person_conflicted", lambda u, v: u == w["board"])
    assert services._contract_period(first) == ""

"""Who approves a bill they entered or submitted themselves (D-OWN-BILL, owner
2026-12-24): up to the amount on Approval rules, or as the only board member, with a
fresh check; never a vendor they are or have an interest in."""

from __future__ import annotations

import datetime
import re

import pytest
from django.utils import timezone

from community.models import BoardSeat, Person
from core import approval_rules as ar
from core import my_items, setup_mode
from core.models import ApprovalRuleUse, SoloApproval
from core.scoping import system_access
from core.tests.test_setup_mode import fresh, stale
from operations import services, vendor_onboarding
from operations.demo_files import attach_sample_invoice
from operations.models import Contract, ContractApproval
from operations.services import OperationsError
from operations.tests.test_expense_lines import DAY, bill, w  # noqa: F401

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fixed_day")]


@pytest.fixture
def limit(w):  # noqa: F811
    """Up to $500: whoever entered it. Not the vendor's first bill (D-SIMPLER)."""
    earlier = services.create_invoice(
        vendor=w["vendor"],
        number="PL-0",
        invoice_date=DAY,
        amount_cents=10_000,
        category=w["cat"],
        actor=w["manager"],
    )
    attach_sample_invoice(earlier, actor=w["manager"])
    services.INVOICE.apply(earlier, "submit", actor=w["manager"])
    earlier.refresh_from_db()
    services.approve(earlier, actor=w["board2"])
    ar._record(services.INVOICE_RULE, ar.OWN_UP_TO, 50_000, actor=None, how="test")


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


@pytest.mark.parametrize("own", [50_000, 900_000])
def test_two_approvals_stay_two_and_contracts_dont_change(w, own):  # noqa: F811
    ar._record(services.INVOICE_RULE, ar.OWN_UP_TO, own, actor=None, how="test")
    invoice = mine(w, 250_000)
    assert services.approvals_required(invoice) == 2
    with pytest.raises(OperationsError, match="other board members must approve it"):
        services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    services.approve(invoice, actor=w["board2"])
    assert state(invoice) == "pending_approval"  # the second is still missing
    assert not ar.starter_may_approve("contract.approve", 10_000)
    assert ar.threshold("contract.approve") == 250_000


def test_setting_it_is_proposed_and_lowering_it_is_at_once(w, client):  # noqa: F811
    from core.tests.test_setup_mode import _mfa

    key, box = services.INVOICE_RULE, "own_up_to"
    _mfa(client, w["board"])
    url = "/settings/approval-rules/"
    row = client.get(url).content.decode().split(f'data-key="{key}"')[1].split("</article>")[0]
    assert "May approve a bill they entered, up to" in row and 'placeholder="off"' in row
    name = next(n for n in re.findall(r'name="([^"]+)"', row) if n.endswith(box))
    assert ar.value(key, ar.OWN_UP_TO) is None
    client.post(url, {"key": key, name: "500"})
    assert ar.value(key, ar.OWN_UP_TO) is None  # proposed, after the notice
    assert [a.payload["changes"] for a in ar.pending()] == [
        [{"key": key, "setting": box, "value": "50000"}]
    ]
    ar._record(key, ar.OWN_UP_TO, 50_000, actor=None, how="test")
    assert f'name="{name}" value="500"' in client.get(url).content.decode()
    client.post(url, {"key": key, name: "200"})
    assert ar.value(key, ar.OWN_UP_TO) == 20_000
    client.post(url, {"key": key, name: ""})
    assert ar.value(key, ar.OWN_UP_TO) is None


def test_the_only_board_member_approves_their_own(w, sole, client):  # noqa: F811
    invoice = mine(w, 900_000)
    assert "Your approval" in page(client, w["board"], invoice)
    with pytest.raises(OperationsError, match="You are the only board member"):
        services.approve(invoice, actor=w["board"], request=stale(w["board"]))
    services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    assert state(invoice) == "approved"
    assert SoloApproval.objects.filter(basis="sole_board").exists()


@pytest.mark.parametrize("how", ["interest", "name", "email"])
def test_never_a_vendor_of_ones_own(w, limit, sole, client, monkeypatch, how):  # noqa: F811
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


def test_two_approvals_fixed_at_submit_stay_two(w, client):  # noqa: F811
    """Raising the amounts afterwards never lets whoever entered it complete it alone."""
    invoice = mine(w, 300_000)
    invoice.refresh_from_db()
    assert invoice.required_approvals == 2
    ar._record(services.INVOICE_RULE, ar.OWN_UP_TO, 500_000, actor=None, how="test")
    assert not services.may_approve_own(w["board"], invoice)
    with pytest.raises(OperationsError, match="other board members"):
        services.approve(invoice, actor=w["board"], request=fresh(w["board"]))
    assert state(invoice) == "pending_approval" and not invoice.approvals.exists()


def test_the_waiting_list_approves_only_the_line_it_showed(w):  # noqa: F811
    from operations.models import ExpenseCategory

    invoice = bill(w, entered="manager", submitted="manager", cents=30_000)
    (item,) = [i for i in my_items.items_for(w["board"]) if i.title.startswith("Invoice ")]
    assert item.seen == str(invoice.category_id) and str(invoice.category) in item.detail
    other = ExpenseCategory.objects.create(code="5998", name="Another line")
    type(invoice).objects.filter(pk=invoice.pk).update(category=other)
    from operations.batch_approvals import _invoice

    with pytest.raises(OperationsError, match="expense line was changed"):
        _invoice(invoice.pk, "approve", "", w["board"], None, seen=item.seen)
    assert state(invoice) == "pending_approval"


def test_my_items_never_asks_for_a_vendor_of_ones_own(w):  # noqa: F811
    invoice = bill(w, entered="manager", submitted="manager", cents=30_000)
    invoice.vendor.email = w["board"].email
    invoice.vendor.save()
    assert not [i for i in my_items.items_for(w["board"]) if i.title.startswith("Invoice ")]
    assert [i for i in my_items.items_for(w["board2"]) if i.title.startswith("Invoice ")]

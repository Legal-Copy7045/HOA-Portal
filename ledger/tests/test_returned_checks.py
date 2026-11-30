"""A check returned by the bank, as one action on the payment (0.55.0): the
payment is reversed (its charges open again), the returned-check fee of the
board's cited rule is charged (none without the rule), the owners are emailed
what happened, the amount now due and how to pay, the bank's returned-item
line is offered for matching; append-only record; never one's own home;
owners never reach it."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.policy import SYSTEM
from ledger import returned_checks as rc
from ledger import services
from ledger.models import EntryKind, LedgerEntry
from ledger.models_collect import ReturnedCheck

pytestmark = pytest.mark.django_db
CITE = "Declaration §6.5 (demo)"


@pytest.fixture
def w():
    board = make_member(board=True)
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Beta Way")
    owner_a = make_member(lots=[lot_a], email="owner-a@example.test")
    owner_b = make_member(lots=[lot_b], email="owner-b@example.test")
    manager = make_member(roles=[Role.MANAGER])
    charge = services.post_charge(
        lot=lot_a,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=15000,
        description="Assessment share (test)",
        posted_on=timezone.localdate() - datetime.timedelta(days=20),
        actor=SYSTEM,  # free-form charges: the system or a charge-back (D146)
    )
    payment = services.record_payment(
        lot=lot_a,
        amount_cents=15000,
        received_on=timezone.localdate() - datetime.timedelta(days=5),
        method="check",
        reference="1042",
        actor=manager,
    )
    return {
        "board": board,
        "manager": manager,
        "lot_a": lot_a,
        "lot_b": lot_b,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "charge": charge,
        "payment": payment,
    }


def _fee(board, cents="3500", citation=CITE):
    community.set_rule(
        key="collections.returned_check_fee_cents", value=cents, citation=citation, actor=board
    )


def test_one_action_reverses_charges_the_fee_and_emails(w, django_capture_on_commit_callbacks):
    _fee(w["board"])
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        record = rc.record(w["payment"], actor=w["manager"])
    assert record.reversal.reverses_id == w["payment"].pk
    assert record.fee.kind == EntryKind.OTHER_CHARGE and record.fee.amount_cents == 3500
    assert CITE in record.fee.description and record.fee_citation == CITE
    assert record.fee.account_id == w["payment"].account_id
    # The charge the check paid is open again, plus the fee.
    assert services.balance(w["lot_a"].pk) == 15000 + 3500
    assert [m.to for m in mail.outbox] == [["owner-a@example.test"]]
    body = mail.outbox[0].body
    assert "returned unpaid" in body and "$185.00" in body and "1042" in body
    assert "How to pay" in body and CITE in body
    assert record.emailed == 1
    ev = AuditEvent.objects.get(action="ledger.check_returned")
    assert ev.metadata["fee_id"] == record.fee.pk
    assert "owner-a" not in str(ev.metadata)


def test_no_rule_no_fee(w, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        record = rc.record(w["payment"], actor=w["board"])
    assert record.fee is None and services.balance(w["lot_a"].pk) == 15000
    assert "returned-check fee" not in mail.outbox[-1].body


def test_a_fee_without_its_citation_is_refused(w):
    _fee(w["board"], citation="")
    with pytest.raises(rc.ReturnedCheckError, match="citation"):
        rc.record(w["payment"], actor=w["board"])
    assert not LedgerEntry.objects.unscoped("t").filter(reverses=w["payment"]).exists()


def test_only_once_and_only_returnable_payments(w):
    rc.record(w["payment"], actor=w["board"])
    w["payment"].refresh_from_db()
    with pytest.raises(rc.ReturnedCheckError):
        rc.record(w["payment"], actor=w["board"])
    with pytest.raises(rc.ReturnedCheckError):
        rc.record(w["charge"], actor=w["board"])
    cash = services.record_payment(
        lot=w["lot_a"],
        amount_cents=100,
        received_on=timezone.localdate(),
        method="cash",
        actor=w["board"],
    )
    assert not rc.returnable(cash)
    with pytest.raises(rc.ReturnedCheckError):
        rc.record(cash, actor=w["board"])


def test_the_record_is_append_only(w):
    record = rc.record(w["payment"], actor=w["board"])
    with pytest.raises(AppendOnlyError):
        record.save()
    with pytest.raises(AppendOnlyError):
        ReturnedCheck.objects.unscoped("t").filter(pk=record.pk).update(emailed=0)


def test_never_on_ones_own_home(w):
    own = LotFactory(street_address="9 Own Way")
    member = make_member(board=True, lots=[own])
    pay = services.record_payment(
        lot=own,
        amount_cents=500,
        received_on=timezone.localdate(),
        method="check",
        reference="77",
        actor=w["board"],
    )
    with pytest.raises(rc.ReturnedCheckError):
        rc.record(pay, actor=member)


def test_owners_are_refused(w):
    with pytest.raises(PermissionDenied):
        rc.record(w["payment"], actor=w["owner_a"])


def test_page_flow_and_cross_owner(w, client):
    _fee(w["board"])
    url = reverse("returned_check", args=[w["payment"].pk])
    for owner in (w["owner_a"], w["owner_b"]):
        client.force_login(owner)
        assert client.get(url).status_code in (403, 404)
        assert client.post(url, {"do": "record"}).status_code in (403, 404)
    assert not ReturnedCheck.objects.unscoped("t").exists()
    client.force_login(w["manager"])
    lot_page = client.get(reverse("lot_ledger", args=[w["lot_a"].pk])).content.decode()
    assert 'data-testid="returned-check"' in lot_page
    page = client.get(url).content.decode()
    assert "$35.00" in page and CITE in page
    r = client.post(url, {"do": "record"})
    assert r.status_code == 302
    page = client.get(url).content.decode()
    assert 'data-testid="returned-done"' in page
    assert ReturnedCheck.objects.unscoped("t").count() == 1


def test_bank_line_is_offered_and_matched(w, monkeypatch):
    record = rc.record(w["payment"], actor=w["board"])
    line = object()
    monkeypatch.setattr(rc, "bank_lines", lambda r: [line] if r == record else [])
    calls = []

    from ledger.bankfeeds import matching

    monkeypatch.setattr(
        matching, "confirm", lambda ln, **kw: calls.append((ln, kw["kind"], kw["object_id"]))
    )
    from ledger import models as ledger_models

    class _QS:
        def filter(self, **kw):
            return self

        def first(self):
            return line

    monkeypatch.setattr(ledger_models.BankTransaction, "objects", _QS())
    rc.match(record, 1, actor=w["board"])
    assert calls == [(line, "returned", record.reversal_id)]


def test_only_the_rules_own_fee_posts_as_an_other_charge(w):
    """D146 addendum A: a free-form other charge is a charge-back; the
    returned-check fee is the rule's amount with its citation, nothing else."""
    community.set_rule(
        key="collections.returned_check_fee_cents",
        value="3500",
        citation="Collection policy §4 (test)",
        actor=SYSTEM,
    )
    lot = w["payment"].lot
    for key, cents in (
        ("collections.returned_check_fee_cents", 9900),  # not the rule's amount
        ("late_fee.cents", 3500),  # not a rule-priced other charge
        ("", 3500),
    ):
        with pytest.raises(services.LedgerError, match="charge-back"):
            services.post_charge(
                lot=lot,
                kind=EntryKind.OTHER_CHARGE,
                amount_cents=cents,
                description="Fee",
                by_rule=key,
                actor=w["manager"],
            )


def test_a_former_owners_returned_check_states_their_own_balance(
    w, django_capture_on_commit_callbacks
):
    # BUG-001 (0.55.0 full check): the email to the former owners of a sold home
    # gave today's owners' balance; it is the balance of the payment's account.
    from community.tests.factories import PersonFactory, days_ago

    buyer = PersonFactory()
    community.transfer_lot(w["lot_a"], new_owners=[buyer], transfer_date=days_ago(1), actor=SYSTEM)
    services.post_charge(
        lot=w["lot_a"],
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=77700,
        description="Buyer's charge (test)",
        actor=SYSTEM,
    )
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        rc.record(w["payment"], actor=w["manager"])
    body = "\n".join(m.body for m in mail.outbox)
    assert "Amount now due: $150.00" in body
    assert "$777.00" not in body

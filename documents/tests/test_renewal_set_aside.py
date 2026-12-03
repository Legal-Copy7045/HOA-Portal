"""WD-BOARD-001 (0.68.0): a stale renewal can be marked handled or snoozed,
so it stops filling My items; who, when and why are kept (append-only,
audited); a contract term is marked handled by the board only."""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.my_items import items_for
from documents import renewals
from documents.models import RenewalSetAside
from operations.models import Contract, ExpenseCategory, Vendor

pytestmark = pytest.mark.django_db


def _today():
    return timezone.localdate()


@pytest.fixture
def w():
    board = make_member(board=True)
    ends = _today() - datetime.timedelta(days=200)  # overdue for months
    pol = renewals.record_policy(
        actor=board,
        kind="general_liability",
        carrier="Example Mutual (test)",
        policy_number="GL-1",
        coverage_cents=100_000_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
    )
    contract = Contract.objects.create(
        vendor=Vendor.objects.create(name="Green Lawn (test)"),
        title="Mowing",
        category=ExpenseCategory.objects.get_or_create(code="5100", name="Landscaping")[0],
        schedule="annual",
        amount_cap_cents=50_000,
        starts_on=ends - datetime.timedelta(days=365),
        ends_on=ends,
        citation="Minutes 2026-01",
        state="active",
        entered_by=board,
    )
    return {
        "board": board,
        "manager": make_member(roles=[Role.MANAGER]),
        "owner": make_member(lots=[LotFactory()]),
        "policy": pol,
        "contract": contract,
    }


def _renewal_items(user):
    return [i for i in items_for(user) if i.area == "Renewals"]


def test_handled_takes_it_off_my_items_with_who_when_and_why(w):
    pol = w["policy"]
    assert any(
        i.url == reverse("renewal_policy", args=[pol.pk]) for i in _renewal_items(w["board"])
    )
    with pytest.raises(renewals.RenewalError, match="note"):
        renewals.set_aside(
            "policy", pol.pk, pol.ends_on, action="handled", note=" ", actor=w["manager"]
        )
    row = renewals.set_aside(
        "policy",
        pol.pk,
        pol.ends_on,
        action="handled",
        note="Renewed by phone; paper policy on file",
        actor=w["manager"],
    )
    assert row.by == w["manager"] and row.until is None
    assert not any(
        i.url == reverse("renewal_policy", args=[pol.pk]) for i in _renewal_items(w["board"])
    )
    (item,) = [r for r in renewals.tracked() if r.kind == "policy"]
    assert item.handled and not item.expired and item.status == "Handled"
    event = AuditEvent.objects.get(action="renewals.set_aside")
    assert event.metadata["action"] == "handled" and event.metadata["kind"] == "policy"
    assert "phone" not in str(event.metadata)  # the note stays on the row, not in the audit
    with pytest.raises(renewals.RenewalError, match="not waiting"):
        renewals.set_aside(
            "policy", pol.pk, pol.ends_on, action="snooze", days=30, actor=w["board"]
        )


def test_snooze_comes_back_after_the_date(w):
    pol = w["policy"]
    with pytest.raises(renewals.RenewalError, match="30, 60 or 90"):
        renewals.set_aside("policy", pol.pk, pol.ends_on, action="snooze", days=5, actor=w["board"])
    row = renewals.set_aside(
        "policy", pol.pk, pol.ends_on, action="snooze", days=30, actor=w["board"]
    )
    assert row.until == _today() + datetime.timedelta(days=30)
    assert all(r.kind != "policy" for r in renewals.due())
    later = _today() + datetime.timedelta(days=31)
    assert any(r.kind == "policy" for r in renewals.due(later))


def test_only_the_board_marks_a_contract_term_handled(w):
    c = w["contract"]
    term = renewals.current_contract_term(c)
    with pytest.raises(PermissionDenied):
        renewals.set_aside(
            "contract", c.pk, term.deadline, action="handled", note="x", actor=w["manager"]
        )
    # Security review 0.68.0 EXP-001: nor may the manager snooze it (a
    # notice-to-cancel deadline could pass unseen); the board may.
    with pytest.raises(PermissionDenied):
        renewals.set_aside(
            "contract", c.pk, term.deadline, action="snooze", days=60, actor=w["manager"]
        )
    renewals.set_aside("contract", c.pk, term.deadline, action="snooze", days=60, actor=w["board"])
    # EXP-002: a snooze is not extended while it runs.
    with pytest.raises(renewals.RenewalError, match="already snoozed"):
        renewals.set_aside(
            "contract", c.pk, term.deadline, action="snooze", days=90, actor=w["board"]
        )
    renewals.set_aside(
        "contract",
        c.pk,
        term.deadline,
        action="handled",
        note="Ended, minutes 2026-05",
        actor=w["board"],
    )
    with pytest.raises(PermissionDenied):
        renewals.set_aside(
            "policy",
            w["policy"].pk,
            w["policy"].ends_on,
            action="snooze",
            days=30,
            actor=w["owner"],
        )


def test_set_aside_rows_are_append_only(w):
    pol = w["policy"]
    row = renewals.set_aside(
        "policy", pol.pk, pol.ends_on, action="snooze", days=30, actor=w["board"]
    )
    with pytest.raises(AppendOnlyError):
        RenewalSetAside.objects.filter(pk=row.pk).update(note="changed")
    with pytest.raises(AppendOnlyError):
        row.delete()


def test_the_page_offers_it_and_the_url_is_refused_to_owners(client, w):
    pol = w["policy"]
    client.force_login(w["board"])
    page = client.get(reverse("renewals")).content.decode()
    assert f'data-testid="renewal-set-aside-policy-{pol.pk}"' in page
    url = reverse("renewal_set_aside")
    data = {
        "kind": "policy",
        "object_id": pol.pk,
        "deadline": pol.ends_on.isoformat(),
        "action": "snooze",
        "days": "90",
    }
    client.force_login(w["owner"])
    assert client.post(url, data).status_code == 403
    assert not RenewalSetAside.objects.exists()
    client.force_login(w["board"])
    assert client.post(url, data).status_code == 302
    page = client.get(reverse("renewals")).content.decode()
    assert "Snoozed until" in page and 'data-testid="renewal-set-aside"' in page


def test_set_aside_is_refused_while_renewals_is_switched_off(client, w):
    # Security review 0.68.0: the address is part of the Renewals feature.
    from core import features
    from core.policy import SYSTEM

    features.set_feature("renewals", False, actor=SYSTEM)
    pol = w["policy"]
    client.force_login(w["board"])
    data = {
        "kind": "policy",
        "object_id": pol.pk,
        "deadline": pol.ends_on.isoformat(),
        "action": "snooze",
        "days": "30",
    }
    assert client.post(reverse("renewal_set_aside"), data).status_code == 404
    assert not RenewalSetAside.objects.exists()


def test_a_manager_is_not_offered_a_contract_snooze(client, w):
    c = w["contract"]
    client.force_login(w["manager"])
    page = client.get(reverse("renewals")).content.decode()
    assert f'data-testid="renewal-set-aside-contract-{c.pk}"' not in page

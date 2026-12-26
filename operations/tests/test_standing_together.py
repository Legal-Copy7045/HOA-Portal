"""The automations that spend or write to owners, set up together (D-SIMPLER-AUTO)."""

from __future__ import annotations

import dataclasses
import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from community.tests.factories import LotFactory, make_member
from core import my_items
from operations import standing
from operations import standing_together as together
from operations.models import Contract, ExpenseCategory, Invoice, Vendor
from operations.standing_models import StandingApproval

pytestmark = pytest.mark.django_db

URL = "/settings/automations/together/"
NOTE = "Resolution 2027-02, January 12, 2027"


@pytest.fixture
def w(monkeypatch):
    for kind in together.KINDS:
        monkeypatch.setitem(
            standing.SPECS,
            kind,
            dataclasses.replace(standing.SPECS[kind], not_ready="", refuse=""),
        )
    LotFactory.create_batch(3)
    out = {"one": make_member(board=True), "two": make_member(board=True)}
    ExpenseCategory.objects.create(code="5100", name="Office")
    out["mail"] = ExpenseCategory.objects.create(code="5150", name="Postage and mailing")
    out["lawn"] = ExpenseCategory.objects.create(code="5200", name="Landscaping")
    out["vendor"] = Vendor.objects.create(name="Pretend Lawns LLC (test)")
    for n in range(4):
        _bill(out, n, 500_00 + n * 10_00)
    return out


def _bill(w, n, cents, vendor=None):
    return Invoice.objects.create(
        vendor=vendor or w["vendor"],
        number=f"B-{n}",
        invoice_date=timezone.localdate() - datetime.timedelta(days=30 * n + 1),
        amount_cents=cents,
        category=w["lawn"],
        state="paid",
        entered_by=w["one"],
    )


def _form(offers) -> dict:
    """What the page posts when nothing is changed, with a late fee typed in."""
    data = {"action": "propose", "choose": [o.key for o in offers]}
    for o in offers:
        data[f"{o.key}-category"] = o.category_id or ""
        for x in o.spec.limits:
            v = o.limits.get(x.key)
            v = 25_00 if v is None and x.required else v
            data[f"{o.key}-{x.key}"] = (
                "" if v is None else f"{v / 100:.2f}" if x.unit == "cents" else str(v)
            )
    return data


def test_the_limits_are_filled_in(w):
    offers = {o.key: o for o in together.offers()}
    routine = offers[f"bills_routine-{w['vendor'].pk}"]
    assert set(offers) == {*(set(together.KINDS) - {"bills_routine"}), routine.key}
    assert offers["statements"].category_id == w["mail"].pk
    assert offers["statements"].limits["batch_cents"] >= 10_00
    assert offers["collection_notices"].limits["owed_cents"] == 1_000_00
    assert routine.category_id == w["lawn"].pk
    assert routine.limits["expected_cents"] == 520_00
    assert routine.limits["tolerance_percent"] == 10
    assert routine.limits["year_cents"] >= 2060_00


def test_only_regular_bills_that_are_alike_are_suggested(w):
    other = Vendor.objects.create(name="Pretend Repairs LLC (test)")
    for n, cents in enumerate((100_00, 900_00, 300_00)):
        _bill(w, 10 + n, cents, other)
    few = Vendor.objects.create(name="Pretend Signs LLC (test)")
    _bill(w, 20, 80_00, few)
    assert [o.vendor for o in together.offers() if o.vendor] == [w["vendor"]]


def test_one_proposal_one_approval_one_resolution(w, client, django_capture_on_commit_callbacks):
    offers = together.offers()
    client.force_login(w["one"])
    assert "Propose the checked ones" in client.get(URL).content.decode()
    client.post(URL, _form(offers))
    assert StandingApproval.objects.count() == len(offers)
    assert not [s for s in standing.states() if s.status == standing.IN_FORCE]
    page = client.get(URL).content.decode()
    assert 'data-testid="together-approve"' not in page  # never by the one who asked
    ids = [s.approval.pk for s in standing.states()]
    client.post(URL, {"action": "approve", "approval": ids})
    assert not [s for s in standing.states() if s.status == standing.IN_FORCE]

    items = [i for i in my_items.items_for(w["two"]) if i.url == reverse("automations_together")]
    assert [i.title for i in items] == [f"Approve {len(offers)} automations together"]
    client.force_login(w["two"])
    page = client.get(URL).content.decode()
    assert f"Approve all {len(offers)}" in page and "RESOLVED, that the Board" in page
    mail.outbox.clear()
    with django_capture_on_commit_callbacks(execute=True):
        client.post(URL, {"action": "approve", "approval": ids, "note": NOTE})
    on = [s for s in standing.states() if s.status == standing.IN_FORCE]
    assert len(on) == len(offers) and {s.resolution for s in on} == {NOTE}
    told = [m for m in mail.outbox if f"{len(offers)} automations were turned on" in m.subject]
    assert len(told) == 2 and len(mail.outbox) == 2  # one email each
    assert "All of these are on" in client.get(URL).content.decode()


def test_the_resolution_is_added_to_all_later(w, client):
    row = [
        standing.propose("vendor_certificates", actor=w["one"]),
        standing.propose(
            "late_fees", limits={"fee_cents": 25_00, "homes": 20, "bank_days": 3}, actor=w["one"]
        ),
    ]
    for r in row:
        standing.approve(r.pk, actor=w["two"])
    client.force_login(w["one"])
    page = client.get(URL).content.decode()
    assert "Add it to all 2 without one" in page and "the most one late fee may be: $25.00" in page
    ids = [r.pk for r in row]
    assert all(f'name="approval" value="{pk}"' in page for pk in ids)
    client.post(URL, {"action": "cite", "note": "x", "approval": ids})
    assert len(together.without_resolution()) == 2
    seen = client.post(URL, {"action": "cite", "note": NOTE, "approval": ids[:1]}, follow=True)
    assert "The list has changed" in seen.content.decode()  # one the page didn't show
    assert len(together.without_resolution()) == 2
    client.post(URL, {"action": "cite", "note": NOTE, "approval": ids})
    assert together.without_resolution() == []


def test_all_or_none(w, client):
    offers = together.offers()
    client.force_login(w["one"])
    bad = {**_form(offers), "statements-batch_cents": ""}
    page = client.post(URL, bad, follow=True).content.decode()
    assert "Mail the paper statements. Enter: the most one batch may cost." in page
    assert not StandingApproval.objects.exists()
    page = client.post(URL, {"action": "propose"}, follow=True).content.decode()
    assert "Check at least one." in page
    standing.propose("vendor_certificates", actor=w["one"])
    client.post(URL, _form(offers))  # an old page: one of its lines is proposed already
    assert StandingApproval.objects.count() == 1


def test_an_approver_only_approves_what_the_page_showed(w, client):
    row = standing.propose("vendor_certificates", actor=w["one"])
    standing.stop(row.pk, actor=w["one"])
    client.force_login(w["two"])
    page = client.post(URL, {"action": "approve", "approval": [row.pk]}, follow=True)
    assert "The list has changed" in page.content.decode()
    helper = standing.propose("one_letter", actor=w["one"])  # not one of these
    client.post(URL, {"action": "approve", "approval": [helper.pk]})
    assert standing.state(helper).status == standing.WAITING


def test_a_member_with_an_interest_in_the_vendor_takes_no_step(w, client, monkeypatch):
    def refuse(actor, action, request, *, vendor):
        if actor == w["two"]:
            raise standing.StandingError("You have an interest in this vendor.")

    monkeypatch.setitem(
        standing.SPECS,
        "bills_routine",
        dataclasses.replace(
            standing.SPECS["bills_routine"], refuse="operations.tests.test_standing_together.REFUSE"
        ),
    )
    monkeypatch.setattr("operations.tests.test_standing_together.REFUSE", refuse, raising=False)
    offers = [o for o in together.offers() if o.vendor]
    client.force_login(w["two"])
    page = client.post(URL, _form(offers), follow=True).content.decode()
    assert "You have an interest in this vendor." in page
    assert not StandingApproval.objects.exists()


@pytest.mark.parametrize("role", ["manager", "auditor", "sysadmin", "owner"])
def test_nobody_but_the_board(w, client, role):
    from community.models import Role

    roles = [] if role == "owner" else [Role(role)]
    client.force_login(make_member(roles=roles))
    assert client.get(URL).status_code == 403
    assert client.post(URL, _form(together.offers())).status_code == 403
    assert not StandingApproval.objects.exists()


def test_a_vendor_paid_under_a_contract_is_not_suggested(w):
    """Its contract has limits of its own."""
    contract = Contract.objects.create(
        vendor=w["vendor"],
        title="Lawn care (test)",
        category=w["lawn"],
        schedule="monthly",
        starts_on=timezone.localdate() - datetime.timedelta(days=200),
        amount_cap_cents=600_00,
        citation="Pretend minutes",
        entered_by=w["one"],
    )
    Invoice.objects.filter(vendor=w["vendor"]).update(contract=contract)
    assert not [o for o in together.offers() if o.vendor]


def test_a_member_tied_to_the_mail_service_is_not_offered_its_automations(w, monkeypatch):
    """Approve all can't fail on one they may not approve; it waits for another member."""
    three = make_member(board=True)
    standing.propose("vendor_certificates", actor=w["one"])
    standing.propose(
        "statements",
        category_id=w["mail"].pk,
        limits={"batch_cents": 50_00, "rise_cents": 100_00},
        actor=w["one"],
    )
    monkeypatch.setattr("comms.auto_mail.own_interest", lambda user: user == w["two"])
    assert [s.spec.kind for s in together.waiting(w["two"])[0]] == ["vendor_certificates"]
    assert len(together.waiting(three)[0]) == 2


def test_the_page_is_linked_while_it_has_something_to_do(w):
    """Also for one more vendor once every kind is on."""
    for o in together.offers():
        limits = {k: v for k, v in o.limits.items() if v is not None}
        if o.spec.kind == "late_fees":
            limits["fee_cents"] = 25_00
        row = standing.propose(
            o.spec.kind,
            limits=limits,
            category_id=o.category_id,
            vendor=o.vendor,
            actor=w["one"],
        )
        standing.approve(row.pk, actor=w["two"])
    assert together.offers() == [] and together.open_work()  # no resolution yet
    ids = [s.approval.pk for s in together.without_resolution()]
    together.cite_all(ids, NOTE, actor=w["one"])
    assert not together.open_work()
    other = Vendor.objects.create(name="Pretend Trash LLC (test)")
    for n in range(4):
        _bill(w, 40 + n, 100_00, other)
    assert together.open_work()

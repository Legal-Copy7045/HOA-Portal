"""Capital projects (D83) and insurance claims (D85): approvals and their
thresholds, change orders, spent from linked paid invoices, the owners'
summary, claim states and settlement approvals, the feature switches (404,
menu, My items), cross-owner access, append-only records and audit."""

from __future__ import annotations

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services as community
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import features
from core.append_only import AppendOnlyError
from core.my_items import items_for
from core.policy import SYSTEM
from operations import capital_projects as cp
from operations import insurance_claims as ic
from operations.models import ExpenseCategory, Invoice, InvoicePayment, Vendor
from operations.models_options import CapitalProjectApproval, ChangeOrder

pytestmark = pytest.mark.django_db


def _on(*keys):
    for key in keys:
        features.set_feature(key, True, actor=SYSTEM)


@pytest.fixture
def w():
    lot_a = LotFactory(street_address="1 Alpha Way")
    lot_b = LotFactory(street_address="2 Bravo Way")
    for key in ("capital.second_approval_cents", "insurance.second_approval_cents"):
        community.set_rule(key=key, value="500000", citation="Resolution (test)", actor=SYSTEM)
    vendor = Vendor.objects.create(name="Pond Pros (test)")
    category = ExpenseCategory.objects.create(code="5100", name="Pond")
    return {
        "owner_a": make_member(lots=[lot_a]),
        "owner_b": make_member(lots=[lot_b]),
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "board3": make_member(board=True),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "vendor": vendor,
        "category": category,
    }


def _project(w, budget=100000, **kw):
    return cp.create(
        title=kw.pop("title", "Entrance sign"),
        budget_cents=budget,
        funding=kw.pop("funding", "reserve"),
        actor=kw.pop("actor", w["manager"]),
        **kw,
    )


def _paid_invoice(w, number, cents, *, paid=True):
    invoice = Invoice.objects.create(
        vendor=w["vendor"],
        number=number,
        invoice_date=timezone.localdate(),
        amount_cents=cents,
        category=w["category"],
        state="paid" if paid else "approved",
        entered_by=w["manager"],
    )
    if paid:
        InvoicePayment.objects.create(
            invoice=invoice,
            paid_on=timezone.localdate(),
            method="check",
            amount_cents=cents,
            recorded_by=w["manager"],
        )
    return invoice


# --- Capital projects (D83) ----------------------------------------------------------------


def test_manager_records_a_project_the_board_approves_with_a_resolution(w):
    project = _project(w)
    with pytest.raises(cp.ProjectError):
        cp.approve(project, actor=w["board"])  # not sent for approval yet
    with pytest.raises(cp.ProjectError):
        cp.ask_approval(project, resolution_ref=" ", actor=w["manager"])
    cp.ask_approval(project, resolution_ref="Resolution 2027-03", actor=w["manager"])
    with pytest.raises(PermissionDenied):
        cp.approve(project, actor=w["manager"])
    project = cp.approve(project, actor=w["board"])
    assert project.state == "approved" and project.required_approvals == 1
    with pytest.raises(cp.ProjectError):
        cp.update(project, budget_cents=200000, actor=w["manager"])  # change orders only


def test_large_projects_need_two_different_board_members(w):
    project = _project(w, budget=600000)
    cp.ask_approval(project, resolution_ref="Resolution 2027-04", actor=w["board"])
    project = cp.approve(project, actor=w["board"])
    assert project.state == "planned"
    with pytest.raises(cp.ProjectError):
        cp.approve(project, actor=w["board"])
    titles = [i.title for i in items_for(w["board2"])]
    assert "Approve capital project: Entrance sign" not in titles  # feature off
    _on("capital_projects")
    assert "Approve capital project: Entrance sign" in [i.title for i in items_for(w["board2"])]
    assert "Approve capital project: Entrance sign" not in [i.title for i in items_for(w["board"])]
    project = cp.approve(project, actor=w["board2"])
    assert project.state == "approved"
    assert CapitalProjectApproval.objects.filter(project=project).count() == 2
    event = AuditEvent.objects.filter(action="capital.approved").order_by("pk").last()
    assert set(event.metadata) == {"project_id", "approvals", "required"}


def test_change_orders_thresholds_and_budget_figures(w):
    project = _project(w, budget=100000)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    cp.change_state(project, "start", actor=w["manager"])
    small = cp.propose_change(project, amount_cents=20000, reason="More stone", actor=w["board"])
    assert small.required_approvals == 1
    with pytest.raises(cp.ProjectError):
        cp.decide_change(small, decision="approve", actor=w["board"])  # own proposal
    with pytest.raises(PermissionDenied):
        cp.decide_change(small, decision="approve", actor=w["manager"])
    assert cp.decide_change(small, decision="approve", actor=w["board2"]) == "approved"
    big = cp.propose_change(project, amount_cents=600000, reason="Redesign", actor=w["manager"])
    assert big.required_approvals == 2
    assert cp.decide_change(big, decision="approve", actor=w["board"]) == "pending"
    with pytest.raises(cp.ProjectError):
        cp.decide_change(big, decision="decline", actor=w["board2"])  # needs a reason
    assert cp.decide_change(big, decision="decline", note="Too much", actor=w["board2"]) == (
        "declined"
    )
    cut = cp.propose_change(project, amount_cents=-5000, reason="Smaller sign", actor=w["manager"])
    cp.decide_change(cut, decision="approve", actor=w["board3"])
    f = cp.figures(project)
    assert f["budget"] == 100000 + 20000 - 5000
    with pytest.raises(cp.ProjectError):
        cp.propose_change(project, amount_cents=-1000000, reason="x", actor=w["manager"])
    with pytest.raises(AppendOnlyError):
        ChangeOrder.objects.filter(pk=small.pk).update(amount_cents=1)


def test_spent_is_payments_on_linked_invoices_and_committed_is_typed(w):
    project = _project(w, budget=100000)
    paid = _paid_invoice(w, "PP-1", 30000)
    unpaid = _paid_invoice(w, "PP-2", 50000, paid=False)
    cp.link(project, kind="invoice", object_id=paid.pk, actor=w["manager"])
    cp.link(project, kind="invoice", object_id=unpaid.pk, actor=w["manager"])
    cp.link(
        project, kind="vendor", object_id=w["vendor"].pk, committed_cents=90000, actor=w["manager"]
    )
    with pytest.raises(cp.ProjectError):
        cp.link(project, kind="invoice", object_id=paid.pk, actor=w["manager"])
    other = _project(w, title="Other")
    with pytest.raises(cp.ProjectError):
        cp.link(other, kind="invoice", object_id=paid.pk, actor=w["manager"])
    f = cp.figures(project)
    assert f["spent"] == 30000 and f["committed"] == 90000 and f["spent_percent"] == 30
    link = next(lk for lk in cp.active_links(project) if lk.invoice_id == paid.pk)
    cp.unlink(link, actor=w["manager"])
    assert cp.figures(project)["spent"] == 0
    with pytest.raises(cp.ProjectError):
        cp.unlink(link, actor=w["manager"])
    assert cp.spend_by_project()[0]["fund"] in ("reserve",)


def test_cancel_is_the_boards_with_a_note(w):
    project = _project(w)
    with pytest.raises(PermissionDenied):
        cp.change_state(project, "cancel", actor=w["manager"], note="x")
    with pytest.raises(cp.ProjectError):
        cp.change_state(project, "cancel", actor=w["board"])
    project = cp.change_state(project, "cancel", actor=w["board"], note="Not needed")
    assert project.state == "cancelled"
    with pytest.raises(cp.ProjectError):
        cp.change_state(project, "start", actor=w["manager"])


def test_owners_see_only_shared_projects_and_four_facts(client, w):
    shown = _project(w, title="Pond fence (shared)")
    _project(w, title="Board only: litigation reserve")
    cp.update(shown, owner_visible=True, actor=w["manager"])
    cp.link(
        shown, kind="vendor", object_id=w["vendor"].pk, committed_cents=1234500, actor=w["manager"]
    )
    client.force_login(w["owner_a"])
    assert client.get(reverse("community_projects")).status_code == 404  # feature off
    _on("capital_projects")
    page = client.get(reverse("community_projects")).content.decode()
    assert "Pond fence (shared)" in page and "$1,000.00" in page
    assert "Board only: litigation" not in page
    assert "Pond Pros" not in page and "12,345.00" not in page
    for name in ("capital_projects",):
        assert client.get(reverse(name)).status_code == 403
    for name in ("capital_project_detail",):
        assert client.get(reverse(name, args=[shown.pk])).status_code == 403
    assert client.get(reverse("capital_project_file", args=[shown.pk, 1])).status_code == 403


def test_capital_pages_for_board_manager_auditor(client, w):
    _on("capital_projects")
    client.force_login(w["manager"])
    response = client.post(
        reverse("capital_projects"),
        {"title": "New sign", "budget_cents": "2500.00", "funding": "operating"},
    )
    assert response.status_code == 302
    project = cp.CapitalProject.objects.get(title="New sign")
    assert project.budget_cents == 250000
    assert client.get(reverse("capital_project_detail", args=[project.pk])).status_code == 200
    client.force_login(w["auditor"])
    assert client.get(reverse("capital_projects")).status_code == 200
    assert client.post(reverse("capital_projects"), {"title": "x"}).status_code == 403
    client.force_login(w["board"])
    # D145: Capital projects is a rare page, on the Property & vendors overview
    # rather than in the sidebar; Insurance claims (feature off) is not offered.
    hub = client.get(reverse("property_hub")).content.decode()
    assert reverse("capital_projects") in hub and reverse("insurance_claims") not in hub


# --- Insurance claims (D85) --------------------------------------------------------------


def _claim(w, **kw):
    values = {
        "carrier": "Fictional Mutual",
        "policy_number": "GL-1",
        "incident_on": timezone.localdate() - datetime.timedelta(days=5),
        "description": "Storm damage to the sign",
    }
    values.update(kw)
    return ic.create(actor=kw.pop("actor", w["manager"]), **values)


def test_claim_states_and_who_takes_each_step(w):
    claim = _claim(w)
    with pytest.raises(ic.ClaimError):
        _claim(w, incident_on=timezone.localdate() + datetime.timedelta(days=1))
    claim = ic.change_state(claim, "review", actor=w["manager"])
    assert claim.state == "under_review"
    with pytest.raises(ic.ClaimError):
        ic.change_state(claim, "deny", actor=w["manager"])  # note required
    claim = ic.change_state(claim, "deny", actor=w["manager"], note="Wear and tear")
    with pytest.raises(PermissionDenied):
        ic.change_state(claim, "reopen", actor=w["manager"], note="Appeal")
    claim = ic.change_state(claim, "reopen", actor=w["board"], note="Appeal with photos")
    assert claim.state == "under_review"
    with pytest.raises(PermissionDenied):
        ic.create(
            actor=w["owner_a"], carrier="x", incident_on=timezone.localdate(), description="x"
        )


def test_settlement_needs_board_approval_two_above_the_threshold(w):
    claim = _claim(w)
    small = ic.record_offer(claim, amount_cents=120000, actor=w["manager"])
    assert small.required_approvals == 1
    with pytest.raises(PermissionDenied):
        ic.approve_offer(small, actor=w["manager"])
    big = ic.record_offer(claim, amount_cents=900000, actor=w["manager"])
    with pytest.raises(ic.ClaimError):
        ic.approve_offer(small, actor=w["board"])  # a newer offer exists
    assert ic.approve_offer(big, actor=w["board"]) == "pending"
    with pytest.raises(ic.ClaimError):
        ic.approve_offer(big, actor=w["board"])
    claim.refresh_from_db()
    assert claim.state == "reported"
    assert ic.approve_offer(big, actor=w["board2"]) == "accepted"
    claim.refresh_from_db()
    assert claim.state == "approved"
    assert ic.money_totals(claim) == {"expected": 900000, "received": 0}
    ic.record_money(
        claim, kind="received", amount_cents=900000, on=timezone.localdate(), actor=w["manager"]
    )
    claim.refresh_from_db()
    assert claim.state == "paid"
    with pytest.raises(PermissionDenied):
        ic.change_state(claim, "close", actor=w["manager"], note="Done")
    claim = ic.change_state(claim, "close", actor=w["board"], note="Repaired and paid")
    with pytest.raises(ic.ClaimError):
        ic.record_money(
            claim, kind="received", amount_cents=1, on=timezone.localdate(), actor=w["manager"]
        )
    event = AuditEvent.objects.filter(action="insurance.money_recorded").first()
    assert set(event.metadata) == {"claim_id", "kind", "amount_cents"}


def test_claim_deadlines_and_settlements_reach_my_items_only_while_on(w):
    claim = _claim(w, proof_of_loss_due=timezone.localdate() + datetime.timedelta(days=7))
    ic.record_offer(claim, amount_cents=100000, actor=w["manager"])
    assert not [i for i in items_for(w["manager"]) if "proof of loss" in i.title]
    _on("insurance_claims")
    assert [i for i in items_for(w["manager"]) if "proof of loss" in i.title]
    assert [i for i in items_for(w["board"]) if "Accept insurance settlement" in i.title]
    assert not [i for i in items_for(w["manager"]) if "Accept insurance" in i.title]
    assert not [i for i in items_for(w["owner_a"]) if "claim" in i.title.lower()]


def test_claim_pages_are_staff_only(client, w):
    claim = _claim(w)
    client.force_login(w["board"])
    assert client.get(reverse("insurance_claims")).status_code == 404
    _on("insurance_claims")
    assert client.get(reverse("insurance_claims")).status_code == 200
    assert client.get(reverse("insurance_claim_detail", args=[claim.pk])).status_code == 200
    client.force_login(w["manager"])
    response = client.post(
        reverse("insurance_claim_detail", args=[claim.pk]), {"do": "offer", "amount": "250.00"}
    )
    assert response.status_code == 302 and claim.offers.count() == 1
    for user in (w["owner_a"], w["owner_b"]):
        client.force_login(user)
        assert client.get(reverse("insurance_claims")).status_code == 403
        assert client.get(reverse("insurance_claim_detail", args=[claim.pk])).status_code == 403
        url = reverse("insurance_claim_file", args=[claim.pk, 1])
        assert client.get(url).status_code == 403
        home = client.get(reverse("home")).content.decode()
        assert reverse("insurance_claims") not in home


def test_every_finance_option_is_off_by_default_and_on_the_features_list():
    keys = {
        "overdue_interest",
        "cashflow_forecast",
        "collections_legal",
        "capital_projects",
        "owner_finance_dashboard",
        "insurance_claims",
    }
    assert keys <= set(features.BY_KEY)
    assert not any(features.BY_KEY[k].default for k in keys)
    assert all(features.BY_KEY[k].description for k in keys)


# --- D170: single steps follow a narrowing (0.60.1, full-check review BUG-001) -----------


def _president():
    from community.models import Office, OfficeHolding
    from community.tests.factories import days_ago
    from core import policy as core_policy
    from core.scoping import system_access

    user = make_member(board=True)
    with system_access("test: an office"):
        OfficeHolding.objects.create(
            person=user.person, office=Office.PRESIDENT, start_date=days_ago(30)
        )
    core_policy.invalidate_roles()
    return user


def test_closing_or_reopening_a_claim_follows_a_narrowed_insurance_decide(w):
    from core import board_matrix
    from core.models import BoardPermissionMatrix

    president = _president()
    claim = ic.change_state(_claim(w), "review", actor=w["manager"])
    claim = ic.change_state(claim, "deny", actor=w["manager"], note="Wear and tear")
    BoardPermissionMatrix.objects.create(narrowed={"insurance.decide": ["president"]})
    with pytest.raises(board_matrix.NarrowedError):
        ic.change_state(claim, "reopen", actor=w["board"], note="Appeal")  # a director
    claim = ic.change_state(claim, "reopen", actor=president, note="Appeal with photos")
    assert claim.state == "under_review"


def test_cancelling_a_project_follows_a_narrowed_capital_project_approve(w):
    from core import board_matrix
    from core.models import BoardPermissionMatrix

    president = _president()
    project = _project(w)
    BoardPermissionMatrix.objects.create(narrowed={"capital_project.approve": ["president"]})
    with pytest.raises(board_matrix.NarrowedError):
        cp.change_state(project, "cancel", actor=w["board"], note="Not needed")
    project = cp.change_state(project, "cancel", actor=president, note="Not needed")
    assert project.state == "cancelled"


def test_one_acting_alone_finishes_what_needed_a_second_approval(w):
    """#533 SIR-561, SIR-562: approved without a recent check, it could never be finished
    by the same person: each new press was refused as a second approval of theirs."""
    from unittest import mock

    from core import setup_mode
    from core.tests.test_setup_mode import fresh, stale

    offer = ic.record_offer(_claim(w), amount_cents=900000, actor=w["manager"])
    project = _project(w, budget=100000)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    change = cp.propose_change(project, amount_cents=600000, reason="Stone", actor=w["manager"])
    me = w["board"]
    # Refused at once, with no check that couldn't help (#537).
    assert ic.approve_offer(offer, actor=me, request=stale(me)) == "pending"
    assert cp.decide_change(change, decision="approve", actor=me, request=stale(me)) == "pending"
    with mock.patch("core.approval_rules.require_fresh") as check:
        with pytest.raises(ic.ClaimError, match="already approved accepting"):
            ic.approve_offer(offer, actor=me, request=stale(me))
        with pytest.raises(cp.ProjectError, match="already decided"):
            cp.decide_change(change, decision="approve", actor=me, request=stale(me))
        check.assert_not_called()
    with mock.patch.object(setup_mode, "on", return_value=True):
        with pytest.raises(ic.ClaimError):
            ic.approve_offer(offer, actor=me, request=stale(me))
        assert ic.approve_offer(offer, actor=me, request=fresh(me)) == "accepted"
        done = cp.decide_change(change, decision="approve", actor=me, request=fresh(me))
    assert done == "approved" and cp.change_order_status(change) == "approved"
    assert offer.approvals.count() == 1 and change.decisions.count() == 1
    alone = AuditEvent.objects.filter(action="setup_mode.approved_alone")
    assert {e.metadata["action"] for e in alone} == {"insurance.accept", "capital.change_order"}


def test_the_claim_page_offers_the_finish_to_one_acting_alone(w, client):
    """0.171.5 review: the page and My items left out whoever had approved already."""
    from unittest import mock

    from core import setup_mode
    from core.tests.test_setup_mode import _mfa, stale

    _on("insurance_claims")
    claim = _claim(w)
    offer = ic.record_offer(claim, amount_cents=900000, actor=w["manager"])
    me = w["board"]
    assert ic.approve_offer(offer, actor=me, request=stale(me)) == "pending"
    _mfa(client, me)
    url = reverse("insurance_claim_detail", args=[claim.pk])

    def mine():
        return [i for i in ic.my_items(me) if i.url.startswith(url) and "settlement" in i.url]

    project = _project(w, budget=100000)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=me)
    change = cp.propose_change(project, amount_cents=600000, reason="Stone", actor=w["manager"])
    assert cp.decide_change(change, decision="approve", actor=me, request=stale(me)) == "pending"

    def orders():
        return [i for i in cp.my_items(me) if "#changes" in i.url]

    assert b"Accept settlement" not in client.get(url).content and not mine() and not orders()
    with mock.patch.object(setup_mode, "on", return_value=True):
        assert b"Accept settlement" in client.get(url).content and mine() and orders()
        client.post(url, {"do": "approve_offer", "offer": offer.pk})
        assert ic.offer_status(offer) == "accepted" and offer.approvals.count() == 1
        assert b"Accept settlement" not in client.get(url).content and not mine()


def test_one_whose_wait_ended_is_asked_for_the_check_they_need(w):
    """#547: nobody else decided it in the rule's days, so the first approver may finish it
    alone after a fresh check; without one they were only told "already approved"."""
    from unittest import mock

    from core import fresh_resume
    from core.tests.test_setup_mode import fresh, stale

    offer = ic.record_offer(_claim(w), amount_cents=900000, actor=w["manager"])
    project = _project(w, budget=100000)
    cp.ask_approval(project, resolution_ref="R-1", actor=w["manager"])
    cp.approve(project, actor=w["board"])
    change = cp.propose_change(project, amount_cents=600000, reason="Stone", actor=w["manager"])
    me = w["board"]
    assert ic.approve_offer(offer, actor=me, request=stale(me)) == "pending"
    assert cp.decide_change(change, decision="approve", actor=me, request=stale(me)) == "pending"
    with mock.patch("core.approval_rules._escalated", return_value=True):
        for press in (
            lambda r: ic.approve_offer(offer, actor=me, request=r),
            lambda r: cp.decide_change(change, decision="approve", actor=me, request=r),
        ):
            request = stale(me)
            with pytest.raises((ic.ClaimError, cp.ProjectError), match="confirm it's you"):
                press(request)
            assert getattr(request, fresh_resume._OFFERED_ATTR)
        assert ic.approve_offer(offer, actor=me, request=fresh(me)) == "accepted"
        assert cp.decide_change(change, decision="approve", actor=me, request=fresh(me))
        # Decided by now: no check that couldn't help (SIR-3201).
        with pytest.raises(ic.ClaimError) as late:
            ic.approve_offer(offer, actor=me, request=stale(me))
        with pytest.raises(cp.ProjectError) as late_change:
            cp.decide_change(change, decision="approve", actor=me, request=stale(me))
        assert "confirm it's you" not in f"{late.value} {late_change.value}"
        # Whoever recorded an offer or created a project is offered it too (SIR-3202).
        own = ic.record_offer(_claim(w), amount_cents=900000, actor=me)
        with pytest.raises(ic.ClaimError, match="confirm it's you"):
            ic.approve_offer(own, actor=me, request=stale(me))
        mine = _project(w, budget=100000, actor=me)
        cp.ask_approval(mine, resolution_ref="R-2", actor=w["manager"])
        with pytest.raises(cp.ProjectError, match="confirm it's you"):
            cp.approve(mine, actor=me, request=stale(me))
    assert cp.change_order_status(change) == "approved"

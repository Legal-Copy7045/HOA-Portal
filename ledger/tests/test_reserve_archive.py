"""Reserve plan: archive, restore and remove components.

Archived components leave every reserve figure, the Components table and new
adopted plans; adopted snapshots keep their own copy. Remove is only for a
component never in an adopted plan and with no spending. The same board
decision as editing ("reserves.manage"), one board member (D111 asks for no
second one), never the manager.
"""

import datetime

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from ledger import budget_prep, reserve_plan
from ledger.models import ReserveComponent, ReserveStudySnapshot

pytestmark = pytest.mark.django_db


def _component(actor, **kw):
    values = {
        "name": "Main road paving",
        "category": "roads",
        "quantity": "1,200 sq yd",
        "replacement_cost_cents": 18000000,
        "useful_life_years": 25,
        "remaining_life_years": 6,
        "last_replaced_year": None,
        "notes": "",
        "active": True,
    }
    values.update(kw)
    return reserve_plan.save_component(actor=actor, **values)


def _settings(actor):
    return reserve_plan.save_settings(
        starting_balance_cents=2500000,
        balance_as_of=datetime.date(timezone.localdate().year, 1, 1),
        annual_contribution_cents=600000,
        inflation_bp=0,
        interest_bp=0,
        horizon_years=30,
        actor=actor,
    )


@pytest.fixture
def w():
    lot = LotFactory()
    return {
        "board": make_member(board=True),
        "board2": make_member(board=True),
        "owner": make_member(lots=[lot]),
        "manager": make_member(roles=[Role.MANAGER]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "member": make_member(),
    }


def _action(pk, action):
    return reverse("reserve_component_action", args=[pk, action])


# --- Archive and restore -------------------------------------------------------------------


def test_archive_and_restore_keep_history_and_audit(w):
    c = _component(w["board"])
    reserve_plan.archive_component(c, actor=w["board"])
    c.refresh_from_db()
    assert c.archived_at is not None and c.archived_by == w["board"] and not c.active
    latest = c.history.first()
    assert latest.archived_at is not None and latest.history_user == w["board"]
    archived = AuditEvent.objects.get(action="reserves.component_archived")
    assert archived.actor == w["board"] and archived.target_id == str(c.pk)
    assert archived.metadata == {"component_id": c.pk, "was_in_plan": True}

    reserve_plan.restore_component(c, actor=w["board2"])
    c.refresh_from_db()
    # Restored out of the plan: the board decides whether to include it again.
    assert c.archived_at is None and c.archived_by is None and c.active is False
    assert c.history.first().history_user == w["board2"]
    assert c.history.count() == 3  # created, archived, restored
    restored = AuditEvent.objects.get(action="reserves.component_restored")
    assert restored.actor == w["board2"] and restored.metadata == {"component_id": c.pk}
    assert "Main road" not in str(archived.metadata) + str(restored.metadata)


def test_archive_twice_and_restore_unarchived_are_refused(w):
    c = _component(w["board"])
    with pytest.raises(reserve_plan.ReserveError):
        reserve_plan.restore_component(c, actor=w["board"])
    reserve_plan.archive_component(c, actor=w["board"])
    with pytest.raises(reserve_plan.ReserveError):
        reserve_plan.archive_component(c, actor=w["board"])


def test_an_archived_component_is_not_edited_until_restored(w):
    c = _component(w["board"])
    reserve_plan.archive_component(c, actor=w["board"])
    c.refresh_from_db()
    with pytest.raises(reserve_plan.ReserveError, match="restore"):
        reserve_plan.save_component(
            c,
            actor=w["board"],
            name="Main road paving",
            category="roads",
            replacement_cost_cents=1,
            useful_life_years=25,
            remaining_life_years=6,
            active=True,
        )
    c.refresh_from_db()
    assert c.active is False and c.replacement_cost_cents == 18000000


def test_archived_is_out_of_every_calculation(w):
    _settings(w["board"])
    _component(w["board"], name="Pond liner", category="stormwater", replacement_cost_cents=5000000)
    before, _ = reserve_plan.current_projection()
    road = _component(w["board"])
    with_road, _ = reserve_plan.current_projection()
    assert with_road.fully_funded_cents > before.fully_funded_cents
    reserve_plan.archive_component(road, actor=w["board"])
    after, _ = reserve_plan.current_projection()
    inputs, _ = reserve_plan.current_inputs()
    assert [c.name for c in inputs.components] == ["Pond liner"]
    assert after.fully_funded_cents == before.fully_funded_cents
    assert after.percent_funded == before.percent_funded
    assert after.needed_contribution_cents == before.needed_contribution_cents
    assert [r.expense_cents for r in after.rows] == [r.expense_cents for r in before.rows]
    # A new adoption leaves it out; the budget reads that adopted plan.
    snap = reserve_plan.adopt(actor=w["board"])
    assert [c["name"] for c in snap.components] == ["Pond liner"]
    assert budget_prep.reserve_contribution() == (snap.annual_contribution_cents, snap)


def test_an_adopted_snapshot_keeps_an_archived_component(w):
    _settings(w["board"])
    c = _component(w["board"])
    snap = reserve_plan.adopt(actor=w["board"])
    as_adopted = (snap.components, snap.fully_funded_cents, snap.needed_contribution_cents)
    reserve_plan.archive_component(c, actor=w["board"])
    snap.refresh_from_db()
    assert (snap.components, snap.fully_funded_cents, snap.needed_contribution_cents) == (
        as_adopted
    )
    assert snap.components[0]["name"] == "Main road paving"
    assert ReserveStudySnapshot.objects.count() == 1


def test_plan_page_lists_archived_apart_and_restore(client, w):
    keep = _component(w["board"], name="Entrance sign", category="signs")
    gone = _component(w["board"], name="Pond Maintenance", category="stormwater", active=False)
    reserve_plan.archive_component(gone, actor=w["board"])
    client.force_login(w["board"])
    html = client.get(reverse("reserve_plan")).content.decode()
    table, _, rest = html.partition('data-testid="archived-components"')
    assert reverse("reserve_component", args=[keep.pk]) in table
    assert reverse("reserve_component", args=[gone.pk]) not in table
    assert "Archived components (1)" in rest and "Pond Maintenance" in rest
    assert _action(gone.pk, "restore") in rest and "data-confirm" in rest
    response = client.post(_action(gone.pk, "restore"))
    assert response.status_code == 302
    gone.refresh_from_db()
    assert gone.archived_at is None and not gone.active
    html = client.get(reverse("reserve_plan")).content.decode()
    assert "Archived components" not in html and "Pond Maintenance" in html


def test_component_page_offers_archive_with_confirm(client, w):
    c = _component(w["board"])
    client.force_login(w["board"])
    html = client.get(reverse("reserve_component", args=[c.pk])).content.decode()
    assert "Archive this component" in html and _action(c.pk, "archive") in html
    assert client.post(_action(c.pk, "archive")).status_code == 302
    c.refresh_from_db()
    assert c.archived_at is not None
    html = client.get(reverse("reserve_component", args=[c.pk])).content.decode()
    assert 'data-testid="component-archived"' in html and "Change this component" not in html


# --- The empty plan ------------------------------------------------------------------------

EMPTY = "No components are in the plan, so there is nothing to fund yet"


def test_empty_plan_says_why_the_figures_are_blank(client, w):
    client.force_login(w["board"])
    assert EMPTY in client.get(reverse("reserve_plan")).content.decode()
    c = _component(w["board"], name="Pond Maintenance", category="stormwater", active=False)
    html = client.get(reverse("reserve_plan")).content.decode()
    assert EMPTY in html and "Percent funded today" in html  # the figures stay
    reserve_plan.save_component(
        c,
        actor=w["board"],
        name="Pond Maintenance",
        category="stormwater",
        replacement_cost_cents=18000000,
        useful_life_years=25,
        remaining_life_years=6,
        active=True,
    )
    assert EMPTY not in client.get(reverse("reserve_plan")).content.decode()


# --- Remove --------------------------------------------------------------------------------


def test_remove_a_mistake_keeps_history_and_audit(client, w):
    c = _component(w["board"], name="Pond Maintenance", category="stormwater", active=False)
    pk = c.pk
    client.force_login(w["board"])
    html = client.get(reverse("reserve_component", args=[pk])).content.decode()
    assert _action(pk, "remove") in html and "data-confirm" in html
    assert client.post(_action(pk, "remove")).status_code == 302
    assert not ReserveComponent.objects.filter(pk=pk).exists()
    rows = ReserveComponent.history.filter(id=pk).order_by("-history_date")
    assert rows.count() == 2 and rows.first().history_type == "-"
    assert rows.first().history_user == w["board"]
    event = AuditEvent.objects.get(action="reserves.component_removed")
    assert event.actor == w["board"]
    assert event.metadata == {"component_id": pk, "category": "stormwater"}
    assert "Pond" not in str(event.metadata)


def test_an_archived_mistake_can_still_be_removed(w):
    c = _component(w["board"], active=False)
    reserve_plan.archive_component(c, actor=w["board"])
    reserve_plan.remove_component(c, actor=w["board"])
    assert not ReserveComponent.objects.exists()


def test_remove_refused_once_in_an_adopted_plan(client, w):
    c = _component(w["board"])
    reserve_plan.adopt(actor=w["board"])
    # Taken out of the plan and renamed afterwards: still adopted once.
    reserve_plan.save_component(
        c,
        actor=w["board"],
        name="Renamed road",
        category="roads",
        replacement_cost_cents=18000000,
        useful_life_years=25,
        remaining_life_years=6,
        active=False,
    )
    assert reserve_plan.in_an_adopted_plan(c)
    with pytest.raises(reserve_plan.ReserveError, match="adopted plan"):
        reserve_plan.remove_component(c, actor=w["board"])
    client.force_login(w["board"])
    html = client.get(reverse("reserve_component", args=[c.pk])).content.decode()
    assert _action(c.pk, "remove") not in html and "Archive this component" in html
    assert 'data-testid="removal-block"' in html and "only be archived" in html
    response = client.post(_action(c.pk, "remove"))
    assert response.status_code == 302
    assert ReserveComponent.objects.filter(pk=c.pk).exists()
    assert not AuditEvent.objects.filter(action="reserves.component_removed").exists()


def test_a_component_out_of_the_plan_when_adopted_can_be_removed(w):
    c = _component(w["board"], active=False)
    snap = reserve_plan.adopt(actor=w["board"])
    assert snap.components == []
    assert not reserve_plan.in_an_adopted_plan(c)
    reserve_plan.remove_component(c, actor=w["board"])
    assert ReserveStudySnapshot.objects.filter(pk=snap.pk).exists()


def test_a_component_without_history_matches_snapshots_by_name(w):
    c = _component(w["board"])
    reserve_plan.adopt(actor=w["board"])
    ReserveComponent.history.filter(id=c.pk).delete()
    assert reserve_plan.in_an_adopted_plan(c)


def test_remove_refused_with_spending(w):
    from operations.models_options import CapitalProject

    c = _component(w["board"], active=False)
    CapitalProject.objects.create(
        title="Road repaving (demo)",
        budget_cents=150000,
        funding="reserve",
        reserve_component=c,
        created_by=w["board"],
    )
    assert "spending" in reserve_plan.removal_block(c)
    with pytest.raises(reserve_plan.ReserveError, match="spending"):
        reserve_plan.remove_component(c, actor=w["board"])
    assert ReserveComponent.objects.filter(pk=c.pk).exists()
    reserve_plan.archive_component(c, actor=w["board"])  # archive is still offered


def test_the_model_still_refuses_a_plain_delete(w):
    c = _component(w["board"], active=False)
    with pytest.raises(PermissionError):
        c.delete()


# --- Authorization -------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "member"])
def test_only_the_board_archives_restores_or_removes(client, w, who):
    c = _component(w["board"], active=False)
    for fn in (
        reserve_plan.archive_component,
        reserve_plan.restore_component,
        reserve_plan.remove_component,
    ):
        with pytest.raises(PermissionDenied):
            fn(c, actor=w[who])
    client.force_login(w[who])
    for action in ("archive", "remove"):
        assert client.post(_action(c.pk, action)).status_code == 403
    reserve_plan.archive_component(c, actor=w["board"])
    assert client.post(_action(c.pk, "restore")).status_code == 403
    c.refresh_from_db()
    assert c.archived_at is not None
    assert not AuditEvent.objects.filter(
        action__in=["reserves.component_restored", "reserves.component_removed"]
    ).exists()
    if who in ("manager", "auditor"):
        html = client.get(reverse("reserve_component", args=[c.pk])).content.decode()
        assert "Restore</button>" not in html and "Remove</button>" not in html
        html = client.get(reverse("reserve_plan")).content.decode()
        assert "Archived components (1)" in html and _action(c.pk, "restore") not in html


def test_one_board_member_decides_as_with_editing(client, w):
    """D111: no security level asks for a second board member to change the
    reserve plan, so archive and remove are one board member's, like editing."""
    c = _component(w["board"])
    client.force_login(w["board"])
    assert client.post(_action(c.pk, "archive")).status_code == 302
    c.refresh_from_db()
    assert c.archived_at is not None
    assert client.post(_action(c.pk, "remove")).status_code == 302
    assert not ReserveComponent.objects.filter(pk=c.pk).exists()


def test_an_unknown_action_or_component_is_404(client, w):
    client.force_login(w["board"])
    assert client.post(_action(999999, "archive")).status_code == 404
    with pytest.raises(NoReverseMatch):
        reverse("reserve_component_action", args=[1, "delete"])
    assert client.get(_action(_component(w["board"]).pk, "archive")).status_code == 405

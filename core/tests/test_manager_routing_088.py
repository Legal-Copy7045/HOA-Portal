"""No manager serving: the manager's work goes to the board (owner
2026-12-08, 0.88.0: "If there's no manager, all Manager activities should
default to all board members")."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import Role, RoleAssignment
from community.tests.factories import LotFactory, make_member
from core import manager_routing
from core.policy import SYSTEM, invalidate_roles
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _end_manager(user):
    with system_access("test"):
        row = RoleAssignment.objects.active().get(role=Role.MANAGER, person__user=user)
    community.end_role(
        row, end_date=timezone.localdate() - datetime.timedelta(days=1), actor=SYSTEM
    )
    invalidate_roles()
    user.__dict__.pop("_roles_cache", None)


def test_manager_serving_needs_an_open_role_and_an_active_login():
    assert not manager_routing.manager_serving()
    manager = make_member(roles=[Role.MANAGER])
    assert manager_routing.manager_serving()
    manager.is_active = False
    manager.save(update_fields=["is_active"])
    assert not manager_routing.manager_serving()
    manager.is_active = True
    manager.save(update_fields=["is_active"])
    _end_manager(manager)
    assert not manager_routing.manager_serving()


@pytest.mark.parametrize(
    ("text", "without"),
    [
        ("The manager: issue the certificate", "The board: issue the certificate"),
        ("The board or manager: reply", "The board: reply"),
        ("The manager or a board member: write the checks", "A board member: write the checks"),
        (
            "The treasurer or manager: send owners the budget",
            "The treasurer or another board member: send owners the budget",
        ),
        ("The committee: vote", "The committee: vote"),
        ("The managers' meeting", "The managers' meeting"),
        ("", ""),
    ],
)
def test_next_lines_name_the_board_only_when_no_manager_serves(text, without):
    assert manager_routing.who_words(text) == without
    make_member(roles=[Role.MANAGER])
    assert manager_routing.who_words(text) == text


def test_the_stage_tracker_says_who_acts_both_ways():
    from core.workflow import strip
    from ledger.models import ResaleRequest

    obj = ResaleRequest(pk=999_001, state="submitted", lot_id=None)
    assert strip(obj).next_who == "The board: start preparing it"
    make_member(roles=[Role.MANAGER])
    assert strip(obj).next_who == "The manager: start preparing it"


def test_arc_completeness_check_goes_to_the_board_without_a_manager():
    from arc import services as arc
    from core import policy

    reviewer = make_member(roles=[Role.ARC_REVIEWER], lots=[LotFactory()])
    board = make_member(board=True)
    assert arc.intake_role() == policy.BOARD  # it was the committee before 0.88.0
    assert arc.does_intake(board) and not arc.does_intake(reviewer)
    manager = make_member(roles=[Role.MANAGER])
    assert arc.intake_role() == policy.MANAGER
    assert arc.does_intake(manager) and not arc.does_intake(board)
    _end_manager(manager)
    assert arc.intake_role() == policy.BOARD


def test_who_must_act_is_the_permission_holders_less_own_matters():
    from ledger import services as ledger

    lot = LotFactory()
    board_owner = make_member(board=True, lots=[lot])
    board = make_member(board=True)
    manager = make_member(roles=[Role.MANAGER])
    make_member(roles=[Role.AUDITOR])
    req = ledger.request_resale(lot=lot, requester_name="Seller", actor=board_owner)
    got = {u.pk for u in manager_routing.who_must_act("resale.manage", req)}
    assert got == {board.pk, manager.pk}
    _end_manager(manager)
    assert {u.pk for u in manager_routing.who_must_act("resale.manage", req)} == {board.pk}


def test_topic_requests_wait_in_the_boards_my_items_not_the_askers_own():
    from core.my_items import items_for
    from governance import agenda

    lot = LotFactory()
    owner = make_member(lots=[lot])
    board = make_member(board=True)
    board_lot = LotFactory()
    asker_on_board = make_member(board=True, lots=[board_lot])
    manager = make_member(roles=[Role.MANAGER])
    req = agenda.request_topic(lot=lot, title="Pool hours", actor=owner)
    url = reverse("agenda_item", args=[req.agenda_item_id])

    def has(user):
        return any(i.url == url for i in items_for(user))

    assert has(board) and has(asker_on_board)
    assert not has(manager) and not has(owner)
    own = agenda.request_topic(lot=board_lot, title="My fence", actor=asker_on_board)
    own_url = reverse("agenda_item", args=[own.agenda_item_id])
    assert not any(i.url == own_url for i in items_for(asker_on_board))
    assert any(i.url == own_url for i in items_for(board))

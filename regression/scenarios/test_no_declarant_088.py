"""No seat type, no "appointed by" (owner 2026-12-08, 0.88.0): "Remove the
Appointed by and Seat Types - the declarant isn't a factor anymore."

A board member records a seat and grants an ARC role through the person page
without being asked either; the seat is stored owner-elected and the ARC member
appointed by the board; no page shows a seat type, and the records stored
before keep their values."""

from __future__ import annotations

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db

WORDS = (
    "Seat type",
    "seat_type",
    "Appointed by",
    "appointed_by",
    "Declarant",
    "declarant",
    "Owner-elected",
    "owner-elected",
)


def _new_person(name):
    from community import services
    from core.policy import SYSTEM

    return services.record_person(display_name=name, actor=SYSTEM)


def _sys():
    from core.scoping import system_access

    return system_access("persona: no declarant")


@pytest.mark.scenario("people.no_declarant", persona="president")
def test_the_person_page_asks_no_seat_type_or_appointing_body(world, as_, effects):
    target = _new_person("Quinn Fictional [seat form]")
    page = as_("president").get(reverse("person_detail", args=[target.pk])).content.decode()
    assert "Record a board seat" in page and "Grant ARC, auditor or manager role" in page
    for word in WORDS:
        assert word not in page, word


@pytest.mark.scenario("people.no_declarant", persona="president")
def test_a_new_arc_member_is_recorded_as_appointed_by_the_board(world, as_, effects):
    from community.models import AppointedBy, Role, RoleAssignment

    target = _new_person("Sage Fictional [arc]")
    response = as_("president").post(
        reverse("person_add_role", args=[target.pk]),
        {"role": Role.ARC_REVIEWER, "start_date": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    with _sys():
        row = RoleAssignment.objects.get(person=target, role=Role.ARC_REVIEWER)
    assert row.appointed_by == AppointedBy.BOARD
    assert effects.audit("role.granted")[-1].actor_id == world.user("president").pk


@pytest.mark.scenario("people.no_declarant", persona="treasurer")
def test_a_new_board_seat_is_proposed_owner_elected_without_asking(world, as_, effects):
    from community.models import BoardSeat, BoardSeatNomination, SeatType

    target = _new_person("Tatum Fictional [seat]")
    response = as_("treasurer").post(
        reverse("person_add_seat", args=[target.pk]),
        {"term_start": timezone.localdate().isoformat()},
    )
    assert response.status_code == 302
    with _sys():
        rows = list(BoardSeatNomination.objects.filter(person=target)) + list(
            BoardSeat.objects.filter(person=target)
        )
    assert rows and all(r.seat_type == SeatType.OWNER_ELECTED for r in rows)


@pytest.mark.scenario("people.no_declarant", persona="sole_owner")
def test_the_directory_and_person_pages_show_no_seat_type_for_stored_seats(world, as_, effects):
    from community.models import BoardSeat, SeatType

    with _sys():
        seat = BoardSeat.objects.active().filter(person=world["president"].person).first()
        BoardSeat.objects.filter(pk=seat.pk).update(seat_type=SeatType.DECLARANT_APPOINTED)
    directory = as_("sole_owner").get(reverse("directory")).content.decode()
    person = (
        as_("secretary")
        .get(reverse("person_detail", args=[world["president"].person.pk]))
        .content.decode()
    )
    for page in (directory, person):
        assert "Declarant-appointed" not in page and "Owner-elected" not in page
    with _sys():
        # The stored value is kept (history), only no longer shown.
        assert BoardSeat.objects.get(pk=seat.pk).seat_type == SeatType.DECLARANT_APPOINTED

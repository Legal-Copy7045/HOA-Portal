"""Catch-up part 43, the vote record of a member who left later that day (#680)."""

import pytest

from community import services as community
from community.models import BoardSeat, Office
from community.tests.factories import days_ago
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from governance import agenda, vote_record  # noqa: F401
from governance.tests.test_vote_record import (  # noqa: F401
    _bytes,
    _consent,
    _download,
    _rules_before_0870,
    board,
)

pytestmark = pytest.mark.django_db


def _resign(user):
    with system_access("t"):
        seat = BoardSeat.objects.get(person__user=user)
    community.end_board_seat(seat, reason="resigned", actor=SYSTEM)


def test_a_director_who_resigns_after_adoption_still_prints_with_their_signature(
    client,
    board,  # noqa: F811
):
    item, _ = _consent(board)
    _resign(board[2])
    text = " ".join(pdf_text(_bytes(_download(client, board[0], item))).split())
    assert f"/s/ {agenda._person(board[2]).display_name}" in text


def test_the_record_keeps_the_office_of_a_member_who_resigned_later_that_day(
    client,
    board,  # noqa: F811
):
    community.record_office(
        person=agenda._person(board[2]),
        office=Office.PRESIDENT,
        start_date=days_ago(90),
        actor=SYSTEM,
    )
    item, _ = _consent(board)
    _resign(board[2])
    text = " ".join(pdf_text(_bytes(_download(client, board[0], item))).split())
    name = agenda._person(board[2]).display_name
    assert f"/s/ {name}, President" in text

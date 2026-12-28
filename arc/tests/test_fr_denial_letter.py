# ruff: noqa: F811
"""Review 2026-12-28 (C5): a denial for an applicant with no email address is emailed to
nobody. The board and whoever sends Paper mail then have "Mail the decision letter: <home>"
on My items, once, until the letter is sent by mail or the request moves on. Fictional data."""

import pytest

from arc import services
from arc.models import ArcState
from arc.tests.test_approval_acknowledgement import _later, _titles, submitted, w  # noqa: F401
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _deny(w):
    req = submitted(w)
    decision = services.decide(
        req,
        outcome=ArcState.DENIED,
        reasons="Taller than the fence rule allows",
        citation="Declaration Article VI",
        actor=w["reviewer"],
    )
    req.refresh_from_db()
    assert req.state == ArcState.DENIED
    return req, decision


def _no_email(user):
    from accounts.models import User
    from community.models import Person

    User.objects.filter(pk=user.pk).update(email="")
    with system_access("t"):
        Person.objects.filter(user=user).update(email="")


def test_a_denial_nobody_was_emailed_is_on_my_items_until_the_letter_is_mailed(w):
    from comms import document_send

    _no_email(w["owner"])
    req, decision = _deny(w)
    title = f"Mail the decision letter: {req.lot.label}"
    assert _titles(w["board"]).count(title) == 1
    assert title in _titles(w["manager"])  # sends Paper mail
    assert title not in _titles(w["owner"])
    result = document_send.send(
        "arc_decision", str(decision.pk), channel=document_send.MAIL, actor=w["board"]
    )
    assert result["letters"] == 1
    assert title not in _titles(w["board"]) and title not in _titles(w["manager"])


def test_a_denial_that_was_emailed_asks_nothing(w):
    req, _decision = _deny(w)
    assert f"Mail the decision letter: {req.lot.label}" not in _titles(w["board"])


def test_the_line_ends_after_sixty_days_and_never_shows_on_ones_own_home(w):
    from community.tests.factories import make_member

    _no_email(w["owner"])
    req, _decision = _deny(w)
    title = f"Mail the decision letter: {req.lot.label}"
    neighbor_on_board = make_member(board=True, lots=[w["lot"]])
    assert title not in _titles(neighbor_on_board)
    with _later(61):
        assert title not in _titles(w["board"])

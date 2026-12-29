# ruff: noqa: F811
"""Review 2026-12-28 (C7, S5, C4): what the release of the pre-launch hold asks again of a
held email, and what becomes of an owner notice that is never emailed. The email choice is
asked only of mail that was sent because of it (an owner communication, a statement);
"still an owner" only of someone who was one when it was written. Fictional data only."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from comms.tests.test_mailhold_release import (  # noqa: F401
    _consent,
    _decide_and_run,
    _outcomes,
    _send,
    production,
)
from community.models import Ownership
from community.tests.factories import LotFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db


def _people():
    board = make_member(board=True, email="board.one@example.com")
    owner = make_member(lots=[LotFactory()], email="owner.a@example.com")
    return board, owner


def test_c7_a_held_arc_decision_reaches_an_applicant_who_chose_paper(production):
    """The ARC decision email goes to the applicant whatever their delivery
    choice (arc.notify.denial_recipients); held and released, it still does."""
    board, owner = _people()
    _consent(owner, electronic_notice_consent=False)  # chose paper at sign-up
    _send("owner.a@example.com", kind="notice", about=("arc_decision", 7), subject="Your request")
    _decide_and_run(board)
    assert list(_outcomes().values()) == [("released", "")], _outcomes()
    assert [m.to for m in mail.outbox] == [["owner.a@example.com"]]


def test_c7_a_held_owner_notice_still_needs_the_email_choice(production):
    """An owner communication was emailed because of the choice: withdrawn while
    it was held, it is skipped (and goes on paper), as before."""
    from comms.tests.test_messages_reach_everyone import _notice, _on_paper

    board, owner = _people()
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    _consent(owner, electronic_notice_consent=False)
    _decide_and_run(board)
    assert ("skipped", "no_consent") in _outcomes().values()
    assert not mail.outbox and owner.person.pk in _on_paper(comm)


def _sell(owner, days_ago: int) -> None:
    day = timezone.localdate() - datetime.timedelta(days=days_ago)
    with system_access("test"):
        Ownership.objects.filter(person=owner.person).update(end_date=day)


def test_mail_written_to_someone_who_had_already_left_is_still_sent(production):
    """A former owner's statement or refund notice held by the hold: they had
    left before it was written, so "no longer an owner" is no reason to drop it."""
    board, owner = _people()
    _sell(owner, 3)
    _send("owner.a@example.com", kind="account", about=("refund", 7), subject="Your credit")
    _decide_and_run(board)
    assert list(_outcomes().values()) == [("released", "")], _outcomes()


def test_mail_to_an_owner_who_left_while_it_was_held_is_skipped(production):
    """Also when the sale is then recorded with an earlier date: they were the
    owner on record when it was written."""
    board, owner = _people()
    _send("owner.a@example.com", kind="account", about=("arc_decision", 7), subject="Your request")
    _sell(owner, 2)
    _decide_and_run(board)
    assert list(_outcomes().values()) == [("skipped", "not_current")], _outcomes()
    assert not mail.outbox


@pytest.mark.parametrize("how", ["expired", "none"])
def test_c4_a_held_owner_notice_that_is_never_emailed_goes_on_paper(production, how):
    """A meeting notice's email kept by the hold for over 60 days, or left out
    with Send none, gets its letter as one skipped at the release does; Paper
    mail then lists it for the board."""
    from comms import mailhold_release
    from comms.models import HeldMessage, HeldOutcome
    from comms.tests.test_mailhold_release import _age, _decide
    from comms.tests.test_messages_reach_everyone import _notice, _on_paper

    board, owner = _people()
    _consent(owner, electronic_notice_consent=True)
    comm = _notice()
    held = HeldMessage.objects.get(channel="email", kind="notice")
    assert owner.person.pk not in _on_paper(comm)
    if how == "expired":
        _age(held.pk, 61)
        assert mailhold_release.expire_old() == 1
        assert HeldOutcome.objects.get(held=held).outcome == "expired"
    else:
        _decide(board, "none")
        assert HeldOutcome.objects.get(held=held).outcome == "discarded"
    assert owner.person.pk in _on_paper(comm)

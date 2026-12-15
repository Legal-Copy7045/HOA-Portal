"""Persona walks for 0.112.0: closing the imported history in one go
(D-HISTORY-CLOSE, owner 2026-12-15).

A board member asks to close every month and year of a fictional history;
the one who asked is refused when they try to confirm; a different board
member confirms and each period is closed with the history. Staff, the
sysadmin and owners can't ask. Every scenario runs in the shared persona
world's savepoint. All data is fictional."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.core.exceptions import PermissionDenied

from ledger.tests import historic_helpers as h

pytestmark = pytest.mark.django_db

FUNCTION = "books.close_history"
MONTHS = ("2019-01", "2019-02", "2019-03")


@pytest.fixture
def history(world, monkeypatch):
    """Three fictional months of 2019 history; the books' own start is the
    world's (step 2 is walked in the books start scenarios)."""
    from ledger.books import start_history
    from operations.models import ExpenseCategory

    ExpenseCategory.objects.get_or_create(code="5100", defaults={"name": "Lawn care"})
    h.import_package(h.quarter(MONTHS), "2019-01", "2019-03", world.user("president"))
    monkeypatch.setattr(start_history, "plan", lambda *a, **k: SimpleNamespace(can_confirm=False))
    monkeypatch.setattr(start_history, "pending", lambda: None)


def _ask(world, who):
    from ledger.books import close_history

    plan = close_history.plan(close_history._history_months()[1])
    return close_history.ask(
        through=plan.through, expect=plan.key(), actor=world.user(who), request=None
    )


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize(("who", "second"), [("president", "treasurer"), ("secretary", "director")])
def test_one_board_member_asks_and_a_different_one_confirms(world, effects, history, who, second):
    from ledger.books import close_history, periods
    from ledger.books.funds import BooksError
    from ledger.books.models import CloseHow

    req = _ask(world, who)
    assert effects.audit("books.history_close_requested")
    with pytest.raises(BooksError):  # never their own request
        close_history.confirm(req, actor=world.user(who), request=None)
    close_history.confirm(req, actor=world.user(second), request=None)
    assert effects.audit("books.history_closed")
    for key in MONTHS:
        assert periods.standing_closes()[key].how == CloseHow.PAST


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner"])
def test_nobody_off_the_board_closes_the_history(world, effects, history, who):
    effects.mark()
    with pytest.raises(PermissionDenied):
        _ask(world, who)
    assert effects.nothing_changed(), effects.changes()

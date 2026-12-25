"""One waiting notice that cannot take effect never holds up the later ones.

Changes that wait out a notice period are carried out oldest first by one job.
A notice whose kind no release registers any more (a retired feature), or
whose handler raises, ends as "Did not take effect" with the board told, and
the notices after it still take effect. My items and the notice's own
cancel keep working for a retired kind."""

import datetime

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.tests.factories import make_member
from core import delayed
from core.models import DelayedAction

pytestmark = pytest.mark.django_db


def _waiting(kind, user, hours_ago, approvals_needed=0):
    return DelayedAction.objects.create(
        kind=kind,
        summary=f"Change {kind}",
        proposed_by=user,
        proposed_at=timezone.now() - datetime.timedelta(hours=hours_ago),
        approvals_needed=approvals_needed,
        delay_hours=1,
    )


@pytest.fixture
def fine():
    """A kind that works, registered for the test only."""
    applied = []
    delayed._handlers()
    delayed.register(
        "test.fine", delayed.Handler(apply=lambda a: applied.append(a.pk) or "", url=lambda a: "/")
    )
    yield applied
    delayed.HANDLERS.pop("test.fine", None)


@pytest.fixture
def broken():
    def boom(action):
        raise RuntimeError("Pat Example, 12 Sample Lane")  # an error's text can name someone

    delayed._handlers()
    delayed.register("test.broken", delayed.Handler(apply=boom, url=lambda a: "/"))
    yield
    delayed.HANDLERS.pop("test.broken", None)


def test_a_retired_kind_ends_as_not_done_and_later_notices_take_effect(fine):
    user = make_member(board=True)
    retired = _waiting("test.retired", user, hours_ago=48)  # older: comes first
    later = _waiting("test.fine", user, hours_ago=24)
    assert delayed.apply_due() == 2
    assert fine == [later.pk]
    state = delayed.state(retired)
    assert state.state == delayed.FAILED
    assert retired.events.get(kind="failed").note == delayed.RETIRED_NOTE
    assert delayed.apply_due() == 0  # ended: never tried again


def test_a_handler_error_ends_as_not_done_and_later_notices_take_effect(fine, broken, caplog):
    user = make_member(board=True)
    bad = _waiting("test.broken", user, hours_ago=48)
    later = _waiting("test.fine", user, hours_ago=24)
    with caplog.at_level("ERROR", logger="core.delayed"):
        assert delayed.apply_due() == 1
    assert fine == [later.pk]
    assert delayed.state(bad).state == delayed.FAILED
    assert bad.events.get(kind="failed").note == delayed.ERROR_NOTE
    # The audit row and the log carry the kind and the error's class, never its text.
    row = AuditEvent.objects.filter(action="delayed.failed").latest("id")
    assert row.outcome == "failure" and row.metadata["delayed_id"] == bad.pk
    said = " ".join(str(r.__dict__) for r in caplog.records) + str(row.metadata)
    assert "RuntimeError" in said and "Pat Example" not in said and "Sample Lane" not in said
    assert delayed.apply_due() == 0


def test_the_board_is_told_which_notice_did_not_take_effect(
    broken, django_capture_on_commit_callbacks
):
    user = make_member(board=True)
    _waiting("test.broken", user, hours_ago=48)
    with django_capture_on_commit_callbacks(execute=True):
        delayed.apply_due()
    told = [m for m in mail.outbox if m.subject.endswith("Not done: Change test.broken")]
    assert told and user.email in {to for m in told for to in m.to}
    assert "nothing was changed" in told[0].body and "proposed again" in told[0].body


def test_my_items_and_cancel_work_for_a_retired_kind_waiting_for_agreement():
    user = make_member(board=True)
    other = make_member(board=True)
    action = _waiting("test.retired", other, hours_ago=1, approvals_needed=1)
    items = delayed.board_items(user)
    mine = [i for i in items if i.title == action.summary]
    assert len(mine) == 1 and mine[0].decision == ()
    assert "no longer part of the portal" in mine[0].detail
    assert delayed.expires_at(action) is None
    assert delayed.cancel(action, actor=user).state == delayed.CANCELLED


def test_the_proposer_of_a_retired_kind_still_has_a_decisions_page(client):
    user = make_member(board=True)
    make_member(board=True)
    action = _waiting("test.retired", user, hours_ago=1, approvals_needed=1)
    assert not delayed.may_agree(action, user) and not delayed.could_agree(action, user)
    client.force_login(user)
    assert client.get(reverse("decisions")).status_code == 200
    with pytest.raises(delayed.DelayedError, match="no longer part of the portal"):
        delayed.agree(action, actor=user)

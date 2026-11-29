"""Records disposal by security level (D111): two board members at High; one
board member with a 7-day notice at Medium and Low, cancellable by any board
member, sooner with a second board member's confirmation."""

import datetime

import pytest
from django.core import mail
from django.utils import timezone

from community.tests.factories import make_member
from core import delayed, security_level
from documents import retention, services
from documents.models import DisposalDecision, DocumentDisposal
from documents.tests.helpers import pdf

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def board2():
    return make_member(board=True)


def _propose(actor):
    today = timezone.localdate()
    services.create_document(
        title="2015 ledger",
        category="financial",
        visibility="board",
        file=pdf("ledger.pdf"),
        dated_on=today.replace(year=today.year - 11),
        actor=actor,
    )
    [item] = retention.preview()["ready"]
    return retention.propose([item.version.pk], reason="Schedule", actor=actor)


def test_at_high_a_second_board_member_confirms(board, board2):
    security_level.set_initial("high")
    req = _propose(board)
    assert delayed.open_for(req) is None
    with pytest.raises(retention.RetentionError, match="different board member"):
        retention.decide(req, approve=True, actor=board)
    assert retention.decide(req, approve=True, actor=board2) == 1


def test_at_medium_it_takes_effect_after_seven_days(
    board, board2, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        req = _propose(board)
    action = delayed.open_for(req, retention.DELAYED_KIND)
    assert action is not None and action.delay_hours == 7 * 24
    assert any(m.subject.startswith("[Board] Notice:") for m in mail.outbox)
    with pytest.raises(retention.RetentionError, match="takes effect on"):
        retention.decide(req, approve=True, actor=board)
    assert delayed.apply_due(timezone.now() + datetime.timedelta(days=6)) == 0
    assert DocumentDisposal.objects.count() == 0
    assert delayed.apply_due(timezone.now() + datetime.timedelta(days=7, minutes=1)) == 1
    assert DocumentDisposal.objects.count() == 1
    assert DisposalDecision.objects.get(request=req).approved


@pytest.mark.parametrize("level", ["medium", "low"])
def test_any_board_member_cancels_it(level, board, board2):
    if level != "medium":
        security_level.set_initial(level)
    req = _propose(board)
    action = delayed.open_for(req, retention.DELAYED_KIND)
    delayed.cancel(action, actor=board2, note="Audit pending")
    assert DisposalDecision.objects.get(request=req).approved is False
    assert delayed.apply_due(timezone.now() + datetime.timedelta(days=8)) == 0
    assert DocumentDisposal.objects.count() == 0


def test_a_second_board_member_may_confirm_sooner(board, board2):
    req = _propose(board)
    assert retention.decide(req, approve=True, actor=board2) == 1
    action = delayed.recent()[0].action
    assert delayed.state(action).state == delayed.CANCELLED
    assert delayed.apply_due(timezone.now() + datetime.timedelta(days=8)) == 0
    assert DocumentDisposal.objects.count() == 1

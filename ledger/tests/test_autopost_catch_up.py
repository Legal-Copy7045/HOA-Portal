"""The daily check posts a month the 1st's run missed (rule ``dues.auto_post``).

The scheduler only makes up a run missed by a few minutes, so a server that
was off or restarting at the 1st's minute left the month unposted until a
board member pressed Post. Now the daily check posts it by itself, once, and
the board hears only when that fails. A month already on some homes is left
to the board, as before."""

import datetime

import pytest
import time_machine
from django.core import mail
from django.utils import timezone

from community import services as community
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import autopost
from ledger import services as ledger
from ledger.models import AssessmentPostingCheck, EntryKind, LedgerEntry
from ledger.tasks import monthly_assessments_check

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    board = make_member(board=True, lots=[LotFactory()])
    community.set_rule(
        key="dues.monthly_cents", value="7500", citation="Declaration §7.2 (demo)", actor=board
    )
    return {"board": board, "owner": make_member(lots=[LotFactory()])}


def _auto(w, on=True, late=False):
    """Switched on before this month's 1st (``late``: only now)."""
    before = timezone.localtime().replace(day=1) - datetime.timedelta(days=3)
    with time_machine.travel(timezone.now() if late else before):
        community.set_rule(
            key="dues.auto_post",
            value="true" if on else "false",
            citation="Board resolution 2026-04 (demo)",
            actor=w["board"],
        )


@pytest.fixture
def missed_day():
    """A day after the 1st's run should have happened (today, or the 1st past
    its run when the suite runs on the 1st before it), as ``test_autopost``."""
    now = timezone.localtime()
    first = datetime.datetime.combine(
        now.date().replace(day=1), datetime.time(ledger.AUTO_POST_DEADLINE_HOUR + 3), now.tzinfo
    )
    with time_machine.travel(max(now, first), tick=True):
        yield timezone.localdate()


def _charged(day):
    with system_access("test"):
        return LedgerEntry.objects.filter(kind=EntryKind.ASSESSMENT, period=f"{day:%Y-%m}").count()


def test_the_daily_check_posts_a_month_the_first_missed(
    w, missed_day, django_capture_on_commit_callbacks
):
    _auto(w)
    with django_capture_on_commit_callbacks(execute=True):
        assert monthly_assessments_check(0) is False  # posted: nothing to tell the board
    assert _charged(missed_day) == 2
    assert not mail.outbox and autopost.missed() is None
    # The next day's check adds nothing: each home is charged once.
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.catch_up() == 0 and monthly_assessments_check(0) is False
    assert _charged(missed_day) == 2


def test_switching_it_on_after_the_first_charges_nobody_that_month(w, missed_day):
    """The month was never lost: it stays with the board's Post button."""
    _auto(w, late=True)
    assert autopost.catch_up() == 0
    assert _charged(missed_day) == 0


def test_switching_it_on_minutes_after_the_run_waits_for_the_next_first(w, missed_day):
    """On at 5:45 AM on the 1st, the run was at 5:23: the month was not lost."""
    first = timezone.localtime().replace(day=1, hour=5, minute=45)
    with time_machine.travel(first):
        community.set_rule(
            key="dues.auto_post",
            value="true",
            citation="Board resolution 2026-04 (demo)",
            actor=w["board"],
        )
    assert autopost.catch_up() == 0
    assert _charged(missed_day) == 0


def test_nothing_is_posted_while_automatic_posting_is_off(w, missed_day):
    assert autopost.catch_up() == 0
    assert _charged(missed_day) == 0


def test_a_month_already_on_some_homes_is_left_to_the_board(
    w, missed_day, django_capture_on_commit_callbacks
):
    """A home that got its first owner after the run is not charged for the
    month by the check: the board decides with the Post button, as before."""
    _auto(w)
    ledger.post_monthly_assessments(year=missed_day.year, month=missed_day.month, actor=SYSTEM)
    make_member(lots=[LotFactory()])
    with django_capture_on_commit_callbacks(execute=True):
        assert autopost.catch_up() == 0
        assert monthly_assessments_check(0) is True  # the board is emailed, as before
    assert _charged(missed_day) == 2


def test_no_amount_set_records_why_and_emails_the_board(
    w, missed_day, django_capture_on_commit_callbacks
):
    _auto(w)
    community.set_rule(key="dues.monthly_cents", value="", citation="", actor=SYSTEM)
    with django_capture_on_commit_callbacks(execute=True):
        assert monthly_assessments_check(0) is True
    row = AssessmentPostingCheck.objects.get(period=f"{missed_day:%Y-%m}")
    assert row.reason == "no_amount" and row.failed_at is not None
    assert "no monthly amount is set" in mail.outbox[0].body
    assert _charged(missed_day) == 0

"""Meeting notices (issue #678): the notice states the agenda, waits for a meeting still
to come, and letters not mailed yet are no notice (68 Pa.C.S. § 5308)."""

import datetime
from zoneinfo import ZoneInfo

import pytest
import time_machine
from django.urls import reverse
from django.utils import timezone

from comms import owner_comms
from comms.models import CommunicationRelease
from community import services as community
from core.scoping import system_access
from governance import services as gov
from governance import statute_rules
from governance.models import Meeting, MeetingStatus
from governance.tests.test_live_meeting_090 import _client, w

pytestmark = pytest.mark.django_db
DAY = datetime.timedelta(days=1)
ET = ZoneInfo("America/New_York")
__all__ = ["w"]


def _annual(w, days=30, **kw):
    return gov.create_meeting(
        title="Annual meeting",
        kind=kw.pop("kind", "annual"),
        location="Clubhouse",
        starts_at=kw.pop("starts_at", timezone.now() + days * DAY),
        agenda=kw.pop("agenda", "1. Budget for next year\n2. Removal of a director"),
        actor=w["board"][0],
        **kw,
    )


def test_the_notice_states_the_items_on_the_agenda(w):
    m = _annual(w)
    _s, body, _f = gov.meeting_notice_wording(m)
    assert "Budget for next year" in body and "Removal of a director" in body


def test_a_canceled_meetings_waiting_notice_is_not_sent(w):
    b = w["board"]
    m = _annual(w)
    comm = gov.draft_notice(m, actor=b[0])
    gov.set_meeting_status(m, MeetingStatus.CANCELLED, actor=b[0])
    with pytest.raises(owner_comms.CommunicationError):
        owner_comms.approve(comm, actor=b[1])
    m.refresh_from_db()
    with system_access("t"):
        assert not CommunicationRelease.objects.filter(communication=comm).exists()
    assert m.notice_sent_at is None


def test_a_past_meetings_waiting_notice_is_not_sent(w):
    b = w["board"]
    m = _annual(w, 20)
    comm = gov.draft_notice(m, actor=b[0])
    with (
        time_machine.travel(timezone.now() + 21 * DAY, tick=False),
        pytest.raises(owner_comms.CommunicationError),
    ):
        owner_comms.approve(comm, actor=b[1])
    with system_access("t"):
        assert not CommunicationRelease.objects.filter(communication=comm).exists()


def test_a_late_notice_with_no_rule_set_is_flagged_by_the_acts_ten_days(w):
    m = _annual(w, 3)
    assert gov.notice_shortfall_days(m) == 7


def test_a_rule_below_the_acts_ten_days_is_held_to_ten(w):
    community.set_rule(
        key="meeting.owner_notice_days", value="3", citation="Bylaws 2.4", actor=w["board"][0]
    )
    assert gov.notice_mail_by(_annual(w, 30)) == timezone.localdate() + 20 * DAY


def test_a_notice_more_than_sixty_days_ahead_is_flagged(w):
    m = _annual(w, 90)
    page = (
        _client(w["board"][0])
        .get(reverse("meeting_detail", args=[m.pk]) + "?step=notice")
        .content.decode()
    )
    step = page[page.index('id="ws-notice"') : page.index('id="ws-agenda"')]
    assert "60 days" in step


def test_ten_day_count_across_the_clock_change(w):
    community.set_rule(
        key="meeting.owner_notice_days", value="10", citation="68 Pa.C.S. 5308", actor=w["board"][0]
    )
    at = datetime.datetime(2027, 3, 17, 19, tzinfo=ET)
    m = Meeting(kind="annual", starts_at=at)
    assert gov.notice_mail_by(m) == datetime.date(2027, 3, 7)
    late = datetime.datetime(2027, 3, 7, 23, 30, tzinfo=ET)
    assert gov.notice_shortfall_days(m, late) is None
    assert gov.notice_shortfall_days(m, late + datetime.timedelta(hours=1)) == 1


def test_unmailed_paper_notice_does_not_open_an_amendment_vote(w):
    """Notice by mail counts when deposited (5308(b)(1)); the letters are only queued."""
    b = w["board"]
    m = _annual(w, 30)
    comm = gov.draft_notice(m, actor=b[0])
    owner_comms.approve(comm, actor=b[1])
    m.refresh_from_db()
    st = owner_comms.status(comm)
    assert st.paper == owner_comms.PAPER_OPEN  # not mailed
    with (
        time_machine.travel(m.starts_at - 10 * DAY, tick=False),
        pytest.raises(statute_rules.StatuteError),
    ):
        statute_rules.check_amendment_meeting(m, m.starts_at)


def test_an_owners_meeting_without_an_agenda_sends_no_notice(w):
    m = _annual(w, agenda="")
    with pytest.raises(gov.GovernanceError, match="agenda"):
        gov.draft_notice(m, actor=w["board"][0])


@pytest.mark.parametrize(
    "first,second,third",
    [
        # across the March clock change, same wall-clock hour, 15 calendar days
        ((2027, 2, 28, 19, 0), (2027, 3, 7, 19, 0), (2027, 3, 15, 19, 0)),
        # an earlier hour on the fifteenth day
        ((2027, 5, 3, 19, 0), (2027, 5, 10, 19, 0), (2027, 5, 18, 18, 30)),
    ],
)
def test_fifteen_days_of_adjournment_count(w, first, second, third):
    a, b, c = (datetime.datetime(*d, tzinfo=ET) for d in (first, second, third))
    with time_machine.travel(b + datetime.timedelta(hours=1), tick=False):
        m1, m2, m3 = (_annual(w, starts_at=d) for d in (a, b, c))
        statute_rules.record_no_quorum(m1, to_meeting=m2, actor=w["board"][0])
        row = statute_rules.record_no_quorum(m2, to_meeting=m3, actor=w["board"][0])
        assert row.notice_states_fallback

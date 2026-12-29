"""The owners' daily summary (0.60.0, owner request): every board decision
owners may see reaches each homeowner login once, in one email a day, by
whichever path it was made; minutes published and owner packets too; the
board sees when owners were told."""

import datetime
from datetime import timedelta

import pytest
import time_machine
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from comms.models import DigestItem, Mailing
from community.models import ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core.append_only import AppendOnlyError
from core.models import FeatureSetting
from core.scoping import system_access
from governance import agenda, services
from governance import resolution_summary as summary
from governance.models import (
    DailySummaryLine,
    DailySummaryPaper,
    DailySummaryRun,
    Meeting,
    ResolutionRead,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def w():
    # The recorded start (the migration's row) pinned a day back, so these
    # tests never depend on when the test database was built or on another
    # test's data (CI order, 0.60.0).
    from governance.models import DailySummaryRun

    DailySummaryRun.objects.create(start=True, ran_at=timezone.now() - timedelta(days=1))
    lot = LotFactory()
    board = [make_member(board=True, lots=[LotFactory()]) for _ in range(3)]
    co_a = make_member(lots=[lot], email="co.a@example.com")
    co_b = make_member(lots=[lot], email="co.b@example.com")
    manager = make_member(roles=[Role.MANAGER], email="manager@example.com")
    sysadmin = make_member(roles=[Role.SYSADMIN], email="sysadmin@example.com")
    today = timezone.localdate()

    def record(title, days_ago=0):
        return services.record_resolution(
            kind="resolution",
            title=title,
            text=f"{title} text.",
            adopted_on=today - timedelta(days=days_ago),
            actor=board[0],
        )

    return {
        "board": board,
        "a": co_a,
        "b": co_b,
        "manager": manager,
        "sysadmin": sysadmin,
        "record": record,
        "homeowners": 5,  # three board members with homes and two co-owners
    }


def _to(address):
    return [m for m in mail.outbox if m.to == [address]]


def _day(value):
    return f"{value:%b} {value.day}, {value.year}"


def _no_paper():
    FeatureSetting.objects.update_or_create(key="summary_paper", defaults={"enabled": False})


# --- One email a day, every link ----------------------------------------------------------


def test_several_in_a_day_make_one_email_per_login_with_every_link(w):
    first, second, third = (w["record"](t) for t in ("Pool hours", "Trash cans", "Fence height"))
    mail.outbox = []
    out = summary.send_summaries()
    assert out["email"] == w["homeowners"] and out["digest"] == 0
    for address in ("co.a@example.com", "co.b@example.com"):
        (message,) = _to(address)  # co-owners each get their own
        assert message.subject.endswith(f"Resolutions passed on {_day(first.adopted_on)}")
        for r in (first, second, third):
            assert r.number in message.body and r.title in message.body
            assert reverse("resolution_open", args=[r.pk]) in message.body
        assert "text." not in message.body  # links only, never the resolution's text
    # Staff without a home and logins without community pages get none.
    assert not _to("manager@example.com") and not _to("sysadmin@example.com")


def test_nothing_is_sent_on_a_day_with_none(w):
    mail.outbox = []
    out = summary.send_summaries()
    assert out["email"] == 0 and out["digest"] == 0 and mail.outbox == []


def test_a_rerun_never_tells_anyone_twice_and_the_log_is_kept(w):
    w["record"]("Pool hours")
    summary.send_summaries()
    mail.outbox = []
    assert summary.send_summaries()["email"] == 0
    assert mail.outbox == []
    later = w["record"]("Trash cans")
    summary.send_summaries()
    (message,) = _to("co.a@example.com")
    assert later.title in message.body and "Pool hours" not in message.body
    line = DailySummaryLine.objects.filter(user=w["a"]).first()
    with pytest.raises(AppendOnlyError):
        line.delete()
    assert DailySummaryRun.objects.filter(start=False).count() == 3


def test_a_resolution_already_read_on_the_portal_is_still_sent(w):
    """Every decision is communicated: reading it first changes nothing."""
    r = w["record"]("Pool hours")
    services.mark_resolution_read(r, w["a"])
    mail.outbox = []
    summary.send_summaries()
    assert r.title in _to("co.a@example.com")[0].body


def test_a_login_created_after_it_was_recorded_is_not_sent_it(w):
    w["record"]("Pool hours")
    newcomer = make_member(lots=[LotFactory()], email="new@example.com")
    User.objects.filter(pk=newcomer.pk).update(date_joined=timezone.now() + timedelta(seconds=1))
    mail.outbox = []
    summary.send_summaries()
    assert not _to("new@example.com")


def test_a_weekly_digest_reader_gets_it_in_the_digest(w):
    with system_access("test setup"):
        ContactProfile.objects.update_or_create(
            person=Person.objects.unscoped("t").get(user=w["a"]), defaults={"weekly_digest": True}
        )
    r = w["record"]("Pool hours")
    mail.outbox = []
    out = summary.send_summaries()
    assert out["digest"] == 1 and out["email"] == w["homeowners"] - 1
    assert not _to("co.a@example.com")
    (item,) = DigestItem.objects.filter(user=w["a"])
    assert item.link.endswith(reverse("resolution_open", args=[r.pk]))
    assert DailySummaryLine.objects.get(user=w["a"]).via == "digest"


def test_an_inactive_login_gets_nothing(w):
    w["a"].is_active = False
    w["a"].save(update_fields=["is_active"])
    w["record"]("Pool hours")
    mail.outbox = []
    summary.send_summaries()
    assert not _to("co.a@example.com")


def test_opening_the_link_marks_it_read_for_that_login_only(client, w):
    r = w["record"]("Pool hours")
    client.force_login(w["a"])
    response = client.get(reverse("resolution_open", args=[r.pk]))
    assert response["Location"] == f"{reverse('resolutions')}#res-{r.pk}"
    assert list(ResolutionRead.objects.values_list("user_id", flat=True)) == [w["a"].pk]
    client.force_login(w["sysadmin"])
    assert client.get(reverse("resolution_open", args=[r.pk])).status_code == 404


def test_the_daily_job_is_paused_on_the_test_box(w):
    from core import environment
    from governance.tasks import resolution_summary

    w["record"]("Pool hours")
    mail.outbox = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(environment, "is_test", lambda: True)
        assert resolution_summary(timestamp=0) == 0
    assert mail.outbox == []
    assert resolution_summary(timestamp=0)["email"] == w["homeowners"]


# --- The catch-up after downtime and the recorded start ------------------------------------


def test_after_days_without_a_run_everything_since_the_start_still_goes(w):
    now = timezone.now()
    DailySummaryRun.objects.create(start=True, ran_at=now - timedelta(days=30))
    User.objects.filter(pk=w["a"].pk).update(date_joined=now - timedelta(days=60))
    w["a"].refresh_from_db()
    with time_machine.travel(now - timedelta(days=40), tick=False):
        w["record"]("Before go-live", days_ago=40)
    with time_machine.travel(now - timedelta(days=12), tick=False):
        w["record"]("While the server was down", days_ago=12)
    w["record"]("Today")
    mail.outbox = []
    summary.send_summaries()
    (message,) = _to("co.a@example.com")
    assert "While the server was down" in message.body and "Today" in message.body
    assert "Before go-live" not in message.body
    assert "Resolutions passed from" in message.subject


# --- Every path that ends in an owner-visible decision -------------------------------------


def _meeting(by, *, kind="board", started=False):
    meeting = services.create_meeting(
        title="Board meeting",
        kind=kind,
        location="Clubhouse",
        starts_at=timezone.now() + timedelta(days=5),
        actor=by,
    )
    if started:
        Meeting.objects.filter(pk=meeting.pk).update(
            starts_at=timezone.now() - timedelta(minutes=5)
        )
        meeting.refresh_from_db()
    return meeting


def _votes(item):
    eligible, _excluded = agenda.voters(item)
    return {p.pk: "approve" for p in eligible}


def test_a_meeting_vote_reaches_owners_and_a_private_one_never(w):
    board = w["board"]
    meeting = _meeting(board[0], started=True)
    public = agenda.add_item(
        title="Repave the entrance", meeting=meeting, needs_decision=True, actor=board[0]
    )
    private = agenda.add_item(
        title="Zebra matter for 9 Quail Court",
        meeting=meeting,
        needs_decision=True,
        private=True,
        private_topic="collections",
        actor=board[0],
    )
    agenda.record_meeting_votes(public, votes=_votes(public), actor=board[0])
    agenda.record_meeting_votes(private, votes=_votes(private), actor=board[0])
    mail.outbox = []
    summary.send_summaries()
    (message,) = _to("co.a@example.com")
    assert "Repave the entrance" in message.body
    for m in mail.outbox:
        assert "Zebra" not in m.subject + m.body and "Quail" not in m.body


def test_a_written_consent_reaches_owners(w):
    board = w["board"]
    item = agenda.add_item(title="Pond aerator contract", needs_decision=True, actor=board[0])
    decision = agenda.send(item, path="consent", actor=board[0])
    for member in board:
        agenda.sign(decision, approve=True, fresh=True, actor=member)
    item.refresh_from_db()
    assert item.resolution_id
    mail.outbox = []
    summary.send_summaries()
    assert "Pond aerator contract" in _to("co.b@example.com")[0].body


def test_a_resolution_recorded_on_the_page_reaches_owners(client, w):
    client.force_login(w["board"][0])
    client.post(
        reverse("resolutions"),
        {
            "kind": "policy",
            "title": "Holiday lights",
            "text": "Up by Dec 10.",
            "adopted_on": timezone.localdate().isoformat(),
            "votes_for": 3,
            "votes_against": 0,
            "abstentions": 0,
        },
    )
    mail.outbox = []
    summary.send_summaries()
    assert "Holiday lights" in _to("co.a@example.com")[0].body


def test_minutes_published_are_in_the_summary_once(w):
    board = w["board"]
    meeting = _meeting(board[0], started=True)
    services.set_meeting_status(meeting, "held", actor=board[0])
    meeting.refresh_from_db()
    agenda.publish(meeting, actor=board[0])
    mail.outbox = []
    summary.send_summaries()
    (message,) = _to("co.a@example.com")
    when = _day(timezone.localtime(meeting.starts_at).date())
    assert f"Minutes of the {when} board meeting are published" in message.body
    assert reverse("meetings_archive_meeting", args=[meeting.pk]) in message.body
    agenda.publish(meeting, actor=board[0])  # a republished correction is not announced again
    mail.outbox = []
    summary.send_summaries()
    assert mail.outbox == []


# --- The board's "Owners told" line and paper ---------------------------------------------


def test_the_board_sees_when_owners_were_told(client, w):
    _no_paper()
    r = w["record"]("Pool hours")
    client.force_login(w["board"][0])
    page = client.get(reverse("resolutions")).content.decode()
    assert "Not yet told: goes out" in page and "no paper copies" in page
    summary.send_summaries()
    page = client.get(reverse("resolutions")).content.decode()
    told = f"Owners told: {_day(timezone.localdate())} (summary email to {w['homeowners']} logins"
    assert told in page and "digest 0" in page
    client.force_login(w["a"])
    page = client.get(reverse("resolutions")).content.decode()
    assert 'data-testid="owners-told"' not in page  # the board's line only
    assert r.title in page


def test_owners_without_email_get_a_paper_batch_by_default(client, w):
    owner = make_member(lots=[LotFactory()])
    User.objects.filter(pk=owner.pk).update(email="")
    r = w["record"]("Pool hours")
    out = summary.send_summaries()
    assert out["paper"] == 1
    paper = DailySummaryPaper.objects.get(object_id=r.pk)
    with system_access("t"):
        mailing = Mailing.objects.get(pk=paper.mailing_id)
    assert mailing.letters_count == 1 and r.number in mailing.body
    host = summary.portal_host()
    assert host and not host.startswith("www.")
    assert mailing.body.endswith(
        f"They are on the owner portal at {host}, under Resolutions and policies."
    )
    assert "ask" not in mailing.body.lower() and "copy" not in mailing.body.lower()
    assert summary.send_summaries()["paper"] == 0  # once per item
    client.force_login(w["board"][0])
    page = client.get(reverse("resolutions")).content.decode()
    assert "paper 1)" in page


def test_with_paper_off_no_batch_is_made(w):
    _no_paper()
    owner = make_member(lots=[LotFactory()])
    User.objects.filter(pk=owner.pk).update(email="")
    w["record"]("Pool hours")
    assert summary.send_summaries()["paper"] == 0
    assert not DailySummaryPaper.objects.exists()


def test_the_told_line_when_the_run_found_nobody_to_email(w):
    r = w["record"]("Pool hours")
    User.objects.update(is_active=False)
    summary.send_summaries()
    line = summary.told_status([r])[r.pk]
    assert line.startswith("Summary ran ") and "no homeowner login to email" in line


def test_a_resolution_from_before_the_start_says_so(w):
    future = timezone.now() + timedelta(days=1)
    r = w["record"]("Pool hours")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(summary, "start_at", lambda: future)
        assert "before the daily summary started" in summary.told_status([r])[r.pk]


def test_the_next_run_time_is_named(w):
    _no_paper()
    r = w["record"]("Pool hours")
    zone = timezone.get_current_timezone()
    early = datetime.datetime.combine(timezone.localdate(), datetime.time(6, 0), tzinfo=zone)
    late = datetime.datetime.combine(timezone.localdate(), datetime.time(9, 0), tzinfo=zone)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(summary, "start_at", lambda: r.recorded_at - timedelta(days=1))
        assert "this morning" in summary.told_status([r], now=early)[r.pk]
        assert "tomorrow morning" in summary.told_status([r], now=late)[r.pk]


def test_the_printed_address_drops_www(settings):
    settings.PORTAL_BASE_URL = "https://www.portal.example.org"
    assert summary.portal_host() == "portal.example.org"
    # A non-standard port is printed too, or the address would not work
    # (one rule for every letter: core.pdf.portal_address).
    settings.PORTAL_BASE_URL = "https://portal.example.org:8443"
    assert summary.portal_host() == "portal.example.org:8443"
